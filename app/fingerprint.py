# -*- coding: utf-8 -*-
"""指纹引擎：加载 YAML 规则，对探活结果打分归类。

设计要点:
- 规则热重载（改文件即生效，按 mtime 判断）
- 支持 all / any / not_any 组合
- 支持 body/title/server/header.*/path/status/body_re
- 负分规则命中即排除
- 同一 kind 多次命中取最高分
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import yaml


class RuleSet:
    def __init__(self, rules_dir: str | Path):
        self.rules_dir = Path(rules_dir)
        self._rules: list[dict] = []
        self._mtime: dict[str, float] = {}

    def load(self, force: bool = False) -> int:
        changed = force
        files = sorted(self.rules_dir.glob("*.y*ml"))
        for f in files:
            m = f.stat().st_mtime
            if self._mtime.get(str(f)) != m:
                changed = True
        if not changed and self._rules:
            return len(self._rules)

        rules: list[dict] = []
        self._mtime = {}
        for f in files:
            try:
                doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            self._mtime[str(f)] = f.stat().st_mtime
            for r in doc.get("rules") or []:
                if not r.get("id"):
                    continue
                r["_file"] = f.name
                rules.append(r)
        # 分值高的优先匹配
        rules.sort(key=lambda r: -abs(float(r.get("score", 0))))
        self._rules = rules
        return len(rules)

    @property
    def rules(self) -> list[dict]:
        self.load()
        return self._rules


def _get_field(ctx: dict, field: str):
    if field.startswith("header."):
        name = field[7:].lower()
        for k, v in (ctx.get("headers") or {}).items():
            if k.lower() == name:
                return v
        return None
    return ctx.get(field)


def _cond_match(ctx: dict, field: str, want: Any) -> bool:
    val = _get_field(ctx, field)
    if val is None:
        return False
    s = str(val).lower()
    if field == "body_re":
        try:
            return bool(re.search(str(want), str(val), re.I))
        except re.error:
            return False
    if field == "status":
        return str(val) == str(want)
    return str(want).lower() in s


def _eval_block(ctx: dict, block: Any) -> bool:
    """block 可以是 list（any 语义）或 dict（all/any/not_any）。"""
    if isinstance(block, list):
        return any(_eval_block(ctx, b) for b in block)
    if not isinstance(block, dict):
        return False

    if "all" in block:
        if not all(_eval_block(ctx, b) for b in block["all"]):
            return False
    if "any" in block:
        if not any(_eval_block(ctx, b) for b in block["any"]):
            return False
    if "not_any" in block:
        if any(_eval_block(ctx, b) for b in block["not_any"]):
            return False

    # 单字段形式: {body: "xxx"} / {header.server: "uvicorn"}
    for k, v in block.items():
        if k in ("all", "any", "not_any"):
            continue
        if not _cond_match(ctx, k, v):
            return False
    return True


class FingerprintEngine:
    def __init__(self, rules_dir: str | Path, drop_below: float = 0):
        self.ruleset = RuleSet(rules_dir)
        self.drop_below = drop_below

    def classify(self, probe: dict) -> dict:
        """probe: {url, status, title, body, server, headers, path}

        返回: {kind, score, rule_id, evidence, hits:[...], dropped:bool}
        """
        self.ruleset.load()
        ctx = {
            "url": probe.get("url", ""),
            "path": probe.get("path", ""),
            "status": probe.get("status"),
            "title": (probe.get("title") or "").lower(),
            "body": (probe.get("body") or "").lower(),
            "server": (probe.get("server") or "").lower(),
            "headers": probe.get("headers") or {},
        }

        hits: list[dict] = []
        for r in self.ruleset.rules:
            m = r.get("match")
            if not m:
                continue
            try:
                if _eval_block(ctx, m):
                    hits.append({
                        "id": r["id"],
                        "kind": r.get("kind", "unknown"),
                        "score": float(r.get("score", 0)),
                        "evidence": r.get("evidence", ""),
                        "verify": r.get("verify"),
                    })
            except Exception:
                continue

        dropped = any(h["score"] < 0 and h["kind"] == "dead" for h in hits)
        pos = [h for h in hits if h["score"] > 0]

        # 同 kind 取最高分
        best_by_kind: dict[str, dict] = {}
        for h in pos:
            k = h["kind"]
            if k not in best_by_kind or h["score"] > best_by_kind[k]["score"]:
                best_by_kind[k] = h

        if not best_by_kind:
            return {"kind": "unknown", "score": 0, "rule_id": "", "evidence": "",
                    "hits": hits, "dropped": dropped, "all_kinds": []}

        top_kind, top = max(best_by_kind.items(), key=lambda kv: kv[1]["score"])
        total = sum(v["score"] for v in best_by_kind.values())

        return {
            "kind": top_kind,
            "score": min(100.0, top["score"] + (total - top["score"]) * 0.3),
            "rule_id": top["id"],
            "evidence": top["evidence"],
            "verify": top.get("verify"),
            "hits": hits,
            "dropped": dropped or (top["score"] + (total - top["score"]) * 0.3) < self.drop_below,
            "all_kinds": sorted(best_by_kind.keys()),
        }

    def test_url_ctx(self, ctx: dict) -> dict:
        """给 UI 的即时测试用：直接传上下文，不走网络。"""
        return self.classify(ctx)
