# -*- coding: utf-8 -*-
"""适配器：把指纹命中的站点变成「可调用端点」。

策略分三档:
  A. 无需鉴权 —— 直接探 /v1/models、/api/tags，并真发一次对话验证
  B. 需要鉴权 —— 只记录，标 auth=apikey
  C. 需要注册 —— 标 kind=register_flow，交给注册机（P4）

支持的协议:
  openai   —— /v1/models + /v1/chat/completions
  ollama   —— /api/tags + /api/chat + /api/generate
  anthropic —— /v1/messages（预留）
"""
from __future__ import annotations

import json
import time
from typing import Any

import requests
import urllib3

urllib3.disable_warnings()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")


def _req(method: str, url: str, timeout: int = 15, **kw) -> requests.Response | None:
    try:
        return requests.request(
            method, url, timeout=timeout, verify=False,
            headers={"User-Agent": UA, "Accept": "application/json"},
            **kw,
        )
    except Exception:
        return None


def _json(r) -> Any:
    if not r:
        return None
    try:
        return r.json()
    except Exception:
        return None


# ---------- A 档：OpenAI 兼容 ----------

# (models 路径, api_base 需去掉的后缀)
MODELS_CANDIDATES = [
    ("/v1/models", "/models"),
    ("/models", "/models"),
    ("/api/v1/models", "/models"),
    ("/openai/v1/models", "/models"),
    ("/v1/model/list", "/model/list"),
    ("/api/models", "/models"),
    ("/v1beta/models", "/v1beta/models"),
]


def probe_openai(base: str, timeout: int = 12) -> dict | None:
    """在多个路径里找 /models。返回 api_base 与模型列表。"""
    root = base.rstrip("/")
    for path, suffix in MODELS_CANDIDATES:
        url = root + path
        r = _req("GET", url, timeout=timeout)
        if not r or r.status_code != 200:
            continue
        d = _json(r)
        if not isinstance(d, dict):
            continue
        data = d.get("data")
        if not isinstance(data, list):
            data = d.get("models") if isinstance(d.get("models"), list) else None
        if not data:
            continue
        models: list[str] = []
        for m in data:
            if isinstance(m, str):
                models.append(m)
            elif isinstance(m, dict):
                mid = m.get("id") or m.get("name") or m.get("model")
                if mid:
                    models.append(str(mid))
        if not models:
            continue
        api_base = url[: -len(suffix)] if suffix and url.endswith(suffix) else root
        return {
            "api_base": api_base.rstrip("/"),
            "models": models,
            "models_url": url,
            "auth": "none",
            "kind": "openai_compat",
            "protocol": "openai",
        }
    return None


def openai_chat(api_base: str, model: str, timeout: int = 60,
                prompt: str = "Reply with exactly: OK") -> dict:
    url = api_base.rstrip("/") + "/chat/completions"
    t0 = time.time()
    r = _req("POST", url, timeout=timeout, json={
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 16,
        "stream": False,
    })
    ms = int((time.time() - t0) * 1000)
    if not r:
        return {"ok": False, "ms": ms, "error": "request_failed"}
    if r.status_code != 200:
        return {"ok": False, "ms": ms, "status": r.status_code,
                "error": (r.text or "")[:200]}
    d = _json(r)
    if not isinstance(d, dict):
        return {"ok": False, "ms": ms, "error": "bad_json"}
    try:
        msg = d["choices"][0]["message"]
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
    except Exception:
        return {"ok": False, "ms": ms, "error": "bad_shape"}
    if not (str(content).strip() or str(reasoning).strip()):
        return {"ok": False, "ms": ms, "error": "empty_reply"}
    return {"ok": True, "ms": ms, "content": str(content)[:200],
            "reasoning": bool(reasoning), "usage": d.get("usage")}


# ---------- A 档：Ollama ----------

def probe_ollama(base: str, timeout: int = 12) -> dict | None:
    root = base.rstrip("/")
    for path in ("/api/tags", "/api/v1/tags", "/tags"):
        r = _req("GET", root + path, timeout=timeout)
        if not r or r.status_code != 200:
            continue
        d = _json(r)
        if not isinstance(d, dict):
            continue
        raw = d.get("models")
        if not isinstance(raw, list) or not raw:
            continue
        models: list[str] = []
        for m in raw:
            if isinstance(m, str):
                models.append(m)
            elif isinstance(m, dict):
                n = m.get("name") or m.get("model") or m.get("id")
                if n:
                    models.append(str(n))
        if not models:
            continue
        # /api/tags -> api_base = root；/tags -> api_base = root
        api_base = root
        if path == "/api/v1/tags":
            api_base = root + "/api/v1"
        return {
            "api_base": api_base,
            "models": models,
            "models_url": root + path,
            "auth": "none",
            "kind": "ollama",
            "protocol": "ollama",
        }
    return None


