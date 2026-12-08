# -*- coding: utf-8 -*-
"""六阶段 pipeline 编排。每个阶段可单独跑，失败不阻塞后续。"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

import requests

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

        # FOFA MCP（优先，独立额度 + 翻页免费）
        fmc = c.get("fofa_mcp") or {}
        if fmc.get("enabled") and fmc.get("queries"):
            mcfg = (self.cfg.get("fofa_mcp") or {})
            if mcfg.get("token"):
                from .mcp_collector import collect_mcp
                add(collect_mcp(
                    self.cfg, fmc["queries"],
                    page_size=int(fmc.get("page_size", 100)),
                    max_pages=int(fmc.get("max_pages", 1)),
                    on_log=lambda m, lv="info": self.log(m, lv, stage)))
            else:
                self.log("FOFA MCP 未配置 token，跳过", "warn", stage)

        # IA 指纹日扫（sglang/vllm 等引擎指纹，自带全套测量）
        iac = self.cfg.get("ia_scan") or {}
        if iac.get("enabled"):
            from .ia_scan import run_daily_scan
            res = run_daily_scan(self.cfg, self.db,
                                 on_log=lambda m: self.log(m, "info", stage))
            self.stats["ia_scan"] = res
            self.log(f"IA指纹日扫: 目标 {res.get('targets', 0)} · "
                     f"noauth {res.get('noauth', 0)} · "
                     f"对话验证 {res.get('chat_verified', 0)} · "
                     f"测速 {res.get('with_speed', 0)} · "
                     f"上下文 {res.get('ctx_tested', 0)}", "info", stage)

        # 注册目标专项扫（送试用站，每指纹拉 1 万）
        rsc = self.cfg.get("reg_scan") or {}
        if rsc.get("enabled"):
            from .reg_scan import run_reg_scan
            res = run_reg_scan(self.cfg, self.db,
                               on_log=lambda m: self.log(m, "info", stage))
            self.stats["reg_scan"] = res
            self.log(f"注册目标扫: {res.get('targets', 0)} 目标 · "
                     f"探到注册API {res.get('reg_api_found', 0)} · "
                     f"新增 {res.get('new_targets', 0)}", "info", stage)

        # FOFA 直连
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

    # ---------- ⑩ 自动注册（识别站点 → 自动建号拿 key） ----------
    def stage_register(self) -> list[dict]:
        stage = "register"
        rc = self.cfg.get("auto_register") or {}
        if not rc.get("enabled"):
            self.stats["registered"] = 0
            return []

        from .auto_registrar import AutoRegistrar
        ar = AutoRegistrar(self.cfg, self.db)

        max_new = int(rc.get("max_per_day", 5))
        # auto_register 是新加的高分 kind；兼容老数据里的 register_flow
        rows = self.db.query(
            "SELECT id,url,api_base,kind,meta,COALESCE(registered,0) reg "
            "FROM endpoints "
            "WHERE kind IN ('auto_register','register_flow') AND reg=0 "
            "AND status!='dead' ORDER BY score DESC")
        # auto_register 优先
        rows.sort(key=lambda r: 0 if r["kind"] == "auto_register" else 1)
        candidates = rows[:max_new * 2]
        self.log(f"注册候选 {len(candidates)} 个（今日上限 {max_new}）", "info", stage)

        # ---- 准入预筛：必须有真实可调的注册 API（杜绝营销页/导航站）----
        screened: list[dict] = []
        for ep in candidates:
            url = ep.get("url") or ep.get("api_base") or ""
            if not url:
                continue
            base = url.rstrip("/")
            # 硬标准: 注册端点必须真实存在且接受请求
            reg_ok = False
            reg_mode = ""
            try:
                r = requests.post(base + "/api/auth/register/code", timeout=8,
                                  verify=False, headers=UA,
                                  json={"email": "probe@invalid.invalid"})
                if r.status_code in (200, 204):
                    reg_ok, reg_mode = True, "email_code"
                elif r.status_code == 400 or r.status_code == 422:
                    # 参数校验错 = 端点存在
                    reg_ok, reg_mode = True, "email_code"
            except Exception:
                pass
            if not reg_ok:
                try:
                    r = requests.post(base + "/api/user/register", timeout=8,
                                      verify=False, headers=UA,
                                      json={"username": "probe_x",
                                            "password": "Probe123456!"})
                    if r.status_code in (200, 201, 400, 422):
                        body = (r.text or "")[:500].lower()
                        if "turnstile" not in body and "captcha" not in body:
                            reg_ok, reg_mode = True, "direct"
                except Exception:
                    pass
            if not reg_ok:
                try:
                    r = requests.post(base + "/api/auth/register", timeout=8,
                                      verify=False, headers=UA,
                                      json={"email": "probe@invalid.invalid",
                                            "password": "Probe123456!"})
                    if r.status_code in (200, 201, 422):
                        reg_ok, reg_mode = True, "email_code"
                except Exception:
                    pass
            if reg_ok:
                ep["reg_mode"] = reg_mode
                screened.append(ep)
                self.log(f"预筛通过 {url[:50]}（{reg_mode}）", "info", stage)
            else:
                # 没有注册 API = 不是送额度站，踢掉
                self.db.execute(
                    "UPDATE endpoints SET registered=-1, registered_at=?, "
                    "status='dead' WHERE id=?", (now(), ep["id"]))
                self.log(f"预筛淘汰 {url[:50]}（无注册 API，非送额度站）",
                         "info", stage)
        candidates = screened
        self.log(f"预筛后剩 {len(candidates)} 个（全部有真实注册 API）", "info", stage)

        made: list[dict] = []
        tried: set[int] = set()
        for ep in candidates:
            if len(made) >= max_new:
                break
            url = ep.get("url") or ep.get("api_base")
            if not url or ep["id"] in tried:
                continue
            tried.add(ep["id"])
            self.log(f"尝试注册 {url}", "info", stage)
            try:
                out = ar.register(url, on_log=lambda m: self.log(m, "info", stage))
            except Exception as e:
                self.log(f"注册异常 {url}: {e}", "error", stage)
                out = {"ok": False, "error": str(e)}

            platform = (url or "").split("//")[-1].split("/")[0]
            if out.get("ok") and (out.get("api_key") or out.get("cookies")):
                key = out.get("api_key") or ""

                # ---- 额度类型判定 ----
                QUOTA_TYPE_HINTS = [
                    (r"每日|每天|daily|per\s*day|24\s*h", "periodic", "daily"),
                    (r"每周|weekly|per\s*week", "periodic", "weekly"),
                    (r"每月|monthly|per\s*month|月度", "periodic", "monthly"),
                ]

                def _guess_quota_type(text: str) -> tuple[str, str]:
                    low = (text or "").lower()
                    import re as _re
                    for pat, qt, rp in QUOTA_TYPE_HINTS:
                        if _re.search(pat, low):
                            return qt, rp
                    return "one_time", ""

                site_text = (out.get("test") or {}).get("site_text") or ""
                quota_type, reset_period = _guess_quota_type(site_text)
                if quota_type == "periodic":
                    names = {"daily": "每日重置", "weekly": "每周重置",
                             "monthly": "每月重置"}
                    quota_note = f"周期性额度（{names.get(reset_period, reset_period)}）"
                else:
                    quota_note = "一次性额度（用完自动补号）"

                test = out.get("test") or {}
                models = test.get("model_list") or []
                self.db.upsert("credentials", {
                    "endpoint_id": ep["id"],
                    "platform": platform,
                    "email": out.get("email"),
                    "password": out.get("password"),
                    "api_key": key,
                    "cookies": json.dumps(out.get("cookies") or {},
                                           ensure_ascii=False),
                    "quota": f"{test.get('models', 0)} 模型"
                             + (f" · ctx {test.get('ctx_tokens')}" if test.get("ctx_tokens") else ""),
                    "quota_num": test.get("ctx_tokens"),
                    "quota_type": quota_type,
                    "reset_period": reset_period or None,
                    "note": quota_note,
                    "status": "active" if (key and test.get("chat_ok")) else
                              ("unknown" if key else "unknown"),
                    "source": "auto",
                    "recipe": out.get("mode"),
                    "checked_at": now(),
                    "created_at": now(),
                    "meta": json.dumps({
                        "base": out.get("base") or url,
                        "models": models[:80],
                        "chat_ok": test.get("chat_ok"),
                        "chat_ms": test.get("chat_ms"),
                        "ctx_tokens": test.get("ctx_tokens"),
                        "protocol": "openai",
                        "quota_type": quota_type,
                    }, ensure_ascii=False),
                }, ["platform", "email"])
                self.db.execute(
                    "UPDATE endpoints SET registered=1, registered_at=?, auth=?, "
                    "status='alive', api_base=?, last_ok=?, models=? WHERE id=?",
                    (now(), "apikey" if key else "session",
                     out.get("base") or url, now(),
                     json.dumps(models[:80], ensure_ascii=False), ep["id"]))
                made.append({k: v for k, v in out.items()
                             if k not in ("cookies",)})
                self.log(
                    f"✅ 注册成功 {platform} key={'有' if key else '无'}"
                    f" · {test.get('models', 0)} 模型"
                    f" · 对话{'通' if test.get('chat_ok') else '未过'}"
                    + (f" · ctx~{test.get('ctx_tokens')}" if test.get("ctx_tokens") else ""),
                    "info", stage)
                # 刷新网关，让新凭据立刻入池（同端口 :2399）
                try:
                    import requests as _rq
                    _rq.post("http://127.0.0.1:2399/admin/refresh", timeout=60,
                             headers={"Authorization": "Bearer " +
                                      ((self.cfg.get("gateway") or {}).get("api_key")
                                       or "727828mkW!")})
                    self.log(f"网关已刷新，{platform} 已入池（渠道前缀模型）",
                             "info", stage)
                except Exception:
                    pass
            else:
                err = (out.get("error") or out.get("step") or "未知")[:150]
                self.log(f"注册失败 {url}: {err}", "warn", stage)
                self.db.execute(
                    "UPDATE endpoints SET registered=-1, registered_at=? WHERE id=?",
                    (now(), ep["id"]))

        self.stats["registered"] = len(made)
        self.stats["register_ok"] = len(made)
        return made

    def _instance_for_credential(self, platform: str, out: dict) -> None:
        """注册拿到 key 的站，直接当网关上游用（无需本地反代）。"""
        # 网关 discover 会从 credentials 表自动捞 active 且有 key 的
        # 这里只需要保证 api_base 正确写进 endpoints
        try:
            import requests as _rq
            _rq.post("http://127.0.0.1:2399/admin/refresh", timeout=30,
                     headers={"Authorization": "Bearer " +
                              ((self.cfg.get("gateway") or {}).get("api_key")
                               or "727828mkW!")})
            self.log(f"网关已刷新，{platform} 上游已入池", "info", "register")
        except Exception:
            pass

    # ---------- ⑪ 保活巡检（端点复测 + 凭据余额 + 实例拉活） ----------
    def stage_reap(self) -> dict:
        stage = "reap"
        from . import adapters as ad

        # 1. 实例拉活
        revived = 0
        try:
            from . import instances as inst
            rt = self.cfg.get("runtime") or {}
            rows = self.db.query(
                "SELECT id,port,pid,status,upstream FROM instances")
            for r in rows:
                alive = inst.is_alive(int(r.get("pid") or 0))
                if r["status"] == "running" and not alive:
                    if rt.get("auto_restart", True):
                        st = inst.start(self.db, r["id"], self.cfg)
                        if st.get("ok"):
                            revived += 1
                            self.log(f"实例 :{r['port']} 已自动拉活", "warn", stage)
                    else:
                        self.db.execute(
                            "UPDATE instances SET status='stopped', pid=NULL WHERE id=?",
                            (r["id"],))
                        self.log(f"实例 :{r['port']} 挂了（不自动重启）", "warn", stage)
        except Exception as e:
            self.log(f"巡检实例异常: {e}", "error", stage)

        # 2. alive 端点抽查复测（最多 30 个，优先最近没查的）
        checked = dead = 0
        rows = self.db.query(
            "SELECT id,api_base,url,kind,models,meta,fail_count FROM endpoints "
            "WHERE status='alive' AND last_ok IS NOT NULL "
            "ORDER BY COALESCE(last_checked,'') ASC LIMIT 30")
        for ep in rows:
            try:
                models = json.loads(ep.get("models") or "[]")
            except Exception:
                models = []
            if not models:
                continue
            meta = {}
            try:
                meta = json.loads(ep.get("meta") or "{}")
            except Exception:
                pass
            proto = meta.get("protocol") or ("ollama" if ep["kind"] == "ollama" else "openai")
            res = ad.chat_test(ep.get("api_base") or ep["url"], models[0],
                               protocol=proto, timeout=60)
            checked += 1
            ok = bool(res.get("ok"))
            fails = int(ep.get("fail_count") or 0)
            if ok:
                self.db.execute(
                    "UPDATE endpoints SET status='alive', fail_count=0, "
                    "last_ok=?, last_checked=? WHERE id=?",
                    (now(), now(), ep["id"]))
            else:
                fails += 1
                dead += 1
                status = "dead" if fails >= 3 else "degraded"
                self.db.execute(
                    "UPDATE endpoints SET status=?, fail_count=?, last_checked=? WHERE id=?",
                    (status, fails, now(), ep["id"]))
                self.log(f"端点失联 {ep['url']} 连败 {fails} 次", "warn", stage)

        # 3. 凭据有效性（有 key 的调 /v1/models）
        cred_ok = cred_bad = 0
        exhausted: list[dict] = []
        for cr in self.db.query(
                "SELECT c.id,c.api_key,c.platform,e.api_base FROM credentials c "
                "LEFT JOIN endpoints e ON e.id=c.endpoint_id "
                "WHERE c.api_key IS NOT NULL AND c.api_key!='' "
                "AND c.status IN ('active','unknown') LIMIT 20"):
            base = (cr.get("api_base") or "").rstrip("/")
            if not base:
                continue
            try:
                r = requests.get(base + "/v1/models",
                                 headers={"Authorization": f"Bearer {cr['api_key']}"},
                                 timeout=20, verify=False)
                if r.status_code == 200:
                    cred_ok += 1
                    self.db.execute(
                        "UPDATE credentials SET status='active', checked_at=? WHERE id=?",
                        (now(), cr["id"]))
                elif r.status_code in (401, 403):
                    cred_bad += 1
                    self.db.execute(
                        "UPDATE credentials SET status='invalid', checked_at=? WHERE id=?",
                        (now(), cr["id"]))
                    self.log(f"凭据失效 {cr['platform']}", "warn", stage)
                elif r.status_code in (402, 429):
                    self.db.execute(
                        "UPDATE credentials SET status='exhausted', checked_at=? WHERE id=?",
                        (now(), cr["id"]))
                    exhausted.append(dict(cr))
                    self.log(f"凭据额度耗尽 {cr['platform']}（402/429）→ 待补号",
                             "warn", stage)
                    try:
                        from . import knowledge
                        knowledge.on_sched_lesson(
                            f"额度耗尽（{cr['platform']}，{r.status_code}）",
                            f"凭据 {cr['platform']} 返回 {r.status_code}，"
                            f"quota_type={cr.get('quota_type')}",
                            "触发自动补号；周期性额度等重置后复活")
                    except Exception:
                        pass
                else:
                    self.db.execute(
                        "UPDATE credentials SET status='unknown', checked_at=? WHERE id=?",
                        (now(), cr["id"]))
            except Exception:
                pass

        # 4. 额度耗尽自动补号
        reup = 0
        if exhausted:
            rc2 = self.cfg.get("auto_register") or {}
            if rc2.get("reup_on_exhausted", True):
                self.log(f"{len(exhausted)} 个凭据额度耗尽，尝试自动补号", "info", stage)
                from .auto_registrar import AutoRegistrar
                ar = AutoRegistrar(self.cfg, self.db)
                for cr in exhausted[:3]:
                    platform = cr["platform"]
                    ep = self.db.one(
                        "SELECT url, api_base FROM endpoints WHERE url LIKE ? "
                        "ORDER BY id DESC LIMIT 1", (f"%{platform}%",))
                    target = (ep or {}).get("api_base") or \
                             (ep or {}).get("url") or f"https://{platform}"
                    try:
                        out = ar.register(target,
                                          on_log=lambda m: self.log(m, "info", stage))
                        if out.get("ok") and out.get("api_key"):
                            test = out.get("test") or {}
                            site_text = (test.get("site_text") or "")
                            qtype, rperiod = "one_time", ""
                            import re as _re
                            for pat, qt, rp in [
                                (r"每日|每天|daily|per\s*day", "periodic", "daily"),
                                (r"每周|weekly", "periodic", "weekly"),
                                (r"每月|monthly", "periodic", "monthly"),
                            ]:
                                if _re.search(pat, site_text.lower()):
                                    qtype, rperiod = qt, rp
                                    break
                            note = (f"周期性额度（{'每日' if rperiod == 'daily' else rperiod}重置）"
                                    if qtype == "periodic" else "一次性额度（补号）")
                            self.db.upsert("credentials", {
                                "platform": platform,
                                "email": out.get("email"),
                                "password": out.get("password"),
                                "api_key": out.get("api_key"),
                                "quota": f"{test.get('models', 0)} 模型",
                                "quota_num": test.get("ctx_tokens"),
                                "quota_type": qtype,
                                "reset_period": rperiod or None,
                                "note": note,
                                "status": "active",
                                "source": "reup",
                                "recipe": out.get("mode"),
                                "checked_at": now(), "created_at": now(),
                                "meta": json.dumps({"base": target,
                                                    "models": (test.get("model_list") or [])[:80],
                                                    "protocol": "openai",
                                                    "quota_type": qtype},
                                                   ensure_ascii=False),
                            }, ["platform", "email"])
                            reup += 1
                            self.log(f"✅ 补号成功 {platform} {out.get('email')}",
                                     "info", stage)
                        else:
                            self.log(f"补号失败 {platform}: {(out.get('error') or '')[:100]}",
                                     "warn", stage)
                    except Exception as e:
                        self.log(f"补号异常 {platform}: {e}", "warn", stage)
                try:
                    requests.post("http://127.0.0.1:2399/admin/refresh", timeout=60,
                                  headers={"Authorization": "Bearer " +
                                           ((self.cfg.get("gateway") or {}).get("api_key")
                                            or "727828mkW!")})
                except Exception:
                    pass

        out = {
            "instances_revived": revived,
            "endpoints_checked": checked,
            "endpoints_dead": dead,
            "creds_ok": cred_ok,
            "creds_bad": cred_bad,
        }
        self.stats.update(out)
        self.log(f"巡检完成 {json.dumps(out, ensure_ascii=False)}", "info", stage)
        return out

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
            registered = self.stage_register(); notify("register")
            self.stage_reap(); notify("reap")

            self.stats["elapsed_s"] = round(time.time() - t0, 1)
            self.db.finish_run(self.run_id, "ok", self.stats)
            self.log("=== 运行完成 ===", "info", "done", self.stats)
            return {"ok": True, "run_id": self.run_id, "stats": self.stats,
                    "registered": registered}
        except Exception as e:
            self.stats["elapsed_s"] = round(time.time() - t0, 1)
            self.db.finish_run(self.run_id, "failed", self.stats, str(e))
            self.log(f"运行失败: {e}", "error", "done")
            return {"ok": False, "run_id": self.run_id, "error": str(e), "stats": self.stats}
