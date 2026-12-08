# -*- coding: utf-8 -*-
"""Intelligence_Agencies 资产导入器。

来源: https://github.com/ooyyh/Intelligence_Agencies
数据: data/latest/*.json —— 每天增量检查的已验证资产

导入原则（用户明确要求）:
    **只要免鉴权直接能用的**。要注册/要 key 的一律不要。

导入哪些:
    - relay_verified.json   noauth + chat_verified 的中继（最高质量）
    - llm_nodes.json        noauth + 有模型的 LLM 节点（2688 个）
    - ctx_ollama_test.json  带上下文实测的 ollama（ctx_estimates 很值钱）
    - tensorfold.json       noauth tensorfold 实例
    - summary.json          高可用列表（ctx 200k+ 的）

映射到 WildHunt:
    endpoints 表: auth='none', status='alive', api_base=host
    models 直接带进去（IA 已经验证过，不用重新探）
    ctx 数据写进 meta（网关调度用得上）

用法:
    python -m app.ia_import            # 从 GitHub 拉最新导入
    python -m app.ia_import --local D:/path/to/IA   # 本地已有副本
"""
from __future__ import annotations

import json
import subprocess
import tempfile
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

REPO = "https://github.com/ooyyh/Intelligence_Agencies.git"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/134.0.0.0"}


def _norm_url(host: str, port, api: str = "") -> str:
    """host 可能是 '1.2.3.4:8888' / 'https://x.com' / 裸域名。"""
    h = (host or "").strip()
    if not h:
        return ""
    if h.startswith(("http://", "https://")):
        return h.rstrip("/")
    p = str(port or "")
    if ":" in h and not h.startswith("["):
        return f"http://{h}"
    if p and p not in ("80", "443"):
        return f"http://{h}:{p}"
    return f"http://{h}" if p == "80" else f"https://{h}"


def _channel_of(url: str) -> str:
    try:
        h = urlparse(url).hostname or url
    except Exception:
        h = url
    return h.lower()


