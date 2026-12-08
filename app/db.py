# -*- coding: utf-8 -*-
"""SQLite 数据层（WAL）。所有表在这里定义，迁移走版本号。"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1

DDL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT
);

CREATE TABLE IF NOT EXISTS runs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL DEFAULT 'running',  -- running/ok/failed/partial
  stage       TEXT,
  stats       TEXT,                             -- JSON
  error       TEXT
);

CREATE TABLE IF NOT EXISTS targets (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  url          TEXT NOT NULL,
  host         TEXT,
  ip           TEXT,
  port         INTEGER,
  scheme       TEXT,
  source       TEXT,                            -- fofa/github/manual/proxy
  query        TEXT,                            -- 命中的查询语句
  country      TEXT,
  first_run_id INTEGER,
  created_at   TEXT NOT NULL,
  UNIQUE(url)
);
CREATE INDEX IF NOT EXISTS idx_targets_host ON targets(host);

CREATE TABLE IF NOT EXISTS probes (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  target_id   INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
  run_id      INTEGER,
  ts          TEXT NOT NULL,
  ok          INTEGER NOT NULL,
  status      INTEGER,
  ms          INTEGER,
  final_url   TEXT,
  title       TEXT,
  server      TEXT,
  tls_subject TEXT,
  body_hash   TEXT,
  body_len    INTEGER,
  error       TEXT,
  meta        TEXT
);
CREATE INDEX IF NOT EXISTS idx_probes_target ON probes(target_id, ts DESC);

CREATE TABLE IF NOT EXISTS fingerprints (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  target_id   INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
  run_id      INTEGER,
  ts          TEXT NOT NULL,
  kind        TEXT NOT NULL,                    -- openai_compat / ollama / doc_assistant / ...
  score       REAL NOT NULL,
  rule_id     TEXT,
  evidence    TEXT,
  UNIQUE(target_id, kind, run_id)
);
CREATE INDEX IF NOT EXISTS idx_fp_kind ON fingerprints(kind, score DESC);

CREATE TABLE IF NOT EXISTS endpoints (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  target_id     INTEGER REFERENCES targets(id) ON DELETE SET NULL,
  url           TEXT NOT NULL,
  kind          TEXT NOT NULL,
  source        TEXT,
  auth          TEXT NOT NULL DEFAULT 'none',   -- none/apikey/cookie/session
  api_base      TEXT,
  models        TEXT,                           -- JSON array
  ctx_limit     INTEGER,
  quota_remain  INTEGER,
  quota_reset   TEXT,
  stream_ok     INTEGER DEFAULT 0,
  tools_ok      INTEGER DEFAULT 0,
  score         REAL DEFAULT 0,
  status        TEXT DEFAULT 'alive',           -- alive/degraded/dead/untested
  fail_count    INTEGER DEFAULT 0,
  first_seen    TEXT NOT NULL,
  last_ok       TEXT,
  last_checked  TEXT,
  meta          TEXT,
  UNIQUE(url)
);
CREATE INDEX IF NOT EXISTS idx_ep_status ON endpoints(status, score DESC);

CREATE TABLE IF NOT EXISTS endpoint_checks (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  endpoint_id INTEGER NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
  ts          TEXT NOT NULL,
  ok          INTEGER NOT NULL,
  ms          INTEGER,
  detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_epc ON endpoint_checks(endpoint_id, ts DESC);

CREATE TABLE IF NOT EXISTS credentials (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  endpoint_id INTEGER REFERENCES endpoints(id) ON DELETE SET NULL,
  platform    TEXT,                            -- 站点名/域名
  email       TEXT,
  password    TEXT,
  api_key     TEXT,
  cookies     TEXT,                            -- JSON
  quota       TEXT,                            -- 余额描述
  quota_num   REAL,                            -- 数字余额
  status      TEXT DEFAULT 'active',           -- active/low/exhausted/invalid/unknown
  source      TEXT DEFAULT 'auto',             -- auto/manual
  recipe      TEXT,
  checked_at  TEXT,
  created_at  TEXT NOT NULL,
  meta        TEXT,
  UNIQUE(platform, email)
);
CREATE INDEX IF NOT EXISTS idx_cred_status ON credentials(status, created_at DESC);

CREATE TABLE IF NOT EXISTS instances (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  endpoint_id INTEGER REFERENCES endpoints(id) ON DELETE SET NULL,
  port        INTEGER NOT NULL,
  upstream    TEXT NOT NULL,
  protocols   TEXT,
  admin_keys  TEXT,
  status      TEXT DEFAULT 'stopped',           -- running/stopped/error
  pid         INTEGER,
  created_at  TEXT NOT NULL,
  meta        TEXT
);

CREATE TABLE IF NOT EXISTS events (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ts        TEXT NOT NULL,
  run_id    INTEGER,
  stage     TEXT,
  level     TEXT,                               -- info/warn/error
  msg       TEXT,
  data      TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);

CREATE TABLE IF NOT EXISTS notifications (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TEXT NOT NULL,
  channel TEXT,
  target  TEXT,
  ok      INTEGER,
  title   TEXT,
  body    TEXT,
  resp    TEXT
);
"""


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init()

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
        return c

    def _init(self) -> None:
        c = sqlite3.connect(self.path, timeout=30)
        try:
            c.executescript(DDL)
            cur = c.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
            if not cur:
                c.execute("INSERT INTO meta(k,v) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
            c.commit()
            self._migrate(c)
        finally:
            c.close()

    def _migrate(self, c: sqlite3.Connection) -> None:
        """增量迁移：老库补表补列。"""
        import sqlite3 as s3
        # v1 -> v2: credentials 表
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "credentials" not in tables:
            c.execute("""CREATE TABLE credentials (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              endpoint_id INTEGER,
              platform TEXT, email TEXT, password TEXT, api_key TEXT,
              cookies TEXT, quota TEXT, quota_num REAL,
              status TEXT DEFAULT 'active', source TEXT DEFAULT 'auto',
              recipe TEXT, checked_at TEXT, created_at TEXT NOT NULL, meta TEXT,
              UNIQUE(platform, email))""")
        # 给 credentials 补可能缺的列
        for col, ddl in [("quota_num", "REAL"), ("source", "TEXT DEFAULT 'auto'"),
                         ("recipe", "TEXT"), ("checked_at", "TEXT")]:
            try:
                cols = {r[1] for r in c.execute("PRAGMA table_info(credentials)").fetchall()}
                if col not in cols:
                    c.execute(f"ALTER TABLE credentials ADD COLUMN {col} {ddl}")
            except Exception:
                pass
        # v2 -> v3: endpoints 加 registered / registered_at
        try:
            cols = {r[1] for r in c.execute("PRAGMA table_info(endpoints)").fetchall()}
            for col, ddl in [("registered", "INTEGER DEFAULT 0"),
                             ("registered_at", "TEXT")]:
                if col not in cols:
                    c.execute(f"ALTER TABLE endpoints ADD COLUMN {col} {ddl}")
        except Exception:
            pass
        # v3 -> v4: credentials 加 quota_type / reset_period / note
        try:
            cols = {r[1] for r in c.execute("PRAGMA table_info(credentials)").fetchall()}
            for col, ddl in [("quota_type", "TEXT DEFAULT 'one_time'"),
                             ("reset_period", "TEXT"),
                             ("note", "TEXT")]:
                if col not in cols:
                    c.execute(f"ALTER TABLE credentials ADD COLUMN {col} {ddl}")
        except Exception:
            pass
        c.commit()

    # ---- helpers ----
    def execute(self, sql: str, params: Iterable = ()) -> sqlite3.Cursor:
        c = self.conn()
        cur = c.execute(sql, tuple(params))
        c.commit()
        return cur

    def query(self, sql: str, params: Iterable = ()) -> list[dict]:
        cur = self.conn().execute(sql, tuple(params))
        return [dict(r) for r in cur.fetchall()]

    def one(self, sql: str, params: Iterable = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def insert(self, table: str, data: dict[str, Any]) -> int:
        cols = ", ".join(data)
        ph = ", ".join("?" for _ in data)
        cur = self.execute(f"INSERT INTO {table}({cols}) VALUES({ph})", data.values())
        return int(cur.lastrowid)

    def upsert(self, table: str, data: dict[str, Any], keys: list[str]) -> int:
        cols = ", ".join(data)
        ph = ", ".join("?" for _ in data)
        upd = ", ".join(f"{k}=excluded.{k}" for k in data if k not in keys)
        conflict = ", ".join(keys)
        sql = f"INSERT INTO {table}({cols}) VALUES({ph}) ON CONFLICT({conflict}) DO UPDATE SET {upd}"
        cur = self.execute(sql, data.values())
        return int(cur.lastrowid)

    # ---- 常用 ----
    def log(self, msg: str, stage: str = "", level: str = "info",
            run_id: int | None = None, data: Any = None) -> None:
        self.insert("events", {
            "ts": now(), "run_id": run_id, "stage": stage, "level": level,
            "msg": msg, "data": json.dumps(data, ensure_ascii=False) if data else None,
        })

    def start_run(self) -> int:
        return self.insert("runs", {"started_at": now(), "status": "running"})

    def finish_run(self, run_id: int, status: str, stats: dict, error: str = "") -> None:
        self.execute(
            "UPDATE runs SET finished_at=?, status=?, stats=?, error=? WHERE id=?",
            (now(), status, json.dumps(stats, ensure_ascii=False), error or None, run_id),
        )
