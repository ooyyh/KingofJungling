# -*- coding: utf-8 -*-
import paramiko

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect("38.76.223.107", 22, "root", "SUbQr4ek9C", timeout=25)

script = r'''
import sys, json, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, "/opt/wildhunt")
from pathlib import Path
import yaml
from app.db import DB
from app.reg_scan import run_reg_scan

cfg = yaml.safe_load(open("/opt/wildhunt/config.yaml", encoding="utf-8"))
db = DB("/opt/wildhunt/data/wildhunt.db")
out = run_reg_scan(cfg, db)
print(json.dumps(out, ensure_ascii=False, indent=2))

rows = db.query("SELECT url,kind,status,score,meta FROM endpoints "
                "WHERE source LIKE 'reg_scan%' ORDER BY score DESC LIMIT 15")
print("\n=== 注册队列（探到真注册 API 的） ===")
for r in rows:
    m = json.loads(r["meta"] or "{}")
    print(f"  [{m.get('reg_mode',''):14}] {m.get('title','')[:30]:30} {r['url'][:50]}")
'''
sftp = c.open_sftp()
with sftp.open("/tmp/reg_scan_test.py", "w") as f:
    f.write(script)
sftp.close()
i, o, e = c.exec_command("/opt/wildhunt/venv/bin/python /tmp/reg_scan_test.py", timeout=2400)
print(o.read().decode("utf-8", "replace"))
err = e.read().decode("utf-8", "replace")
if err.strip():
    print("[err]", err[:800])
c.close()
