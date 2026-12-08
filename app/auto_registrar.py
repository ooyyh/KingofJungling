# -*- coding: utf-8 -*-
"""通用注册适配器 —— 自动学习任意站点的注册流程。

设计理念:
    每个站不一样，渠道也不一样。所以不硬编码"类型"，而是:

    1. 探测（Probe）: 抓首页/JS/API，找出这个站的注册端点和字段
    2. 学习（Learn）: 用常见模式套一遍，成功了把端点+字段存成配方
    3. 复用（Reuse）: 下次扫到同站直接用学到的配方，秒注册

    学到的配方存 recipes/learned/<host>.yaml，可人工修正。

探测策略（按顺序）:
    A. 已学配方直接用
    B. API 端点指纹:
       - POST /api/auth/register/code {email} → 204  = 邮箱码模式
       - POST /api/user/register {username,password} = new-api 模式
       - POST /api/v1/user / /api/register 等变体
    C. JS bundle 分析: 提取所有 fetch/post 端点字符串
    D. Playwright 打开注册页观察表单（兜底，P4）

注册模式（模式库，可扩展）:
    email_code   —— 发码到邮箱，注册时带 code（无图形码，全自动）
    direct       —— 直接用户名密码注册
    email_verify —— 注册后发验证链接

实测（拿到 key 后自动跑）:
    /v1/models 列模型 → chat 一次 → 上下文二分探测 → 全部记进 credentials

渠道（邮箱）也是自适应的:
    mail.tm 失败自动换 1secmail，再失败换 temp.tf
"""
from __future__ import annotations

import json
import random
import re
import string
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass
import yaml

