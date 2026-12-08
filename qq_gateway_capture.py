# -*- coding: utf-8 -*-
"""QQ 官方机器人 WebSocket 网关客户端：抓事件里的 openid。

用法: py qq_gateway_capture.py [秒数]

会打印收到的每条事件，并把 openid 汇总到 qq_openids.json。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import requests

try:
    import websocket  # websocket-client
except ImportError:
    print("需要 pip install websocket-client")
    sys.exit(1)

APPID = os.environ.get("QQBOT_APPID", "1906649127")
SECRET = os.environ.get("QQBOT_SECRET", "hKlzyiEXTBh03qMb")
TOKEN_URL = "https://api.bot.qq.com/app/getAppAccessToken"
GATEWAY_URL = "https://api.bot.qq.com/gateway"
OUT = os.environ.get("QQBOT_OUT", "qq_openids.json")

# op codes
OP_DISPATCH = 0
OP_HEARTBEAT = 1
OP_IDENTIFY = 2
OP_RESUME = 6
OP_RECONNECT = 7
OP_INVALID_SESSION = 9
OP_HELLO = 10
OP_HEARTBEAT_ACK = 11

found: dict[str, dict] = {}
lock = threading.Lock()


def get_token() -> str:
    r = requests.post(TOKEN_URL, json={"appId": APPID, "clientSecret": SECRET}, timeout=30)
    d = r.json()
    if d.get("code"):
        raise RuntimeError(d)
    return d["access_token"]


def handle_event(evt: dict) -> None:
    t = evt.get("t") or ""
    d = evt.get("d") or {}
    if not t:
        return

    rec = None
    # 单聊消息
    if t in ("C2C_MESSAGE_CREATE", "AT_MESSAGE_CREATE", "DIRECT_MESSAGE_CREATE"):
        rec = {
            "type": "c2c",
            "openid": d.get("author", {}).get("user_openid") or d.get("author", {}).get("id"),
            "nick": d.get("author", {}).get("username") or d.get("author", {}).get("nickname"),
            "content": (d.get("content") or "")[:80],
            "event": t,
        }
    # 群聊消息
    elif t in ("GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"):
        rec = {
            "type": "group",
            "group_openid": d.get("group_openid") or d.get("group_id"),
            "openid": d.get("author", {}).get("member_openid"),
            "nick": d.get("author", {}).get("username"),
            "content": (d.get("content") or "")[:80],
            "event": t,
        }
    # 频道消息
    elif t in ("MESSAGE_CREATE", "AT_MESSAGE_CREATE_CHANNEL"):
        rec = {
            "type": "channel",
            "channel_id": d.get("channel_id"),
            "guild_id": d.get("guild_id"),
            "openid": d.get("author", {}).get("id"),
            "nick": d.get("author", {}).get("username"),
            "content": (d.get("content") or "")[:80],
            "event": t,
        }

    print(f"\n[事件] {t}")
    print(json.dumps(d, ensure_ascii=False)[:1200], flush=True)

    if rec:
        key = f"{rec['type']}:{rec.get('openid') or rec.get('group_openid') or rec.get('channel_id')}"
        with lock:
            found[key] = rec
            with open(OUT, "w", encoding="utf-8") as f:
                json.dump(list(found.values()), f, ensure_ascii=False, indent=2)
        print(f"  -> 已记录 {key}", flush=True)


def main() -> int:
    duration = int(sys.argv[1]) if len(sys.argv) > 1 else 180
    token = get_token()
    gw = requests.get(GATEWAY_URL, headers={"Authorization": f"QQBot {token}"}, timeout=20).json()
    url = gw.get("url") or "wss://api.sgroup.qq.com/websocket"
    print(f"连接 {url}（监听 {duration}s）", flush=True)

    ws = websocket.create_connection(url, timeout=30)
    seq = None
    stop = threading.Event()

    def heartbeat(interval: float):
        while not stop.is_set():
            time.sleep(interval)
            if stop.is_set():
                break
            try:
                ws.send(json.dumps({"op": OP_HEARTBEAT, "d": seq}))
            except Exception:
                break

    hb_thread = None
    deadline = time.time() + duration

    while time.time() < deadline:
        try:
            ws.settimeout(max(1, deadline - time.time()))
            raw = ws.recv()
        except Exception as e:
            if time.time() >= deadline:
                break
            print(f"[recv] {type(e).__name__}", flush=True)
            continue
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except Exception:
            continue

        op = msg.get("op")
        if msg.get("s") is not None:
            seq = msg["s"]

        if op == OP_HELLO:
            interval = (msg.get("d") or {}).get("heartbeat_interval", 30000) / 1000.0
            ws.send(json.dumps({
                "op": OP_IDENTIFY,
                "d": {
                    "token": f"QQBot {token}",
                    "intents": 1 << 25 | 1 << 30 | 1 << 0,  # C2C + 群 + 频道
                    "shard": [0, 1],
                    "properties": {},
                },
            }))
            hb_thread = threading.Thread(target=heartbeat, args=(interval,), daemon=True)
            hb_thread.start()
            print(f"已 IDENTIFY，心跳 {interval}s", flush=True)
        elif op == OP_DISPATCH:
            handle_event(msg)
        elif op == OP_INVALID_SESSION:
            print("[!] INVALID_SESSION", flush=True)
            break
        elif op == OP_RECONNECT:
            print("[!] RECONNECT", flush=True)
            break
        elif op == OP_HEARTBEAT_ACK:
            pass
        else:
            print(f"[op={op}] {str(msg)[:200]}", flush=True)

    stop.set()
    try:
        ws.close()
    except Exception:
        pass

    print(f"\n=== 共抓到 {len(found)} 个目标 ===", flush=True)
    for k, v in found.items():
        print(f"  {k}  {v.get('nick')}  {v.get('event')}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
