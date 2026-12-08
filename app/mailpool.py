# -*- coding: utf-8 -*-
"""邮箱池：mail.tm / temp.tf / 1secmail / 自建 CF 临时邮箱。

统一接口:
    pool = MailPool(cfg)
    box = pool.create(provider="auto")     # 创建一个临时邮箱
    box.address                            # xxx@mail.tm
    code = pool.wait_code(box, timeout=120) # 轮询收件箱，提取 4-8 位验证码
    html = pool.wait_link(box, timeout=120) # 提取验证链接

设计要点:
- provider 可插拔，配置里 enabled 决定用哪些
- 失败自动换下一个 provider
- 全部无状态（不落库，除非调用方要）
- 提取验证码支持 4-8 位数字/字母，优先取上下文含 verify/confirm/code 的
"""
from __future__ import annotations

import random
import re
import string
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")

CODE_RE = re.compile(r"\b(\d{4,8})\b")
LINK_RE = re.compile(r"https?://[^\s\"'<>]+")

VERIFY_WORDS = ("verify", "confirm", "activation", "activate", "验证", "确认", "code", "otp", "passcode")


@dataclass
class MailBox:
    provider: str
    address: str
    password: str = ""
    token: str = ""
    account_id: str = ""
    meta: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "provider": self.provider, "address": self.address,
            "password": self.password, "token": self.token,
            "account_id": self.account_id, "meta": self.meta,
        }


def _rand_str(n: int = 10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


# ============================================================
# mail.tm
# ============================================================
class MailTm:
    name = "mail.tm"
    BASE = "https://api.mail.tm"

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}

    def _domains(self) -> list[str]:
        r = requests.get(self.BASE + "/domains?page=1", timeout=20,
                         headers={"User-Agent": UA})
        r.raise_for_status()
        items = (r.json() or {}).get("hydra:member") or []
        return [d["domain"] for d in items if d.get("isActive", True)]

    def create(self) -> MailBox:
        domains = self._domains()
        if not domains:
            raise RuntimeError("mail.tm 无可用域名")
        domain = domains[0]
        addr = f"{_rand_str(10)}@{domain}"
        pwd = _rand_str(16)
        r = requests.post(self.BASE + "/accounts", timeout=30,
                          headers={"User-Agent": UA, "Content-Type": "application/json"},
                          json={"address": addr, "password": pwd})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"mail.tm 建号失败 {r.status_code}: {r.text[:200]}")
        acc = r.json()
        # 登录拿 token
        r = requests.post(self.BASE + "/token", timeout=30,
                          headers={"User-Agent": UA, "Content-Type": "application/json"},
                          json={"address": addr, "password": pwd})
        if r.status_code != 200:
            raise RuntimeError(f"mail.tm 登录失败 {r.status_code}: {r.text[:200]}")
        tok = r.json().get("token") or ""
        return MailBox(provider=self.name, address=addr, password=pwd,
                       token=tok, account_id=acc.get("id", ""))

    def messages(self, box: MailBox) -> list[dict]:
        r = requests.get(self.BASE + "/messages?page=1", timeout=30,
                         headers={"User-Agent": UA,
                                  "Authorization": f"Bearer {box.token}"})
        if r.status_code != 200:
            return []
        return (r.json() or {}).get("hydra:member") or []

    def read(self, box: MailBox, msg_id: str) -> dict:
        r = requests.get(self.BASE + f"/messages/{msg_id}", timeout=30,
                         headers={"User-Agent": UA,
                                  "Authorization": f"Bearer {box.token}"})
        return r.json() if r.status_code == 200 else {}

    def delete(self, box: MailBox) -> None:
        try:
            requests.delete(self.BASE + f"/accounts/{box.account_id}", timeout=20,
                            headers={"User-Agent": UA,
                                     "Authorization": f"Bearer {box.token}"})
        except Exception:
            pass


# ============================================================
# 1secmail（极简，无需注册）
# ============================================================
class OneSecMail:
    name = "1secmail"
    BASE = "https://www.1secmail.com/api/v1/"

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self._domains: list[str] | None = None

    def _domains(self) -> list[str]:
        if self._domains:
            return self._domains
        r = requests.get(self.BASE, params={"action": "getDomainList"},
                         timeout=20, headers={"User-Agent": UA})
        self._domains = r.json() if r.status_code == 200 else ["1secmail.com"]
        return self._domains

    def create(self) -> MailBox:
        doms = self._domains()
        dom = random.choice(doms)
        login = _rand_str(9)
        return MailBox(provider=self.name, address=f"{login}@{dom}",
                       meta={"login": login, "domain": dom})

    def messages(self, box: MailBox) -> list[dict]:
        r = requests.get(self.BASE, params={
            "action": "getMessages",
            "login": box.meta.get("login"),
            "domain": box.meta.get("domain"),
        }, timeout=30, headers={"User-Agent": UA})
        return r.json() if r.status_code == 200 else []

    def read(self, box: MailBox, msg_id: str) -> dict:
        r = requests.get(self.BASE, params={
            "action": "readMessage",
            "login": box.meta.get("login"),
            "domain": box.meta.get("domain"),
            "id": msg_id,
        }, timeout=30, headers={"User-Agent": UA})
        return r.json() if r.status_code == 200 else {}


