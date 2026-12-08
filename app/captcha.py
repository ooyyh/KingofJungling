# -*- coding: utf-8 -*-
"""打码工具槽 —— 预留统一接口，接任意验证码服务。

支持的槽位（按配置优先级）:
    none       —— 不处理（默认，仅记录）
    manual     —— 人工：截图存盘 + 等 UI 输入
    yescaptcha —— YesCaptcha (https://yescaptcha.com)
    capsolver  —— CapSolver (https://capsolver.com)
    2captcha   —— 2Captcha
    anticaptcha—— Anti-Captcha
    custom     —— 自定义 HTTP 接口（你填 URL + 字段映射）

统一接口:
    solver = CaptchaSolver(cfg)
    solver.available()                    -> list[str]
    solver.solve_image(image_bytes)       -> {"ok":bool,"text":str}
    solver.solve_turnstile(site_key, url) -> {"ok":bool,"token":str}
    solver.solve_recaptcha(site_key, url, invisible=False)
    solver.solve_hcaptcha(site_key, url)

配置示例（config.yaml）:
    captcha:
      enabled: true
      provider: "manual"          # none/manual/yescaptcha/capsolver/2captcha/anticaptcha/custom
      fallback: ["manual"]
      yescaptcha:
        client_key: ""
      capsolver:
        api_key: ""
      2captcha:
        api_key: ""
      anticaptcha:
        api_key: ""
      custom:
        url: ""
        method: "POST"
        image_field: "image"      # 图片怎么传（base64）
        image_encoding: "base64"
        result_path: "data.text"  # 从响应里取结果的 JSON 路径
        token_field: ""           # 打 token 型验证码时
      manual:
        dir: "data/captcha"       # 截图落盘目录
        timeout: 300
"""
from __future__ import annotations

import base64
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent


class BaseSolver:
    name = "base"

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}

    def available(self) -> bool:
        return False

    def solve_image(self, image: bytes) -> dict:
        return {"ok": False, "error": "not implemented"}

    def solve_turnstile(self, site_key: str, url: str) -> dict:
        return {"ok": False, "error": "not supported"}

    def solve_recaptcha(self, site_key: str, url: str, invisible: bool = False) -> dict:
        return {"ok": False, "error": "not supported"}

    def solve_hcaptcha(self, site_key: str, url: str) -> dict:
        return {"ok": False, "error": "not supported"}


# ---------------- 人工 ----------------
class ManualSolver(BaseSolver):
    name = "manual"

    def available(self) -> bool:
        return True

    def solve_image(self, image: bytes) -> dict:
        d = Path(self.cfg.get("dir") or (ROOT / "data" / "captcha"))
        d.mkdir(parents=True, exist_ok=True)
        fn = d / f"{int(time.time())}_{uuid.uuid4().hex[:8]}.png"
        fn.write_bytes(image)
        return {
            "ok": False, "manual": True,
            "file": str(fn),
            "hint": f"截图已存 {fn}，请在 UI「打码」页输入答案",
            "timeout": int(self.cfg.get("timeout", 300)),
        }


# ---------------- YesCaptcha ----------------
class YesCaptcha(BaseSolver):
    name = "yescaptcha"
    API = "https://api.yescaptcha.com"

    def available(self) -> bool:
        return bool(self.cfg.get("client_key"))

    def _create(self, task: dict) -> dict:
        r = requests.post(self.API + "/createTask", timeout=40, json={
            "clientKey": self.cfg["client_key"],
            "task": task,
        })
        return r.json() if r.status_code == 200 else {"errorCode": r.status_code}

    def _poll(self, task_id: str, timeout: int = 180) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = requests.post(self.API + "/getTaskResult", timeout=40, json={
                "clientKey": self.cfg["client_key"], "taskId": task_id,
            })
            d = r.json() if r.status_code == 200 else {}
            if d.get("status") == "ready":
                return d
            if d.get("errorId"):
                return d
            time.sleep(3)
        return {"errorDescription": "timeout"}

    def solve_image(self, image: bytes) -> dict:
        if not self.available():
            return {"ok": False, "error": "no client_key"}
        b64 = base64.b64encode(image).decode()
        d = self._create({"type": "ImageToTextTask", "body": b64})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        sol = (res.get("solution") or {}).get("text")
        return {"ok": bool(sol), "text": sol or ""}

    def solve_turnstile(self, site_key: str, url: str) -> dict:
        if not self.available():
            return {"ok": False, "error": "no client_key"}
        d = self._create({"type": "TurnstileTaskProxyless",
                          "websiteURL": url, "websiteKey": site_key})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        tok = (res.get("solution") or {}).get("token")
        return {"ok": bool(tok), "token": tok or ""}

    def solve_recaptcha(self, site_key: str, url: str, invisible: bool = False) -> dict:
        if not self.available():
            return {"ok": False, "error": "no client_key"}
        t = "RecaptchaV2TaskProxyless" if not invisible else "RecaptchaV2TaskProxyless"
        d = self._create({"type": t, "websiteURL": url, "websiteKey": site_key})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        tok = (res.get("solution") or {}).get("gRecaptchaResponse")
        return {"ok": bool(tok), "token": tok or ""}

    def solve_hcaptcha(self, site_key: str, url: str) -> dict:
        if not self.available():
            return {"ok": False, "error": "no client_key"}
        d = self._create({"type": "HCaptchaTaskProxyless",
                          "websiteURL": url, "websiteKey": site_key})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        tok = (res.get("solution") or {}).get("gRecaptchaResponse")
        return {"ok": bool(tok), "token": tok or ""}


