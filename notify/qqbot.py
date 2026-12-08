# -*- coding: utf-8 -*-
"""QQ 官方机器人通知通道（可编辑配置 + token 自动刷新 + 多目标）。

用法:
    from notify.qqbot import QQNotifier

    n = QQNotifier.from_config("config.yaml")
    n.send_text("hello")
    n.send_markdown("# 日报\n今天扫到 12 个新端点")

配置结构见 CONFIG_TEMPLATE。
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import requests

TOKEN_URL = "https://api.bot.qq.com/app/getAppAccessToken"
API_BASE = "https://api.bot.qq.com"

# 目标类型 -> 发送路径模板
TARGET_PATHS = {
    "c2c": "/v2/users/{id}/messages",            # 单聊
    "group": "/v2/groups/{id}/messages",         # 群聊
    "channel": "/channels/{id}/messages",        # 频道子频道
    "dms": "/dms/{guild_id}/messages",           # 频道私信
}

MSG_TYPES = {
    "text": 0,
    "markdown": 2,
    "ark": 3,
    "embed": 4,
    "media": 7,
}


CONFIG_TEMPLATE = {
    "qqbot": {
        "enabled": True,
        "app_id": "1906649127",
        "app_secret": "hKlzyiEXTBh03qMb",
        "sandbox": False,
        "msg_type": "markdown",       # text / markdown
        "msg_id": "",                 # 被动回复时填，主动推送留空
        "msg_seq": 1,
        "targets": [
            # 示例：{"kind": "group", "id": "群号", "label": "打野日报群"}
            # 示例：{"kind": "c2c",   "id": "用户openid", "label": "私聊"}
        ],
        "retry": {"times": 3, "backoff": 2},
        "timeout": 20,
    }
}


@dataclass
class QQTarget:
    kind: str
    id: str
    label: str = ""


class QQNotifier:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        targets: list[QQTarget] | None = None,
        msg_type: str = "markdown",
        sandbox: bool = False,
        msg_id: str = "",
        msg_seq: int = 1,
        retry_times: int = 3,
        retry_backoff: float = 2.0,
        timeout: int = 20,
    ):
        self.app_id = app_id
        self.app_secret = app_secret
        self.targets = targets or []
        self.msg_type = msg_type
        self.sandbox = sandbox
        self.msg_id = msg_id
        self.msg_seq = msg_seq
        self.retry_times = retry_times
        self.retry_backoff = retry_backoff
        self.timeout = timeout
        self._token = ""
        self._token_exp = 0.0
        self._lock = threading.Lock()

    # ---------- 配置 ----------
    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "QQNotifier":
        c = (cfg or {}).get("qqbot", cfg or {})
        targets = [
            QQTarget(kind=t.get("kind", "group"), id=str(t.get("id", "")), label=t.get("label", ""))
            for t in (c.get("targets") or [])
            if t.get("id")
        ]
        retry = c.get("retry") or {}
        return cls(
            app_id=str(c.get("app_id", "")),
            app_secret=str(c.get("app_secret", "")),
            targets=targets,
            msg_type=c.get("msg_type", "markdown"),
            sandbox=bool(c.get("sandbox", False)),
            msg_id=c.get("msg_id", ""),
            msg_seq=int(c.get("msg_seq", 1)),
            retry_times=int(retry.get("times", 3)),
            retry_backoff=float(retry.get("backoff", 2)),
            timeout=int(c.get("timeout", 20)),
        )

    @classmethod
    def from_file(cls, path: str) -> "QQNotifier":
        with open(path, encoding="utf-8") as f:
            if path.endswith((".yaml", ".yml")):
                import yaml
                cfg = yaml.safe_load(f)
            else:
                cfg = json.load(f)
        return cls.from_config(cfg)

    # ---------- token ----------
    def token(self, force: bool = False) -> str:
        with self._lock:
            now = time.time()
            if not force and self._token and now < self._token_exp - 60:
                return self._token
            r = requests.post(
                TOKEN_URL,
                json={"appId": self.app_id, "clientSecret": self.app_secret},
                timeout=self.timeout,
            )
            d = r.json()
            if d.get("code"):
                raise RuntimeError(f"getAppAccessToken failed: {d}")
            self._token = d["access_token"]
            self._token_exp = now + int(d.get("expires_in", 7200))
            return self._token

    # ---------- 发送 ----------
    def _payload(self, content: str, msg_type: str | None = None) -> dict:
        mt = msg_type or self.msg_type
        body: dict[str, Any] = {
            "content": content,
            "msg_type": MSG_TYPES.get(mt, 0),
            "msg_seq": self.msg_seq,
        }
        if self.msg_id:
            body["msg_id"] = self.msg_id
        if mt == "markdown":
            body["markdown"] = {"content": content}
        return body

    def _url(self, t: QQTarget) -> str:
        path = TARGET_PATHS.get(t.kind)
        if not path:
            raise ValueError(f"unknown target kind: {t.kind}")
        return API_BASE + path.format(id=t.id, guild_id=t.id)

    def send_to(self, target: QQTarget, content: str, msg_type: str | None = None) -> dict:
        last_err = None
        for attempt in range(1, self.retry_times + 1):
            try:
                r = requests.post(
                    self._url(target),
                    headers={
                        "Authorization": f"QQBot {self.token()}",
                        "Content-Type": "application/json",
                    },
                    json=self._payload(content, msg_type),
                    timeout=self.timeout,
                )
                d = r.json() if r.text else {}
                if r.status_code == 200 and not d.get("code"):
                    return {"ok": True, "target": target.label or target.id,
                            "id": d.get("id"), "ts": d.get("timestamp")}
                last_err = {"ok": False, "status": r.status_code, "body": d,
                            "target": target.label or target.id}
                # token 失效 -> 强刷一次
                if d.get("code") in (11244, 11245, 401):
                    self.token(force=True)
                    continue
            except Exception as e:
                last_err = {"ok": False, "error": f"{type(e).__name__}: {e}",
                            "target": target.label or target.id}
            if attempt < self.retry_times:
                time.sleep(self.retry_backoff * attempt)
        return last_err or {"ok": False, "error": "unknown"}

    def send_text(self, content: str) -> list[dict]:
        return self._broadcast(content, "text")

    def send_markdown(self, content: str) -> list[dict]:
        return self._broadcast(content, "markdown")

    def _broadcast(self, content: str, msg_type: str) -> list[dict]:
        if not self.targets:
            return [{"ok": False, "error": "no targets configured"}]
        return [self.send_to(t, content, msg_type) for t in self.targets]

    # ---------- 诊断 ----------
    def me(self) -> dict:
        r = requests.get(API_BASE + "/users/@me",
                         headers={"Authorization": f"QQBot {self.token()}"},
                         timeout=self.timeout)
        return r.json()

    def diagnose(self) -> dict:
        out: dict[str, Any] = {"token": False, "me": None, "targets": []}
        try:
            self.token()
            out["token"] = True
            out["me"] = self.me()
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
            return out
        for t in self.targets:
            try:
                r = requests.get(
                    self._url(t),
                    headers={"Authorization": f"QQBot {self.token()}"},
                    timeout=self.timeout,
                )
                out["targets"].append({"target": t.label or t.id, "kind": t.kind,
                                       "probe_status": r.status_code})
            except Exception as e:
                out["targets"].append({"target": t.label or t.id, "kind": t.kind,
                                       "probe_error": type(e).__name__})
        return out


if __name__ == "__main__":
    import sys
    cfg_path = sys.argv[1] if len(sys.argv) > 1 else ""
    if cfg_path and os.path.exists(cfg_path):
        n = QQNotifier.from_file(cfg_path)
    else:
        n = QQNotifier.from_config(CONFIG_TEMPLATE)
    print(json.dumps(n.diagnose(), ensure_ascii=False, indent=2))
