# -*- coding: utf-8 -*-
"""WildHunt 聚合网关 —— 单入口、自动路由、故障切换。

解决什么问题:
    打野平台每天产出一堆可用端点/注册账号/反代实例，分散在各端口。
    网关把它们聚成一个入口:

        http://38.76.223.107:2399/v1

    任何 OpenAI SDK 指过来，请求自动路由到当时最健康的上游，
    挂了自动切换下一个，全程无感。

上游来源（自动发现）:
    1. instances 表 status=running 的反代实例（type=instance）
    2. credentials 表 status=active 且有 api_key 的（type=credential）
    3. endpoints 表 status=alive auth=none 的（type=endpoint）

路由策略:
    - 按模型: /v1/models 汇总全部上游模型。请求带 model=X 时优先路由到拥有 X 的上游
    - 健康分: 每个上游维护 score，成功 +1，失败 -3，定期健康检查重置
    - 故障切换: 逐个试候选，全挂才 502
    - 兜底: 模型找不到时选全局最优上游透传

用法:
    python gateway.py --port 2399 --key 727828mkW!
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

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")

STATE: dict[str, Any] = {
    "key": "",
    "port": 2399,
    "started": time.time(),
    "stats": {"requests": 0, "errors": 0, "failovers": 0,
              "tokens_in": 0, "tokens_out": 0},
}

# upstream_id -> {type, name, base, api_key, score, last_ok, last_err, models}
UPSTREAMS: dict[str, dict] = {}
_lock = threading.Lock()


# ---------------- DB ----------------
def db() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB_PATH), timeout=30)
    c.row_factory = sqlite3.Row
    return c


# ---------------- 上游发现 ----------------
def discover() -> list[dict]:
    """从库里捞出所有可用上游。"""
    out: list[dict] = []
    c = db()
    try:
        # 反代实例（代理对外统一 OpenAI 协议，协议转换在代理内部完成）
        for r in c.execute(
                "SELECT id,port,upstream,protocols FROM instances "
                "WHERE status='running'"):
            out.append({
                "id": f"inst:{r['id']}",
                "type": "instance",
                "name": f"inst{r['id']}:{r['port']}",
                "base": f"http://127.0.0.1:{r['port']}/v1",
                "api_key": STATE["key"],
                "protocol": "openai",
            })
        # 注册凭据（有 key 的）
        for r in c.execute(
                "SELECT c.id,c.platform,c.api_key,e.api_base FROM credentials c "
                "LEFT JOIN endpoints e ON e.id=c.endpoint_id "
                "WHERE c.status='active' AND c.api_key IS NOT NULL AND c.api_key!='' "
                "AND e.api_base IS NOT NULL AND e.api_base!=''"):
            out.append({
                "id": f"cred:{r['id']}",
                "type": "credential",
                "name": str(r["platform"]),
                "base": r["api_base"].rstrip("/") + "/v1"
                if not r["api_base"].rstrip("/").endswith("/v1") else r["api_base"].rstrip("/"),
                "api_key": r["api_key"],
                "protocol": "openai",
            })
        # 无鉴权端点（排除已有反代实例覆盖的，避免同一上游重复进池）
        covered = {r["endpoint_id"] for r in c.execute(
            "SELECT endpoint_id FROM instances WHERE status='running' "
            "AND endpoint_id IS NOT NULL")}
        for r in c.execute(
                "SELECT id,api_base,meta FROM endpoints "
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
            base = r["api_base"].rstrip("/")
            out.append({
                "id": f"ep:{r['id']}",
                "type": "endpoint",
                "name": base.split("//")[-1][:40],
                "base": base,
                "api_key": "",
                "protocol": proto,
            })
    finally:
        c.close()
    return out


def refresh_models(up: dict) -> list[str]:
    """拉一个上游的模型列表。"""
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if up.get("api_key"):
        headers["Authorization"] = f"Bearer {up['api_key']}"
    try:
        if up["protocol"] == "ollama":
            r = requests.get(up["base"].rstrip("/") + "/api/tags",
                             timeout=15, headers=headers)
            if r.status_code == 200:
                return [m.get("name") for m in (r.json().get("models") or [])
                        if m.get("name")]
        else:
            base = up["base"]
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
    """重新发现上游 + 保留旧健康分。"""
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
    """对所有上游拉模型。拉到 = 健康。"""
    with _lock:
        ups = list(UPSTREAMS.values())
    ok = bad = 0
    for u in ups:
        models = refresh_models(u)
        with _lock:
            if models:
                u["models"] = models
                u["score"] = max(u.get("score", 0), 1) + 1
                u["last_ok"] = time.strftime("%H:%M:%S")
                ok += 1
            else:
                u["score"] = u.get("score", 0) - 3
                u["last_err"] = time.strftime("%H:%M:%S")
                bad += 1
    return {"ok": ok, "bad": bad, "total": len(ups)}


def _ranked() -> list[dict]:
    with _lock:
        return sorted(UPSTREAMS.values(), key=lambda u: -u.get("score", 0))


def _candidates_for(model: str) -> list[dict]:
    """有该模型的优先，然后按分数。"""
    ranked = _ranked()
    have = [u for u in ranked if model in (u.get("models") or [])]
    return have + [u for u in ranked if u not in have]


def _mark(u: dict, ok: bool) -> None:
    with _lock:
        u["score"] = (u.get("score", 0) + 1) if ok else (u.get("score", 0) - 3)
        u["last_ok"] = time.strftime("%H:%M:%S") if ok else u.get("last_ok")
        if not ok:
            u["last_err"] = time.strftime("%H:%M:%S")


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
        "healthy": sum(1 for u in ups if (u.get("models") or [])),
        "models_total": sum(len(u.get("models") or []) for u in ups),
        "stats": dict(STATE["stats"]),
    }


@app.get("/v1/models")
def models(authorization: str | None = Header(None),
           x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    seen: dict[str, set] = {}
    with _lock:
        ups = list(UPSTREAMS.values())
    for u in ups:
        for m in (u.get("models") or []):
            seen.setdefault(m, set()).add(u["name"])
    return {"object": "list", "data": [
        {"id": m, "object": "model", "created": 0,
         "owned_by": ",".join(sorted(seen[m]))[:60]} for m in sorted(seen)
    ]}


@app.get("/admin/upstreams")
def admin_upstreams(authorization: str | None = Header(None),
                    x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    with _lock:
        ups = [dict(u) for u in UPSTREAMS.values()]
    for u in ups:
        u["model_count"] = len(u.get("models") or [])
    return {"items": sorted(ups, key=lambda x: -x.get("score", 0))}


@app.post("/admin/refresh")
def admin_refresh(authorization: str | None = Header(None),
                  x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    n = sync_upstreams()
    h = health_check()
    return {"ok": True, "upstreams": n, "health": h}


def _forward_chat(body: dict, model: str):
    """逐个候选试。返回 (response, upstream_name) 或抛出。"""
    cands = _candidates_for(model)[:6]
    if not cands:
        raise HTTPException(502, f"无可用上游（model={model}）")
    last_err = ""
    for u in cands:
        if u["protocol"] == "ollama":
            url = u["base"].rstrip("/") + "/v1/chat/completions"
        else:
            base = u["base"]
            url = base.rstrip("/") + "/chat/completions" \
                if base.rstrip("/").endswith("/v1") \
                else base.rstrip("/") + "/v1/chat/completions"
        headers = {"User-Agent": UA, "Content-Type": "application/json"}
        if u["api_key"]:
            headers["Authorization"] = f"Bearer {u['api_key']}"
        try:
            r = requests.post(url, json=body, timeout=180,
                              headers=headers, verify=False)
            if r.status_code == 200:
                d = r.json()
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
                    return d, u["name"]
                last_err = f"{u['name']}: 空回复"
                _mark(u, False)
            else:
                last_err = f"{u['name']}: {r.status_code}"
                _mark(u, False)
        except Exception as e:
            last_err = f"{u['name']}: {type(e).__name__}"
            _mark(u, False)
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
        d, name = _forward_chat(body, model)
        d.setdefault("model", model)
        d["_wh_upstream"] = name
        return JSONResponse(d)
    except HTTPException:
        STATE["stats"]["errors"] += 1
        raise


def _stream(body: dict, model: str):
    cands = _candidates_for(model)[:6]
    if not cands:
        return JSONResponse({"error": {"message": f"无可用上游（{model}）"}},
                            status_code=502)
    body = dict(body)
    body["stream"] = True

    def gen():
        tried = 0
        for u in cands:
            tried += 1
            if u["protocol"] == "ollama":
                url = u["base"].rstrip("/") + "/v1/chat/completions"
            else:
                base = u["base"]
                url = base.rstrip("/") + "/chat/completions" \
                    if base.rstrip("/").endswith("/v1") \
                    else base.rstrip("/") + "/v1/chat/completions"
            headers = {"User-Agent": UA, "Content-Type": "application/json"}
            if u["api_key"]:
                headers["Authorization"] = f"Bearer {u['api_key']}"
            got = False
            try:
                with requests.post(url, json=body, timeout=300, stream=True,
                                   headers=headers, verify=False) as r:
                    if r.status_code != 200:
                        _mark(u, False)
                        continue
                    for chunk in r.iter_lines(chunk_size=1024):
                        if chunk:
                            got = True
                            yield chunk + b"\n\n"
                    _mark(u, True)
                    if got:
                        return
            except Exception:
                _mark(u, False)
                continue
        yield (b"data: " + json.dumps(
            {"error": {"message": "全部上游失败"}}).encode() + b"\n\n")

    return StreamingResponse(gen(), media_type="text/event-stream")


# ---------------- 后台循环 ----------------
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
    print(f"[gateway] :{a.port} · {len(UPSTREAMS)} upstreams", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
