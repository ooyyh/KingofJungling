# -*- coding: utf-8 -*-
"""把 wildhunt 部署到 38.76.223.107"""
import io
import os
import posixpath
import sys
import tarfile
import time

import paramiko

HOST, PORT, USER, PWD = "38.76.223.107", 22, "root", "SUbQr4ek9C"
LOCAL = os.path.dirname(os.path.abspath(__file__))
REMOTE = "/opt/wildhunt"

SKIP_DIRS = {"__pycache__", ".git", "data", "node_modules", ".pytest_cache"}
SKIP_FILES = {"wildhunt.db", "wildhunt.db-wal", "wildhunt.db-shm"}
SKIP_EXT = {".pyc", ".pyo", ".log"}


def build_tar():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for root, dirs, files in os.walk(LOCAL):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for fn in files:
                if fn in SKIP_FILES:
                    continue
                if os.path.splitext(fn)[1].lower() in SKIP_EXT:
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, LOCAL).replace("\\", "/")
                tf.add(full, arcname=rel)
    buf.seek(0)
    return buf.getvalue()


def run(c, cmd, timeout=300, show=True):
    ch = c.get_transport().open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    out = ch.makefile("rb").read().decode("utf-8", "replace")
    err = ch.makefile_stderr("rb").read().decode("utf-8", "replace")
    code = ch.recv_exit_status()
    if show:
        if out.strip():
            print(out.rstrip())
        if err.strip():
            print("[stderr]", err.rstrip()[:2000])
    return code, out, err


def main():
    data = build_tar()
    print(f"tar size: {len(data)/1024:.0f} KB")

    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(HOST, PORT, USER, PWD, timeout=25)
    print("connected")

    run(c, f"mkdir -p {REMOTE}/data {REMOTE}/logs")

    # 上传
    sftp = c.open_sftp()
    remote_tar = "/tmp/wildhunt.tar.gz"
    with sftp.open(remote_tar, "wb") as f:
        f.write(data)
    sftp.close()
    print("uploaded")

    run(c, f"cd {REMOTE} && tar xzf {remote_tar} && rm -f {remote_tar} && ls -la")

    # 依赖
    print("\n=== pip install ===")
    run(c, "python3 -m venv /opt/wildhunt/venv 2>&1 | tail -2 || true")
    run(c, "/opt/wildhunt/venv/bin/pip install -q --upgrade pip 2>&1 | tail -2", timeout=300)
    code, out, err = run(
        c,
        "/opt/wildhunt/venv/bin/pip install -q fastapi 'uvicorn[standard]' "
        "requests pyyaml apscheduler python-multipart 2>&1 | tail -20",
        timeout=600,
    )
    print("pip exit:", code)

    print("\n=== 依赖版本 ===")
    run(c, "/opt/wildhunt/venv/bin/python -c \"import fastapi,uvicorn,yaml,requests,apscheduler;"
           "print('fastapi',fastapi.__version__);print('apscheduler',apscheduler.__version__)\"")

    c.close()
    print("\nDONE")


if __name__ == "__main__":
    main()
