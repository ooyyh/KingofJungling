# -*- coding: utf-8 -*-
"""探活器：并发 HTTP 探测，抓标题/body/headers/TLS。"""
from __future__ import annotations

import hashlib
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

import requests
import urllib3

urllib3.disable_warnings()

BODY_KEEP = 400_000


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(1)).strip()[:200]


def probe_one(url: str, cfg: dict) -> dict:
    timeout = int(cfg.get("timeout", 12))
    uas = cfg.get("user_agents") or [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
    ]
    ua = uas[hash(url) % len(uas)]
    verify = bool(cfg.get("verify_tls", False))
    allow_redirects = bool(cfg.get("follow_redirects", True))

    t0 = time.time()
    out: dict[str, Any] = {"url": url, "ok": False}
    try:
        r = requests.get(
            url,
            timeout=timeout,
            verify=verify,
            allow_redirects=allow_redirects,
            headers={
                "User-Agent": ua,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
            },
            stream=True,
        )
        body = ""
        try:
            raw = r.raw.read(BODY_KEEP, decode_content=True) or b""
            body = raw.decode(r.encoding or "utf-8", "replace")
        except Exception:
            body = (r.text or "")[:BODY_KEEP]

        out.update({
            "ok": r.status_code < 500,
            "status": r.status_code,
            "ms": int((time.time() - t0) * 1000),
            "final_url": r.url,
            "title": _title(body),
            "server": (r.headers.get("server") or "")[:80],
            "headers": {k.lower(): v for k, v in r.headers.items()},
            "body": body,
            "body_len": len(body),
            "body_hash": hashlib.md5(body.encode("utf-8", "replace")).hexdigest()[:16],
            "content_type": (r.headers.get("content-type") or "")[:80],
        })
        r.close()
    except requests.exceptions.SSLError as e:
        out["error"] = "SSL"
        out["ms"] = int((time.time() - t0) * 1000)
    except requests.exceptions.ConnectTimeout:
        out["error"] = "CONNECT_TIMEOUT"
        out["ms"] = int((time.time() - t0) * 1000)
    except requests.exceptions.ReadTimeout:
        out["error"] = "READ_TIMEOUT"
        out["ms"] = int((time.time() - t0) * 1000)
    except requests.exceptions.TooManyRedirects:
        out["error"] = "TOO_MANY_REDIRECTS"
        out["ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        out["error"] = type(e).__name__
        out["ms"] = int((time.time() - t0) * 1000)
    return out


def probe_batch(targets: list[dict], cfg: dict,
                on_progress: Callable | None = None) -> list[dict]:
    concurrency = int(cfg.get("concurrency", 24))
    results: list[dict] = []
    done = 0
    total = len(targets)

    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        futs = {ex.submit(probe_one, t["url"], cfg): t for t in targets}
        for fut in as_completed(futs):
            t = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"url": t["url"], "ok": False, "error": type(e).__name__}
            r["target"] = t
            results.append(r)
            done += 1
            if on_progress and done % 25 == 0:
                alive = sum(1 for x in results if x.get("ok"))
                on_progress(done, total, alive)
    return results
