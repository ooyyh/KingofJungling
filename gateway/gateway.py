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

# 请求体里的智能调度权重
# ============================================================
STATE: dict[str, Any] = {"key": "", "port": 2399, "started": time.time(),
                         "stats": {"requests": 0, "errors": 0, "failovers": 0,
                                   "tokens_in": 0, "tokens_out": 0}}

# id -> {channel, type, base, api_key, protocol, score, models, ...}
UPSTREAMS: dict[str, dict] = {}
_lock = threading.Lock()

# ---- 智能调度 ----
# usage: {upstream_id: {tokens_in, tokens_out, requests, first_used, window_start, window_tokens}}
USAGE: dict[str, dict] = {}
USAGE_LOCK = threading.Lock()
WINDOW_SEC = 3600   # 滑动窗口 1 小时

# ---- 熔断器（借鉴 ARTEX llmpool/health.go）----
# State: 连续失败计数 + trip 次数 + OpenUntil
# 冷却阶梯: 1st trip 1min, 2nd 5min, 之后 30min
# 确定性失败(402/401) 第 1 次就跳闸; 瞬态(429/5xx) 连续 3 次才跳
# 状态持久化到 data/gateway_breakers.json, 重启不丢
BREAKER_FILE = ROOT / "data" / "gateway_breakers.json"
BREAKER_LADDER = [60, 300, 1800]     # 秒
SOFT_TRIP_AFTER = 3
BREAKERS: dict[str, dict] = {}       # id -> {fails, trips, open_until, last_err, lane}
_BREAKER_LOCK = threading.Lock()


def _breaker_load() -> None:
    global BREAKERS
    try:
        if BREAKER_FILE.exists():
            BREAKERS = json.loads(BREAKER_FILE.read_text(encoding="utf-8"))
    except Exception:
        BREAKERS = {}