# ============================================================
def import_all(db, ia_dir: Path, on_log=None) -> dict:
    """把 IA 的 data/latest 导入 endpoints/credentials。"""
    log = on_log or (lambda m: print(m, flush=True))
    latest = ia_dir / "data" / "latest"
    if not latest.exists():
        return {"ok": False, "error": f"{latest} 不存在"}

    stats = {"targets": 0, "endpoints": 0, "skipped_auth": 0,
             "with_models": 0, "with_ctx": 0, "channels": set()}
    now = time.strftime("%Y-%m-%dT%H:%M:%S")

    def add_endpoint(url: str, models: list, meta: dict, kind: str,
                     source_tag: str):
        if not url:
            return
        stats["targets"] += 1
        # 明确要鉴权的跳过（用户: 要鉴权的不要）
        if meta.get("needs_auth") or meta.get("auth") not in (None, "none"):
            stats["skipped_auth"] += 1
            return
        m = {
            "protocol": "openai",
            "source": "intelligence_agencies",
            "tag": source_tag,
            **meta,
        }
        if models:
            m["models"] = models[:200]
            stats["with_models"] += 1
        if meta.get("ctx_max") or meta.get("ctx_estimates"):
            stats["with_ctx"] += 1
        try:
            db.upsert("endpoints", {
                "target_id": None,
                "url": url,
                "kind": kind,
                "source": "intelligence_agencies",
                "auth": "none",
                "api_base": url,
                "models": json.dumps(models[:200], ensure_ascii=False),
                "status": "alive",
                "score": 100 if meta.get("chat_verified") else 80,
                "first_seen": now,
                "last_ok": now if meta.get("chat_verified") else None,
                "last_checked": now,
                "meta": json.dumps(m, ensure_ascii=False),
            }, ["url"])
            stats["endpoints"] += 1
            stats["channels"].add(_channel_of(url))
        except Exception as e:
            log(f"入库失败 {url}: {e}")

    # ---- 1. relay_verified（最高质量：noauth + chat_verified）----
    rv = latest / "relay_verified.json"
    if rv.exists():
        items = json.loads(rv.read_text(encoding="utf-8"))
        for x in items:
            if not x.get("noauth"):
                stats["skipped_auth"] += 1
                continue
            url = _norm_url(x.get("host"), x.get("port"))
            add_endpoint(url, x.get("models") or [], {
                "chat_verified": bool(x.get("chat_verified")),
                "chat_model": x.get("chat_model"),
                "latency_ms": x.get("latency_ms"),
                "title": x.get("title"),
                "engine": x.get("engine") or "openai",
                "server": x.get("server"),
            }, "openai_compat", x.get("tag") or "relay")
        log(f"relay_verified: {len(items)} 条")

    # ---- 2. llm_nodes（2688 个 noauth+models）----
    ln = latest / "llm_nodes.json"
    if ln.exists():
        items = json.loads(ln.read_text(encoding="utf-8"))
        for x in items:
            if not x.get("noauth") or not x.get("alive"):
                continue
            if not (x.get("models") or []):
                continue
            url = _norm_url(x.get("host"), x.get("port"))
            # 引擎判断: 11434 = ollama
            kind = "ollama" if ":11434" in url or (x.get("engine") == "ollama") \
                else "openai_compat"
            proto = "ollama" if kind == "ollama" else "openai"
            add_endpoint(url, x.get("models") or [], {
                "protocol": proto,
                "latency_ms": x.get("latency_ms"),
                "engine": x.get("engine"),
                "title": x.get("title"),
                "api": x.get("api"),
            }, kind, x.get("tag") or "llm_node")
        log(f"llm_nodes: {len(items)} 条")

    # ---- 3. ctx_ollama_test（带上下文实测，最值钱）----
    co = latest / "ctx_ollama_test.json"
    if co.exists():
        items = json.loads(co.read_text(encoding="utf-8"))
        for x in items:
            if not x.get("noauth") or not x.get("alive"):
                continue
            url = _norm_url(x.get("host"), x.get("port"))
            ctx_est = x.get("ctx_estimates") or {}
            ctx_max = max((v for v in ctx_est.values()
                           if isinstance(v, (int, float))), default=None)
            add_endpoint(url, x.get("models") or [], {
                "protocol": "ollama",
                "ctx_estimates": ctx_est,
                "ctx_max": ctx_max,
                "latency_ms": x.get("latency_ms"),
            }, "ollama", "ctx_tested")
        log(f"ctx_ollama_test: {len(items)} 条")

    # ---- 4. tensorfold ----
    tf = latest / "tensorfold.json"
    if tf.exists():
        items = json.loads(tf.read_text(encoding="utf-8"))
        for x in items:
            if not x.get("noauth"):
                continue
            url = _norm_url(x.get("host"), x.get("port"))
            add_endpoint(url, x.get("models") or [], {
                "protocol": "openai",
                "engine": "llamacpp",
                "api": x.get("api"),
            }, "openai_compat", "tensorfold")
        log(f"tensorfold: {len(items)} 条")

    # ---- 5. summary 高可用（ctx 200k+）----
    sm = latest / "summary.json"
    if sm.exists():
        d = json.loads(sm.read_text(encoding="utf-8"))
        for x in d.get("high_availability") or []:
            url = _norm_url(x.get("host"), x.get("port"))
            add_endpoint(url, x.get("models") or [], {
                "chat_verified": True,
                "ctx_max": x.get("ladder_max"),
                "latency_s": x.get("latency_s"),
                "engine": x.get("engine"),
                "high_availability": True,
            }, "openai_compat", "high_avail")
        log(f"high_availability: {len(d.get('high_availability') or [])} 条")

    stats["channels"] = len(stats["channels"])
    return {"ok": True, **stats}


# ============================================================
def fetch_repo(dest: Path) -> Path:
    """clone 或 pull IA 仓库到 dest。"""
    if (dest / "data").exists():
        # 已有 → git pull
        subprocess.run(["git", "-C", str(dest), "pull", "--ff-only"],
                       capture_output=True, timeout=120)
        return dest
    subprocess.run(["git", "clone", "--depth", "1", REPO, str(dest)],
                   capture_output=True, timeout=600)
    return dest


def import_from_github(db, on_log=None) -> dict:
    """一键: 拉仓库 + 导入。"""
    tmp = ROOT_TMP / "ia_repo"
    fetch_repo(tmp)
    return import_all(db, tmp, on_log)


ROOT_TMP = Path(tempfile.gettempdir()) / "wildhunt"


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from app.db import DB
    db = DB(Path(__file__).resolve().parent.parent / "data" / "wildhunt.db")
    if len(sys.argv) > 2 and sys.argv[1] == "--local":
        out = import_all(db, Path(sys.argv[2]))
    else:
        out = import_from_github(db)
    print(json.dumps(out, ensure_ascii=False, indent=2))
