# -*- coding: utf-8 -*-
"""注册机目标专项扫 —— 每天用一批「送免费试用额度」指纹全量拉新。

跟 ia_scan 的区别:
    ia_scan    找无鉴权推理引擎（sglang/vllm…），重点是直接能用
    reg_scan   找「注册送额度的 LLM 试用站」，重点是能注册拿 key

指纹设计（围绕真实送试用站的硬特征）:
    1. new-api / one-api 面板    —— 注册后建令牌，普遍送额度
    2. VoceChat/CiYuanX 系       —— /api/auth/register/code 邮箱码注册
    3. aistudio2api / cliproxy   —— 免费反代层
    4. LLM trial 平台            —— free trial + LLM 硬特征
准入: 一样是硬标准——必须 POST 探到真实注册 API
"""
from __future__ import annotations

import json
import time
from typing import Callable

import requests

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/134.0.0.0 Safari/537.36"}

# 送试用站的 FOFA 指纹（每天每条拉 1 万条最新）
# 注: aistudio2api 已在 ia_scan 里扫，这里不重复
REG_QUERIES = [
    # --- new-api / one-api 面板（主力，注册就送额度）---
    ('body="new-api" && status_code="200"', "new-api"),
    ('body="one-api" && body="注册" && status_code="200"', "one-api"),
    ('title="New API" && status_code="200"', "new-api"),
    ('title="One API" && status_code="200"', "one-api"),
    # --- 邮箱码注册系（CiYuanX 同款）---
    ('body="/api/auth/register/code" && status_code="200"', "email-code"),
    # --- 试用平台（LLM 硬特征 + trial）---
    ('body="free trial" && body="chat completions" && status_code="200"', "trial-llm"),
    ('body="免费额度" && body="api" && status_code="200"', "trial-cn"),
    ('body="注册送" && body="模型" && status_code="200"', "gift-quota"),
    ('body="get started free" && body="/v1/models" && status_code="200"', "trial-api"),
]


def check_reg_api(base: str, timeout: int = 8) -> tuple[bool, str]:
    """硬标准: 探到真实注册 API。返回 (ok, mode)。"""
    # 邮箱码
    try:
        r = requests.post(base + "/api/auth/register/code", timeout=timeout,
                          verify=False, headers=UA,
                          json={"email": "probe@invalid.invalid"})
        if r.status_code in (200, 204, 400, 422):
            return True, "email_code"
    except Exception:
        pass
    # new-api 系
    try:
        r = requests.post(base + "/api/user/register", timeout=timeout,
                          verify=False, headers=UA,
                          json={"username": "probe_x99", "password": "Probe123456!"})
        if r.status_code in (200, 201, 400, 422):
            body = (r.text or "")[:600].lower()
            if "turnstile" not in body and "captcha" not in body:
                return True, "direct"
            return True, "direct_captcha"
    except Exception:
        pass
    # 通用
    try:
        r = requests.post(base + "/api/auth/register", timeout=timeout,
                          verify=False, headers=UA,
                          json={"email": "probe@invalid.invalid",
                                "password": "Probe123456!"})
        if r.status_code in (200, 201, 422):
            return True, "email_code"
    except Exception:
        pass
    return False, ""


def run_reg_scan(cfg: dict, db, on_log: Callable | None = None) -> dict:
    """送试用站专项扫。"""
    log = on_log or (lambda m: print(m, flush=True))
    from .mcp_collector import FofaMCP

    mc = cfg.get("fofa_mcp") or {}
    if not mc.get("token"):
        return {"ok": False, "error": "FOFA MCP 未配置 token"}
    m = FofaMCP(mc)
    rs_cfg = cfg.get("reg_scan") or {}
    size = int(rs_cfg.get("size", 10000))     # 每指纹拉满 1 万
    concurrency = int(rs_cfg.get("concurrency", 32))

    # ① 每条指纹拉最新的 1 万条
    urls: dict[str, str] = {}
    for q, tag in REG_QUERIES:
        try:
            d = m.search(q, fields=["host", "ip", "port", "title", "lastupdatetime"],
                         size=size)
            rows = d.get("rows") or []
            for r in rows:
                host = r.get("host") or ""
                if not host:
                    continue
                url = host if host.startswith("http") else f"http://{host}"
                urls.setdefault(url, tag)
            log(f"[{tag}] 命中 {d.get('total', 0)} / 本页 {len(rows)}")
        except Exception as e:
            log(f"[{tag}] 失败: {e}")
        time.sleep(1)

    log(f"共 {len(urls)} 个待验证")

    # ② 探活 + 硬准入（注册 API 必须存在）
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def verify(u: str) -> dict:
        base = u.rstrip("/")
        try:
            r = requests.get(base, timeout=10, verify=False, headers=UA)
            if r.status_code >= 500:
                return {"url": u, "alive": False}
            title = ""
            import re
            mm = re.search(r"<title[^>]*>(.*?)</title>", r.text or "", re.S | re.I)
            if mm:
                title = mm.group(1).strip()[:120]
            ok, mode = check_reg_api(base)
            return {"url": u, "alive": True, "title": title,
                    "reg_ok": ok, "reg_mode": mode, "tag": urls[u],
                    "latency_ms": int(r.elapsed.total_seconds() * 1000)}
        except Exception:
            return {"url": u, "alive": False}

    results = []
    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        futs = {ex.submit(verify, u): u for u in urls}
        done = 0
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception:
                pass
            done += 1
            if done % 200 == 0:
                log(f"验证 {done}/{len(urls)}")

    # ③ 入库：只有 reg_ok 的才进注册队列
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    new_n = ok_n = 0
    for r in results:
        if not r.get("alive"):
            continue
        if r.get("reg_ok"):
            ok_n += 1
            meta = {"reg_mode": r["reg_mode"], "tag": r["tag"],
                    "title": r.get("title"), "latency_ms": r.get("latency_ms"),
                    "verified_at": now}
            try:
                existed = db.one("SELECT id FROM endpoints WHERE url=?", (r["url"],))
                db.upsert("endpoints", {
                    "url": r["url"], "kind": "register_flow",
                    "source": f"reg_scan:{r['tag']}",
                    "auth": "signup",
                    "api_base": r["url"],
                    "models": "[]",
                    "status": "alive",
                    "score": 85 if r["reg_mode"] == "email_code" else 75,
                    "first_seen": now, "last_checked": now,
                    "registered": 0,
                    "meta": json.dumps(meta, ensure_ascii=False),
                }, ["url"])
                if not existed:
                    new_n += 1
            except Exception as e:
                log(f"入库失败 {r['url']}: {e}")

    out = {
        "scanned": len(REG_QUERIES),
        "targets": len(urls),
        "alive": sum(1 for r in results if r.get("alive")),
        "reg_api_found": ok_n,
        "new_targets": new_n,
        "by_mode": {
            "email_code": sum(1 for r in results if r.get("reg_mode") == "email_code"),
            "direct": sum(1 for r in results if r.get("reg_mode") == "direct"),
            "direct_captcha": sum(1 for r in results
                                  if r.get("reg_mode") == "direct_captcha"),
        },
    }
    log(f"注册目标扫完成: {json.dumps(out, ensure_ascii=False)}")
    return {"ok": True, **out}


if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import yaml
    from app.db import DB
    cfg = yaml.safe_load(open(Path(__file__).resolve().parent.parent / "config.yaml",
                              encoding="utf-8"))
    db = DB(Path(__file__).resolve().parent.parent / "data" / "wildhunt.db")
    print(json.dumps(run_reg_scan(cfg, db), ensure_ascii=False, indent=2))
