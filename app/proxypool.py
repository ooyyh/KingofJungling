# -*- coding: utf-8 -*-
"""代理池：多来源 + 自动验活 + 轮换 + 失败隔离。

用途:
    1. 探活/适配走代理（防目标站封我们 IP）
    2. 注册机遇图形验证码 → 先换代理再试（很多站按 IP 限风控）
    3. 网关调用上游走代理（可选）

来源（可同时开多个）:
    static    —— 手工填代理列表（config.proxies.static.list）
    api       —— 订阅接口返回文本（一行一个 ip:port 或 URL）
    fofa      —— 用 FOFA MCP 扫开放代理（可选项，谨慎）

代理格式:
    http://user:pass@host:port
    socks5://host:port      （需 pip install requests[socks]）

验活:
    拿 httpbin/ip 或 gstatic 204 测，超时 N 秒踢掉
    健康分: 成功 +1 / 失败 -3，连续失败 3 次标记 dead
    静置 10 分钟后自动复活重测

轮换策略:
    round_robin   —— 轮流用（默认）
    random        —— 随机
    sticky        —— 同一个 key 粘住同一个代理（注册场景用）
"""
from __future__ import annotations

import json
import random
import threading
import time
from typing import Callable
from urllib.parse import urlparse

import requests

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

ROOT_PROXY_KEYS = ("proxies",)

# 验活目标（快、全球可达、返回小）
PROBE_URLS = [
    "http://www.gstatic.com/generate_204",
    "http://cp.cloudflare.com/generate_204",
    "http://connectivitycheck.gstatic.com/generate_204",
]


class Proxy:
    __slots__ = ("url", "score", "fail", "last_check", "last_ok", "busy",
                 "sticky_key")

    def __init__(self, url: str):
        self.url = url
        self.score = 0
        self.fail = 0
        self.last_check = 0.0
        self.last_ok = 0.0
        self.busy = False
        self.sticky_key = ""

    @property
    def alive(self) -> bool:
        return self.fail < 3

    def as_dict(self) -> dict:
        return {"url": self.url, "score": self.score, "fail": self.fail,
                "alive": self.alive,
                "last_ok": time.strftime("%H:%M:%S",
                                         time.localtime(self.last_ok))
                if self.last_ok else ""}


