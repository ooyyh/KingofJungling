# -*- coding: utf-8 -*-
"""单端点反向代理 —— 把扫到的匿名端点包成自己的 OpenAI 兼容 API。

用法:
    python one_endpoint_proxy.py --upstream URL --protocol ollama --port 2301 --key YOURKEY

暴露:
    GET  /v1/models
    POST /v1/chat/completions      (openai 协议，支持 stream)
    POST /v1/messages              (anthropic 协议 → 转 openai)
    GET  /health
    GET  /admin/stats
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import requests
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

urllib3_off = True
try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

STATE: dict[str, Any] = {
    "upstream": "",
    "protocol": "openai",
    "key": "",
    "requests": 0,
    "errors": 0,
    "tokens_in": 0,
    "tokens_out": 0,
    "started": time.time(),
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")

app = FastAPI(title="WildHunt Endpoint Proxy", docs_url=None, redoc_url=None)


def _check(authorization: str | None, x_api_key: str | None):
    if not STATE["key"]:
        return
    tok = (authorization or "").replace("Bearer ", "").strip() or (x_api_key or "").strip()
    if tok != STATE["key"]:
        raise HTTPException(401, "invalid api key")


def _up(path: str) -> str:
    """拼上游 URL。自动处理 upstream 已带 /v1 的情况。"""
    base = STATE["upstream"].rstrip("/")
    p = path if path.startswith("/") else "/" + path
    # upstream 已含 /v1，且 path 也以 /v1 开头 -> 去重
    if base.endswith("/v1") and p.startswith("/v1/"):
        return base + p[3:]
    return base + p


# ---------------- 健康 ----------------
@app.get("/health")
def health():
    return {
        "ok": True,
        "upstream": STATE["upstream"],
        "protocol": STATE["protocol"],
        "uptime_s": round(time.time() - STATE["started"], 1),
        "requests": STATE["requests"],
        "errors": STATE["errors"],
    }


@app.get("/admin/stats")
def admin_stats(authorization: str | None = Header(None),
                x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    return dict(STATE)


# ---------------- 模型列表 ----------------
@app.get("/v1/models")
def models(authorization: str | None = Header(None),
           x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    try:
        if STATE["protocol"] == "ollama":
            r = requests.get(_up("/api/tags"), timeout=20, verify=False,
                             headers={"User-Agent": UA})
            data = r.json().get("models") or []
            ids = [m.get("name") or m.get("model") for m in data if isinstance(m, dict)]
        else:
            r = requests.get(_up("/v1/models"), timeout=20, verify=False,
                             headers={"User-Agent": UA})
            d = r.json()
            ids = [m.get("id") for m in (d.get("data") or []) if isinstance(m, dict)]
    except Exception as e:
        STATE["errors"] += 1
        raise HTTPException(502, f"upstream error: {type(e).__name__}")

    return {
        "object": "list",
        "data": [{"id": i, "object": "model", "created": 0, "owned_by": "wildhunt"}
                 for i in ids if i],
    }


# ---------------- OpenAI 对话 ----------------
def _to_ollama_chat(body: dict) -> dict:
    msgs = body.get("messages") or []
    prompt_parts = []
    system = ""
    for m in msgs:
        role = m.get("role")
        content = m.get("content")
        if isinstance(content, list):
            content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
        if role == "system":
            system = str(content or "")
        elif role == "user":
            prompt_parts.append(str(content or ""))
        elif role == "assistant":
            prompt_parts.append(f"Assistant: {content or ''}")
    prompt = "\n".join(prompt_parts)
    if system:
        prompt = f"System: {system}\n{prompt}"
    return {
        "model": body.get("model"),
        "prompt": prompt,
        "stream": bool(body.get("stream")),
        "options": {
            "num_predict": body.get("max_tokens") or 512,
            "temperature": body.get("temperature", 0.7),
        },
    }


@app.post("/v1/chat/completions")
async def chat_completions(request: Request,
                           authorization: str | None = Header(None),
                           x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    body = await request.json()
    STATE["requests"] += 1
    stream = bool(body.get("stream"))
    model = body.get("model") or ""

    try:
        if STATE["protocol"] == "ollama":
            if stream:
                return _ollama_stream(body, model)
            return _ollama_once(body, model)
        # openai 直通
        if stream:
            return _openai_stream(body)
        return _openai_once(body)
    except HTTPException:
        raise
    except Exception as e:
        STATE["errors"] += 1
        return JSONResponse({"error": {"message": f"{type(e).__name__}: {e}",
                                       "type": "upstream_error"}}, status_code=502)


def _openai_once(body: dict):
    r = requests.post(_up("/v1/chat/completions"), json=body, timeout=180,
                      verify=False, headers={"User-Agent": UA,
                                             "Content-Type": "application/json"})
    if r.status_code != 200:
        STATE["errors"] += 1
        return JSONResponse({"error": {"message": (r.text or "")[:500],
                                       "type": "upstream_error"}}, status_code=r.status_code)
    d = r.json()
    u = d.get("usage") or {}
    STATE["tokens_in"] += int(u.get("prompt_tokens") or 0)
    STATE["tokens_out"] += int(u.get("completion_tokens") or 0)
    # 空内容标记出来，方便上层判断
    try:
        c = (d.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        if not str(c).strip():
            d["_wh_empty"] = True
    except Exception:
        pass
    return JSONResponse(d)


def _openai_stream(body: dict):
    def gen():
        try:
            with requests.post(_up("/v1/chat/completions"), json=body, timeout=300,
                               verify=False, stream=True,
                               headers={"User-Agent": UA,
                                        "Content-Type": "application/json"}) as r:
                for chunk in r.iter_lines(chunk_size=1024):
                    if chunk:
                        yield chunk + b"\n\n"
        except Exception as e:
            STATE["errors"] += 1
            err = {"error": {"message": str(e)}}
            yield (b"data: " + json.dumps(err).encode() + b"\n\n")
    return StreamingResponse(gen(), media_type="text/event-stream")


def _ollama_once(body: dict, model: str):
    payload = _to_ollama_chat(body)
    payload["stream"] = False
    # 空回复时放宽限制重试一次
    for attempt, opts in enumerate([
        payload["options"],
        {"num_predict": max(128, int(payload["options"].get("num_predict") or 128))},
    ]):
        payload["options"] = opts
        r = requests.post(_up("/api/chat"), json=payload, timeout=300,
                          verify=False, headers={"User-Agent": UA,
                                                 "Content-Type": "application/json"})
        content = ""
        if r.status_code == 200:
            d = r.json()
            content = (d.get("message") or {}).get("content") or d.get("response") or ""
            if str(content).strip():
                pin = int(d.get("prompt_eval_count") or 0)
                pout = int(d.get("eval_count") or 0)
                STATE["tokens_in"] += pin
                STATE["tokens_out"] += pout
                return JSONResponse({
                    "id": f"chatcmpl-wh-{int(time.time()*1000)}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": str(content)},
                        "finish_reason": d.get("done_reason") or "stop",
                    }],
                    "usage": {"prompt_tokens": pin, "completion_tokens": pout,
                              "total_tokens": pin + pout},
                })
        # 退到 /api/generate
        r2 = requests.post(_up("/api/generate"), json={
            "model": model, "prompt": payload["prompt"], "stream": False,
            "options": opts,
        }, timeout=300, verify=False, headers={"User-Agent": UA,
                                               "Content-Type": "application/json"})
        if r2.status_code == 200:
            d2 = r2.json()
            c2 = d2.get("response") or (d2.get("message") or {}).get("content") or ""
            if str(c2).strip():
                pin = int(d2.get("prompt_eval_count") or 0)
                pout = int(d2.get("eval_count") or 0)
                STATE["tokens_in"] += pin
                STATE["tokens_out"] += pout
                return JSONResponse({
                    "id": f"chatcmpl-wh-{int(time.time()*1000)}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": str(c2)},
                        "finish_reason": d2.get("done_reason") or "stop",
                    }],
                    "usage": {"prompt_tokens": pin, "completion_tokens": pout,
                              "total_tokens": pin + pout},
                })

    STATE["errors"] += 1
    last = r2 if 'r2' in dir() else r
    return JSONResponse({"error": {"message": "上游返回空内容",
                                   "type": "empty_upstream"}},
                        status_code=502)


def _ollama_stream(body: dict, model: str):
    def gen():
        payload = _to_ollama_chat(body)
        payload["stream"] = True
        cid = f"chatcmpl-wh-{int(time.time()*1000)}"
        created = int(time.time())
        try:
            with requests.post(_up("/api/chat"), json=payload, timeout=300,
                               verify=False, stream=True,
                               headers={"User-Agent": UA,
                                        "Content-Type": "application/json"}) as r:
                for line in r.iter_lines(chunk_size=1024):
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    piece = (d.get("message") or {}).get("content") or d.get("response") or ""
                    if piece:
                        chunk = {
                            "id": cid, "object": "chat.completion.chunk",
                            "created": created, "model": model,
                            "choices": [{"index": 0, "delta": {"content": piece},
                                         "finish_reason": None}],
                        }
                        yield ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()
                    if d.get("done"):
                        done = {
                            "id": cid, "object": "chat.completion.chunk",
                            "created": created, "model": model,
                            "choices": [{"index": 0, "delta": {},
                                         "finish_reason": "stop"}],
                        }
                        yield ("data: " + json.dumps(done) + "\n\n").encode()
                        break
        except Exception as e:
            STATE["errors"] += 1
            yield ("data: " + json.dumps({"error": {"message": str(e)}}) + "\n\n").encode()
        yield b"data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


# ---------------- Anthropic 兼容 ----------------
@app.post("/v1/messages")
async def anthropic_messages(request: Request,
                             authorization: str | None = Header(None),
                             x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    body = await request.json()
    msgs = body.get("messages") or []
    system = body.get("system") or ""
    if system:
        msgs = [{"role": "system", "content": system}] + msgs
    oai = {
        "model": body.get("model"),
        "messages": msgs,
        "max_tokens": body.get("max_tokens") or 1024,
        "temperature": body.get("temperature", 0.7),
        "stream": False,
    }
    if STATE["protocol"] == "ollama":
        resp = _ollama_once(oai, oai["model"])
    else:
        resp = _openai_once(oai)
    try:
        d = json.loads(resp.body)
    except Exception:
        return resp
    content = ""
    if isinstance(d, dict):
        ch = (d.get("choices") or [{}])[0]
        content = (ch.get("message") or {}).get("content") or ""
    return JSONResponse({
        "id": f"msg_wh_{int(time.time()*1000)}",
        "type": "message", "role": "assistant", "model": oai["model"],
        "content": [{"type": "text", "text": content}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 0, "output_tokens": 0},
    })


# ---------------- Gemini 兼容 ----------------
@app.post("/v1beta/models/{model}:generateContent")
async def gemini_generate(model: str, request: Request,
                          authorization: str | None = Header(None),
                          x_api_key: str | None = Header(None)):
    _check(authorization, x_api_key)
    body = await request.json()
    parts = []
    for c in (body.get("contents") or []):
        for p in (c.get("parts") or []):
            if p.get("text"):
                parts.append(p["text"])
    oai = {
        "model": model, "messages": [{"role": "user", "content": "\n".join(parts)}],
        "max_tokens": 2048, "stream": False,
    }
    resp = _ollama_once(oai, model) if STATE["protocol"] == "ollama" else _openai_once(oai)
    try:
        d = json.loads(resp.body)
        text = (d.get("choices") or [{}])[0].get("message", {}).get("content", "")
    except Exception:
        text = ""
    return JSONResponse({
        "candidates": [{"content": {"parts": [{"text": text}], "role": "model"},
                        "finishReason": "STOP", "index": 0}],
        "usageMetadata": {"promptTokenCount": 0, "candidatesTokenCount": 0,
                          "totalTokenCount": 0},
    })


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--upstream", required=True)
    p.add_argument("--protocol", default="openai", choices=["openai", "ollama"])
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--key", default="")
    p.add_argument("--host", default="0.0.0.0")
    a = p.parse_args()

    STATE["upstream"] = a.upstream
    STATE["protocol"] = a.protocol
    STATE["key"] = a.key

    print(f"[proxy] {a.upstream} ({a.protocol}) -> :{a.port}", flush=True)
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
