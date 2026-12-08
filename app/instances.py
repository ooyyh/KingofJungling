# -*- coding: utf-8 -*-
"""反代实例管理：起停进程、分配端口、健康检查、日志。"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent
PROXY_SCRIPT = ROOT / "proxy" / "one_endpoint_proxy.py"
RUN_DIR = ROOT / "data" / "instances"
RUN_DIR.mkdir(parents=True, exist_ok=True)

PY = sys.executable


def _free_port(lo: int, hi: int) -> int:
    for p in range(lo, hi):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", p))
                return p
            except OSError:
                continue
    raise RuntimeError(f"no free port in {lo}-{hi}")


def _pid_file(iid: int) -> Path:
    return RUN_DIR / f"{iid}.pid"


def _log_file(iid: int) -> Path:
    return RUN_DIR / f"{iid}.log"


def is_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def start(db, iid: int, cfg: dict) -> dict:
    row = db.one("SELECT * FROM instances WHERE id=?", (iid,))
    if not row:
        return {"ok": False, "error": "instance not found"}

    # 已运行
    pid = int(row.get("pid") or 0)
    if is_alive(pid):
        return {"ok": True, "pid": pid, "port": row["port"], "note": "already running"}

    port = int(row["port"] or 0)
    if not port:
        pr = (cfg.get("runtime") or {}).get("port_range") or [2300, 2400]
        port = _free_port(int(pr[0]), int(pr[1]))

    protocol = (row.get("protocols") or "openai").split(",")[0].strip() or "openai"
    admin_keys = row.get("admin_keys") or ""
    key = admin_keys.split(",")[0].strip() if admin_keys else ""

    log = open(_log_file(iid), "ab")
    cmd = [
        PY, str(PROXY_SCRIPT),
        "--upstream", row["upstream"],
        "--protocol", protocol,
        "--port", str(port),
        "--key", key,
    ]
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.Popen(
            cmd, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
            cwd=str(ROOT), env=env, start_new_session=True,
        )
    except Exception as e:
        log.close()
        db.execute("UPDATE instances SET status='error', meta=? WHERE id=?",
                   (json.dumps({"error": str(e)}, ensure_ascii=False), iid))
        return {"ok": False, "error": str(e)}

    _pid_file(iid).write_text(str(proc.pid))

    # 等健康
    ok = False
    for _ in range(30):
        time.sleep(0.5)
        try:
            r = requests.get(f"http://127.0.0.1:{port}/health", timeout=2)
            if r.status_code == 200:
                ok = True
                break
        except Exception:
            pass
        if proc.poll() is not None:
            break

    if ok:
        db.execute("UPDATE instances SET status='running', pid=?, port=?, meta=? WHERE id=?",
                   (proc.pid, port,
                    json.dumps({"started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                "protocol": protocol}, ensure_ascii=False), iid))
        return {"ok": True, "pid": proc.pid, "port": port}
    else:
        db.execute("UPDATE instances SET status='error', pid=?, meta=? WHERE id=?",
                   (proc.pid,
                    json.dumps({"error": "health check failed",
                                "log": _tail_log(iid, 800)}, ensure_ascii=False), iid))
        return {"ok": False, "error": "health check failed", "log": _tail_log(iid, 800)}


def stop(db, iid: int) -> dict:
    row = db.one("SELECT * FROM instances WHERE id=?", (iid,))
    if not row:
        return {"ok": False, "error": "not found"}
    pid = int(row.get("pid") or 0)
    if pid and is_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(20):
                time.sleep(0.2)
                if not is_alive(pid):
                    break
            else:
                os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    db.execute("UPDATE instances SET status='stopped', pid=NULL WHERE id=?", (iid,))
    try:
        _pid_file(iid).unlink()
    except Exception:
        pass
    return {"ok": True}


def _tail_log(iid: int, n: int = 4000) -> str:
    p = _log_file(iid)
    if not p.exists():
        return ""
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


def status(db, iid: int) -> dict:
    row = db.one("SELECT * FROM instances WHERE id=?", (iid,))
    if not row:
        return {"ok": False, "error": "not found"}
    pid = int(row.get("pid") or 0)
    alive = is_alive(pid)
    out = {
        "id": iid, "port": row["port"], "upstream": row["upstream"],
        "pid": pid, "alive": alive,
        "status": "running" if alive else (row.get("status") or "stopped"),
    }
    if alive:
        try:
            r = requests.get(f"http://127.0.0.1:{row['port']}/health", timeout=3)
            out["health"] = r.json()
        except Exception as e:
            out["health_error"] = type(e).__name__
    return out


def log(iid: int, n: int = 8000) -> str:
    return _tail_log(iid, n)


def reconcile(db) -> int:
    """启动时校正状态：DB 说 running 但进程已死 -> 改 stopped。"""
    fixed = 0
    for row in db.query("SELECT id, pid, status FROM instances WHERE status='running'"):
        if not is_alive(int(row.get("pid") or 0)):
            db.execute("UPDATE instances SET status='stopped', pid=NULL WHERE id=?",
                       (row["id"],))
            fixed += 1
    return fixed
