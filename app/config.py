# -*- coding: utf-8 -*-
"""配置加载：YAML + 环境变量覆盖 + 热重载。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("WILDHUNT_CONFIG", ROOT / "config.yaml"))


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else CONFIG_PATH
    with open(p, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    # 环境变量覆盖关键项
    env_map = {
        "WILDHUNT_PORT": ("ui", "port", int),
        "WILDHUNT_HOST": ("ui", "host", str),
        "WILDHUNT_TOKEN": ("ui", "admin_token", str),
        "WILDHUNT_DB": ("catalog", "db_path", str),
    }
    for env, (sec, key, cast) in env_map.items():
        val = os.environ.get(env)
        if val is not None:
            cfg.setdefault(sec, {})[key] = cast(val)

    cfg["_root"] = str(ROOT)
    cfg["_path"] = str(p)
    return cfg


def save(cfg: dict[str, Any], path: Path | None = None) -> None:
    p = Path(path) if path else CONFIG_PATH
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, width=120)
    tmp.replace(p)


def get(cfg: dict, dotted: str, default=None):
    cur: Any = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_(cfg: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    cur = cfg
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value