def ollama_chat(api_base: str, model: str, timeout: int = 90,
                prompt: str = "Reply with exactly: OK") -> dict:
    root = api_base.rstrip("/")
    t0 = time.time()

    # 优先 /api/chat
    r = _req("POST", root + "/api/chat", timeout=timeout, json={
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"num_predict": 16},
    })
    ms = int((time.time() - t0) * 1000)
    if r and r.status_code == 200:
        d = _json(r)
        if isinstance(d, dict):
            msg = d.get("message") or {}
            content = msg.get("content") or d.get("response") or ""
            if str(content).strip():
                return {"ok": True, "ms": ms, "content": str(content)[:200],
                        "protocol": "ollama-chat",
                        "eval_count": d.get("eval_count"),
                        "total_duration": d.get("total_duration")}

    # 退到 /api/generate
    t0 = time.time()
    r = _req("POST", root + "/api/generate", timeout=timeout, json={
        "model": model, "prompt": prompt, "stream": False,
        "options": {"num_predict": 16},
    })
    ms = int((time.time() - t0) * 1000)
    if r and r.status_code == 200:
        d = _json(r)
        if isinstance(d, dict):
            content = d.get("response") or (d.get("message") or {}).get("content") or ""
            if str(content).strip():
                return {"ok": True, "ms": ms, "content": str(content)[:200],
                        "protocol": "ollama-generate",
                        "eval_count": d.get("eval_count")}
    return {"ok": False, "ms": ms,
            "error": f"status={r.status_code if r else 'no_response'}",
            "detail": (r.text or "")[:160] if r else ""}


def chat_test(api_base: str, model: str, timeout: int = 60,
              protocol: str = "openai", prompt: str = "Reply with exactly: OK") -> dict:
    if protocol == "ollama":
        return ollama_chat(api_base, model, timeout=timeout, prompt=prompt)
    return openai_chat(api_base, model, timeout=timeout, prompt=prompt)


# ---------- 上下文探测 ----------

def context_test(api_base: str, model: str, max_chars: int = 600_000,
                 timeout: int = 120, protocol: str = "openai") -> int | None:
    """二分探测上下文上限，返回可用最大 prompt_tokens。"""
    unit = "The quick brown fox jumps over the lazy dog. "

    def try_chars(n: int) -> tuple[bool, int | None]:
        filler = (unit * (n // len(unit) + 1))[:n]
        if protocol == "ollama":
            r = _req("POST", api_base.rstrip("/") + "/api/generate", timeout=timeout, json={
                "model": model, "prompt": filler + "\nReply OK",
                "stream": False, "options": {"num_predict": 8},
            })
            if not r or r.status_code != 200:
                return False, None
            d = _json(r) or {}
            return True, d.get("prompt_eval_count")
        r = _req("POST", api_base.rstrip("/") + "/chat/completions", timeout=timeout, json={
            "model": model,
            "messages": [{"role": "user", "content": filler + "\nReply OK"}],
            "max_tokens": 8,
        })
        if not r or r.status_code != 200:
            return False, None
        d = _json(r) or {}
        return True, (d.get("usage") or {}).get("prompt_tokens")

    lo, hi = 2000, max_chars
    ok, tok = try_chars(lo)
    if not ok:
        return None
    best_tokens = tok
    while hi - lo > max(5000, lo // 4):
        mid = (lo + hi) // 2
        ok, tok = try_chars(mid)
        if ok:
            lo, best_tokens = mid, tok
        else:
            hi = mid
    return best_tokens


# ---------- 分派 ----------

def adapt(fp: dict, probe: dict) -> dict | None:
    """根据指纹结果选适配器。返回端点描述或 None。"""
    kind = fp.get("kind")
    url = probe.get("final_url") or probe.get("url") or ""

    if kind == "openai_compat":
        for base in (url, url.rstrip("/") + "/v1"):
            res = probe_openai(base)
            if res:
                return res
        # 有些站首页是 UI，API 在 /v1，但指纹只命中了模型名
        res = probe_ollama(url)
        if res:
            return res
        return None

    if kind == "ollama":
        for base in (url, url.rstrip("/")):
            res = probe_ollama(base)
            if res:
                return res
        res = probe_openai(url)
        if res:
            return res
        return None

    # B/C 档：只标记
    if kind == "register_flow":
        return {"kind": "register_flow", "auth": "signup", "api_base": url,
                "models": [], "protocol": "web", "note": "需要注册机"}
    if kind == "guest_session":
        return {"kind": "guest_session", "auth": "session", "api_base": url,
                "models": [], "protocol": "web", "note": "需要会话逆向"}
    if kind in ("doc_assistant", "float_widget", "ai_customer_service"):
        return {"kind": kind, "auth": "unknown", "api_base": url,
                "models": [], "protocol": "web", "note": "网页助手，未验证"}

    return None
