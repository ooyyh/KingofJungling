# -*- coding: utf-8 -*-
"""采集器：FOFA / 手工 / GitHub（预留）/ 代理池（预留）。"""
from __future__ import annotations

import base64
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

import requests

FOFA_SEARCH = "https://fofa.info/api/v1/search/all"
FOFA_INFO = "https://fofa.info/api/v1/info/my"


class FofaAccount:
    def __init__(self, email: str, key: str, label: str = ""):
        self.email = email
        self.key = key
        self.label = label or email
        self._remain: int | None = None
        self._last_q = 0.0

    def info(self) -> dict:
        r = requests.get(FOFA_INFO, params={"email": self.email, "key": self.key}, timeout=30)
        return r.json()

    def search(self, query: str, page: int = 1, size: int = 100,
               fields: str = "host,ip,port,protocol,title,server,country_name,domain",
               qps: float = 1.0) -> dict:
        # 限速
        gap = 1.0 / max(qps, 0.1)
        wait = gap - (time.time() - self._last_q)
        if wait > 0:
            time.sleep(wait)
        self._last_q = time.time()

        qb = base64.b64encode(query.encode()).decode()
        for attempt in range(3):
            try:
                r = requests.get(FOFA_SEARCH, params={
                    "email": self.email, "key": self.key, "qbase64": qb,
                    "fields": fields, "page": page, "size": size, "full": "false",
                }, timeout=45)
                d = r.json()
                if d.get("error"):
                    msg = str(d.get("errmsg") or d)
                    if "45012" in msg or "过快" in msg:
                        time.sleep(2 * (attempt + 1))
                        continue
                    return {"error": msg}
                return d
            except Exception as e:
                if attempt == 2:
                    return {"error": f"{type(e).__name__}: {e}"}
                time.sleep(1 + attempt)
        return {"error": "retry exhausted"}


def normalize_url(host: str, port, proto: str) -> str:
    try:
        p = int(port)
    except Exception:
        p = 443
    scheme = "https" if (str(proto).lower() in ("https", "tls") or p in (443, 8443)) else "http"
    if (scheme == "http" and p == 80) or (scheme == "https" and p == 443):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{p}"


class FofaCollector:
    def __init__(self, cfg: dict):
        self.accounts = [
            FofaAccount(a.get("email", ""), a.get("key", ""), a.get("label", ""))
            for a in (cfg.get("accounts") or [])
            if a.get("key")
        ]
        self.qps = float(cfg.get("qps", 1.0))
        self.page_size = int(cfg.get("page_size", 100))
        self.max_pages = int(cfg.get("max_pages", 3))
        self._idx = 0

    def _acct(self) -> FofaAccount | None:
        if not self.accounts:
            return None
        return self.accounts[self._idx % len(self.accounts)]

    def rotate(self) -> None:
        self._idx += 1

    def count(self, query: str) -> int:
        acct = self._acct()
        if not acct:
            return 0
        d = acct.search(query, page=1, size=1, qps=self.qps)
        if d.get("error"):
            return -1
        return int(d.get("size") or 0)

    def collect(self, queries: list[str], on_log: Callable | None = None) -> Iterator[dict]:
        acct = self._acct()
        if not acct:
            if on_log:
                on_log("FOFA 未配置账号", "warn")
            return

        for q in queries:
            total = 0
            for page in range(1, self.max_pages + 1):
                d = acct.search(q, page=page, size=self.page_size, qps=self.qps)
                if d.get("error"):
                    if on_log:
                        on_log(f"FOFA 查询失败 [{q[:40]}] {d['error']}", "warn")
                    if "45012" in str(d["error"]) or "过快" in str(d["error"]):
                        self.rotate()
                        acct = self._acct()
                    break
                rows = d.get("results") or []
                if not rows:
                    break
                for row in rows:
                    if not row or len(row) < 4:
                        continue
                    host, ip, port, proto = row[0], row[1], row[2], row[3]
                    url = normalize_url(host, port, proto)
                    yield {
                        "url": url,
                        "host": host,
                        "ip": ip,
                        "port": int(port) if str(port).isdigit() else None,
                        "scheme": urlparse(url).scheme,
                        "source": "fofa",
                        "query": q,
                        "title": row[4] if len(row) > 4 else "",
                        "server": row[5] if len(row) > 5 else "",
                        "country": row[6] if len(row) > 6 else "",
                        "domain": row[7] if len(row) > 7 else "",
                    }
                    total += 1
                if len(rows) < self.page_size:
                    break
            if on_log:
                on_log(f"FOFA [{q[:50]}] -> {total} 条")


class ManualCollector:
    def __init__(self, cfg: dict):
        self.urls = cfg.get("urls") or []

    def collect(self, on_log: Callable | None = None) -> Iterator[dict]:
        for u in self.urls:
            u = u.strip()
            if not u or u.startswith("#"):
                continue
            if not u.startswith(("http://", "https://")):
                u = "http://" + u
            p = urlparse(u)
            yield {
                "url": u, "host": p.hostname, "ip": None,
                "port": p.port or (443 if p.scheme == "https" else 80),
                "scheme": p.scheme, "source": "manual", "query": "",
                "title": "", "server": "", "country": "", "domain": "",
            }
        if on_log:
            on_log(f"手工导入 {len(self.urls)} 条")
