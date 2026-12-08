# -*- coding: utf-8 -*-
"""Agent 工具集：把平台能力暴露给 AI。

所有工具都是薄封装，实际逻辑还在原模块里，避免双份实现。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import requests

from . import agent
from .agent import tool

ROOT = Path(__file__).resolve().parent.parent


def register(ctx: dict) -> None:
    """ctx 里要有 db / cfg / cfgmod / pipeline / instances / adapters"""
    db = ctx["db"]
    get_cfg = ctx["get_cfg"]
    cfgmod = ctx["cfgmod"]
    ROOT = ctx["root"]

    # ==========================================================
    # 只读
    # ==========================================================
    @tool("get_stats", "获取平台统计：目标数/存活/端点/可用/反代实例数", {}, readonly=True)
    def _get_stats():
        def n(sql):
            r = db.one(sql)
            return list(r.values())[0] if r else 0
        return {
            "ok": True,
            "targets": n("SELECT COUNT(*) FROM targets"),
            "probes": n("SELECT COUNT(*) FROM probes"),
            "alive": n("SELECT COUNT(*) FROM probes WHERE ok=1"),
            "fingerprints": n("SELECT COUNT(*) FROM fingerprints"),
            "endpoints": n("SELECT COUNT(*) FROM endpoints"),
            "endpoints_alive": n("SELECT COUNT(*) FROM endpoints WHERE status='alive'"),
            "endpoints_verified": n("SELECT COUNT(*) FROM endpoints WHERE last_ok IS NOT NULL"),
            "instances_running": n("SELECT COUNT(*) FROM instances WHERE status='running'"),
            "runs": n("SELECT COUNT(*) FROM runs"),
            "by_kind": db.query("SELECT kind, COUNT(*) n FROM endpoints GROUP BY kind ORDER BY n DESC"),
        }

    @tool("get_config", "读取平台配置。可传 path 只读某个键，如 schedule.cron", 
          {"path": "点分路径，可选"})
    def _get_config(path: str = ""):
        cfg = get_cfg()
        if path:
            cur: Any = cfg
            for p in path.split("."):
                if not isinstance(cur, dict) or p not in cur:
                    return {"ok": False, "error": f"键不存在: {path}"}
                cur = cur[p]
            return {"ok": True, "path": path, "value": cur}
        # 脱敏
        def mask(o):
            if isinstance(o, dict):
                out = {}
                for k, v in o.items():
                    if k.startswith("_"):
                        continue
                    if any(s in k.lower() for s in ("secret", "key", "token", "password")) \
                            and isinstance(v, str) and len(v) > 6:
                        out[k] = v[:4] + "***" + v[-3:]
                    else:
                        out[k] = mask(v)
                return out
            if isinstance(o, list):
                return [mask(x) for x in o]
            return o
        return {"ok": True, "config": mask(cfg)}

    @tool("list_endpoints", "列出端点。可按 kind/status 过滤，默认只列可用的",
          {"kind": "可选 openai_compat/ollama/register_flow/...",
           "status": "可选 alive/untested/dead", "limit": "默认 30"})
    def _list_endpoints(kind: str = "", status: str = "", limit: int = 30):
        sql = "SELECT id,url,kind,api_base,auth,models,status,score,last_ok,meta FROM endpoints WHERE 1=1"
        params: list[Any] = []
        if kind:
            sql += " AND kind=?"; params.append(kind)
        if status:
            sql += " AND status=?"; params.append(status)
        sql += " ORDER BY score DESC LIMIT ?"; params.append(int(limit))
        rows = db.query(sql, params)
        for r in rows:
            try:
                r["models"] = json.loads(r.get("models") or "[]")
            except Exception:
                r["models"] = []
            try:
                m = json.loads(r.get("meta") or "{}")
                r["protocol"] = m.get("protocol")
            except Exception:
                r["protocol"] = None
            r.pop("meta", None)
        return {"ok": True, "count": len(rows), "items": rows}

    @tool("list_instances", "列出反代实例及运行状态", {}, readonly=True)
    def _list_instances():
        from . import instances as inst
        rows = db.query(
            "SELECT i.id,i.port,i.upstream,i.protocols,i.status,i.pid,"
            "e.url AS endpoint_url FROM instances i "
            "LEFT JOIN endpoints e ON e.id=i.endpoint_id ORDER BY i.id DESC")
        for r in rows:
            r["alive"] = inst.is_alive(int(r.get("pid") or 0))
        return {"ok": True, "count": len(rows), "items": rows}

    @tool("get_logs", "读取运行日志。可按 stage/level 过滤",
          {"stage": "可选 collect/probe/fingerprint/adapt/store/done",
           "level": "可选 info/warn/error", "limit": "默认 50"})
    def _get_logs(stage: str = "", level: str = "", limit: int = 50):
        sql = "SELECT ts,stage,level,msg FROM events WHERE 1=1"
        params: list[Any] = []
        if stage:
            sql += " AND stage=?"; params.append(stage)
        if level:
            sql += " AND level=?"; params.append(level)
        sql += " ORDER BY id DESC LIMIT ?"; params.append(int(limit))
        return {"ok": True, "items": db.query(sql, params)}

    @tool("list_runs", "列出历史运行记录", {"limit": "默认 10"}, readonly=True)
    def _list_runs(limit: int = 10):
        rows = db.query(
            "SELECT id,started_at,finished_at,status,stats FROM runs ORDER BY id DESC LIMIT ?",
            (int(limit),))
        for r in rows:
            try:
                r["stats"] = json.loads(r.get("stats") or "{}")
            except Exception:
                pass
        return {"ok": True, "items": rows}

    @tool("read_kb", "读取知识库文件", {"path": "如 INDEX.md 或 context/SESSION.md"})
    def _read_kb(path: str = "INDEX.md"):
        kb = (ROOT / "kb").resolve()
        p = (kb / path).resolve()
        if not str(p).startswith(str(kb)) or not p.is_file():
            return {"ok": False, "error": "文件不存在"}
        return {"ok": True, "path": path, "content": p.read_text(encoding="utf-8")}

    @tool("list_kb", "列出知识库所有文件", {}, readonly=True)
    def _list_kb():
        kb = ROOT / "kb"
        out = []
        if kb.exists():
            for f in sorted(kb.rglob("*")):
                if f.is_file():
                    out.append(str(f.relative_to(kb)).replace("\\", "/"))
        return {"ok": True, "files": out}

    @tool("list_rules", "列指纹规则文件", {}, readonly=True)
    def _list_rules():
        d = ROOT / (get_cfg().get("fingerprint", {}).get("rules_dir") or "rules")
        return {"ok": True, "files": [f.name for f in sorted(d.glob("*.y*ml"))]}

    @tool("read_rules", "读取指纹规则文件内容", {"file": "如 default.yaml"})
    def _read_rules(file: str = "default.yaml"):
        d = ROOT / (get_cfg().get("fingerprint", {}).get("rules_dir") or "rules")
        p = (d / file).resolve()
        if not str(p).startswith(str(d.resolve())) or not p.is_file():
            return {"ok": False, "error": "文件不存在"}
        return {"ok": True, "file": file, "yaml": p.read_text(encoding="utf-8")}

    @tool("test_fingerprint", "用给定上下文测试指纹规则命中情况",
          {"title": "页面标题", "body": "页面内容", "url": "可选", "server": "可选"})
    def _test_fp(title: str = "", body: str = "", url: str = "", server: str = ""):
        pl = ctx["pipeline"]
        return {"ok": True, "result": pl.fp.classify({
            "url": url, "path": url, "title": title, "body": body,
            "server": server, "status": 200, "headers": {},
        })}

    @tool("list_recipes", "列出注册配方", {}, readonly=True)
    def _list_recipes():
        from .registrar import load_recipes
        return {"ok": True, "items": [
            {"file": r.get("_file"), "site": r.get("site"),
             "steps": len(r.get("steps") or [])}
            for r in load_recipes()]}

    @tool("captcha_status", "查看打码通道配置和可用性", {}, readonly=True)
    def _captcha_status():
        from .captcha import CaptchaSolver
        c = get_cfg().get("captcha") or {}
        return {"ok": True, "provider": c.get("provider"),
                "available": CaptchaSolver(c).available()}

    @tool("mail_status", "查看邮箱池可用通道", {}, readonly=True)
    def _mail_status():
        from .mailpool import MailPool
        m = MailPool(get_cfg().get("register", {}).get("mail") or {})
        return {"ok": True, "available": m.available()}

    @tool("list_sessions", "列出 Agent 历史会话", {}, readonly=True)
    def _list_sessions():
        return {"ok": True, "items": agent.list_sessions()}

    # ==========================================================
    # 写操作
    # ==========================================================
    @tool("set_config", "修改配置项（点分路径）。改完自动热重载",
          {"path": "如 schedule.cron", "value": "新值（JSON 类型）"})
    def _set_config(path: str = "", value: Any = None):
        if not path:
            return {"ok": False, "error": "path 必填"}
        cfg = get_cfg()
        old = None
        cur: Any = cfg
        for p in path.split(".")[:-1]:
            if isinstance(cur, dict):
                cur = cur.setdefault(p, {})
        last = path.split(".")[-1]
        if isinstance(cur, dict):
            old = cur.get(last)
        cfgmod.set_(cfg, path, value)
        cfgmod.save(cfg)
        ctx["reload_cfg"]()
        return {"ok": True, "path": path, "old": old, "new": value}

    @tool("write_rules", "覆盖写入指纹规则文件（热重载）",
          {"file": "如 default.yaml", "yaml": "完整 YAML 内容"})
    def _write_rules(file: str = "", yaml: str = ""):
        import yaml as _y
        try:
            _y.safe_load(yaml)
        except Exception as e:
            return {"ok": False, "error": f"YAML 语法错误: {e}"}
        d = ROOT / (get_cfg().get("fingerprint", {}).get("rules_dir") or "rules")
        p = (d / file).resolve()
        if not str(p).startswith(str(d.resolve())):
            return {"ok": False, "error": "非法路径"}
        p.write_text(yaml, encoding="utf-8")
        ctx["pipeline"].fp.ruleset.load(force=True)
        return {"ok": True, "file": file,
                "rules_loaded": len(ctx["pipeline"].fp.ruleset.rules)}

    @tool("write_kb", "写入知识库文件", {"path": "如 findings/2026-12-08.md",
                                     "content": "完整内容"})
    def _write_kb(path: str = "", content: str = ""):
        kb = (ROOT / "kb").resolve()
        p = (kb / path).resolve()
        if not str(p).startswith(str(kb)):
            return {"ok": False, "error": "非法路径"}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return {"ok": True, "path": path, "bytes": len(content)}

    @tool("write_recipe", "写入注册配方", {"file": "如 mysite.yaml", "yaml": "完整 YAML"})
    def _write_recipe(file: str = "", yaml: str = ""):
        import yaml as _y
        try:
            doc = _y.safe_load(yaml) or {}
        except Exception as e:
            return {"ok": False, "error": f"YAML 语法错误: {e}"}
        if not doc.get("site"):
            return {"ok": False, "error": "缺少 site 字段"}
        from .registrar import RECIPE_DIR
        RECIPE_DIR.mkdir(parents=True, exist_ok=True)
        p = (RECIPE_DIR / file).resolve()
        if not str(p).startswith(str(RECIPE_DIR.resolve())):
            return {"ok": False, "error": "非法路径"}
        p.write_text(yaml, encoding="utf-8")
        return {"ok": True, "file": file}

    @tool("run_scan", "立即跑一轮完整扫描（采集→探活→指纹→适配→验证→入库）。"
                      "会消耗 FOFA 额度（每查询每页 1 次）", {})
    def _run_scan():
        pl = ctx["pipeline"]
        pl.cfg = get_cfg()
        res = pl.run_all()
        return res

    @tool("run_stage", "单独跑某个阶段",
          {"stage": "collect / probe"})
    def _run_stage(stage: str = "collect"):
        pl = ctx["pipeline"]
        pl.cfg = get_cfg()
        pl.run_id = db.start_run()
        if stage == "collect":
            t = pl.stage_collect()
            db.finish_run(pl.run_id, "ok", pl.stats)
            return {"ok": True, "collected": len(t)}
        if stage == "probe":
            rows = db.query("SELECT url,host,ip,port,scheme,source FROM targets ORDER BY id DESC LIMIT 500")
            alive = pl.stage_probe(rows)
            db.finish_run(pl.run_id, "ok", pl.stats)
            return {"ok": True, "alive": len(alive)}
        return {"ok": False, "error": f"不支持的阶段 {stage}"}

    @tool("start_instance", "给某个端点起反代实例",
          {"endpoint_id": "端点 id", "protocol": "openai/ollama/auto"})
    def _start_instance(endpoint_id: int = 0, protocol: str = "auto"):
        from . import instances as inst
        ep = db.one("SELECT * FROM endpoints WHERE id=?", (int(endpoint_id),))
        if not ep:
            return {"ok": False, "error": "端点不存在"}
        proto = protocol
        if proto == "auto":
            try:
                m = json.loads(ep.get("meta") or "{}")
                proto = "ollama" if m.get("protocol") == "ollama" or ep["kind"] == "ollama" else "openai"
            except Exception:
                proto = "openai"
        rt = get_cfg().get("runtime") or {}
        pr = rt.get("port_range") or [2300, 2400]
        port = inst._free_port(int(pr[0]), int(pr[1]))
        keys = rt.get("default_admin_keys") or []
        iid = db.insert("instances", {
            "endpoint_id": ep["id"], "port": port,
            "upstream": ep.get("api_base") or ep["url"],
            "protocols": proto, "admin_keys": keys[0] if keys else "",
            "status": "stopped", "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "meta": json.dumps({"by": "agent"}, ensure_ascii=False),
        })
        st = inst.start(db, iid, get_cfg())
        return {"ok": st.get("ok"), "instance_id": iid, "port": port,
                "protocol": proto, "detail": st}

    @tool("stop_instance", "停止反代实例", {"instance_id": "实例 id"})
    def _stop_instance(instance_id: int = 0):
        from . import instances as inst
        return inst.stop(db, int(instance_id))

    @tool("recheck_endpoint", "复测端点是否可用（真发一次对话）",
          {"endpoint_id": "端点 id"})
    def _recheck_endpoint(endpoint_id: int = 0):
        from . import adapters as ad
        ep = db.one("SELECT * FROM endpoints WHERE id=?", (int(endpoint_id),))
        if not ep:
            return {"ok": False, "error": "端点不存在"}
        try:
            models = json.loads(ep.get("models") or "[]")
        except Exception:
            models = []
        if not models:
            return {"ok": False, "error": "该端点无模型记录"}
        meta = {}
        try:
            meta = json.loads(ep.get("meta") or "{}")
        except Exception:
            pass
        proto = meta.get("protocol") or ("ollama" if ep["kind"] == "ollama" else "openai")
        res = ad.chat_test(ep.get("api_base") or ep["url"], models[0], protocol=proto)
        db.execute(
            "UPDATE endpoints SET status=?,fail_count=?,last_ok=?,last_checked=? WHERE id=?",
            ("alive" if res.get("ok") else "dead",
             0 if res.get("ok") else (ep.get("fail_count") or 0) + 1,
             time.strftime("%Y-%m-%dT%H:%M:%S") if res.get("ok") else ep.get("last_ok"),
             time.strftime("%Y-%m-%dT%H:%M:%S"), int(endpoint_id)))
        return {"ok": bool(res.get("ok")), "detail": res}

    @tool("chat_endpoint", "直接跟某个端点的模型对话（测试用）",
          {"endpoint_id": "端点 id", "prompt": "提示词",
           "model": "可选，默认第一个模型"})
    def _chat_endpoint(endpoint_id: int = 0, prompt: str = "hi", model: str = ""):
        from . import adapters as ad
        ep = db.one("SELECT * FROM endpoints WHERE id=?", (int(endpoint_id),))
        if not ep:
            return {"ok": False, "error": "端点不存在"}
        try:
            models = json.loads(ep.get("models") or "[]")
        except Exception:
            models = []
        if not models and not model:
            return {"ok": False, "error": "无模型"}
        meta = {}
        try:
            meta = json.loads(ep.get("meta") or "{}")
        except Exception:
            pass
        proto = meta.get("protocol") or ("ollama" if ep["kind"] == "ollama" else "openai")
        m = model or models[0]
        if proto == "ollama":
            r = ad.ollama_chat(ep.get("api_base") or ep["url"], m, prompt=prompt)
        else:
            r = ad.openai_chat(ep.get("api_base") or ep["url"], m, prompt=prompt)
        return r

    @tool("notify_qq", "发 QQ 消息给用户（主动推送）", {"text": "markdown 或纯文本内容"})
    def _notify_qq(text: str = ""):
        from notify.qqbot import QQNotifier
        n = QQNotifier.from_config(get_cfg())
        if not n.targets:
            return {"ok": False, "error": "未配置 QQ 目标"}
        res = n.send_markdown(text)
        return {"ok": any(r.get("ok") for r in res), "results": res}

    @tool("list_credentials", "列出注册拿到的账号/凭据（平台/邮箱/key/额度类型/余额/状态）",
          {"status": "可选 active/invalid/exhausted/unknown", "limit": "默认 30"},
          readonly=True)
    def _list_credentials(status: str = "", limit: int = 30):
        sql = ("SELECT c.id,c.platform,c.email,c.quota,c.quota_num,c.quota_type,"
               "c.reset_period,c.note,c.status,c.created_at,c.checked_at "
               "FROM credentials c WHERE 1=1")
        params: list[Any] = []
        if status:
            sql += " AND c.status=?"; params.append(status)
        sql += " ORDER BY c.id DESC LIMIT ?"; params.append(int(limit))
        rows = db.query(sql, params)
        for r in rows:
            if r.get("email"):
                at = r["email"].find("@")
                if at > 2:
                    r["email"] = r["email"][:2] + "***" + r["email"][at:]
        return {"ok": True, "count": len(rows), "items": rows}

    @tool("delete_credential", "删除一条凭据", {"credential_id": "凭据 id"})
    def _delete_credential(credential_id: int = 0):
        db.execute("DELETE FROM credentials WHERE id=?", (int(credential_id),))
        return {"ok": True}

    @tool("check_credential", "验证凭据是否还有效（真调一次 /v1/models）",
          {"credential_id": "凭据 id"})
    def _check_credential(credential_id: int = 0):
        cr = db.one(
            "SELECT c.*, e.api_base FROM credentials c "
            "LEFT JOIN endpoints e ON e.id=c.endpoint_id WHERE c.id=?",
            (int(credential_id),))
        if not cr:
            return {"ok": False, "error": "凭据不存在"}
        base = (cr.get("api_base") or "").rstrip("/")
        if not base:
            return {"ok": False, "error": "无 api_base"}
        try:
            r = requests.get(base + "/v1/models", headers={
                "Authorization": f"Bearer {cr['api_key']}"}, timeout=20, verify=False)
            ok = r.status_code == 200
            status = "active" if ok else ("invalid" if r.status_code in (401, 403) else "unknown")
            db.execute("UPDATE credentials SET status=?, checked_at=? WHERE id=?",
                       (status, time.strftime("%Y-%m-%dT%H:%M:%S"), int(credential_id)))
            return {"ok": ok, "status": status, "http": r.status_code}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @tool("gateway_status", "聚合网关状态（单入口路由 + 上游健康 + 逐上游明细）",
          {"upstreams": "可选 true，返回逐上游 name/type/score/model_count 明细"},
          readonly=True)
    def _gateway_status(upstreams: bool = False):
        try:
            r = requests.get("http://127.0.0.1:2399/health", timeout=8)
            out = {"ok": True, "gateway": r.json()}
            if upstreams:
                r2 = requests.get("http://127.0.0.1:2399/admin/upstreams",
                                  headers={"Authorization": "Bearer " +
                                           (get_cfg().get("gateway") or {}).get("api_key", "727828mkW!")},
                                  timeout=8)
                out["upstream_list"] = r2.json().get("items") or []
            return out
        except Exception as e:
            return {"ok": False, "error": f"网关未运行: {type(e).__name__}"}

    @tool("set_credential_quota_type", "手动标注凭据额度类型",
          {"credential_id": "凭据 id", "quota_type": "one_time/periodic/unlimited",
           "reset_period": "可选 daily/weekly/monthly", "note": "可选备注"})
    def _set_cred_qt(credential_id: int = 0, quota_type: str = "one_time",
                     reset_period: str = "", note: str = ""):
        if quota_type not in ("one_time", "periodic", "unlimited"):
            return {"ok": False, "error": "quota_type 必须是 one_time/periodic/unlimited"}
        db.execute(
            "UPDATE credentials SET quota_type=?, reset_period=?, note=? WHERE id=?",
            (quota_type, reset_period or None, note or None, int(credential_id)))
        return {"ok": True}

    @tool("reap_now", "立即跑保活巡检（实例拉活 + 端点复测 + 凭据验证 + 额度耗尽补号）", {})
    def _reap_now():
        pl = ctx["pipeline"]
        pl.cfg = get_cfg()
        return {"ok": True, "result": pl.stage_reap()}

    @tool("proxy_status", "代理池状态（数量/存活/列表）", {}, readonly=True)
    def _proxy_status():
        from .proxypool import get_pool
        p = get_pool(get_cfg())
        return {"ok": True, **p.status()}

    @tool("proxy_check", "验活全部代理（踢掉死的）", {})
    def _proxy_check():
        from .proxypool import get_pool
        p = get_pool(get_cfg())
        p.load(force=True)
        return {"ok": True, **p.check_all()}

    @tool("proxy_reload", "重新加载代理（静态+订阅接口）", {})
    def _proxy_reload():
        from .proxypool import get_pool
        p = get_pool(get_cfg())
        p.cfg = get_cfg().get("proxies") or {}
        n = p.load(force=True)
        return {"ok": True, "loaded": n}

    @tool("register_endpoint", "对端点自动注册建号拿 key（自动识别站点类型，无需配方；"
                              "遇验证码自动换代理）",
          {"endpoint_id": "端点 id", "url": "直接给 URL 也行",
           "use_proxy": "可选，强制走/不走代理"})
    def _register_endpoint(endpoint_id: int = 0, url: str = "",
                           use_proxy: bool | None = None):
        from .auto_registrar import AutoRegistrar
        target = url
        if not target and endpoint_id:
            ep = db.one("SELECT * FROM endpoints WHERE id=?", (int(endpoint_id),))
            if not ep:
                return {"ok": False, "error": "端点不存在"}
            target = ep.get("api_base") or ep["url"]
        if not target:
            return {"ok": False, "error": "要 endpoint_id 或 url"}
        logs = []
        ar = AutoRegistrar(get_cfg(), db)
        out = ar.register(target, on_log=logs.append, use_proxy=use_proxy)
        out = {k: v for k, v in out.items() if k != "cookies"}
        out["logs"] = logs
        return out

    @tool("mail_create", "开一个临时邮箱（测试邮箱池）", {"provider": "auto/1secmail/mail.tm/temp.tf"})
    def _mail_create(provider: str = "auto"):
        from .mailpool import MailPool
        m = MailPool(get_cfg().get("register", {}).get("mail") or {})
        try:
            box = m.create(provider)
            return {"ok": True, **box.as_dict()}
        except Exception as e:
            return {"ok": False, "error": str(e)}
