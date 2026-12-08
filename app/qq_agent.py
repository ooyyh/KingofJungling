# -*- coding: utf-8 -*-
"""QQ ↔ Agent 桥接。

功能:
    QQ 私聊机器人 → 这条消息直接喂给平台 Agent（28 个工具）→ 结果回复到 QQ。

    用户在 QQ 里说"跑一轮扫描"，Agent 就真的跑；
    说"把 FOFA 查询改成 xxx"，Agent 就真的改配置；
    说"现在什么状态"，Agent 调 get_stats 汇报。

链路:
    QQ(WS) → C2C_MESSAGE_CREATE → 白名单校验 → agent.run_turn → 回复 QQ

回复策略:
    1. 收到先回一条"收到，处理中"（被动回复 seq=1）
    2. Agent 跑完用 msg_id 被动回复（seq=2，5 分钟窗口内）
    3. 超时/失败 → 主动推送（已验证可用）
    4. 长回复自动分段（每段 ~1500 字符）

会话:
    每个 openid 一个持久 session（qq-<openid>.json），QQ 里上下文连续。
    发 /reset 开新会话，/status 快速查状态（不经 LLM）。

启动:
    python -m app.qq_agent           # 或 systemd wildhunt-qq.service
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import requests
import websocket  # pip install websocket-client

ROOT = Path(__file__).resolve().parent.parent
TOKEN_URL = "https://api.bot.qq.com/app/getAppAccessToken"
API_BASE = "https://api.bot.qq.com"
WS_URL = "wss://api.sgroup.qq.com/websocket"

SEGMENT_LEN = 1500     # QQ 单条回复分段长度
BUSY_HINT = "收到，处理中…（工具多的任务要几分钟）"


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def load_cfg() -> dict:
    import yaml
    p = ROOT / "config.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


# ============================================================
# Agent 会话管理（每个 openid 一个）
# ============================================================
class AgentRunner:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        from . import agent as ag
        from . import agent_tools
        agent_tools.register({
            "db": _get_db(),
            "get_cfg": lambda: self.cfg,
            "cfgmod": _cfgmod(),
            "root": ROOT,
            "pipeline": _get_pipeline(cfg),
            "reload_cfg": self.reload,
        })
        self.agent = ag

    def reload(self) -> None:
        self.cfg = load_cfg()

    def session_for(self, openid: str) -> dict:
        sid = "qq-" + openid[:16]
        s = self.agent.load_session(sid)
        if not s:
            s = self.agent.new_session("QQ-" + sid)
            # 改名成固定 id 方便复用
            s["id"] = sid
            self.agent.save_session(s)
        return s

    def reset(self, openid: str) -> dict:
        sid = "qq-" + openid[:16]
        self.agent.delete_session(sid)
        s = self.agent.new_session("QQ-" + sid)
        s["id"] = sid
        self.agent.save_session(s)
        return s

    def run(self, openid: str, text: str) -> dict:
        sess = self.session_for(openid)
        return self.agent.run_turn(self.cfg, sess, text, max_steps=10)


_lazy: dict[str, Any] = {}


def _get_db():
    if "db" not in _lazy:
        from .db import DB
        cfg = load_cfg()
        _lazy["db"] = DB(ROOT / (cfg.get("catalog", {}).get("db_path") or "data/wildhunt.db"))
    return _lazy["db"]


def _cfgmod():
    from . import config as c
    return c


def _get_pipeline(cfg):
    if "pipeline" not in _lazy:
        from .pipeline import Pipeline
        _lazy["pipeline"] = Pipeline(cfg, _get_db())
    _lazy["pipeline"].cfg = cfg
    return _lazy["pipeline"]


# ============================================================
# QQ 发送（被动优先，主动兜底，自动分段）
# ============================================================
class QQSender:
    def __init__(self, cfg: dict):
        self.app_id = str((cfg.get("qqbot") or {}).get("app_id", ""))
        self.secret = str((cfg.get("qqbot") or {}).get("app_secret", ""))
        self._token = ""
        self._exp = 0.0
        self._seq_lock = threading.Lock()
        self._seqs: dict[str, int] = {}

    def token(self, force: bool = False) -> str:
        if not force and self._token and time.time() < self._exp - 60:
            return self._token
        r = requests.post(TOKEN_URL, json={
            "appId": self.app_id, "clientSecret": self.secret}, timeout=20)
        d = r.json()
        if d.get("code"):
            raise RuntimeError(f"token failed: {d}")
        self._token = d["access_token"]
        self._exp = time.time() + int(d.get("expires_in", 7200))
        return self._token

    def _next_seq(self, msg_id: str) -> int:
        with self._seq_lock:
            n = self._seqs.get(msg_id, 0) + 1
            self._seqs[msg_id] = n
            if n > 5:
                self._seqs[msg_id] = 1
                n = 1
            return n

    def send(self, openid: str, content: str,
             msg_id: str = "", markdown: bool = True) -> bool:
        """发消息。给 msg_id 走被动，否则主动。自动分段。"""
        segs = self._split(content)
        all_ok = True
        for i, seg in enumerate(segs):
            ok = self._send_one(openid, seg, msg_id if i == 0 else "",
                                markdown, prefix=f"({i+1}/{len(segs)}) "
                                if len(segs) > 1 else "")
            all_ok = all_ok and ok
            if len(segs) > 1 and i < len(segs) - 1:
                time.sleep(0.8)
        return all_ok

    def _split(self, text: str) -> list[str]:
        text = (text or "").strip()
        if len(text) <= SEGMENT_LEN:
            return [text] if text else ["(空)"]
        out = []
        cur = ""
        for para in text.split("\n"):
            if len(cur) + len(para) + 1 > SEGMENT_LEN and cur:
                out.append(cur)
                cur = para
            else:
                cur = (cur + "\n" + para) if cur else para
            while len(cur) > SEGMENT_LEN * 2:
                out.append(cur[:SEGMENT_LEN])
                cur = cur[SEGMENT_LEN:]
        if cur.strip():
            out.append(cur)
        return out

    def _send_one(self, openid: str, content: str, msg_id: str,
                  markdown: bool, prefix: str = "") -> bool:
        body: dict[str, Any] = {
            "content": (prefix + content)[:SEGMENT_LEN + 64],
            "msg_type": 2 if markdown else 0,
        }
        if msg_id:
            body["msg_id"] = msg_id
            body["msg_seq"] = self._next_seq(msg_id)
        else:
            body["msg_seq"] = int(time.time()) % 100000
        if markdown:
            body["markdown"] = {"content": body["content"]}
        path = f"/v2/users/{openid}/messages"
        for attempt in range(3):
            try:
                r = requests.post(API_BASE + path, json=body, timeout=25,
                                  headers={
                                      "Authorization": f"QQBot {self.token()}",
                                      "Content-Type": "application/json",
                                  })
                d = r.json() if r.text else {}
                if r.status_code == 200 and not d.get("code"):
                    return True
                # 被动回复失效（超时/次数用尽）→ 主动兜底
                if msg_id and d.get("code") in (11244, 40011028, 11253):
                    return self._send_one(openid, content, "", markdown, prefix)
                if d.get("code") in (11244, 11245):
                    self.token(force=True)
                    continue
                log(f"send fail {r.status_code} {d}")
            except Exception as e:
                log(f"send err {type(e).__name__}: {e}")
            time.sleep(2 * (attempt + 1))
        return False


# ============================================================
# 快速状态（不经 LLM）
# ============================================================
def quick_status(db) -> str:
    def n(sql):
        r = db.one(sql)
        return list(r.values())[0] if r else 0
    try:
        insts = db.query("SELECT port,protocols,status FROM instances ORDER BY port")
        alive = [i for i in insts if i.get("status") == "running"]
        creds = db.query(
            "SELECT platform,email,status FROM credentials ORDER BY id DESC LIMIT 5")
        n_alive = n("SELECT COUNT(*) FROM endpoints WHERE status='alive'")
        lines = [
            "📊 **平台状态**",
            f"- 目标 {n('SELECT COUNT(*) FROM targets')} · 存活 {n('SELECT COUNT(*) FROM probes WHERE ok=1')}",
            f"- 端点 {n('SELECT COUNT(*) FROM endpoints')} · 可用 {n_alive}",
            f"- 凭据 {n('SELECT COUNT(*) FROM credentials')} · 反代实例 {len(alive)}/{len(insts)}",
        ]
        if alive:
            lines.append("- 实例: " + ", ".join(f":{i['port']}({i['protocols']})" for i in alive))
        if creds:
            lines.append("- 最新凭据: " + "; ".join(
                f"{c['platform']}/{(c['status'] or '?')[:8]}" for c in creds))
        next_run = db.one("SELECT started_at FROM runs ORDER BY id DESC LIMIT 1")
        if next_run:
            lines.append(f"- 最近一轮: {next_run['started_at']}")
        return "\n".join(lines)
    except Exception as e:
        return f"状态读取失败: {e}"


# ============================================================
# Goal 辅助（QQ 桥用的薄封装）
# ============================================================
def goal_new(desc: str, steps: int, minutes: int) -> dict:
    from .goal import new_goal
    return new_goal(desc, steps, minutes)


def goal_list_all() -> list[dict]:
    from .goal import list_goals
    return list_goals()


def goal_current() -> dict | None:
    from .goal import list_goals, load
    for s in list_goals():
        if s.get("state") in ("planning", "running", "waiting"):
            return load(s["id"])
    return None


def goal_summary(g: dict | None) -> str:
    if not g:
        return "没有正在运行的目标。用 /goal <描述> 创建。"
    from .goal import status_summary
    return status_summary(g)


# ============================================================
# 桥接主类
# ============================================================
class QQAgentBridge:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        qa = cfg.get("qq_agent") or {}
        self.enabled = bool(qa.get("enabled", True))
        self.allowed = [str(x) for x in (qa.get("allowed_openids") or [])]
        self.max_concurrent = int(qa.get("max_concurrent", 2))
        self.sender = QQSender(cfg)
        self.runner: AgentRunner | None = None
        if self.enabled:
            self.runner = AgentRunner(cfg)
        self._queue: dict[str, bool] = {}   # openid -> busy
        self._qlock = threading.Lock()
        self._ws = None

    # ---------- Goal 执行 ----------
    def _run_goal(self, openid: str, g: dict) -> None:
        """后台跑 goal，完成/预算耗尽后推 QQ。"""
        from . import goal as goalmod
        from . import agent as ag

        def on_done(gd: dict):
            summary = goalmod.status_summary(gd)
            self.sender.send(openid,
                             f"🎯 目标结束\n\n{summary}")

        goalmod.run_goal(self.cfg, g,
                         lambda c, s, m: ag.run_turn(c, s, m),
                         on_done=on_done)

    # ---------- 消息处理 ----------
    def on_message(self, openid: str, content: str, msg_id: str) -> None:
        content = (content or "").strip()
        if not content:
            return

        # 白名单
        if self.allowed and openid not in self.allowed:
            log(f"未授权用户 {openid[:8]}… 忽略")
            self.sender.send(openid, "此机器人未对你开放。", msg_id)
            return

        # 命令
        low = content.lower()
        if low in ("/reset", "/new", "重置", "新会话"):
            self.runner.reset(openid)
            self.sender.send(openid, "✅ 已开新会话，上下文已清空。", msg_id)
            return
        if low in ("/status", "状态", "/help", "/帮助"):
            db = _get_db()
            self.sender.send(openid, quick_status(db) + "\n\n直接说话即可操控平台。/reset 开新会话。", msg_id)
            return

        # ---- Goal 模式 ----
        if content.startswith("/goal "):
            desc = content[6:].strip()
            if not desc:
                self.sender.send(openid, "用法: /goal <目标描述>", msg_id)
                return
            gc = (cfg.get("goal") or {})
            g = goal_new(desc, int(gc.get("budget_steps", 40)),
                         int(gc.get("budget_minutes", 30)))
            self.sender.send(openid,
                             f"🎯 目标已创建: {desc}\n预算 {g['budget']['steps']} 步 / "
                             f"{g['budget']['minutes']} 分钟\n开始自主执行…",
                             msg_id)
            threading.Thread(target=self._run_goal, args=(openid, g),
                             daemon=True).start()
            return
        if low in ("/goals", "/目标列表"):
            items = goal_list_all()
            txt = "\n".join(
                f"{'▶' if i['state'] == 'running' else '✓' if i['state'] == 'done' else '·'}"
                f" {i['desc']} [{i['intents']}] {i['state']}"
                for i in items[:10]) or "（无目标）"
            self.sender.send(openid, "🎯 目标列表:\n" + txt, msg_id)
            return
        if low in ("/goalstatus", "/进度"):
            g = goal_current()
            self.sender.send(openid, goal_summary(g), msg_id)
            return
        if low in ("/stop", "/停止"):
            g = goal_current()
            if g:
                from app.goal import stop as goal_stop_fn
                goal_stop_fn(g)
                self.sender.send(openid, f"⏹ 已停止: {g['desc'][:40]}", msg_id)
            else:
                self.sender.send(openid, "没有正在运行的目标", msg_id)
            return

        # 并发控制：同一用户串行
        with self._qlock:
            if self._queue.get(openid):
                self.sender.send(openid, "⏳ 你上一个任务还没跑完，稍等。", msg_id)
                return
            self._queue[openid] = True

        self.sender.send(openid, BUSY_HINT, msg_id)
        threading.Thread(target=self._worker, args=(openid, content),
                         daemon=True).start()

    def _worker(self, openid: str, content: str) -> None:
        t0 = time.time()
        try:
            res = self.runner.run(openid, content)
            if res.get("ok"):
                reply = res.get("reply") or "(空回复)"
                tools = res.get("tools_used") or []
                if tools:
                    names = " → ".join(f"{t['name']}({'✓' if t['ok'] else '✗'})"
                                       for t in tools)
                    reply = f"🔧 {names}\n\n{reply}"
                reply += f"\n\n_{int(time.time()-t0)}s_"
            else:
                reply = f"❌ 出错了：{res.get('error') or '未知'}"
        except Exception as e:
            reply = f"❌ 异常：{type(e).__name__}: {e}"
        finally:
            with self._qlock:
                self._queue.pop(openid, None)
        # 主动推送（Agent 可能跑超 5 分钟，被动窗口早没了）
        self.sender.send(openid, reply)

    # ---------- WebSocket ----------
    def connect(self) -> None:
        while True:
            try:
                self._run_ws()
            except Exception as e:
                log(f"WS 断开: {type(e).__name__}: {e}，5 秒后重连")
                time.sleep(5)

    def _run_ws(self) -> None:
        tok = self.sender.token()
        log("连接 QQ 网关…")
        ws = websocket.WebSocketApp(
            WS_URL,
            header={"Authorization": f"QQBot {tok}"},
            on_open=self._on_open,
            on_message=self._on_msg,
            on_error=lambda w, e: log(f"WS error: {e}"),
            on_close=lambda w, c, m: log(f"WS closed: {c} {m}"),
        )
        self._ws = ws
        ws.run_forever(ping_interval=25, ping_timeout=15)

    def _on_open(self, ws) -> None:
        payload = {
            "op": 2,
            "d": {"token": f"QQBot {self.sender.token()}",
                  "intents": 1 << 25,       # C2C_MESSAGE_CREATE
                  "shard": [0, 1],
                  "properties": {"$os": "linux", "$browser": "wildhunt",
                                 "$device": "wildhunt"}},
        }
        ws.send(json.dumps(payload))
        log("WS 已连接，鉴权中…")

    def _on_msg(self, ws, raw: str) -> None:
        try:
            d = json.loads(raw)
        except Exception:
            return
        op = d.get("op")

        if op == 0:  # 事件
            t = d.get("t")
            data = d.get("d") or {}
            if t == "READY":
                u = (data.get("user") or {})
                log(f"✅ 已就绪：{u.get('username')} (id={u.get('id')})")
                return
            if t == "C2C_MESSAGE_CREATE":
                author = data.get("author") or {}
                openid = str(author.get("user_openid") or author.get("id") or "")
                content = data.get("content") or ""
                msg_id = data.get("id") or ""
                log(f"📩 [{author.get('username')}] {content[:60]}")
                if openid:
                    threading.Thread(
                        target=self.on_message,
                        args=(openid, content, msg_id), daemon=True).start()
                return
            # 其他事件忽略
            return

        if op == 10:  # Hello
            heartbeat_interval = (d.get("d") or {}).get("heartbeat_interval", 30000)
            log(f"Hello，心跳 {heartbeat_interval}ms")
            self._hb_interval = heartbeat_interval / 1000.0
            threading.Thread(target=self._heartbeat, daemon=True).start()
            return

        if op == 1:  # 心跳 ACK
            return

        if op == 7:  # 重连
            log("服务端要求重连")
            if self._ws:
                self._ws.close()
            return

    def _heartbeat(self) -> None:
        while True:
            time.sleep(getattr(self, "_hb_interval", 30))
            try:
                if self._ws:
                    self._ws.send(json.dumps({"op": 1, "d": int(time.time())}))
            except Exception:
                return


# ============================================================
def main() -> None:
    cfg = load_cfg()
    qa = cfg.get("qq_agent") or {}
    if not qa.get("enabled", True):
        log("qq_agent 未启用（config.qq_agent.enabled=false）")
        return
    if not (cfg.get("qqbot") or {}).get("app_id"):
        log("qqbot.app_id 未配置")
        return
    log("=== WildHunt QQ-Agent 桥启动 ===")
    log(f"白名单 {len(qa.get('allowed_openids') or [])} 个 openid")
    bridge = QQAgentBridge(cfg)
    bridge.connect()


if __name__ == "__main__":
    main()