class ProxyPool:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.enabled = bool(self.cfg.get("enabled", False))
        self.strategy = self.cfg.get("strategy", "round_robin")
        self.timeout = int(self.cfg.get("timeout", 8))
        self.check_interval = int(self.cfg.get("check_interval", 600))
        self.revive_after = int(self.cfg.get("revive_after", 600))
        self._proxies: list[Proxy] = []
        self._idx = 0
        self._lock = threading.Lock()
        self._loaded = False

    # ---------------- 加载 ----------------
    def load(self, force: bool = False) -> int:
        if self._loaded and not force:
            return len(self._proxies)
        found: dict[str, None] = {}   # 保序去重

        # 1. 静态列表
        static = (self.cfg.get("static") or {}).get("list") or []
        for u in static:
            u = str(u).strip()
            if u and not u.startswith(("http://", "socks")):
                u = "http://" + u
            if u:
                found.setdefault(u, None)

        # 2. 订阅 API
        for api in (self.cfg.get("api") or []):
            url = (api.get("url") or "").strip()
            if not url:
                continue
            try:
                r = requests.get(url, timeout=int(api.get("timeout", 20)),
                                 headers={"User-Agent": "Mozilla/5.0"})
                if r.status_code != 200:
                    continue
                for line in (r.text or "").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "://" not in line:
                        line = "http://" + line
                    found.setdefault(line, None)
            except Exception:
                continue

        with self._lock:
            old = {p.url: p for p in self._proxies}
            self._proxies = [old.get(u) or Proxy(u) for u in found]
        self._loaded = True
        return len(self._proxies)

    # ---------------- 取代理 ----------------
    def next(self, sticky_key: str = "") -> str | None:
        """拿一个代理 URL。sticky 模式下同 key 返回同一个。"""
        if not self.enabled:
            return None
        self.load()
        with self._lock:
            alive = [p for p in self._proxies if p.alive]
            if not alive:
                # 尝试复活静置的
                now = time.time()
                revived = [p for p in self._proxies
                           if now - p.last_check > self.revive_after]
                for p in revived:
                    p.fail = 0
                alive = [p for p in self._proxies if p.alive]
                if not alive:
                    return None
            if self.strategy == "sticky" and sticky_key:
                for p in alive:
                    if p.sticky_key == sticky_key:
                        return p.url
                p = random.choice(alive)
                p.sticky_key = sticky_key
                return p.url
            if self.strategy == "random":
                return random.choice(alive).url
            # round_robin
            self._idx = (self._idx + 1) % len(alive)
            return alive[self._idx].url

    def for_request(self, sticky_key: str = "") -> dict | None:
        """requests 格式的 proxies dict。"""
        u = self.next(sticky_key)
        if not u:
            return None
        return {"http": u, "https": u}

    # ---------------- 反馈 ----------------
    def report(self, proxy_url: str, ok: bool) -> None:
        with self._lock:
            for p in self._proxies:
                if p.url == proxy_url:
                    if ok:
                        p.score += 1
                        p.fail = 0
                        p.last_ok = time.time()
                    else:
                        p.score -= 3
                        p.fail += 1
                    p.last_check = time.time()
                    return

    # ---------------- 验活 ----------------
    def check_all(self) -> dict:
        self.load()
        with self._lock:
            ps = list(self._proxies)
        ok = bad = 0
        for p in ps:
            if self._check_one(p):
                ok += 1
            else:
                bad += 1
        return {"total": len(ps), "ok": ok, "bad": bad}

    def _check_one(self, p: Proxy) -> bool:
        try:
            r = requests.get(random.choice(PROBE_URLS),
                             proxies={"http": p.url, "https": p.url},
                             timeout=self.timeout)
            ok = r.status_code in (200, 204)
        except Exception:
            ok = False
        self.report(p.url, ok)
        return ok

    # ---------------- 状态 ----------------
    def status(self) -> dict:
        self.load()
        with self._lock:
            ps = [p.as_dict() for p in self._proxies]
        return {
            "enabled": self.enabled,
            "strategy": self.strategy,
            "total": len(ps),
            "alive": sum(1 for p in ps if p["alive"]),
            "proxies": ps[:100],
        }

    # ---------------- 带代理的请求封装 ----------------
    def request(self, method: str, url: str, sticky_key: str = "",
                max_retries: int = 2, **kw) -> requests.Response:
        """优先走代理；代理全失败自动直连（或全失败抛错，看 allow_direct）。"""
        allow_direct = self.cfg.get("allow_direct", True)
        last_exc = None
        tried: set[str] = set()
        for _ in range(max_retries + 1):
            px = self.next(sticky_key)
            if px and px not in tried:
                tried.add(px)
                try:
                    kw.setdefault("timeout", 30)
                    kw.setdefault("verify", False)
                    r = requests.request(method, url,
                                         proxies={"http": px, "https": px},
                                         **kw)
                    self.report(px, True)
                    return r
                except Exception as e:
                    self.report(px, False)
                    last_exc = e
                    continue
            elif px:
                try:
                    self.report(px, False)
                except Exception:
                    pass
        if allow_direct:
            return requests.request(method, url, **kw)
        if last_exc:
            raise last_exc
        raise RuntimeError("无可用代理且 allow_direct=false")


# ============================================================
# 全局单例（按 config 重建）
# ============================================================
_pool: ProxyPool | None = None
_pool_lock = threading.Lock()


def get_pool(cfg: dict | None = None) -> ProxyPool:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ProxyPool((cfg or {}).get("proxies") or {})
        elif cfg is not None:
            want = cfg.get("proxies") or {}
            if want != _pool.cfg:
                _pool = ProxyPool(want)
        return _pool