# ============================================================
# temp.tf（复用已有 cloudflare_temp_email 部署）
# ============================================================
class TempTf:
    name = "temp.tf"

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.base = (self.cfg.get("base_url") or "").rstrip("/")
        self.admin_pwd = self.cfg.get("admin_password") or ""
        self.domain = self.cfg.get("domain") or ""

    def available(self) -> bool:
        return bool(self.base)

    def create(self) -> MailBox:
        if not self.base:
            raise RuntimeError("temp.tf 未配置 base_url")
        addr = f"{_rand_str(10)}@{self.domain}" if self.domain else _rand_str(10)
        # CF 临时邮箱通常 /api/new_address
        r = requests.post(self.base + "/api/new_address", timeout=30,
                          headers={"User-Agent": UA, "Content-Type": "application/json"},
                          json={"name": addr, "enablePrefix": True})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"temp.tf 建号失败 {r.status_code}: {r.text[:200]}")
        d = r.json()
        return MailBox(provider=self.name,
                       address=d.get("address") or addr,
                       token=d.get("jwt") or d.get("token") or "",
                       meta={"raw": d})

    def messages(self, box: MailBox) -> list[dict]:
        r = requests.get(self.base + "/api/mails", timeout=30,
                         headers={"User-Agent": UA,
                                  "Authorization": f"Bearer {box.token}"})
        if r.status_code != 200:
            return []
        d = r.json()
        return d.get("results") if isinstance(d, dict) else (d or [])

    def read(self, box: MailBox, msg_id: str) -> dict:
        r = requests.get(self.base + f"/api/mails/{msg_id}", timeout=30,
                         headers={"User-Agent": UA,
                                  "Authorization": f"Bearer {box.token}"})
        return r.json() if r.status_code == 200 else {}


# ============================================================
# 统一池
# ============================================================
PROVIDERS = {
    "mail.tm": MailTm,
    "1secmail": OneSecMail,
    "temp.tf": TempTf,
}


class MailPool:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.enabled = self.cfg.get("enabled_providers") or ["mail.tm", "1secmail"]
        self.order = self.cfg.get("order") or self.enabled
        self._inst: dict[str, Any] = {}
        for name in self.enabled:
            cls = PROVIDERS.get(name)
            if not cls:
                continue
            try:
                self._inst[name] = cls(self.cfg.get(name) or {})
            except Exception:
                pass

    def available(self) -> list[str]:
        return [n for n in self.order if n in self._inst]

    def create(self, provider: str = "auto") -> MailBox:
        names = [provider] if provider != "auto" else self.available()
        last = None
        for n in names:
            inst = self._inst.get(n)
            if not inst:
                continue
            try:
                return inst.create()
            except Exception as e:
                last = e
                continue
        raise RuntimeError(f"所有邮箱 provider 都失败: {last}")

    def _all_text(self, box: MailBox) -> list[tuple[str, str]]:
        inst = self._inst.get(box.provider)
        if not inst:
            return []
        out = []
        try:
            msgs = inst.messages(box) or []
        except Exception:
            return []
        for m in msgs:
            mid = str(m.get("id") or m.get("msgid") or "")
            if not mid:
                continue
            try:
                full = inst.read(box, mid) or {}
            except Exception:
                full = m
            text = " ".join(str(v) for v in [
                full.get("subject"), full.get("intro"), full.get("text"),
                full.get("html"), full.get("body"), m.get("subject"),
                m.get("intro"),
            ] if v)
            out.append((mid, text))
        return out

    def wait_code(self, box: MailBox, timeout: int = 150,
                  interval: float = 4.0,
                  on_log: Callable | None = None) -> str | None:
        """轮询收件箱，提取验证码。返回 None 表示超时。"""
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline:
            for mid, text in self._all_text(box):
                if mid in seen:
                    continue
                seen.add(mid)
                if on_log:
                    on_log(f"收到邮件 {mid}")
                code = extract_code(text)
                if code:
                    return code
            time.sleep(interval)
        return None

    def wait_link(self, box: MailBox, timeout: int = 150,
                  interval: float = 4.0,
                  must_contain: str = "",
                  on_log: Callable | None = None) -> str | None:
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline:
            for mid, text in self._all_text(box):
                if mid in seen:
                    continue
                seen.add(mid)
                for link in LINK_RE.findall(text):
                    if must_contain and must_contain not in link:
                        continue
                    if any(w in link.lower() for w in ("verify", "confirm", "activate",
                                                       "token", "auth", "email")):
                        if on_log:
                            on_log(f"提取到验证链接: {link[:100]}")
                        return link
            time.sleep(interval)
        return None

    def wait_any(self, box: MailBox, timeout: int = 150,
                 interval: float = 4.0) -> list[dict]:
        """等第一封邮件，返回原始列表。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            msgs = []
            try:
                inst = self._inst.get(box.provider)
                msgs = inst.messages(box) if inst else []
            except Exception:
                pass
            if msgs:
                return msgs
            time.sleep(interval)
        return []


def extract_code(text: str) -> str | None:
    """从邮件正文提取验证码。优先带验证语义的上下文。"""
    if not text:
        return None
    low = text.lower()
    # 优先：验证语义附近的数字
    for w in VERIFY_WORDS:
        idx = low.find(w)
        while idx >= 0:
            window = text[max(0, idx - 120): idx + 220]
            m = CODE_RE.search(window)
            if m:
                return m.group(1)
            idx = low.find(w, idx + 1)
    # 退化：全文第一个 4-8 位数字
    m = CODE_RE.search(text)
    return m.group(1) if m else None


if __name__ == "__main__":
    import sys
    pool = MailPool({"enabled_providers": ["1secmail", "mail.tm"]})
    print("providers:", pool.available())
    box = pool.create()
    print("created:", box.provider, box.address)