ROOT = Path(__file__).resolve().parent.parent
LEARNED_DIR = ROOT / "recipes" / "learned"
LEARNED_DIR.mkdir(parents=True, exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"}

ProbeLog = Callable[[str], None]


def _rand(n: int = 10, chars: str = string.ascii_lowercase + string.digits) -> str:
    return "".join(random.choices(chars, k=n))


def _rand_pwd() -> str:
    return "Wh" + _rand(12, string.ascii_letters + string.digits) + "!1"


def _host_of(url: str) -> str:
    try:
        return urlparse(url).hostname or url.split("/")[0]
    except Exception:
        return url


# ============================================================
# 邮箱渠道（自适应切换）
# ============================================================
class MailChannel:
    """邮箱渠道抽象。失败自动换下一个。"""

    providers = ["mail.tm", "1secmail"]

    def __init__(self, log: ProbeLog | None = None):
        self.log = log or (lambda m: None)
        self.provider = ""
        self.address = ""
        self.password = ""
        self.token = ""          # mail.tm JWT
        self._login = ""         # 1secmail login
        self._domain = ""        # 1secmail domain

    def create(self) -> "MailChannel":
        last = None
        for p in self.providers:
            try:
                if p == "mail.tm":
                    self._mk_mailtm()
                else:
                    self._mk_1secmail()
                self.provider = p
                # 沉淀可用性
                try:
                    from . import knowledge
                    knowledge.on_mail_event(p, "可用", f"建号成功 {self.address}")
                except Exception:
                    pass
                return self
            except Exception as e:
                last = e
                # 沉淀失败
                try:
                    from . import knowledge
                    knowledge.on_mail_event(p, "失败", f"{type(e).__name__}: {e}")
                except Exception:
                    pass
                self.log(f"邮箱渠道 {p} 失败: {e}")
        raise RuntimeError(f"所有邮箱渠道失败: {last}")

    def _mk_mailtm(self):
        r = requests.get("https://api.mail.tm/domains?page=1", timeout=20, headers=UA)
        domains = [d["domain"] for d in (r.json().get("hydra:member") or [])]
        self.address = f"{_rand(10)}@{domains[0]}"
        self.password = _rand(16)
        r = requests.post("https://api.mail.tm/accounts", timeout=30,
                          headers={**UA, "Content-Type": "application/json"},
                          json={"address": self.address, "password": self.password})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"建号 {r.status_code}")
        r = requests.post("https://api.mail.tm/token", timeout=30,
                          headers={**UA, "Content-Type": "application/json"},
                          json={"address": self.address, "password": self.password})
        self.token = r.json().get("token", "")

    def _mk_1secmail(self):
        r = requests.get("https://www.1secmail.com/api/v1/",
                         params={"action": "getDomainList"}, timeout=20, headers=UA)
        doms = r.json() or ["1secmail.com"]
        self._login = _rand(9)
        self._domain = random.choice(doms)
        self.address = f"{self._login}@{self._domain}"
        self.password = _rand(16)

    def _messages(self) -> list[dict]:
        if self.provider == "mail.tm":
            r = requests.get("https://api.mail.tm/messages?page=1", timeout=20,
                             headers={**UA, "Authorization": f"Bearer {self.token}"})
            return r.json().get("hydra:member") or []
        r = requests.get("https://www.1secmail.com/api/v1/", params={
            "action": "getMessages", "login": self._login, "domain": self._domain,
        }, timeout=20, headers=UA)
        return r.json() if r.status_code == 200 else []

    def _read(self, mid: str) -> dict:
        if self.provider == "mail.tm":
            r = requests.get(f"https://api.mail.tm/messages/{mid}", timeout=20,
                             headers={**UA, "Authorization": f"Bearer {self.token}"})
            return r.json()
        r = requests.get("https://www.1secmail.com/api/v1/", params={
            "action": "readMessage", "login": self._login,
            "domain": self._domain, "id": mid,
        }, timeout=20, headers=UA)
        return r.json() if r.status_code == 200 else {}

    def wait_code(self, timeout: int = 150) -> str | None:
        deadline = time.time() + timeout
        seen: set[str] = set()
        result = None
        while time.time() < deadline:
            time.sleep(4)
            try:
                msgs = self._messages()
            except Exception:
                continue
            for m in msgs:
                mid = str(m.get("id") or "")
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                try:
                    full = self._read(mid)
                except Exception:
                    continue
                text = " ".join(str(x) for x in
                                [full.get("subject"), full.get("intro"),
                                 full.get("text"), full.get("body"),
                                 full.get("html")] if x)
                m2 = re.search(r"\b(\d{4,8})\b", text)
                if m2:
                    result = m2.group(1)
                    break
            if result:
                break
        if not result:
            try:
                from . import knowledge
                knowledge.on_mail_event(self.provider, "慢",
                                        f"{timeout}s 未收到验证码")
            except Exception:
                pass
        return result

    def wait_link(self, timeout: int = 150, pattern: str = "") -> str | None:
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline:
            time.sleep(4)
            try:
                msgs = self._messages()
            except Exception:
                continue
            for m in msgs:
                mid = str(m.get("id") or "")
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                try:
                    full = self._read(mid)
                except Exception:
                    continue
                text = " ".join(str(x) for x in
                                [full.get("text"), full.get("html"),
                                 full.get("body")] if x)
                for link in re.findall(r"https?://[^\s\"'<>]+", text):
                    if pattern and pattern not in link:
                        continue
                    if any(w in link.lower() for w in
                           ("verify", "confirm", "activate", "token")):
                        return link
        return None