# ---------------- CapSolver ----------------
class CapSolver(BaseSolver):
    name = "capsolver"
    API = "https://api.capsolver.com"

    def available(self) -> bool:
        return bool(self.cfg.get("api_key"))

    def _create(self, task: dict) -> dict:
        r = requests.post(self.API + "/createTask", timeout=40, json={
            "clientKey": self.cfg["api_key"], "task": task,
        })
        return r.json() if r.status_code == 200 else {"errorId": 1}

    def _poll(self, task_id: str, timeout: int = 180) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = requests.post(self.API + "/getTaskResult", timeout=40, json={
                "clientKey": self.cfg["api_key"], "taskId": task_id,
            })
            d = r.json() if r.status_code == 200 else {}
            if d.get("status") == "ready":
                return d
            if d.get("errorId"):
                return d
            time.sleep(3)
        return {"errorDescription": "timeout"}

    def solve_image(self, image: bytes) -> dict:
        if not self.available():
            return {"ok": False, "error": "no api_key"}
        b64 = base64.b64encode(image).decode()
        d = self._create({"type": "ImageToTextTask", "body": b64})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        sol = (res.get("solution") or {}).get("text")
        return {"ok": bool(sol), "text": sol or ""}

    def solve_turnstile(self, site_key: str, url: str) -> dict:
        if not self.available():
            return {"ok": False, "error": "no api_key"}
        d = self._create({"type": "AntiTurnstileTaskProxyLess",
                          "websiteURL": url, "websiteKey": site_key})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        tok = (res.get("solution") or {}).get("token")
        return {"ok": bool(tok), "token": tok or ""}

    def solve_recaptcha(self, site_key: str, url: str, invisible: bool = False) -> dict:
        if not self.available():
            return {"ok": False, "error": "no api_key"}
        d = self._create({"type": "ReCaptchaV2TaskProxyLess",
                          "websiteURL": url, "websiteKey": site_key})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        tok = (res.get("solution") or {}).get("gRecaptchaResponse")
        return {"ok": bool(tok), "token": tok or ""}

    def solve_hcaptcha(self, site_key: str, url: str) -> dict:
        if not self.available():
            return {"ok": False, "error": "no api_key"}
        d = self._create({"type": "HCaptchaTaskProxyLess",
                          "websiteURL": url, "websiteKey": site_key})
        if d.get("errorId"):
            return {"ok": False, "error": d.get("errorDescription")}
        res = self._poll(d.get("taskId", ""))
        tok = (res.get("solution") or {}).get("gRecaptchaResponse")
        return {"ok": bool(tok), "token": tok or ""}


# ---------------- 2Captcha ----------------
class TwoCaptcha(BaseSolver):
    name = "2captcha"
    API = "https://2captcha.com"

    def available(self) -> bool:
        return bool(self.cfg.get("api_key"))

    def solve_image(self, image: bytes) -> dict:
        if not self.available():
            return {"ok": False, "error": "no api_key"}
        r = requests.post(self.API + "/in.php", timeout=40, data={
            "key": self.cfg["api_key"], "method": "base64",
            "body": base64.b64encode(image).decode(),
        })
        txt = r.text or ""
        if not txt.startswith("OK|"):
            return {"ok": False, "error": txt[:200]}
        cid = txt.split("|", 1)[1]
        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(5)
            rr = requests.get(self.API + "/res.php", timeout=30, params={
                "key": self.cfg["api_key"], "action": "get", "id": cid,
            })
            t = rr.text or ""
            if t.startswith("OK|"):
                return {"ok": True, "text": t.split("|", 1)[1]}
            if "CAPCHA_NOT_READY" not in t:
                return {"ok": False, "error": t[:200]}
        return {"ok": False, "error": "timeout"}

    def solve_turnstile(self, site_key: str, url: str) -> dict:
        if not self.available():
            return {"ok": False, "error": "no api_key"}
        r = requests.post(self.API + "/in.php", timeout=40, data={
            "key": self.cfg["api_key"], "method": "turnstile",
            "sitekey": site_key, "pageurl": url, "json": 1,
        })
        try:
            d = r.json()
        except Exception:
            return {"ok": False, "error": r.text[:200]}
        cid = d.get("request")
        if not cid:
            return {"ok": False, "error": str(d)[:200]}
        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(5)
            rr = requests.get(self.API + "/res.php", timeout=30, params={
                "key": self.cfg["api_key"], "action": "get", "id": cid, "json": 1,
            })
            try:
                dd = rr.json()
            except Exception:
                continue
            if dd.get("status") == 1:
                return {"ok": True, "token": dd.get("request") or ""}
            if dd.get("request") not in ("CAPCHA_NOT_READY",):
                if dd.get("error_text"):
                    return {"ok": False, "error": dd["error_text"]}
        return {"ok": False, "error": "timeout"}


