# -*- coding: utf-8 -*-
"""IA 指纹日扫 —— 用 Intelligence_Agencies 的引擎指纹每天扫新节点。

不扫 IA 仓库本身（那是别人验证过的池子），而是用【同样的指纹语法】
去 FOFA MCP 挖同款新端点，然后做 WildHunt 自己的全套验证:

    ① FOFA 指纹采集（sglang/vllm/llamacpp/localai/lmstudio/koboldcpp/openai-compat…）
    ② 探活（HTTP 层 + 引擎识别）
    ③ 测鉴权（/v1/models 匿名能不能列模型 → noauth/apikey/dead）
    ④ 测上下文（二分到 token 上限，记录 ctx_max）
    ⑤ 测速（TTFT 首 token 延迟 / 完整延迟 / 吞吐 tok/s）
    ⑥ 全部数据进 endpoints（meta 里带完整指纹）

粒度: 每个端点记录
    engine / server / title / status / latency_ms / ttft_ms /
    ctx_max / tokens_per_sec / models[] / verified_at
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/134.0.0.0 Safari/537.36"}

# ---- IA 同款引擎指纹（FOFA 查询语法）----
IA_ENGINE_QUERIES = [
    # 推理引擎（IA 数据里验证过的类型）
    ('body="SGLang" && status_code="200"', "sglang"),
    ('header="x-powered-by: vllm" && status_code="200"', "vllm"),
    ('body="llama.cpp server" && status_code="200"', "llamacpp"),
    ('body="LocalAI" && status_code="200"', "localai"),
    ('body="LM Studio" && body="/v1/models"', "lmstudio"),
    ('body="koboldcpp" && status_code="200"', "koboldcpp"),
    ('body="TensorFold" && status_code="200"', "tensorfold"),
    ('title="Ollama" && status_code="200"', "ollama"),
    ('body="Ollama is running" && status_code="200"', "ollama"),
    # API 面（直接找暴露的模型列表）
    ('body="/v1/models" && body="object" && body="list" && status_code="200"', "openai-compat"),
    ('body="/api/tags" && status_code="200"', "ollama"),
    # 中继
    ('body="aistudio2api" && status_code="200"', "aistudio2api"),
    ('body="one-api" && status_code="200"', "one-api"),
    ('body="new-api" && status_code="200"', "new-api"),
]


# ============================================================
# 探测器：对单个 URL 做全套测量
# ============================================================
def probe_full(url: str, timeout: int = 20) -> dict:
    """一个端点的完整测量。返回详细指纹 dict。"""
    out: dict[str, Any] = {
        "url": url, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "alive": False, "auth": "unknown", "engine": "", "server": "",
        "title": "", "models": [], "model_count": 0,
        "latency_ms": None, "ttft_ms": None, "tokens_per_sec": None,
        "ctx_max": None, "protocol": "",
    }
    base = url.rstrip("/")
    t0 = time.time()
    try:
        r = requests.get(base, timeout=timeout, verify=False, headers=UA)
        out["latency_ms"] = int((time.time() - t0) * 1000)
        out["alive"] = r.status_code < 500
        out["server"] = (r.headers.get("server") or "")[:80]
        out["status_code"] = r.status_code
        if r.headers.get("x-powered-by"):
            out["powered_by"] = r.headers["x-powered-by"][:60]
        import re
        m = re.search(r"<title[^>]*>(.*?)</title>", r.text or "", re.S | re.I)
        if m:
            out["title"] = m.group(1).strip()[:120]
        body = (r.text or "")[:20000]
        out["_body"] = body.lower()
    except Exception as e:
        out["error"] = f"{type(e).__name__}"
        return out

    # ---- 引擎识别（body/header 特征）----
    body = out.pop("_body", "")
    sigs = {
        "sglang": ("sglang" in body),
        "vllm": ("vllm" in body or out.get("powered_by") == "vllm"),
        "llamacpp": ("llama.cpp" in body or "llama-server" in body),
        "localai": ("localai" in body),
        "lmstudio": ("lm studio" in body or "lmstudio" in body),
        "koboldcpp": ("koboldcpp" in body),
        "tensorfold": ("tensorfold" in body),
        "ollama": ("ollama is running" in body),
    }
    out["engine"] = next((k for k, v in sigs.items() if v), "")

    # ---- 测鉴权: /v1/models ----
    models: list[str] = []
    proto = "openai"
    for path, kind in (("/v1/models", "openai"), ("/api/tags", "ollama")):
        try:
            t1 = time.time()
            r = requests.get(base + path, timeout=timeout, verify=False, headers=UA)
            ms = int((time.time() - t1) * 1000)
            if r.status_code == 401 or r.status_code == 403:
                out["auth"] = "apikey"
                out["auth_detail"] = f"{path} -> {r.status_code}"
                continue
            if r.status_code != 200:
                continue
            try:
                d = r.json()
            except Exception:
                continue
            if kind == "ollama":
                raw = d.get("models") or []
                models = [m.get("name") for m in raw if isinstance(m, dict)] or \
                         [str(m) for m in raw]
                proto = "ollama"
            else:
                raw = d.get("data") or []
                models = [m.get("id") for m in raw if isinstance(m, dict)] or \
                         [str(m) for m in raw]
                proto = "openai"
            if models:
                out["auth"] = "none"
                out["models_latency_ms"] = ms
                out["auth_detail"] = f"{path} 200 匿名"
                break
        except Exception:
            continue
    out["protocol"] = proto
    out["models"] = models[:300]
    out["model_count"] = len(models)

    if out["auth"] != "none" or not models:
        return out

    # ---- 测速: 真发一次对话（TTFT + 吞吐）----
    model = models[0]
    try:
        if proto == "ollama":
            url_chat = base + "/api/chat"
            payload = {"model": model, "messages": [
                {"role": "user", "content": "数到 20，只输出数字，逗号分隔"}],
                "stream": True}
        else:
            url_chat = base + "/chat/completions" if base.endswith("/v1") \
                else base + "/v1/chat/completions"
            payload = {"model": model, "messages": [
                {"role": "user", "content": "数到 20，只输出数字，逗号分隔"}],
                "stream": True, "max_tokens": 64}
        headers = {**UA, "Content-Type": "application/json", "Accept": "text/event-stream"}
        t2 = time.time()
        ttft = None
        chars = 0
        t_end = None
        with requests.post(url_chat, json=payload, stream=True, timeout=120,
                           verify=False, headers=headers) as r:
            if r.status_code == 200:
                for line in r.iter_lines(chunk_size=512):
                    if not line:
                        continue
                    now = time.time()
                    if ttft is None:
                        ttft = int((now - t2) * 1000)
                    try:
                        s = line.decode("utf-8", "replace")
                        if s.startswith("data:"):
                            s = s[5:].strip()
                            if "[DONE]" in s:
                                continue
                            d = json.loads(s)
                            delta = ""
                            if proto == "ollama":
                                delta = (d.get("message") or {}).get("content") or ""
                            else:
                                try:
                                    delta = d["choices"][0]["delta"].get("content") or ""
                                except Exception:
                                    pass
                            chars += len(delta)
                    except Exception:
                        pass
                t_end = time.time()
        if ttft is not None:
            out["ttft_ms"] = ttft
            total_s = t_end - t2
            # 粗估 tokens: chars/3.5（中英混合）
            est_tokens = max(1, int(chars / 3.5))
            if total_s > 0.3:
                out["tokens_per_sec"] = round(est_tokens / total_s, 1)
            out["chat_verified"] = True
            out["chat_chars"] = chars
    except Exception as e:
        out["chat_error"] = f"{type(e).__name__}"

    return out


def probe_ctx(base: str, model: str, protocol: str = "openai",
              max_chars: int = 400_000) -> int | None:
    """二分测上下文上限（tokens）。只在 chat_verified 后跑。"""
    unit = "The quick brown fox jumps over the lazy dog. "

    def try_chars(n: int):
        filler = (unit * (n // len(unit) + 1))[:n]
        try:
            if protocol == "ollama":
                r = requests.post(base.rstrip("/") + "/api/generate", timeout=90,
                                  verify=False, json={
                                      "model": model, "prompt": filler + "\nReply OK",
                                      "stream": False, "options": {"num_predict": 8}})
            else:
                url = base.rstrip("/") + "/chat/completions" \
                    if base.rstrip("/").endswith("/v1") \
                    else base.rstrip("/") + "/v1/chat/completions"
                r = requests.post(url, timeout=90, verify=False, json={
                    "model": model,
                    "messages": [{"role": "user", "content": filler + "\nReply OK"}],
                    "max_tokens": 8})
            if r.status_code != 200:
                return False, None
            try:
                d = r.json()
                pt = (d.get("usage") or {}).get("prompt_tokens") or \
                     d.get("prompt_eval_count")
                return True, pt
            except Exception:
                return True, None
        except Exception:
            return False, None

    ok, tok = try_chars(2000)
    if not ok:
        return None
    lo, hi, best = 2000, max_chars, tok
    while hi - lo > max(10000, lo // 3):
        mid = (lo + hi) // 2
        ok, t = try_chars(mid)
        if ok:
            lo, best = mid, t
        else:
            hi = mid
    return best or lo


# ============================================================
# 日扫管线（接 pipeline 的 stage）
# ============================================================
def run_daily_scan(cfg: dict, db, on_log=None) -> dict:
    """IA 指纹日扫主入口。"""
    log = on_log or (lambda m: print(m, flush=True))
    from .mcp_collector import FofaMCP

    mc_cfg = cfg.get("fofa_mcp") or {}
    if not mc_cfg.get("token"):
        return {"ok": False, "error": "FOFA MCP 未配置 token"}
    m = FofaMCP(mc_cfg)

    # 只扫配置启用的引擎
    eng_cfg = (cfg.get("ia_scan") or {})
    enabled = eng_cfg.get("engines") or None
    queries = [(q, tag) for q, tag in IA_ENGINE_QUERIES
               if not enabled or tag in enabled]

    # ① 采集
    all_urls: dict[str, str] = {}   # url -> tag
    for q, tag in queries:
        try:
            d = m.search(q, fields=["host", "ip", "port", "title"],
                         size=int(eng_cfg.get("size", 5000)))
            rows = d.get("rows") or []
            for r in rows:
                host = r.get("host") or ""
                if not host:
                    continue
                url = host if host.startswith("http") else f"http://{host}"
                all_urls.setdefault(url, tag)
            log(f"IA指纹 [{tag}] 命中 {d.get('total', 0)}，本页 {len(rows)}")
        except Exception as e:
            log(f"IA指纹 [{tag}] 查询失败: {e}")
        time.sleep(1)

    # ② 逐个全套测量
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    results = []
    concurrency = int(eng_cfg.get("concurrency", 32))
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        futs = {ex.submit(probe_full, u): u for u in all_urls}
        done = 0
        for fut in as_completed(futs):
            u = futs[fut]
            try:
                res = fut.result()
            except Exception:
                continue
            res["tag"] = all_urls[u]
            results.append(res)
            done += 1
            if done % 50 == 0:
                log(f"测量 {done}/{len(all_urls)}")

    # ③ 上下文（只对 noauth 且 chat_verified 的做，限量）
    ctx_limit = int(eng_cfg.get("ctx_limit", 20))
    ctx_done = 0
    for res in results:
        if ctx_done >= ctx_limit:
            break
        if res.get("auth") != "none" or not res.get("chat_verified"):
            continue
        ctx = probe_ctx(res["url"], res["models"][0], res.get("protocol") or "openai")
        if ctx:
            res["ctx_max"] = ctx
            ctx_done += 1
    log(f"上下文实测 {ctx_done} 个")

    # ④ 入库（详细数据全进 meta）
    new_n = alive_n = 0
    for res in results:
        if not res.get("alive"):
            continue
        alive_n += 1
        meta = {k: v for k, v in res.items()
                if k in ("engine", "server", "title", "tag", "protocol",
                         "ttft_ms", "tokens_per_sec", "ctx_max",
                         "latency_ms", "models_latency_ms", "chat_verified",
                         "auth_detail", "status_code", "powered_by",
                         "chat_chars", "checked_at")}
        kind = "ollama" if res.get("protocol") == "ollama" else "openai_compat"
        try:
            existed = db.one("SELECT id FROM endpoints WHERE url=?", (res["url"],))
            db.upsert("endpoints", {
                "url": res["url"], "kind": kind,
                "source": f"ia_scan:{res.get('tag', '')}",
                "auth": res.get("auth") or "unknown",
                "api_base": res["url"],
                "models": json.dumps(res.get("models") or [], ensure_ascii=False),
                "ctx_limit": res.get("ctx_max"),
                "status": "alive" if res.get("auth") == "none" else
                          ("needs_key" if res.get("auth") == "apikey" else "untested"),
                "score": 90 if res.get("chat_verified") else
                         (70 if res.get("auth") == "none" else 40),
                "first_seen": now, "last_checked": now,
                "last_ok": now if res.get("chat_verified") else None,
                "meta": json.dumps(meta, ensure_ascii=False),
            }, ["url"])
            if not existed:
                new_n += 1
        except Exception as e:
            log(f"入库失败 {res['url']}: {e}")

    out = {
        "scanned_queries": len(queries),
        "targets": len(all_urls),
        "alive": alive_n,
        "noauth": sum(1 for r in results if r.get("auth") == "none"),
        "chat_verified": sum(1 for r in results if r.get("chat_verified")),
        "ctx_tested": sum(1 for r in results if r.get("ctx_max")),
        "new_endpoints": new_n,
        "with_speed": sum(1 for r in results if r.get("ttft_ms")),
    }
    return {"ok": True, **out}


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(ROOT))
    import yaml
    from app.db import DB
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    db = DB(ROOT / "data" / "wildhunt.db")
    out = run_daily_scan(cfg, db)
    print(json.dumps(out, ensure_ascii=False, indent=2))