# ============================================================
# 站点探测 + 学习
# ============================================================
class SiteProbe:
    """探测一个站的注册流程，产出 profile。支持代理池。"""

    def __init__(self, base: str, log: ProbeLog | None = None,
                 pool=None):
        self.base = base.rstrip("/")
        if not self.base.startswith("http"):
            self.base = "https://" + self.base
        self.log = log or (lambda m: None)
        self.S = requests.Session()
        self.S.headers.update(UA)
        self.pool = pool  # 可选 ProxyPool

    def _get(self, url: str, timeout: int = 15) -> requests.Response:
        if self.pool and self.pool.enabled:
            return self.pool.request("GET", url, timeout=timeout,
                                     headers=UA)
        return requests.get(url, timeout=timeout, verify=False, headers=UA)

    def _post(self, url: str, json_body: dict, timeout: int = 15,
              origin: str = "") -> requests.Response:
        H = {**UA, "Content-Type": "application/json"}
        if origin:
            H["Origin"] = origin
            H["Referer"] = origin + "/"
        if self.pool and self.pool.enabled:
            return self.pool.request("POST", url, json=json_body,
                                     timeout=timeout, headers=H)
        return requests.post(url, json=json_body, timeout=timeout,
                             verify=False, headers=H)

    def profile(self) -> dict:
        """返回注册 profile:
        {mode, endpoints:{...}, fields:[...], needs_captcha:bool}
        """
        # 1. JS 里的 API 端点
        endpoints = self._js_endpoints()
        # 2. 逐个探测
        return self._detect(endpoints)

    def _js_endpoints(self) -> set[str]:
        found: set[str] = set()
        try:
            r = self.S.get(self.base, timeout=15, verify=False)
            html = r.text or ""
            for sc in re.findall(r'src="(/[^"]+\.js)"', html)[:3]:
                try:
                    js = self.S.get(self.base + sc, timeout=30, verify=False).text
                except Exception:
                    continue
                for m in re.findall(r'"(/api/[a-z0-9_\-/]+)"', js):
                    found.add(m)
        except Exception:
            pass
        return found

    def _detect(self, js_endpoints: set[str]) -> dict:
        B = self.base

        # --- 模式1: 邮箱验证码注册（ciyuanx / VoceChat 等 Rust 系）---
        code_paths = [p for p in js_endpoints
                      if "register" in p and ("code" in p or "email" in p)]
        code_paths += ["/api/auth/register/code", "/api/user/register/email-code",
                       "/api/email/code", "/api/register/code"]
        for p in dict.fromkeys(code_paths):
            try:
                r = self.S.post(B + p, timeout=15, verify=False,
                                json={"email": "probe@invalid.invalid"},
                                headers={"Content-Type": "application/json",
                                         "Origin": B, "Referer": B + "/"})
                if r.status_code in (200, 204, 400, 422):
                    # 400/422 = 参数错但端点存在; 204/200 = 真发出去了
                    reg = p.replace("/code", "").replace("/email-code", "")
                    if self._exists(reg, "POST"):
                        self.log(f"识别: 邮箱码模式 ({p})")
                        return {"mode": "email_code",
                                "send_code": p, "register": reg,
                                "login": self._guess_login(js_endpoints),
                                "key_paths": ["/api/api-keys", "/api/keys",
                                              "/api/token", "/api/tokens"],
                                "needs_captcha": False}
            except Exception:
                continue

        # --- 模式2: new-api / one-api ---
        for p in ("/api/user/register", "/api/register", "/api/v1/user/register"):
            try:
                r = self.S.post(B + p, timeout=15, verify=False,
                                json={"username": "probe", "password": "probe123"},
                                headers={"Content-Type": "application/json",
                                         "Origin": B, "Referer": B + "/"})
                # 400 参数错/已存在 = 端点活着
                if r.status_code in (200, 400, 401, 422):
                    if "turnstile" not in (r.text or "").lower():
                        self.log(f"识别: new-api 模式 ({p})")
                        return {"mode": "direct",
                                "register": p,
                                "login": "/api/user/login",
                                "key_paths": ["/api/token/", "/api/token"],
                                "needs_captcha": "turnstile" in (r.text or "").lower()}
            except Exception:
                continue

        # --- 模式3: JS 里有 register 但端点不明 → 返回给 Playwright 兜底 ---
        reg_like = [p for p in js_endpoints if "register" in p or "signup" in p]
        if reg_like:
            return {"mode": "js_found", "endpoints": reg_like,
                    "needs_captcha": None}

        return {"mode": "unknown"}

    def _exists(self, path: str, method: str = "GET") -> bool:
        try:
            r = self.S.request(method, self.base + path, timeout=10, verify=False,
                               headers={"Content-Type": "application/json",
                                        "Origin": self.base})
            return r.status_code not in (404, 405, 502)
        except Exception:
            return False

    def _guess_login(self, eps: set[str]) -> str:
        for p in eps:
            if "login" in p:
                return p
        return "/api/auth/login"


# ============================================================
# 学习配方存储
# ============================================================
def load_learned(host: str) -> dict | None:
    p = LEARNED_DIR / f"{host}.yaml"
    if not p.exists():
        return None
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_learned(host: str, profile: dict, result: dict) -> None:
    p = LEARNED_DIR / f"{host}.yaml"
    doc = {
        "host": host,
        "learned_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "profile": profile,
        "last_result": {k: v for k, v in result.items()
                        if k in ("ok", "mode", "step")},
    }
    p.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False),
                 encoding="utf-8")


