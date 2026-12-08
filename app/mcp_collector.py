# -*- coding: utf-8 -*-
"""FOFA MCP 采集器 —— 走 Streamable HTTP 协议（as3.cc.cd 站）。

为什么:
    之前的直连 FOFA API（test@test.com 那个号）每天有总次数限制且质量一般。
    MCP 站点给你独立的 500 次/天额度，翻页免费，返回结构化 JSON。

额度规则:
    - fofa_search 首次查询（page=1）消耗 1 次
    - 翻页（page>=2）免费
    - 单次最多 10000 条
    - fofa_quota 不消耗额度

用法:
    from app.mcp_collector import FofaMCP
    m = FofaMCP(cfg)
    m.quota()                      # 查额度
    m.search('body="Ollama is running"', size=100)
    m.search(q, page=2)            # 翻页免费
"""
from __future__ import annotations

import json
import time
from typing import Any

import requests

URL = "https://fofa.as3.cc.cd/mcp"
MCP_KEY = "mcp_7d48889359a8331b5d09b44a8204e2e1"
PROTO = "2024-11-05"


class FofaMCP:
    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        self.token = cfg.get("token") or cfg.get("mcp_token") or ""
        self.url = cfg.get("url") or URL
        self.mcp_key = cfg.get("mcp_key") or MCP_KEY
        self._session = None
        self._id = 0
        self.last_meta: dict = {}

    def _headers(self) -> dict:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
            "X-MCP-Key": self.mcp_key,
            **({"mcp-session-id": self._session} if self._session else {}),
        }

    def _call(self, method: str, params: dict | None = None,
              timeout: int = 120) -> Any:
        self._id += 1
        rid = self._id
        body = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        r = requests.post(self.url, headers=self._headers(),
                          json=body, timeout=timeout)
        if r.status_code == 404 and self._session:
            # 会话失效，重建
            self._session = None
            return self._call(method, params, timeout)
        if not self._session:
            sid = r.headers.get("mcp-session-id")
            if sid:
                self._session = sid
        if r.status_code != 200:
            raise RuntimeError(f"MCP HTTP {r.status_code}: {(r.text or '')[:300]}")
        text = r.text or ""
        # SSE 或 JSON
        if text.startswith("event:") or text.startswith("data:"):
            for line in text.splitlines():
                if line.startswith("data:"):
                    text = line[5:].strip()
                    break
        d = json.loads(text)
        if d.get("error"):
            raise RuntimeError(f"MCP error: {d['error']}")
        return d.get("result")

    def initialize(self) -> None:
        if self._session:
            return
        self._call("initialize", {
            "protocolVersion": PROTO,
            "capabilities": {},
            "clientInfo": {"name": "wildhunt", "version": "1.0"},
        })
        try:
            self._call("notifications/initialized")
        except Exception:
            pass

    # ---------------- 工具封装 ----------------
    def _tool(self, name: str, args: dict, timeout: int = 120) -> Any:
        self.initialize()
        res = self._call("tools/call", {"name": name, "arguments": args},
                         timeout=timeout)
        # MCP tool 返回 {content: [{type: text, text: ...}]}
        if isinstance(res, dict):
            contents = res.get("content") or []
            for c in contents:
                if isinstance(c, dict) and c.get("type") == "text":
                    try:
                        return json.loads(c["text"])
                    except Exception:
                        return c["text"]
        return res

    def quota(self) -> dict:
        """剩余额度/今日已用/日限额。不消耗额度。"""
        r = self._tool("fofa_quota", {})
        if isinstance(r, dict):
            self.last_meta = r
        return r

    def search(self, query: str, fields: list[str] | None = None,
               page: int = 1, size: int = 100,
               timeout: int = 180) -> dict:
        """FOFA 检索。page=1 消耗 1 次额度，翻页免费。

        返回: {total, page, size, returned, consumed, columns, rows:[...]}
        """
        args = {"query": query, "page": page, "size": size}
        if fields:
            args["fields"] = fields
        return self._tool("fofa_search", args, timeout=timeout)

    def stats(self, query: str, field: str = "title") -> dict:
        """聚合统计（全部命中，不受 1 万条上限约束）。消耗 1 次。"""
        return self._tool("fofa_stats", {"query": query, "field": field})


