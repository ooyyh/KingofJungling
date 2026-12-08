# -*- coding: utf-8 -*-
"""注册机：给 register_flow 类端点自动建号拿 key。

流程（可配置）:
    1. 开邮箱（mail.tm / 1secmail / temp.tf）
    2. 打开注册页（Playwright，无则退回纯 HTTP）
    3. 填表 / 点提交
    4. 等验证邮件 → 提取验证码或链接
    5. 提交验证
    6. 抓 API key / 抓 cookie / 抓 session token
    7. 回写 endpoints 表

每个站点一个「配方」(recipe)，YAML 描述，不用改代码。

配方示例（recipes/example.yaml）:
    site: "https://example.com"
    match_hosts: ["example.com"]
    steps:
      - goto: "/signup"
      - fill: {selector: "input[name=email]", value: "{{email}}"}
      - fill: {selector: "input[name=password]", value: "{{password}}"}
      - click: "button[type=submit]"
      - wait_email: {timeout: 150}
      - fill: {selector: "input[name=code]", value: "{{code}}"}
      - click: "button[type=submit]"
      - wait: 2
      - capture:
          key: {selector: ".api-key", attr: "text"}
          cookie: {type: "cookie", name: "session"}
    verify:
      url: "https://example.com/v1/models"
      auth: {type: "bearer", value: "{{key}}"}
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

import requests

from . import mailpool
from .captcha import CaptchaSolver

ROOT = Path(__file__).resolve().parent.parent
RECIPE_DIR = ROOT / "recipes"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")


def _tpl(value: Any, ctx: dict) -> Any:
    """把 {{email}} 这类占位符替换掉。"""
    if not isinstance(value, str):
        return value
    out = value
    for k, v in ctx.items():
        out = out.replace("{{" + k + "}}", str(v or ""))
    return out


def load_recipes(dir_path: Path | None = None) -> list[dict]:
    d = dir_path or RECIPE_DIR
    out: list[dict] = []
    if not d.exists():
        return out
    try:
        import yaml
    except Exception:
        return out
    for f in sorted(d.glob("*.y*ml")):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        if not doc.get("site"):
            continue
        doc["_file"] = f.name
        out.append(doc)
    return out


def find_recipe(url: str, recipes: list[dict]) -> dict | None:
    low = (url or "").lower()
    for r in recipes:
        for h in (r.get("match_hosts") or []):
            if h.lower() in low:
                return r
    return None


class RegisterResult(dict):
    @property
    def ok(self) -> bool:
        return bool(self.get("ok"))


class Registrar:
    """执行一个注册配方。"""

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.mail = mailpool.MailPool(self.cfg.get("mail") or {})
        self.captcha = CaptchaSolver(self.cfg.get("captcha") or {})
        self.headless = bool(self.cfg.get("headless", True))
        self.timeout = int(self.cfg.get("timeout", 60))

    # ---------- 浏览器 ----------
    def _browser(self):
        try:
            from playwright.sync_api import sync_playwright
        except Exception:
            return None, None
        p = sync_playwright().start()
        try:
            browser = p.chromium.launch(
                headless=self.headless,
                args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            )
        except Exception:
            p.stop()
            return None, None
        ctx = browser.new_context(
            user_agent=UA, viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        return p, ctx

    # ---------- 主流程 ----------
    def run(self, recipe: dict, on_log: Callable | None = None) -> RegisterResult:
        log = on_log or (lambda m: None)
        site = recipe.get("site") or ""
        out = RegisterResult(ok=False, site=site, step="init")

        # 1. 邮箱
        try:
            box = self.mail.create()
        except Exception as e:
            out.update(step="email", error=f"开邮箱失败: {e}")
            return out
        log(f"邮箱 {box.address} ({box.provider})")
        out["email"] = box.address

        pwd = recipe.get("password") or ("Wh" + str(int(time.time()))[-8:] + "!aA")
        ctx = {
            "email": box.address,
            "password": pwd,
            "site": site,
            "name": "Wh" + str(int(time.time()))[-6:],
        }
        out["password"] = pwd

        pw, bctx = self._browser()
        if not bctx:
            out.update(step="browser", error="Playwright 不可用，无法执行浏览器配方")
            return out

        page = bctx.new_page()
        try:
            for i, step in enumerate(recipe.get("steps") or []):
                out["step"] = f"step{i}"
                try:
                    self._do_step(page, step, ctx, box, out, log)
                except Exception as e:
                    out.update(error=f"step{i} 失败: {type(e).__name__}: {e}")
                    return out

            # 抓取
            out["ok"] = bool(out.get("key") or out.get("cookies") or out.get("token"))
            out["step"] = "done"
        finally:
            try:
                page.close()
            except Exception:
                pass
            try:
                bctx.close()
            except Exception:
                pass
            try:
                pw.stop()
            except Exception:
                pass

        # 清理邮箱
        if recipe.get("delete_mailbox", True):
            try:
                self.mail._inst[box.provider].delete(box)  # type: ignore[attr-defined]
            except Exception:
                pass

        return out

    def _do_step(self, page, step: dict, ctx: dict, box, out: dict,
                 log: Callable) -> None:
        if "goto" in step:
            url = _tpl(step["goto"], ctx)
            if not url.startswith("http"):
                url = ctx["site"].rstrip("/") + "/" + url.lstrip("/")
            page.goto(url, timeout=self.timeout * 1000,
                      wait_until=step.get("wait_until", "domcontentloaded"))
            log(f"打开 {url}")
            return

        if "fill" in step:
            f = step["fill"]
            page.fill(_tpl(f["selector"], ctx), _tpl(f.get("value", ""), ctx),
                      timeout=self.timeout * 1000)
            return

        if "click" in step:
            page.click(_tpl(step["click"], ctx), timeout=self.timeout * 1000)
            return

        if "press" in step:
            page.keyboard.press(step["press"])
            return

        if "wait" in step:
            page.wait_for_timeout(float(step["wait"]) * 1000)
            return

        if "wait_selector" in step:
            page.wait_for_selector(_tpl(step["wait_selector"], ctx),
                                   timeout=int(step.get("timeout", self.timeout)) * 1000)
            return

        if "wait_email" in step:
            t = int(step["wait_email"].get("timeout", 150))
            if step["wait_email"].get("link"):
                link = self.mail.wait_link(box, timeout=t,
                                           must_contain=step["wait_email"].get("link_contains", ""),
                                           on_log=log)
                if not link:
                    raise RuntimeError("等验证链接超时")
                page.goto(link, timeout=self.timeout * 1000)
                ctx["link"] = link
                log("已点验证链接")
            else:
                code = self.mail.wait_code(box, timeout=t, on_log=log)
                if not code:
                    raise RuntimeError("等验证码超时")
                ctx["code"] = code
                log(f"验证码 {code}")
            return

        if "captcha" in step:
            c = step["captcha"]
            if c.get("type") == "turnstile":
                r = self.captcha.solve_turnstile(c["site_key"], page.url)
                if not r.get("ok"):
                    raise RuntimeError(f"turnstile 失败: {r.get('error')}")
                # 注入 token
                page.evaluate(
                    """([name, tok]) => {
                        let el = document.querySelector(`input[name="${name}"]`);
                        if (!el) { el = document.createElement('input'); el.type='hidden'; el.name=name; document.body.appendChild(el); }
                        el.value = tok;
                    }""",
                    [c.get("field", "cf-turnstile-response"), r["token"]],
                )
                log("turnstile 已注入")
            elif c.get("type") == "image":
                el = page.query_selector(c["selector"])
                if not el:
                    raise RuntimeError("找不到验证码图片")
                img = el.screenshot()
                r = self.captcha.solve_image(img)
                if not r.get("ok"):
                    raise RuntimeError(f"图片打码失败: {r.get('error')}")
                ctx["captcha_text"] = r["text"]
                if c.get("input"):
                    page.fill(_tpl(c["input"], ctx), r["text"])
                log(f"打码 {r['text']}")
            return

        if "capture" in step:
            cap = step["capture"]
            for name, spec in cap.items():
                if spec.get("type") == "cookie":
                    cookies = page.context.cookies()
                    for ck in cookies:
                        if ck.get("name") == spec["name"]:
                            out.setdefault("cookies", {})[spec["name"]] = ck["value"]
                elif spec.get("type") == "url":
                    m = re.search(spec.get("regex", "(.*)"), page.url)
                    if m:
                        out[name] = m.group(1)
                elif spec.get("type") == "js":
                    out[name] = page.evaluate(spec["expr"])
                else:
                    el = page.query_selector(spec["selector"])
                    if not el:
                        continue
                    val = el.inner_text() if spec.get("attr", "text") == "text" \
                        else el.get_attribute(spec["attr"])
                    if val:
                        out[name] = val.strip()
            log(f"抓取: {list(cap.keys())}")
            return

        if "http" in step:
            h = step["http"]
            url = _tpl(h["url"], ctx)
            method = h.get("method", "POST").upper()
            body = {k: _tpl(v, ctx) for k, v in (h.get("json") or {}).items()}
            headers = {k: _tpl(v, ctx) for k, v in (h.get("headers") or {}).items()}
            headers.setdefault("User-Agent", UA)
            r = requests.request(method, url, json=body or None,
                                 headers=headers, timeout=self.timeout, verify=False)
            log(f"HTTP {method} {url} -> {r.status_code}")
            if h.get("capture_path"):
                try:
                    d = r.json()
                    cur = d
                    for part in h["capture_path"].split("."):
                        cur = cur.get(part) if isinstance(cur, dict) else None
                    if cur:
                        out[h.get("capture_as", "key")] = cur
                except Exception:
                    pass
            return

        if "sleep" in step:
            time.sleep(float(step["sleep"]))
            return

        raise RuntimeError(f"未知步骤: {list(step.keys())}")

    # ---------- 验证拿到的凭据 ----------
    def verify(self, recipe: dict, out: RegisterResult) -> dict:
        v = recipe.get("verify")
        if not v:
            return {"ok": False, "error": "配方无 verify 段"}
        url = _tpl(v.get("url", ""), {**out})
        auth = v.get("auth") or {}
        headers = {"User-Agent": UA}
        atype = auth.get("type")
        if atype == "bearer":
            headers["Authorization"] = "Bearer " + _tpl(auth.get("value", ""), {**out})
        elif atype == "header":
            headers[auth.get("name", "x-api-key")] = _tpl(auth.get("value", ""), {**out})
        elif atype == "cookie":
            ck = out.get("cookies") or {}
            headers["Cookie"] = "; ".join(f"{k}={val}" for k, val in ck.items())
        try:
            r = requests.get(url, headers=headers, timeout=30, verify=False)
            ok = r.status_code == 200
            return {"ok": ok, "status": r.status_code, "body": (r.text or "")[:500]}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
