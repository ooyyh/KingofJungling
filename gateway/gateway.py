# -*- coding: utf-8 -*-
"""WildHunt 聚合网关 v2 —— 唯一端口，渠道前缀模型，自动路由。

设计:
    所有上游（注册账号 key / 无鉴权端点 / 反代实例）收敛到一个入口:

        http://38.76.223.107:2399/v1

    模型 ID 带渠道前缀:
        chenyii.com/deepseek-v4-flash     ← 注册渠道
        54.90.20.181/qwen2.5:14b          ← 无鉴权 Ollama
        azaki2142.com/gpt-4o              ← 兼容端点

    路由:
        - 带前缀 → 精确路由该渠道（请求时剥掉前缀用真实模型名）
        - 不带前缀 → 全局搜有该模型的所有渠道，按健康分排序
        - 渠道挂了 → 自动切换下一个同模型渠道

上游来源（自动发现，每 5 分钟刷新）:
    1. credentials 表 status=active 有 api_key（渠道名=platform）
    2. endpoints 表 status=alive auth=none（渠道名=host）
    3. instances 表 running（渠道名=host，兼容期保留）

健康分: 成功 +1 / 失败 -3，拉模型成功也加分。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import requests
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "wildhunt.db"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"}

STATE: dict[str, Any] = {"key": "", "port": 2399, "started": time.time(),
                         "stats": {"requests": 0, "errors": 0, "failovers": 0,
                                   "tokens_in": 0, "tokens_out": 0}}

# id -> {channel, type, base, api_key, protocol, score, models, ...}
UPSTREAMS: dict[str, dict] = {}
_lock = threading.Lock()


def db() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB_PATH), timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _channel_name(host_or_url: str) -> str:
    """渠道名：取 host，去掉端口和 www/api 前缀，不能含 /。"""
    s = (host_or_url or "").strip()
    if "://" in s:
        s = s.split("://", 1)[1]
    s = s.split("/")[0].split(":")[0].lower()
    for pre in ("www.", "api."):
        if s.startswith(pre) and s.count(".") > 1:
            s = s[len(pre):]
    return s or "unknown"


# ---------------- 上游发现 ----------------
def discover() -> list[dict]:
    out: list[dict] = []
    c = db()
    try:
        # 1. 注册凭据（最高优先）
        for r in c.execute(
                "SELECT c.id,c.platform,c.api_key,c.meta,e.api_base,e.url "
                "FROM credentials c LEFT JOIN endpoints e ON e.id=c.endpoint_id "
                "WHERE c.status='active' AND c.api_key IS NOT NULL "
                "AND c.api_key!=''"):
            base = (r["api_base"] or r["url"] or ("https://" + str(r["platform"]))) \
                .rstrip("/")
            meta = {}
            try:
                meta = json.loads(r["meta"] or "{}")
            except Exception:
                pass
            base = (meta.get("base") or base).rstrip("/")
            if not base.startswith("http"):
                base = "https://" + base
            out.append({
                "id": f"cred:{r['id']}",
                "channel": _channel_name(r["platform"] or base),
                "type": "credential",
                "base": base,
                "api_key": r["api_key"],
                "protocol": "openai",
                "priority": 100,
            })

        # 2. 无鉴权端点
        covered = {r["endpoint_id"] for r in c.execute(
            "SELECT endpoint_id FROM instances WHERE status='running' "
            "AND endpoint_id IS NOT NULL")}
        for r in c.execute(
                "SELECT id,api_base,url,meta FROM endpoints "
                "WHERE status='alive' AND auth='none' "
                "AND api_base IS NOT NULL AND api_base!=''"):
            if r["id"] in covered:
                continue
            meta = {}
            try:
                meta = json.loads(r["meta"] or "{}")
            except Exception:
                pass
            proto = meta.get("protocol") or "openai"
            base = (r["api_base"] or r["url"]).rstrip("/")
            out.append({
                "id": f"ep:{r['id']}",
                "channel": _channel_name(base),
                "type": "endpoint",
                "base": base,
                "api_key": "",
                "protocol": proto,
                "priority": 50,
            })

        # 3. 反代实例（兼容期保留）
        for r in c.execute(
                "SELECT id,port,upstream FROM instances WHERE status='running'"):
            out.append({
                "id": f"inst:{r['id']}",
                "channel": _channel_name(r["upstream"] or f"inst{r['id']}"),
                "type": "instance",
                "base": f"http://127.0.0.1:{r['port']}",
                "api_key": STATE["key"],
                "protocol": "openai",
                "priority": 30,
            })

        # 渠道名去重（同 channel 多上游加序号）
        seen: dict[str, int] = {}
        for u in out:
            ch = u["channel"]
            seen[ch] = seen.get(ch, 0) + 1
            if seen[ch] > 1:
                u["channel"] = f"{ch}-{seen[ch]}"
    finally:
        c.close()
    return out


def _chat_url(u: dict) -> str:
    b = u["base"].rstrip("/")
    if u["protocol"] == "ollama" and u["type"] != "instance":
        return b + "/api/chat"
    return b + "/chat/completions" if b.endswith("/v1") else b + "/v1/chat/completions"


def refresh_models(u: dict) -> list[str]:
    headers = {**UA, "Accept": "application/json"}
    if u.get("api_key"):
        headers["Authorization"] = f"Bearer {u['api_key']}"
    try:
        if u["protocol"] == "ollama" and u["type"] != "instance":
            r = requests.get(u["base"].rstrip("/") + "/api/tags", timeout=15,
                             headers=headers)
            if r.status_code == 200:
                return [m.get("name") for m in (r.json().get("models") or [])
                        if m.get("name")]
            return []
        base = u["base"].rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        r = requests.get(base + "/models", timeout=15, headers=headers)
        if r.status_code == 200:
            d = r.json()
            return [m.get("id") for m in (d.get("data") or []) if m.get("id")]
    except Exception:
        pass
    return []


def sync_upstreams() -> int:
    global UPSTREAMS
    found = discover()
    with _lock:
        old = UPSTREAMS
        new: dict[str, dict] = {}
        for u in found:
            prev = old.get(u["id"])
            u["score"] = (prev or {}).get("score", 0)
            u["models"] = (prev or {}).get("models", [])
            u["last_ok"] = (prev or {}).get("last_ok")
            u["last_err"] = (prev or {}).get("last_err")
            new[u["id"]] = u
        UPSTREAMS = new
    return len(new)


def health_check() -> dict:
    with _lock:
        ups = list(UPSTREAMS.values())
    ok = bad = 0
    for u in ups:
        models = refresh_models(u)
        with _lock:
            if models:
                u["models"] = models
                u["score"] = (u.get("score", 0) + 2)
                u["last_ok"] = time.strftime("%H:%M:%S")
                ok += 1
            else:
                u["score"] = u.get("score", 0) - 3
                u["last_err"] = time.strftime("%H:%M:%S")
                bad += 1
    return {"ok": ok, "bad": bad, "total": len(ups)}


def _mark(u: dict, ok: bool) -> None:
    with _lock:
        u["score"] = (u.get("score", 0) + 1) if ok else (u.get("score", 0) - 3)
        if ok:
            u["last_ok"] = time.strftime("%H:%M:%S")
        else:
            u["last_err"] = time.strftime("%H:%M:%S")


# ---------------- 路由 ----------------
def _parse_model(model: str) -> tuple[str, str]:
    """拆 '渠道/模型' → (渠道, 模型)。无前缀返回 ('', model)。"""
    if "/" in model:
        ch, real = model.split("/", 1)
        return ch, real
    return "", model


def _candidates(model: str) -> list[tuple[dict, str]]:
    """返回 [(upstream, 真实模型名)] 候选列表，按优先级+健康分。"""
    ch, real = _parse_model(model)
    with _lock:
        ups = list(UPSTREAMS.values())
    out = []
    for u in ups:
        if not (u.get("models") or []):
            continue
        if ch and u["channel"] != ch:
            continue
        if real in u["models"]:
            out.append((u, real))
    if not out and not ch:
        # 无前缀且全局没有：允许没有模型列表的渠道试透传
        for u in ups:
            out.append((u, real))
    out.sort(key=lambda x: (-(x[0].get("priority", 0)),
                            -x[0].get("score", 0)))
    return out[:8]


# ---------------- App ----------------
app = FastAPI(title="WildHunt Gateway", docs_url=None, redoc_url=None)


def _check(authorization: str | None, x_api_key: str | None):
    if not STATE["key"]:
        return
    tok = (authorization or "").replace("Bearer ", "").strip() or (x_api_key or "").strip()
    if tok != STATE["key"]:
        raise HTTPException(401, "invalid api key")


@app.get("/health")
def health():
    with _lock:
        ups = [dict(u) for u in UPSTREAMS.values()]
    return {
        "ok": True, "port": STATE["port"],
        "uptime_s": round(time.time() - STATE["started"]),
        "upstreams": len(ups),
        "channels": len({u["channel"] for u in ups}),
        "healthy": sum(1 for u in ups if (u.get("models") or [])),
        "models_total": sum(len(u.get("models") or []) for u in ups),
        "stats": dict(STATE["stats"]),
    }


@app.get("/v1/models")
def models(authorization: str | None = Header(None),
           x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    with _lock:
        ups = list(UPSTREAMS.values())
    out = []
    for u in ups:
        for m in (u.get("models") or []):
            out.append({
                "id": f"{u['channel']}/{m}",
                "object": "model", "created": 0,
                "owned_by": u["channel"],
            })
    out.sort(key=lambda x: x["id"])
    return {"object": "list", "data": out}


@app.get("/admin/upstreams")
def admin_upstreams(authorization: str | None = Header(None),
                    x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    with _lock:
        ups = [dict(u) for u in UPSTREAMS.values()]
    for u in ups:
        u["model_count"] = len(u.get("models") or [])
        u["sample_models"] = (u.get("models") or [])[:6]
        u.pop("api_key", None)
    return {"items": sorted(ups, key=lambda x: -x.get("score", 0))}


@app.post("/admin/refresh")
def admin_refresh(authorization: str | None = Header(None),
                  x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    n = sync_upstreams()
    h = health_check()
    return {"ok": True, "upstreams": n, "health": h}


def _forward(body: dict, model: str):
    cands = _candidates(model)
    if not cands:
        raise HTTPException(502, f"无可用上游（model={model}）")
    last_err = ""
    for u, real_model in cands:
        payload = dict(body)
        payload["model"] = real_model
        url = _chat_url(u)
        is_ollama = u["protocol"] == "ollama" and u["type"] != "instance"
        if is_ollama:
            payload["stream"] = False
            payload.setdefault("options", {})
            if "max_tokens" in payload:
                payload["options"]["num_predict"] = payload.pop("max_tokens")
            if "temperature" in payload:
                payload["options"]["temperature"] = payload.pop("temperature")
        headers = {**UA, "Content-Type": "application/json"}
        if u.get("api_key"):
            headers["Authorization"] = f"Bearer {u['api_key']}"
        try:
            r = requests.post(url, json=payload, timeout=180,
                              headers=headers, verify=False)
            if r.status_code == 200:
                d = r.json()
                if is_ollama:
                    # Ollama /api/chat -> OpenAI 格式
                    msg = d.get("message") or {}
                    content = msg.get("content") or d.get("response") or ""
                    pin = int(d.get("prompt_eval_count") or 0)
                    pout = int(d.get("eval_count") or 0)
                    STATE["stats"]["tokens_in"] += pin
                    STATE["stats"]["tokens_out"] += pout
                    d = {
                        "id": f"chatcmpl-wh-{int(time.time()*1000)}",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": f"{u['channel']}/{real_model}",
                        "choices": [{
                            "index": 0,
                            "message": {"role": "assistant",
                                        "content": str(content)},
                            "finish_reason": d.get("done_reason") or "stop",
                        }],
                        "usage": {"prompt_tokens": pin,
                                  "completion_tokens": pout,
                                  "total_tokens": pin + pout},
                        "_wh_upstream": u["id"],
                    }
                    if str(content).strip() or not body.get("stream"):
                        _mark(u, True)
                        return d, u
                    last_err = f"{u['channel']}: 空回复"
                    _mark(u, False)
                    STATE["stats"]["failovers"] += 1
                else:
                    content = ""
                    try:
                        content = d["choices"][0]["message"]["content"] or ""
                    except Exception:
                        pass
                    if str(content).strip() or not body.get("stream"):
                        _mark(u, True)
                        usage = d.get("usage") or {}
                        STATE["stats"]["tokens_in"] += int(usage.get("prompt_tokens") or 0)
                        STATE["stats"]["tokens_out"] += int(usage.get("completion_tokens") or 0)
                        d["model"] = f"{u['channel']}/{real_model}"
                        d["_wh_upstream"] = u["id"]
                        return d, u
                    last_err = f"{u['channel']}: 空回复"
                    _mark(u, False)
                    STATE["stats"]["failovers"] += 1
            else:
                last_err = f"{u['channel']}: HTTP {r.status_code}"
                _mark(u, False)
                STATE["stats"]["failovers"] += 1
        except Exception as e:
            last_err = f"{u['channel']}: {type(e).__name__}"
            _mark(u, False)
            STATE["stats"]["failovers"] += 1
    raise HTTPException(502, f"全部上游失败: {last_err}")


@app.post("/v1/chat/completions")
async def chat_completions(request: Request,
                           authorization: str | None = Header(None),
                           x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    body = await request.json()
    STATE["stats"]["requests"] += 1
    model = body.get("model") or ""
    if body.get("stream"):
        return _stream(body, model)
    try:
        d, u = _forward(body, model)
        return JSONResponse(d)
    except HTTPException:
        STATE["stats"]["errors"] += 1
        raise


def _stream(body: dict, model: str):
    cands = _candidates(model)

    def gen():
        got_any = False
        for u, real_model in cands:
            payload = dict(body)
            payload["model"] = real_model
            payload["stream"] = True
            headers = {**UA, "Content-Type": "application/json"}
            if u.get("api_key"):
                headers["Authorization"] = f"Bearer {u['api_key']}"
            got = False
            try:
                with requests.post(_chat_url(u), json=payload, timeout=300,
                                   stream=True, headers=headers,
                                   verify=False) as r:
                    if r.status_code != 200:
                        _mark(u, False)
                        continue
                    for chunk in r.iter_lines(chunk_size=1024):
                        if chunk:
                            got = True
                            got_any = True
                            # 把 chunk 里的 model 字段改成渠道前缀
                            try:
                                s = chunk.decode("utf-8", "replace")
                                if s.startswith("data:") and "[DONE]" not in s:
                                    d = json.loads(s[5:])
                                    d["model"] = f"{u['channel']}/{real_model}"
                                    yield ("data: " + json.dumps(d, ensure_ascii=False)
                                           + "\n\n").encode()
                                    continue
                            except Exception:
                                pass
                            yield chunk + b"\n\n"
                    _mark(u, True)
                    if got:
                        return
            except Exception:
                _mark(u, False)
                continue
        if not got_any:
            yield (b"data: " + json.dumps(
                {"error": {"message": "全部上游失败"}}).encode() + b"\n\n")

    return StreamingResponse(gen(), media_type="text/event-stream")


def _bg_loop(interval: int):
    while True:
        try:
            sync_upstreams()
            health_check()
        except Exception:
            pass
        time.sleep(max(30, interval))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=2399)
    p.add_argument("--key", default="727828mkW!")
    p.add_argument("--check-interval", type=int, default=300)
    a = p.parse_args()
    STATE["key"] = a.key
    STATE["port"] = a.port
    sync_upstreams()
    health_check()
    threading.Thread(target=_bg_loop, args=(a.check_interval,), daemon=True).start()
    print(f"[gateway] :{a.port} · {len(UPSTREAMS)} upstreams · "
          f"{len({u['channel'] for u in UPSTREAMS.values()})} channels", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