# ---------------- 自定义 HTTP ----------------
class CustomSolver(BaseSolver):
    name = "custom"

    def available(self) -> bool:
        return bool(self.cfg.get("url"))

    def _pick(self, d: Any, path: str):
        cur = d
        for part in (path or "").split("."):
            if not part:
                continue
            if isinstance(cur, dict):
                cur = cur.get(part)
            elif isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                except Exception:
                    return None
            else:
                return None
        return cur

    def solve_image(self, image: bytes) -> dict:
        if not self.available():
            return {"ok": False, "error": "no url"}
        url = self.cfg["url"]
        method = (self.cfg.get("method") or "POST").upper()
        field = self.cfg.get("image_field") or "image"
        enc = self.cfg.get("image_encoding") or "base64"
        val = base64.b64encode(image).decode() if enc == "base64" else image
        headers = self.cfg.get("headers") or {}
        try:
            if method == "POST":
                r = requests.post(url, data={field: val}, headers=headers, timeout=60)
            else:
                r = requests.get(url, params={field: val}, headers=headers, timeout=60)
            try:
                d = r.json()
            except Exception:
                return {"ok": False, "error": r.text[:300]}
            out = self._pick(d, self.cfg.get("result_path") or "data.text")
            return {"ok": bool(out), "text": str(out or "")}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def solve_turnstile(self, site_key: str, url: str) -> dict:
        if not self.available():
            return {"ok": False, "error": "no url"}
        try:
            r = requests.post(self.cfg["url"], timeout=120, json={
                "type": "turnstile", "site_key": site_key, "url": url,
            }, headers=self.cfg.get("headers") or {})
            d = r.json()
            tok = self._pick(d, self.cfg.get("token_field") or "token")
            return {"ok": bool(tok), "token": str(tok or "")}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ============================================================
SOLVERS = {
    "manual": ManualSolver,
    "yescaptcha": YesCaptcha,
    "capsolver": CapSolver,
    "2captcha": TwoCaptcha,
    "anticaptcha": TwoCaptcha,   # 2Captcha 兼容协议
    "custom": CustomSolver,
}


class CaptchaSolver:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.enabled = bool(self.cfg.get("enabled", True))
        chain = []
        primary = self.cfg.get("provider") or "manual"
        chain.append(primary)
        for x in (self.cfg.get("fallback") or []):
            if x not in chain:
                chain.append(x)
        self.chain: list[BaseSolver] = []
        for name in chain:
            cls = SOLVERS.get(name)
            if not cls:
                continue
            inst = cls(self.cfg.get(name) or {})
            if inst.available():
                self.chain.append(inst)

    def available(self) -> list[str]:
        return [s.name for s in self.chain]

    def _try(self, method: str, *args, **kw) -> dict:
        if not self.enabled:
            return {"ok": False, "error": "captcha disabled"}
        if not self.chain:
            return {"ok": False, "error": "no solver configured"}
        last = None
        for s in self.chain:
            fn = getattr(s, method, None)
            if not fn:
                continue
            try:
                r = fn(*args, **kw)
            except Exception as e:
                last = {"ok": False, "error": f"{s.name}: {type(e).__name__}: {e}"}
                continue
            if r.get("ok"):
                r["solver"] = s.name
                return r
            last = r
            last["solver"] = s.name
        return last or {"ok": False, "error": "all solvers failed"}

    def solve_image(self, image: bytes) -> dict:
        return self._try("solve_image", image)

    def solve_turnstile(self, site_key: str, url: str) -> dict:
        return self._try("solve_turnstile", site_key, url)

    def solve_recaptcha(self, site_key: str, url: str, invisible: bool = False) -> dict:
        return self._try("solve_recaptcha", site_key, url, invisible)

    def solve_hcaptcha(self, site_key: str, url: str) -> dict:
        return self._try("solve_hcaptcha", site_key, url)