# ============================================================
# 注册执行器
# ============================================================
class AutoRegistrar:
    def __init__(self, cfg: dict | None = None, db=None):
        self.cfg = cfg or {}
        self.db = db
        from .proxypool import get_pool
        self.pool = get_pool(self.cfg if self.cfg.get("proxies") else None)

    def register(self, url: str, on_log: ProbeLog | None = None,
                 use_proxy: bool | None = None) -> dict:
        log = on_log or (lambda m: None)
        base = url.rstrip("/")
        if not base.startswith("http"):
            base = "https://" + base
        host = _host_of(base)
        self.base = base
        self.host = host

        # 代理池
        if use_proxy is None:
            use_proxy = bool((self.cfg.get("register") or {}).get("use_proxy",
                                                                  True))
        pool = self.pool if (use_proxy and self.pool and self.pool.enabled) else None
        if pool:
            pool.load()
            log(f"代理池: {pool.status().get('alive', 0)} 个可用")

        # 1. 已学配方？
        profile = load_learned(host)
        if profile:
            log(f"用已学配方（{profile.get('learned_at', '')[:10]}）")
            profile = profile.get("profile") or profile
        else:
            probe = SiteProbe(base, log, pool=pool)
            profile = probe.profile()
            if profile.get("mode") == "unknown":
                return {"ok": False, "url": base, "error":
                        "无法识别注册流程（无邮箱码/直接注册端点），需要 Playwright 兜底"}

        mode = profile.get("mode")
        # 需要打码/被风控 → 先换代理重试一轮
        if profile.get("needs_captcha") and pool:
            log("检测到验证码/风控 → 换代理重探")
            probe = SiteProbe(base, log, pool=pool)
            profile2 = probe.profile()
            if not profile2.get("needs_captcha"):
                profile = profile2
                log("换代理后验证码消失了")

        # 2. 开邮箱
        try:
            box = MailChannel(log).create()
        except Exception as e:
            return {"ok": False, "url": base, "error": f"邮箱渠道失败: {e}"}
        log(f"邮箱: {box.address} ({box.provider})")
        password = _rand_pwd()
        username = "wh" + _rand(8)

        # 3. 执行
        if mode == "email_code":
            out = self._do_email_code(profile, box, username, password, log, pool)
        elif mode == "direct":
            out = self._do_direct(profile, box, username, password, log, pool)
        else:
            out = {"ok": False, "error": f"模式 {mode} 待实现（需 Playwright）"}

        # 4. 学习保存（成功的才存）
        if out.get("ok"):
            save_learned(host, profile, out)
            # 5. 实测
            if out.get("api_key"):
                out["test"] = self._verify_key(out, log)
            # 经验沉淀
            try:
                from . import knowledge
                knowledge.on_register_success(base, mode, profile, out)
            except Exception:
                pass
        else:
            # 失败也要沉淀踩坑
            try:
                from . import knowledge
                knowledge.on_register_failure(base, out.get("mode") or mode,
                                              out.get("step") or "profile",
                                              out.get("error") or "未知")
            except Exception:
                pass

        out["url"] = base
        out["mode"] = mode
        return out

    # ---------- 邮箱码模式 ----------
    def _do_email_code(self, pf: dict, box: MailChannel, name: str,
                       password: str, log: ProbeLog, pool=None) -> dict:
        S = requests.Session()
        S.headers.update({**UA, "Content-Type": "application/json",
                          "Origin": self.base, "Referer": self.base + "/"})
        B = self.base
        sticky = f"reg:{self.host}"

        def _post(url: str, json_body: dict, timeout: int = 30) -> requests.Response:
            if pool and pool.enabled:
                return pool.request("POST", url, json=json_body, sticky_key=sticky,
                                    timeout=timeout, headers=S.headers)
            return S.post(url, json=json_body, timeout=timeout, verify=False)

        # 发码（失败换代理重试一次）
        r = _post(B + pf["send_code"], {"email": box.address})
        if r.status_code == 403 or "captcha" in (r.text or "").lower() \
                or "turnstile" in (r.text or "").lower():
            if pool and pool.enabled:
                log("发码被风控 → 换代理重试")
                r = _post(B + pf["send_code"], {"email": box.address})
        if r.status_code not in (200, 201, 204):
            return {"ok": False, "step": "send_code", "email": box.address,
                    "error": f"{r.status_code}: {(r.text or '')[:200]}"}
        log("验证码已发")

        code = box.wait_code(timeout=150)
        if not code:
            return {"ok": False, "step": "wait_code", "email": box.address,
                    "error": "150s 没收到码"}
        log(f"验证码 {code}")

        # 注册（字段自适应: 先标准四字段，失败按报错补）
        fields = {"name": name, "email": box.address,
                  "password": password, "code": code}
        r = _post(B + pf["register"], fields)
        if r.status_code == 422:
            err = (r.text or "")
            m = re.search(r"missing field `(\w+)`", err)
            if m:
                f = m.group(1)
                guess = {"username": name, "nickname": name, "confirm": password,
                         "password_confirm": password, "invite": "",
                         "invitation": "", "referral": ""}.get(f, "")
                fields[f] = guess
                r = _post(B + pf["register"], fields)
        if r.status_code not in (200, 201):
            # 去掉 name 试 username 变体
            if "username" in (r.text or "").lower() and "username" not in fields:
                fields["username"] = name
                r = _post(B + pf["register"], fields)
        if r.status_code not in (200, 201):
            return {"ok": False, "step": "register", "email": box.address,
                    "error": f"{r.status_code}: {(r.text or '')[:250]}"}
        log("注册成功")

        # 登录
        r = _post(B + pf.get("login", "/api/auth/login"),
                  {"email": box.address, "password": password})
        if r.status_code != 200:
            return {"ok": False, "step": "login", "email": box.address,
                    "password": password,
                    "error": f"{r.status_code}: {(r.text or '')[:200]}"}
        csrf = S.cookies.get("csrf", "")
        H = {**S.headers, "X-CSRF-Token": csrf} if csrf else S.headers

        # 找 key
        key = ""
        for kp in pf.get("key_paths", ["/api/api-keys"]):
            # 先列表
            try:
                r = S.get(B + kp, timeout=15, verify=False)
                m = re.search(r'"(?:full_key|key|secret)"\s*:\s*"(sk-[^"]+|fk-[^"]+|[A-Za-z0-9_\-]{32,})"',
                              r.text or "")
                if m:
                    key = m.group(1)
                    break
            except Exception:
                pass
            # 再创建
            try:
                r = S.post(B + kp, timeout=30, verify=False, headers=H,
                           json={"name": "wild-" + _rand(4)})
                d = r.json() if r.text else {}
                key = (d.get("full_key") or d.get("key")
                       or ((d.get("data") or {}).get("key") or ""))
                if key and not key.startswith(("sk-", "fk-")) and len(key) < 20:
                    key = "sk-" + key
                if key:
                    break
            except Exception:
                continue

        return {"ok": bool(key or S.cookies), "email": box.address,
                "password": password, "name": name,
                "api_key": key,
                "cookies": {k: v for k, v in S.cookies.items()},
                "note": "" if key else "注册成功但没拿到 key（session 可用）"}

    # ---------- 直接注册模式（new-api 系）----------
    def _do_direct(self, pf: dict, box: MailChannel, username: str,
                   password: str, log: ProbeLog, pool=None) -> dict:
        S = requests.Session()
        S.headers.update({**UA, "Content-Type": "application/json",
                          "Origin": self.base, "Referer": self.base + "/"})
        B = self.base
        sticky = f"reg:{self.host}"

        def _post(url, body, timeout=30):
            if pool and pool.enabled:
                return pool.request("POST", url, json=body, sticky_key=sticky,
                                    timeout=timeout, headers=S.headers)
            return S.post(url, json=body, timeout=timeout, verify=False)

        payload = {"username": username, "password": password}
        r = _post(B + pf["register"], payload)
        if r.status_code not in (200, 201):
            err = (r.text or "")
            if "email" in err.lower() or "邮箱" in err:
                payload["email"] = box.address
                r = _post(B + pf["register"], payload)
            if r.status_code not in (200, 201):
                return {"ok": False, "step": "register",
                        "error": f"{r.status_code}: {(r.text or '')[:200]}"}
        log("注册成功")

        r = _post(B + "/api/user/login", payload)
        if r.status_code != 200:
            return {"ok": False, "step": "login",
                    "error": f"{r.status_code}: {(r.text or '')[:200]}"}

        key = ""
        try:
            r = S.post(B + "/api/token/", timeout=30, verify=False, json={
                "name": "wild-" + _rand(4), "remain_quota": 500000,
                "expired_time": -1, "unlimited_quota": True})
            if r.status_code in (200, 201):
                key = ((r.json().get("data") or {}).get("key") or "")
                if key and not key.startswith("sk-"):
                    key = "sk-" + key
        except Exception:
            pass
        return {"ok": bool(key), "email": box.address, "username": username,
                "password": password, "api_key": key}

    # ---------- 实测: 模型 + 对话 + 上下文 + 站点文案 ----------
    def _verify_key(self, out: dict, log: ProbeLog) -> dict:
        key = out.get("api_key")
        base = self.base
        H = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        test = {"models": 0, "chat_ok": False, "ctx_tokens": None}

        # 0. 站点文案（判断额度类型: 每日重置/一次性）
        try:
            r = requests.get(base, timeout=15, verify=False, headers=UA)
            test["site_text"] = (r.text or "")[:8000]
        except Exception:
            test["site_text"] = ""
        # 用户中心页往往写着额度规则
        try:
            r = requests.get(base + "/dashboard", timeout=15, verify=False,
                             headers={**UA, "Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                test["site_text"] += (r.text or "")[:8000]
        except Exception:
            pass

        # 1. 模型
        try:
            r = requests.get(base + "/v1/models", headers=H, timeout=20, verify=False)
            if r.status_code == 200:
                models = [m.get("id") for m in (r.json().get("data") or [])
                          if m.get("id")]
                test["models"] = len(models)
                test["model_list"] = models[:60]
                log(f"实测: {len(models)} 个模型")
        except Exception:
            return test
        if not test.get("model_list"):
            return test

        # 2. 对话
        model = test["model_list"][0]
        try:
            t0 = time.time()
            r = requests.post(base + "/v1/chat/completions", headers=H,
                              timeout=90, verify=False,
                              json={"model": model, "messages": [
                                  {"role": "user", "content": "Reply with exactly: OK"}],
                                  "max_tokens": 32})
            if r.status_code == 200:
                content = ""
                try:
                    content = r.json()["choices"][0]["message"]["content"] or ""
                except Exception:
                    pass
                test["chat_ok"] = bool(str(content).strip())
                test["chat_ms"] = int((time.time() - t0) * 1000)
                test["chat_model"] = model
                log(f"实测对话: {content!r}")
        except Exception:
            pass

        # 3. 上下文二分（只在对话成功时）
        if test["chat_ok"]:
            try:
                test["ctx_tokens"] = self._probe_ctx(base, H, model, log)
            except Exception:
                pass

        return test

    def _probe_ctx(self, base, H, model, log, max_chars: int = 300_000) -> int | None:
        unit = "The quick brown fox jumps over the lazy dog. "

        def try_chars(n: int):
            filler = (unit * (n // len(unit) + 1))[:n]
            try:
                r = requests.post(base + "/v1/chat/completions", headers=H,
                                  timeout=120, verify=False,
                                  json={"model": model, "messages": [
                                      {"role": "user",
                                       "content": filler + "\nReply OK"}],
                                      "max_tokens": 8})
                if r.status_code != 200:
                    return False, None
                d = r.json()
                return True, (d.get("usage") or {}).get("prompt_tokens")
            except Exception:
                return False, None

        ok, tok = try_chars(2000)
        if not ok:
            return None
        lo, hi, best = 2000, max_chars, tok
        while hi - lo > max(8000, lo // 3):
            mid = (lo + hi) // 2
            ok, t = try_chars(mid)
            if ok:
                lo, best = mid, t
            else:
                hi = mid
        log(f"上下文上限: ~{best} tokens")
        return best


if __name__ == "__main__":
    import sys
    ar = AutoRegistrar()
    logs = []
    out = ar.register(sys.argv[1] if len(sys.argv) > 1
                      else "https://api.chenyii.com", on_log=logs.append)
    for l in logs:
        print(" ", l)
    print(json.dumps({k: v for k, v in out.items() if k != "cookies"},
                     ensure_ascii=False, indent=2, default=str))