def _breaker_save() -> None:
    try:
        BREAKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        BREAKER_FILE.write_text(json.dumps(BREAKERS, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    except Exception:
        pass


def _breaker_is_open(uid: str) -> bool:
    with _BREAKER_LOCK:
        st = BREAKERS.get(uid)
        if not st:
            return False
        return time.time() < st.get("open_until", 0)


def _breaker_record(uid: str, ok: bool, err: str = "",
                    deterministic: bool = False) -> bool:
    """记一次结果。返回是否刚跳闸。"""
    tripped = False
    with _BREAKER_LOCK:
        st = BREAKERS.setdefault(uid, {"fails": 0, "trips": 0,
                                       "open_until": 0, "last_err": ""})
        if ok:
            st["fails"] = 0      # Pass 清零失败计数（trips 不清，进下一档）
            st["open_until"] = 0
        else:
            st["fails"] += 1
            st["last_err"] = (err or "")[:200]
            st["last_at"] = time.time()
            should_trip = (deterministic and st["fails"] >= 1) or \
                          (st["fails"] >= SOFT_TRIP_AFTER)
            if should_trip:
                st["trips"] += 1
                idx = min(st["trips"], len(BREAKER_LADDER)) - 1
                st["open_until"] = time.time() + BREAKER_LADDER[idx]
                st["fails"] = 0
                tripped = True
    if tripped or ok:
        _breaker_save()
    return tripped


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
        # IA 端点数量大但死亡率高，只取有 chat_verified/ctx 实测的 + 限量抽样
        IA_LIMIT = int(STATE.get("ia_limit", 300))
        # 1. 注册凭据（最高优先）
        for r in c.execute(
                "SELECT c.id,c.platform,c.api_key,c.meta,c.quota_num,c.quota_type,"
                "e.api_base,e.url "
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
            qt = r["quota_type"] or meta.get("quota_type") or ""
            out.append({
                "id": f"cred:{r['id']}",
                "channel": _channel_name(r["platform"] or base),
                "type": "credential",
                "base": base,
                "api_key": r["api_key"],
                "protocol": "openai",
                "priority": 100,
                "quota_num": r["quota_num"] or meta.get("ctx_tokens") or 0,
                "quota_type": qt if qt in ("one_time", "periodic") else
                              ("unlimited" if qt == "unlimited" else "one_time"),
                "hour_cap": 100_000,
            })

        # 2. 无鉴权端点（活跃 + 网关曾经验证过的优先；IA 大池子限量）
        covered = {r["endpoint_id"] for r in c.execute(
            "SELECT endpoint_id FROM instances WHERE status='running' "
            "AND endpoint_id IS NOT NULL")}

        def _mk(r_row, source: str):
            meta = {}
            try:
                meta = json.loads(r_row["meta"] or "{}")
            except Exception:
                pass
            proto = meta.get("protocol") or "openai"
            base = (r_row["api_base"] or r_row["url"]).rstrip("/")
            score = int(r_row["score"] or 0)
            pri = 50 if source != "intelligence_agencies" else (
                70 if meta.get("chat_verified") else 55)
            out.append({
                "id": f"ep:{r_row['id']}",
                "channel": _channel_name(base),
                "type": "endpoint",
                "base": base,
                "api_key": "",
                "protocol": proto,
                "priority": pri,
                "quota_type": "unlimited",
                "score": score,
            })

        # 2a. 非 IA 来源全收
        for r in c.execute(
                "SELECT id,api_base,url,meta,score FROM endpoints "
                "WHERE status='alive' AND auth='none' "
                "AND COALESCE(source,'')!='intelligence_agencies' "
                "AND api_base IS NOT NULL AND api_base!=''"):
            if r["id"] in covered:
                continue
            _mk(r, "other")

        # 2b. IA 来源: chat_verified 全收 + 其余按 score 限量
        ia_verified = list(c.execute(
            "SELECT id,api_base,url,meta,score FROM endpoints "
            "WHERE status='alive' AND auth='none' "
            "AND source='intelligence_agencies' "
            "AND (meta LIKE '%\"chat_verified\": true%' "
            "     OR meta LIKE '%high_availability%') "
            "AND api_base IS NOT NULL AND api_base!=''"))
        for r in ia_verified:
            if r["id"] in covered:
                continue
            _mk(r, "intelligence_agencies")
        ia_rest = list(c.execute(
            "SELECT id,api_base,url,meta,score FROM endpoints "
            "WHERE status='alive' AND auth='none' "
            "AND source='intelligence_agencies' "
            "AND api_base IS NOT NULL AND api_base!='' "
            "ORDER BY score DESC LIMIT ?", (IA_LIMIT,)))
        seen_ids = {r["id"] for r in ia_verified}
        for r in ia_rest:
            if r["id"] in seen_ids or r["id"] in covered:
                continue
            _mk(r, "intelligence_agencies")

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


# ---------------- 经验沉淀（网关独立进程，直接写文件）----------------
def _kb_sched_lesson(u: dict, status: int) -> None:
    try:
        from pathlib import Path as _P
        p = _P(__file__).resolve().parent.parent / "kb" / "scheduling" / "lessons.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        text = p.read_text(encoding="utf-8") if p.exists() else "# 调度经验\n\n"
        import hashlib as _h
        import re as _re
        fp = _h.md5(f"{u['channel']}|{status}".encode()).hexdigest()[:10]
        if fp in text:
            # count+1
            def _bump(m):
                return f"- **count**: {int(m.group(1))+1}"
            text = _re.sub(r"- \*\*count\*\*: (\d+)", _bump, text, count=0)
        else:
            entry = (f"## {u['channel']} 返回 {status}\n\n"
                     f"- **type**: {u['type']}\n"
                     f"- **quota_type**: {u.get('quota_type')}\n"
                     f"- **count**: 1\n"
                     f"- **last**: {time.strftime('%Y-%m-%d %H:%M')}\n"
                     f"- **fp**: `{fp}`\n\n"
                     f"**教训**: {'额度耗尽(402)' if status==402 else '限流(429)'}，"
                     f"调度权重清零 + 10 分钟冷却\n\n")
            text += entry
        p.write_text(text, encoding="utf-8")
    except Exception:
        pass


# ---------------- 智能调度 ----------------
def track_usage(u: dict, pin: int, pout: int) -> None:
    """记一次用量（滑动窗口）。"""
    now = time.time()
    with USAGE_LOCK:
        rec = USAGE.setdefault(u["id"], {"tokens_in": 0, "tokens_out": 0,
                                         "requests": 0, "first_used": now,
                                         "window_start": now,
                                         "window_tokens": 0})
        # 窗口滚动
        if now - rec["window_start"] > WINDOW_SEC:
            rec["window_start"] = now
            rec["window_tokens"] = 0
        rec["tokens_in"] += pin
        rec["tokens_out"] += pout
        rec["requests"] += 1
        rec["window_tokens"] += pin + pout
        rec["last_used"] = now


def _sched_weight(u: dict) -> float:
    """调度权重 = 优先级 × 健康分 × 剩余额度因子 × 冷却因子。

    - credential（单号额度有限）: 有窗口预算，超了降权
    - endpoint（无鉴权）: 不限额，权重天然高
    - 每号有小时窗口上限，避免一个号被打爆
    """
    w = float(u.get("priority", 50))

    # 健康分（-20 ~ +20 映射到 0.2 ~ 1.5）
    w *= max(0.2, min(1.5, 1.0 + u.get("score", 0) * 0.05))

    if u["type"] == "credential":
        # 单号额度保护
        # 402/429 冷却期: 10 分钟内权重 0
        with USAGE_LOCK:
            rec = USAGE.get(u["id"]) or {}
        if rec.get("quota_dead") and time.time() - rec["quota_dead"] < 600:
            return 0.01

        qtype = u.get("quota_type") or "one_time"
        if qtype == "unlimited":
            # 不限量：只受健康分约束
            pass
        elif qtype == "periodic":
            # 周期性额度：只看小时窗口，不看总量（会回血）
            hour_cap = float(u.get("hour_cap", 100_000))
            window = rec.get("window_tokens", 0)
            if window >= hour_cap:
                w *= 0.1
            elif window > hour_cap * 0.7:
                w *= 0.5
        else:
            # 一次性额度：总量预算制，省着用
            quota_num = u.get("quota_num") or 0
            budget = quota_num * 10 if quota_num else 500_000
            used_total = rec.get("tokens_in", 0) + rec.get("tokens_out", 0)
            window = rec.get("window_tokens", 0)
            if budget > 0:
                ratio = used_total / budget
                if ratio >= 1.0:
                    w *= 0.05
                elif ratio > 0.8:
                    w *= (1.0 - (ratio - 0.8) / 0.2 * 0.95)
            hour_cap = float(u.get("hour_cap", 100_000))
            if window >= hour_cap:
                w *= 0.1
            elif window > hour_cap * 0.7:
                w *= 0.5
    return max(0.01, w)


def _candidates(model: str) -> list[tuple[dict, str]]:
    """返回 [(upstream, 真实模型名)] 候选列表，按调度权重排序。跳过熔断 open 的。"""
    ch, real = _parse_model(model)
    with _lock:
        ups = list(UPSTREAMS.values())
    out = []
    for u in ups:
        if _breaker_is_open(u["id"]):
            continue          # 冷却中，跳过
        if not (u.get("models") or []):
            continue
        if ch and u["channel"] != ch:
            continue
        if real in u["models"]:
            out.append((u, real))
    if not out and not ch and not _breaker_all_open():
        for u in ups:
            if not _breaker_is_open(u["id"]):
                out.append((u, real))
    # 智能调度排序: 权重 + 同权重按稳定散列打散（负载均衡）
    import hashlib
    def jitter(u: dict) -> float:
        h = hashlib.md5(f"{u['id']}:{real}".encode()).hexdigest()
        return int(h[:8], 16) / 0xFFFFFFFF
    out.sort(key=lambda x: (-_sched_weight(x[0]), jitter(x[0])))
    return out[:8]


def _breaker_all_open() -> bool:
    with _lock:
        ups = list(UPSTREAMS.values())
    if not ups:
        return True
    return all(_breaker_is_open(u["id"]) for u in ups)


def _is_quota_error(status: int, body: str) -> bool:
    """确定性额度失败（欠费/坏key）——第 1 次就跳闸。
    区分「欠费」（换号才能解决）和「限流」（等一会就好）。"""
    if status in (402, 401):
        return True
    low = (body or "").lower()
    for kw in ("insufficient_quota", "billing_not_active", "credit balance",
               "insufficient funds", "exceeded your current quota"):
        if kw in low:
            return True
    return False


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
        u["sched_weight"] = round(_sched_weight(u), 2)
        u.pop("api_key", None)
    with USAGE_LOCK:
        usage = {k: {kk: (round(vv, 0) if isinstance(vv, float) else vv)
                     for kk, vv in v.items() if kk != "first_used"}
                 for k, v in USAGE.items()}
    return {"items": sorted(ups, key=lambda x: -x.get("sched_weight", 0)),
            "usage": usage,
            "sched": {"window_sec": WINDOW_SEC,
                      "hour_cap_default": 100_000,
                      "budget_default": 500_000}}


@app.post("/admin/usage/reset")
def admin_usage_reset(upstream_id: str = "",
                      authorization: str | None = Header(None),
                      x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    with USAGE_LOCK:
        if upstream_id:
            USAGE.pop(upstream_id, None)
        else:
            USAGE.clear()
    return {"ok": True, "cleared": upstream_id or "all"}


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
                    track_usage(u, pin, pout)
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
                    _breaker_record(u["id"], False, "empty_reply")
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
                        pin = int(usage.get("prompt_tokens") or 0)
                        pout = int(usage.get("completion_tokens") or 0)
                        STATE["stats"]["tokens_in"] += pin
                        STATE["stats"]["tokens_out"] += pout
                        track_usage(u, pin, pout)
                        _breaker_record(u["id"], True)
                        d["model"] = f"{u['channel']}/{real_model}"
                        d["_wh_upstream"] = u["id"]
                        return d, u
                    last_err = f"{u['channel']}: 空回复"
                    _mark(u, False)
                    _breaker_record(u["id"], False, "empty_reply")
                    STATE["stats"]["failovers"] += 1
            else:
                last_err = f"{u['channel']}: HTTP {r.status_code}"
                _mark(u, False)
                STATE["stats"]["failovers"] += 1
                det = _is_quota_error(r.status_code, r.text or "")
                tripped = _breaker_record(u["id"], False,
                                          f"HTTP {r.status_code}",
                                          deterministic=det)
                if tripped:
                    print(f"[breaker] {u['channel']} tripped: HTTP {r.status_code}",
                          flush=True)
                if det:
                    _kb_sched_lesson(u, r.status_code)
        except Exception as e:
            last_err = f"{u['channel']}: {type(e).__name__}"
            _mark(u, False)
            STATE["stats"]["failovers"] += 1
            _breaker_record(u["id"], False, type(e).__name__)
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
        emitted = False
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
                        _breaker_record(u["id"], False, f"HTTP {r.status_code}",
                                        deterministic=_is_quota_error(r.status_code, ""))
                        continue
                    for chunk in r.iter_lines(chunk_size=1024):
                        if chunk:
                            got = True
                            got_any = True
                            emitted = True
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
                    _breaker_record(u["id"], True)
                    if got:
                        return
            except Exception:
                _mark(u, False)
                _breaker_record(u["id"], False, "stream_err")
                if emitted:
                    break
                continue
        if not got_any:
            yield (b"data: " + json.dumps(
                {"error": {"message": "全部上游失败"}}).encode() + b"\n\n")

    return StreamingResponse(gen(), media_type="text/event-stream")


_hc_running = threading.Event()


def _bg_loop(interval: int):
    while True:
        try:
            sync_upstreams()
            # 防重入：上一轮还没跑完就跳过
            if not _hc_running.is_set():
                _hc_running.set()
                try:
                    health_check()
                finally:
                    _hc_running.clear()
        except Exception:
            pass
        time.sleep(max(30, interval))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=2399)
    p.add_argument("--key", default="727828mkW!")
    p.add_argument("--check-interval", type=int, default=300)
    p.add_argument("--ia-limit", type=int, default=300)
    a = p.parse_args()
    STATE["key"] = a.key
    STATE["port"] = a.port
    STATE["ia_limit"] = a.ia_limit
    _breaker_load()
    sync_upstreams()
    # 初始健康检查放后台（300+ 上游会阻塞端口启动）
    threading.Thread(target=health_check, daemon=True).start()
    threading.Thread(target=_bg_loop, args=(a.check_interval,), daemon=True).start()
    print(f"[gateway] :{a.port} · {len(UPSTREAMS)} upstreams · "
          f"{len({u['channel'] for u in UPSTREAMS.values()})} channels", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
