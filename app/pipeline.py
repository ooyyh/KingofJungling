# -*- coding: utf-8 -*-
"""六阶段 pipeline 编排。每个阶段可单独跑，失败不阻塞后续。"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

from . import adapters, collectors, config as cfgmod, fingerprint, prober
from .db import DB, now


class Pipeline:
    def __init__(self, cfg: dict, db: DB):
        self.cfg = cfg
        self.db = db
        self.fp = fingerprint.FingerprintEngine(
            str(cfgmod.ROOT / (cfg.get("fingerprint", {}).get("rules_dir") or "rules")),
            float(cfg.get("fingerprint", {}).get("drop_below", 0)),
        )
        self.run_id: int | None = None
        self.stats: dict[str, Any] = {}

    # ---------- 日志 ----------
    def log(self, msg: str, level: str = "info", stage: str = "", data=None):
        self.db.log(msg, stage=stage, level=level, run_id=self.run_id, data=data)

    # ---------- ① 采集 ----------
    def stage_collect(self) -> list[dict]:
        stage = "collect"
        c = self.cfg.get("collectors", {})
        out: list[dict] = []
        seen: set[str] = set()

        def add(items):
            for it in items:
                u = it.get("url", "")
                if not u or u in seen:
                    continue
                seen.add(u)
                out.append(it)

        # FOFA
        fc = c.get("fofa") or {}
        if fc.get("enabled") and fc.get("queries"):
            col = collectors.FofaCollector(self.cfg.get("fofa") or {})
            if col.accounts:
                add(col.collect(fc["queries"], on_log=lambda m, lv="info": self.log(m, lv, stage)))
            else:
                self.log("FOFA 未配置账号，跳过", "warn", stage)

        # 手工
        mc = c.get("manual") or {}
        if mc.get("enabled") and mc.get("urls"):
            add(collectors.ManualCollector(mc).collect(on_log=lambda m: self.log(m, "info", stage)))

        self.stats["collected"] = len(out)
        self.log(f"采集完成 {len(out)} 个目标", "info", stage)
        return out

    # ---------- ② 探活 ----------
    def stage_probe(self, targets: list[dict]) -> list[dict]:
        stage = "probe"
        if not targets:
            return []
        pcfg = self.cfg.get("probe") or {}

        def prog(done, total, alive):
            self.log(f"探活 {done}/{total} 存活 {alive}", "info", stage)

        results = prober.probe_batch(targets, pcfg, on_progress=prog)
        alive = [r for r in results if r.get("ok")]
        self.stats["probed"] = len(results)
        self.stats["alive"] = len(alive)
        self.log(f"探活完成 {len(results)} 个，存活 {len(alive)}", "info", stage)
        return alive

    # ---------- ③ 指纹 ----------
    def stage_fingerprint(self, probes: list[dict]) -> list[dict]:
        stage = "fingerprint"
        out = []
        for p in probes:
            ctx = {
                "url": p.get("final_url") or p.get("url"),
                "path": p.get("url", ""),
                "status": p.get("status"),
                "title": p.get("title"),
                "body": p.get("body"),
                "server": p.get("server"),
                "headers": p.get("headers"),
            }
            fp = self.fp.classify(ctx)
            p["fp"] = fp
            if not fp.get("dropped"):
                out.append(p)
        self.stats["fingerprinted"] = len(probes)
        self.stats["kept"] = len(out)
        self.log(f"指纹完成，保留 {len(out)}/{len(probes)}", "info", stage)
        return out

    # ---------- ④ 适配 + ⑤ 验证 ----------
    def stage_adapt_verify(self, probes: list[dict]) -> list[dict]:
        stage = "adapt"
        vcfg = self.cfg.get("verify") or {}
        found: list[dict] = []
        # 只对高价值类型做自动适配
        candidates = [
            p for p in probes
            if p.get("fp", {}).get("kind") in ("openai_compat", "ollama", "register_flow",
                                               "guest_session", "doc_assistant",
                                               "float_widget", "ai_customer_service")
        ]
        self.log(f"适配候选 {len(candidates)} 个", "info", stage)

        for p in candidates:
            fp = p["fp"]
            ep = adapters.adapt(fp, p)
            if not ep:
                continue
            ep["target_url"] = p.get("final_url") or p.get("url")
            ep["fp_kind"] = fp.get("kind")
            ep["fp_score"] = fp.get("score")

            # 只有 none 鉴权才做真实验证
            if ep.get("auth") == "none" and ep.get("models"):
                protocol = ep.get("protocol", "openai")
                model = ep["models"][0]
                if vcfg.get("require_chat", True):
                    ct = adapters.chat_test(ep["api_base"], model,
                                            protocol=protocol)
                    ep["chat"] = ct
                    if not ct.get("ok"):
                        self.log(f"对话失败 {ep['api_base']} {ct.get('error')}", "warn", stage)
                        continue
                if vcfg.get("probe_context", False):
                    try:
                        ep["ctx_tokens"] = adapters.context_test(
                            ep["api_base"], model,
                            int(vcfg.get("max_ctx_probe_chars", 600_000)),
                            protocol=protocol)
                    except Exception as e:
                        self.log(f"上下文探测失败 {e}", "warn", stage)
                ep["verified"] = True
            else:
                ep["verified"] = False

            found.append(ep)
            if ep.get("verified"):
                self.log(f"✅ 可用端点 {ep['api_base']} ({len(ep.get('models') or [])} 模型)", "info", stage)

        self.stats["adapted"] = len(found)
        self.stats["verified"] = sum(1 for e in found if e.get("verified"))
        return found

    # ---------- ⑥ 入库 ----------
    def stage_store(self, targets: list[dict], probes: list[dict],
                    endpoints: list[dict]) -> dict:
        stage = "store"
        tmap: dict[str, int] = {}

        for t in targets:
            try:
                tid = self.db.upsert("targets", {
                    "url": t["url"], "host": t.get("host"), "ip": t.get("ip"),
                    "port": t.get("port"), "scheme": t.get("scheme"),
                    "source": t.get("source"), "query": t.get("query"),
                    "country": t.get("country"), "first_run_id": self.run_id,
                    "created_at": now(),
                }, ["url"])
                tmap[t["url"]] = tid
            except Exception as e:
                self.log(f"入库 target 失败 {t['url']}: {e}", "error", stage)

        for p in probes:
            url = p.get("url")
            tid = tmap.get(url)
            if not tid:
                continue
            try:
                self.db.insert("probes", {
                    "target_id": tid, "run_id": self.run_id, "ts": now(),
                    "ok": 1 if p.get("ok") else 0, "status": p.get("status"),
                    "ms": p.get("ms"), "final_url": p.get("final_url"),
                    "title": (p.get("title") or "")[:200], "server": p.get("server"),
                    "body_hash": p.get("body_hash"), "body_len": p.get("body_len"),
                    "error": p.get("error"),
                })
                fp = p.get("fp") or {}
                if fp.get("kind") and fp["kind"] != "unknown":
                    self.db.execute(
                        "INSERT OR REPLACE INTO fingerprints"
                        "(target_id,run_id,ts,kind,score,rule_id,evidence) VALUES(?,?,?,?,?,?,?)",
                        (tid, self.run_id, now(), fp["kind"], fp.get("score", 0),
                         fp.get("rule_id"), fp.get("evidence")),
                    )
            except Exception as e:
                self.log(f"入库 probe 失败 {url}: {e}", "error", stage)

        new_count = 0
        new_verified: list[dict] = []
        for ep in endpoints:
            try:
                existed = self.db.one("SELECT id FROM endpoints WHERE url=?", (ep["api_base"],))
                self.db.upsert("endpoints", {
                    "target_id": tmap.get(ep.get("target_url")),
                    "url": ep["api_base"], "kind": ep.get("kind", "unknown"),
                    "source": "auto", "auth": ep.get("auth", "none"),
                    "api_base": ep["api_base"],
                    "models": json.dumps(ep.get("models") or [], ensure_ascii=False),
                    "ctx_limit": ep.get("ctx_tokens"),
                    "stream_ok": 0,
                    "tools_ok": 0,
                    "score": ep.get("fp_score", 0),
                    "status": "alive" if ep.get("verified") else "untested",
                    "first_seen": now(),
                    "last_ok": now() if ep.get("verified") else None,
                    "last_checked": now(),
                    "meta": json.dumps({
                        "fp_kind": ep.get("fp_kind"),
                        "protocol": ep.get("protocol"),
                        "note": ep.get("note"),
                        "chat": ep.get("chat"),
                    }, ensure_ascii=False),
                }, ["url"])
                if not existed:
                    new_count += 1
                    if ep.get("verified"):
                        row = self.db.one("SELECT * FROM endpoints WHERE url=?", (ep["api_base"],))
                        if row:
                            new_verified.append(row)
            except Exception as e:
                self.log(f"入库 endpoint 失败 {ep.get('api_base')}: {e}", "error", stage)

        self.stats["new_endpoints"] = new_count
        self.stats["new_verified"] = len(new_verified)
        self.log(f"入库完成，新增端点 {new_count}（其中可用 {len(new_verified)}）", "info", stage)

        # 自动起反代实例
        try:
            self._auto_instances(new_verified)
        except Exception as e:
            self.log(f"自动起实例失败: {e}", "warn", stage)

        return {"new_endpoints": new_count, "new_verified": len(new_verified)}

    def _auto_instances(self, rows: list[dict]) -> None:
        """对新增的可用端点自动起反代实例。"""
        from . import instances as inst
        rt = self.cfg.get("runtime") or {}
        if not rt.get("auto_start_new"):
            return
        cap = int(rt.get("max_instances") or 20)
        running = self.db.one(
            "SELECT COUNT(*) c FROM instances WHERE status='running'")["c"]
        if running >= cap:
            self.log(f"实例已达上限 {cap}，跳过自动创建", "warn", "store")
            return

        started = 0
        for ep in rows:
            if running + started >= cap:
                break
            try:
                proto = "openai"
                try:
                    meta = json.loads(ep.get("meta") or "{}")
                    if meta.get("protocol") == "ollama":
                        proto = "ollama"
                except Exception:
                    pass
                if ep.get("kind") == "ollama":
                    proto = "ollama"

                pr = rt.get("port_range") or [2300, 2400]
                port = inst._free_port(int(pr[0]), int(pr[1]))
                keys = rt.get("default_admin_keys") or []
                iid = self.db.insert("instances", {
                    "endpoint_id": ep["id"], "port": port,
                    "upstream": ep.get("api_base") or ep["url"],
                    "protocols": proto,
                    "admin_keys": keys[0] if keys else "",
                    "status": "stopped", "created_at": now(),
                    "meta": json.dumps({"auto": True, "endpoint_url": ep["url"]},
                                       ensure_ascii=False),
                })
                st = inst.start(self.db, iid, self.cfg)
                if st.get("ok"):
                    started += 1
                    self.log(f"自动起反代 :{port} -> {ep['url']} ({proto})",
                             "info", "store")
                else:
                    self.log(f"自动起反代失败 {ep['url']}: {st.get('error')}",
                             "warn", "store")
            except Exception as e:
                self.log(f"自动起反代异常 {ep.get('url')}: {e}", "warn", "store")

        if started:
            self.stats["auto_instances"] = started

    # ---------- 全流程 ----------
    def run_all(self, on_stage: Callable | None = None) -> dict:
        self.run_id = self.db.start_run()
        t0 = time.time()
        try:
            self.log("=== 开始运行 ===", "info", "start")

            def notify(stage):
                if on_stage:
                    on_stage(stage, self.stats)

            targets = self.stage_collect(); notify("collect")
            probes_all = self.stage_probe(targets); notify("probe")
            kept = self.stage_fingerprint(probes_all); notify("fingerprint")
            eps = self.stage_adapt_verify(kept); notify("adapt")
            self.stage_store(targets, probes_all, eps); notify("store")

            self.stats["elapsed_s"] = round(time.time() - t0, 1)
            self.db.finish_run(self.run_id, "ok", self.stats)
            self.log("=== 运行完成 ===", "info", "done", self.stats)
            return {"ok": True, "run_id": self.run_id, "stats": self.stats}
        except Exception as e:
            self.stats["elapsed_s"] = round(time.time() - t0, 1)
            self.db.finish_run(self.run_id, "failed", self.stats, str(e))
            self.log(f"运行失败: {e}", "error", "done")
            return {"ok": False, "run_id": self.run_id, "error": str(e), "stats": self.stats}