# ============================================================
# 适配到平台 pipeline 的采集器接口（collect -> yield 目标）
# ============================================================
def collect_mcp(cfg: dict, queries: list[str], page_size: int = 100,
                max_pages: int = 1, on_log=None):
    """走 MCP 采集，yield 平台标准目标 dict。"""
    log = on_log or (lambda m, lv="info": None)
    mc = (cfg.get("fofa_mcp") or cfg.get("mcp") or {})
    m = FofaMCP({"token": mc.get("token"), "url": mc.get("url"),
                 "mcp_key": mc.get("mcp_key")})
    if not m.token:
        log("FOFA MCP 未配置 token", "warn")
        return

    fields = mc.get("fields") or ["host", "ip", "port", "protocol",
                                  "title", "server", "country_name", "domain"]

    seen = set()
    total_new = 0
    for q in queries:
        got = 0
        # MCP 按次计费：一次最多 1 万条，只查第 1 页（翻页 = 再花一次额度）
        page_size = min(int(cfg.get("collectors", {}).get("fofa_mcp", {})
                            .get("page_size", 10000) or 10000), 10000)
        max_pages = int(cfg.get("collectors", {}).get("fofa_mcp", {})
                        .get("max_pages", 1) or 1)
        for page in range(1, max_pages + 1):
            try:
                d = m.search(q, fields=fields, page=page, size=page_size)
            except Exception as e:
                log(f"MCP 查询失败 [{q[:40]}]: {e}", "warn")
                break
            rows = d.get("rows") or []
            if not rows:
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                host = row.get("host") or ""
                ip = row.get("ip") or ""
                port = str(row.get("port") or "")
                proto = row.get("protocol") or ""
                if not host:
                    continue
                # host 可能是 1.2.3.4:443 或 domain
                h = host.split(":")[0] if ":" in host and not host.startswith("[") else host
                scheme = "https" if (proto == "https" or port == "443"
                                     or str(row.get("base_protocol")) == "https"
                                     or host.startswith("https")) else "http"
                # link 字段优先
                link = row.get("link") or ""
                if link:
                    url = link
                elif ":" in host and not host.startswith(("http", "[")):
                    url = f"{scheme}://{host}"
                else:
                    url = f"{scheme}://{host}" + (f":{port}" if port
                                                  and port not in ("80", "443") else "")
                if url in seen:
                    continue
                seen.add(url)
                got += 1
                total_new += 1
                yield {
                    "url": url,
                    "host": row.get("domain") or h,
                    "ip": ip,
                    "port": int(port) if port.isdigit() else None,
                    "scheme": scheme,
                    "source": "fofa_mcp",
                    "query": q,
                    "title": row.get("title") or "",
                    "server": row.get("server") or "",
                    "country": row.get("country_name") or row.get("country") or "",
                    "domain": row.get("domain") or "",
                }
            log(f"MCP [{q[:50]}] 第{page}页 -> {len(rows)} 条（共 {d.get('total', '?')}）")
            if len(rows) < page_size or page >= (d.get("maxPage") or 1):
                break
            time.sleep(1.0)
    log(f"MCP 采集完成，共 {total_new} 个目标")


if __name__ == "__main__":
    import sys
    import yaml
    cfg = yaml.safe_load(open(sys.argv[1] if len(sys.argv) > 1
                              else "config.yaml", encoding="utf-8"))
    mc = (cfg.get("fofa_mcp") or cfg.get("fofa") or {}).get("mcp") or {}
    m = FofaMCP({"token": sys.argv[2] if len(sys.argv) > 2 else mc.get("token")})
    print(json.dumps(m.quota(), ensure_ascii=False, indent=2))
