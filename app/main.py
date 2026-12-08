# -*- coding: utf-8 -*-
"""WildHunt API 服务。"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config as cfgmod
from .db import DB
from .pipeline import Pipeline

ROOT = cfgmod.ROOT
cfg = cfgmod.load()
db = DB(Path(cfg["_root"]) / (cfg.get("catalog", {}).get("db_path") or "data/wildhunt.db"))
pipeline = Pipeline(cfg, db)
scheduler = BackgroundScheduler(timezone=cfg.get("schedule", {}).get("timezone", "Asia/Shanghai"))

_run_lock = threading.Lock()
_current: dict[str, Any] = {"running": False, "stage": "", "stats": {}}

app = FastAPI(title="WildHunt", version="0.1.0", docs_url="/api/docs")


# ---------------- 鉴权 ----------------
def auth(request: Request):
    token = cfg.get("ui", {}).get("admin_token") or "727828mkW!"
    authz = request.headers.get("authorization") or ""
    bearer = authz.replace("Bearer ", "").strip()
    xkey = (request.headers.get("x-api-key") or "").strip()
    q = request.query_params.get("token") or ""
    if token in (bearer, xkey, q):
        return True
    # 允许同源页面访问（不带 token 的 GET 静态资源）
    if request.method == "GET" and not request.url.path.startswith("/api/"):
        return True
    raise HTTPException(401, "invalid admin token")


# ---------------- 健康 ----------------
@app.get("/health")
def health():
    return {
        "ok": True,
        "version": "0.1.0",
        "running": _current["running"],
        "stage": _current["stage"],
        "scheduler": scheduler.running,
    }


# ---------------- 配置 ----------------
@app.get("/api/config")
def get_config(_=Depends(auth)):
    def mask(v):
        if isinstance(v, str) and len(v) > 12 and any(
                k in v.lower() for k in ("secret", "key", "token")):
            return v[:6] + "***" + v[-4:]
        return v

    def walk(o):
        if isinstance(o, dict):
            return {k: (mask(v) if k in ("app_secret", "key", "admin_token", "admin_keys") else walk(v))
                    for k, v in o.items() if not k.startswith("_")}
        if isinstance(o, list):
            return [walk(x) for x in o]
        return o

    return walk(cfg)


class ConfigPatch(BaseModel):
    patch: dict[str, Any]


@app.post("/api/config")
def patch_config(body: ConfigPatch, _=Depends(auth)):
    for k, v in body.patch.items():
        cfgmod.set_(cfg, k, v)
    cfgmod.save(cfg)
    apply_schedule()
    return {"ok": True}


@app.get("/api/config/raw")
def get_config_raw(_=Depends(auth)):
    return {"path": cfg["_path"], "yaml": Path(cfg["_path"]).read_text(encoding="utf-8")}


class RawBody(BaseModel):
    yaml: str


@app.post("/api/config/raw")
def put_config_raw(body: RawBody, _=Depends(auth)):
    import yaml as _y
    try:
        new = _y.safe_load(body.yaml) or {}
    except Exception as e:
        raise HTTPException(400, f"YAML 解析失败: {e}")
    global cfg
    new["_root"] = cfg["_root"]
    new["_path"] = cfg["_path"]
    cfgmod.save(new)
    cfg = cfgmod.load()
    apply_schedule()
    return {"ok": True}


# ---------------- 运行 ----------------
def _do_run():
    if not _run_lock.acquire(blocking=False):
        return {"ok": False, "error": "已有运行在进行"}
    try:
        _current.update({"running": True, "stage": "start", "stats": {}})
        pipeline.cfg = cfg
        pipeline.db = db

        def on_stage(stage, stats):
            _current["stage"] = stage
            _current["stats"] = dict(stats)

        res = pipeline.run_all(on_stage=on_stage)
        _current.update({"running": False, "stage": "done", "stats": res.get("stats", {})})
        try:
            from notify.qqbot import QQNotifier
            n = QQNotifier.from_config(cfg)
            if n.targets and cfg.get("notify_policy", {}).get("daily_report", True):
                st = res.get("stats", {})
                md = (f"# 打野日报\n\n"
                      f"- 采集 **{st.get('collected', 0)}**\n"
                      f"- 存活 **{st.get('alive', 0)}**\n"
                      f"- 保留 **{st.get('kept', 0)}**\n"
                      f"- 新端点 **{st.get('new_endpoints', 0)}**"
                      f"（可用 {st.get('new_verified', 0)}）\n"
                      f"- 新注册账号 **{st.get('registered', 0)}**\n"
                      f"- 自动反代 **{st.get('auto_instances', 0)}**\n"
                      f"- 巡检: 拉活 {st.get('instances_revived', 0)}"
                      f" / 失联 {st.get('endpoints_dead', 0)}"
                      f" / 凭据失效 {st.get('creds_bad', 0)}\n"
                      f"- 耗时 **{st.get('elapsed_s', 0)}s**\n")
                n.send_markdown(md)
        except Exception:
            pass
        return res
    finally:
        _current["running"] = False
        _run_lock.release()


@app.post("/api/run")
async def run_now(_=Depends(auth)):
    if _current["running"]:
        raise HTTPException(409, "已有运行在进行")
    threading.Thread(target=_do_run, daemon=True).start()
    return {"ok": True, "started": True}


@app.get("/api/run/status")
def run_status(_=Depends(auth)):
    return _current


@app.get("/api/runs")
def list_runs(limit: int = 30, _=Depends(auth)):
    return db.query("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))


# ---------------- 阶段单跑 ----------------
@app.post("/api/stage/{name}")
def run_stage(name: str, _=Depends(auth)):
    if _current["running"]:
        raise HTTPException(409, "已有运行在进行")

    def go():
        with _run_lock:
            _current.update({"running": True, "stage": name})
            try:
                pipeline.run_id = db.start_run()
                if name == "collect":
                    t = pipeline.stage_collect()
                    pipeline.db.finish_run(pipeline.run_id, "ok", pipeline.stats)
                    _current["stats"] = {"collected": len(t)}
                elif name == "probe":
                    rows = db.query("SELECT url,host,ip,port,scheme,source FROM targets ORDER BY id DESC LIMIT 500")
                    alive = pipeline.stage_probe(rows)
                    pipeline.db.finish_run(pipeline.run_id, "ok", pipeline.stats)
                    _current["stats"] = {"alive": len(alive)}
                else:
                    pipeline.db.finish_run(pipeline.run_id, "failed", {}, f"unknown stage {name}")
            finally:
                _current.update({"running": False, "stage": "done"})

    threading.Thread(target=go, daemon=True).start()
    return {"ok": True, "stage": name}


# ---------------- 端点 ----------------
@app.get("/api/endpoints")
def list_endpoints(
    kind: str | None = None, status: str | None = None,
    min_score: float = 0, q: str | None = None,
    limit: int = 200, offset: int = 0, _=Depends(auth),
):
    sql = "SELECT * FROM endpoints WHERE score >= ?"
    params: list[Any] = [min_score]
    if kind:
        sql += " AND kind = ?"; params.append(kind)
    if status:
        sql += " AND status = ?"; params.append(status)
    if q:
        sql += " AND (url LIKE ? OR models LIKE ?)"; params += [f"%{q}%", f"%{q}%"]
    total = db.one(sql.replace("SELECT *", "SELECT COUNT(*) c"), params)["c"]
    sql += " ORDER BY score DESC, id DESC LIMIT ? OFFSET ?"
    params += [limit, offset]
    rows = db.query(sql, params)
    for r in rows:
        try:
            r["models"] = json.loads(r["models"] or "[]")
        except Exception:
            r["models"] = []
    return {"total": total, "items": rows}


@app.get("/api/endpoints/{eid}")
def get_endpoint(eid: int, _=Depends(auth)):
    r = db.one("SELECT * FROM endpoints WHERE id=?", (eid,))
    if not r:
        raise HTTPException(404, "not found")
    try:
        r["models"] = json.loads(r["models"] or "[]")
    except Exception:
        r["models"] = []
    r["checks"] = db.query(
        "SELECT * FROM endpoint_checks WHERE endpoint_id=? ORDER BY id DESC LIMIT 20", (eid,))
    return r


class EndpointPatch(BaseModel):
    status: str | None = None
    score: float | None = None
    meta: dict | None = None


@app.patch("/api/endpoints/{eid}")
def patch_endpoint(eid: int, body: EndpointPatch, _=Depends(auth)):
    sets, params = [], []
    if body.status:
        sets.append("status=?"); params.append(body.status)
    if body.score is not None:
        sets.append("score=?"); params.append(body.score)
    if body.meta is not None:
        sets.append("meta=?"); params.append(json.dumps(body.meta, ensure_ascii=False))
    if not sets:
        return {"ok": True}
    params.append(eid)
    db.execute(f"UPDATE endpoints SET {', '.join(sets)} WHERE id=?", params)
    return {"ok": True}


@app.delete("/api/endpoints/{eid}")
def delete_endpoint(eid: int, _=Depends(auth)):
    db.execute("DELETE FROM endpoints WHERE id=?", (eid,))
    return {"ok": True}


@app.post("/api/endpoints/{eid}/recheck")
def recheck_endpoint(eid: int, _=Depends(auth)):
    from . import adapters as ad
    ep = db.one("SELECT * FROM endpoints WHERE id=?", (eid,))
    if not ep:
        raise HTTPException(404, "not found")
    models = []
    try:
        models = json.loads(ep["models"] or "[]")
    except Exception:
        pass
    if not models:
        return {"ok": False, "error": "无模型记录"}
    res = ad.chat_test(ep["api_base"], models[0])
    db.execute(
        "UPDATE endpoints SET status=?, fail_count=?, last_ok=?, last_checked=? WHERE id=?",
        ("alive" if res.get("ok") else "dead",
         0 if res.get("ok") else (ep.get("fail_count") or 0) + 1,
         time.strftime("%Y-%m-%dT%H:%M:%S") if res.get("ok") else ep.get("last_ok"),
         time.strftime("%Y-%m-%dT%H:%M:%S"), eid),
    )
    db.insert("endpoint_checks", {
        "endpoint_id": eid, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "ok": 1 if res.get("ok") else 0, "ms": res.get("ms"),
        "detail": json.dumps(res, ensure_ascii=False)[:2000],
    })
    return res


# ---------------- 目标 / 指纹 ----------------
@app.get("/api/targets")
def list_targets(limit: int = 100, offset: int = 0, source: str | None = None,
                 _=Depends(auth)):
    sql = "SELECT * FROM targets"
    params: list[Any] = []
    if source:
        sql += " WHERE source=?"; params.append(source)
    total = db.one(sql.replace("SELECT *", "SELECT COUNT(*) c"), params)["c"]
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params += [limit, offset]
    return {"total": total, "items": db.query(sql, params)}


@app.get("/api/fingerprints")
def list_fp(kind: str | None = None, limit: int = 100, _=Depends(auth)):
    sql = ("SELECT f.*, t.url, t.host, t.country FROM fingerprints f "
           "JOIN targets t ON t.id=f.target_id")
    params: list[Any] = []
    if kind:
        sql += " WHERE f.kind=?"; params.append(kind)
    sql += " ORDER BY f.score DESC, f.id DESC LIMIT ?"; params.append(limit)
    return db.query(sql, params)


@app.get("/api/fingerprints/stats")
def fp_stats(_=Depends(auth)):
    return db.query("SELECT kind, COUNT(*) n, AVG(score) avg_score "
                    "FROM fingerprints GROUP BY kind ORDER BY n DESC")


# ---------------- 规则 ----------------
@app.get("/api/rules")
def list_rules(_=Depends(auth)):
    rules_dir = ROOT / (cfg.get("fingerprint", {}).get("rules_dir") or "rules")
    out = []
    for f in sorted(rules_dir.glob("*.y*ml")):
        out.append({"file": f.name, "yaml": f.read_text(encoding="utf-8"),
                    "mtime": f.stat().st_mtime})
    return {"dir": str(rules_dir), "files": out}


class RuleTest(BaseModel):
    url: str = ""
    title: str = ""
    body: str = ""
    server: str = ""
    status: int = 200
    headers: dict[str, str] = {}


@app.post("/api/rules/test")
def test_rules(body: RuleTest, _=Depends(auth)):
    ctx = {"url": body.url, "path": body.url, "title": body.title,
           "body": body.body, "server": body.server, "status": body.status,
           "headers": body.headers}
    return pipeline.fp.classify(ctx)


class RuleFile(BaseModel):
    file: str
    yaml: str


@app.post("/api/rules")
def save_rule_file(body: RuleFile, _=Depends(auth)):
    import yaml as _y
    try:
        _y.safe_load(body.yaml)
    except Exception as e:
        raise HTTPException(400, f"YAML 错误: {e}")
    rules_dir = ROOT / (cfg.get("fingerprint", {}).get("rules_dir") or "rules")
    rules_dir.mkdir(parents=True, exist_ok=True)
    p = rules_dir / body.file
    p.write_text(body.yaml, encoding="utf-8")
    pipeline.fp.ruleset.load(force=True)
    return {"ok": True, "rules": len(pipeline.fp.ruleset.rules)}


# ---------------- 统计 ----------------
@app.get("/api/stats")
def stats(_=Depends(auth)):
    def n(sql, params=()):
        r = db.one(sql, params)
        return list(r.values())[0] if r else 0
    return {
        "targets": n("SELECT COUNT(*) FROM targets"),
        "probes": n("SELECT COUNT(*) FROM probes"),
        "alive": n("SELECT COUNT(*) FROM probes WHERE ok=1"),
        "fingerprints": n("SELECT COUNT(*) FROM fingerprints"),
        "endpoints": n("SELECT COUNT(*) FROM endpoints"),
        "endpoints_alive": n("SELECT COUNT(*) FROM endpoints WHERE status='alive'"),
        "endpoints_verified": n("SELECT COUNT(*) FROM endpoints WHERE last_ok IS NOT NULL"),
        "runs": n("SELECT COUNT(*) FROM runs"),
        "by_kind": db.query("SELECT kind, COUNT(*) n FROM endpoints GROUP BY kind ORDER BY n DESC"),
        "by_country": db.query(
            "SELECT t.country, COUNT(*) n FROM endpoints e "
            "JOIN targets t ON t.id=e.target_id GROUP BY t.country "
            "ORDER BY n DESC LIMIT 15"),
        "trend": db.query(
            "SELECT substr(started_at,1,10) d, COUNT(*) n FROM runs "
            "GROUP BY d ORDER BY d DESC LIMIT 14"),
    }


# ---------------- 日志 ----------------
@app.get("/api/logs")
def logs(limit: int = 200, level: str | None = None, stage: str | None = None,
         run_id: int | None = None, _=Depends(auth)):
    sql = "SELECT * FROM events WHERE 1=1"
    params: list[Any] = []
    if level:
        sql += " AND level=?"; params.append(level)
    if stage:
        sql += " AND stage=?"; params.append(stage)
    if run_id:
        sql += " AND run_id=?"; params.append(run_id)
    sql += " ORDER BY id DESC LIMIT ?"; params.append(limit)
    return db.query(sql, params)


@app.get("/api/agent/config")
def agent_config_get(_=Depends(auth)):
    ac = cfg.get("agent") or {}
    key = ac.get("api_key") or ""
    return {
        "enabled": bool(ac.get("enabled", True)),
        "upstream": ac.get("upstream") or "",
        "model": ac.get("model") or "",
        "protocol": ac.get("protocol") or "openai",
        "api_key": (key[:4] + "***" + key[-3:]) if len(key) > 8 else key,
        "has_key": bool(key),
        "max_tokens": int(ac.get("max_tokens") or 2048),
        "temperature": float(ac.get("temperature", 0.1)),
        "max_steps": int(ac.get("max_steps") or 8),
    }


class AgentConfigBody(BaseModel):
    enabled: bool | None = None
    upstream: str | None = None
    model: str | None = None
    protocol: str | None = None
    api_key: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    max_steps: int | None = None


@app.post("/api/agent/config")
def agent_config_set(body: AgentConfigBody, _=Depends(auth)):
    patch: dict[str, Any] = {}
    for f in ("enabled", "upstream", "model", "protocol", "max_tokens",
              "temperature", "max_steps"):
        v = getattr(body, f)
        if v is not None:
            patch[f"agent.{f}"] = v
    # api_key 单独处理：空字符串或含 *** 视为不修改
    if body.api_key is not None:
        k = body.api_key.strip()
        if k and "***" not in k:
            patch["agent.api_key"] = k
        elif k == "":
            patch["agent.api_key"] = ""
    if not patch:
        return {"ok": True, "changed": 0}
    for k, v in patch.items():
        cfgmod.set_(cfg, k, v)
    cfgmod.save(cfg)
    _reload_cfg()
    return {"ok": True, "changed": len(patch), "keys": list(patch.keys())}


@app.get("/api/agent/models")
def agent_models(upstream: str = "", api_key: str = "", protocol: str = "",
                 _=Depends(auth)):
    """从指定 upstream 拉模型列表，供 UI 下拉选择。"""
    import requests as _rq
    ac = cfg.get("agent") or {}
    up = (upstream or ac.get("upstream") or "").rstrip("/")
    key = api_key or ""
    if not key or "***" in key:
        key = ac.get("api_key") or ""
    proto = protocol or ac.get("protocol") or "openai"
    if not up:
        return {"ok": False, "error": "未填 upstream"}

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    try:
        if proto == "ollama":
            r = _rq.get(up + "/api/tags", timeout=25, headers=headers)
            if r.status_code != 200:
                return {"ok": False, "error": f"{r.status_code}: {(r.text or '')[:200]}"}
            d = r.json()
            models = [m.get("name") for m in (d.get("models") or [])
                      if isinstance(m, dict) and m.get("name")]
            return {"ok": True, "protocol": "ollama", "models": models}
        # openai
        base = up if up.endswith("/v1") else up + "/v1"
        r = _rq.get(base + "/models", timeout=25, headers=headers)
        if r.status_code != 200:
            return {"ok": False, "error": f"{r.status_code}: {(r.text or '')[:200]}"}
        d = r.json()
        models = [m.get("id") for m in (d.get("data") or [])
                  if isinstance(m, dict) and m.get("id")]
        return {"ok": True, "protocol": "openai", "models": models}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class AgentTestBody(BaseModel):
    upstream: str = ""
    model: str = ""
    protocol: str = ""
    api_key: str = ""


@app.post("/api/agent/test")
def agent_test(body: AgentTestBody, _=Depends(auth)):
    """用给定配置发一次最小请求，验证连通 + 是否会输出工具块。"""
    from . import agent as ag
    ac = dict(cfg.get("agent") or {})
    if body.upstream:
        ac["upstream"] = body.upstream
    if body.model:
        ac["model"] = body.model
    if body.protocol:
        ac["protocol"] = body.protocol
    if body.api_key and "***" not in body.api_key:
        ac["api_key"] = body.api_key
    tmp = {"agent": ac}

    probe = (
        "你有工具 get_stats(无参数)。想调用时输出：\n"
        '```tool\n{"name": "get_stats", "args": {}}\n```\n'
        "现在查一下统计。只输出 tool 块。"
    )
    t0 = time.time()
    r = ag._call_llm(tmp, [{"role": "user", "content": probe}], timeout=120)
    ms = int((time.time() - t0) * 1000)
    if not r.get("ok"):
        return {"ok": False, "ms": ms, "error": r.get("error")}

    content = r.get("content") or ""
    blocks = ag.parse_tool_blocks(content)
    supports_tools = any(b.get("name") for b in blocks)
    return {
        "ok": True, "ms": ms,
        "supports_tools": supports_tools,
        "reply": content[:600],
        "parsed_tools": blocks,
        "verdict": "可以用作 Agent 大脑" if supports_tools
                   else "能连通，但不会输出工具块（不适合当 Agent）",
    }


@app.get("/api/proxies/status")
def proxy_status(_=Depends(auth)):
    from .proxypool import get_pool
    return get_pool(cfg).status()


@app.post("/api/proxies/check")
def proxy_check(_=Depends(auth)):
    from .proxypool import get_pool
    p = get_pool(cfg)
    return {**p.check_all(), "items": p.status()["proxies"]}


@app.post("/api/proxies/reload")
def proxy_reload(_=Depends(auth)):
    from .proxypool import get_pool
    p = get_pool(cfg)
    p.cfg = cfg.get("proxies") or {}
    n = p.load(force=True)
    return {"ok": True, "loaded": n, **p.status()}


class ProxyTestBody(BaseModel):
    url: str
    timeout: int = 10


@app.post("/api/proxies/test")
def proxy_test(body: ProxyTestBody, _=Depends(auth)):
    import requests as _rq
    t0 = time.time()
    try:
        r = _rq.get("http://www.gstatic.com/generate_204",
                    proxies={"http": body.url, "https": body.url},
                    timeout=body.timeout)
        return {"ok": r.status_code in (200, 204),
                "status": r.status_code,
                "ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "ms": int((time.time() - t0) * 1000)}


# ---------------- Goal 模式 ----------------
@app.get("/api/goals")
def goals_list(_=Depends(auth)):
    from . import goal as goalmod
    return {"items": goalmod.list_goals()}


class GoalCreate(BaseModel):
    desc: str
    budget_steps: int = 40
    budget_minutes: int = 30


@app.post("/api/goals")
def goal_create(body: GoalCreate, _=Depends(auth)):
    from . import goal as goalmod
    g = goalmod.new_goal(body.desc, body.budget_steps, body.budget_minutes)
    # 后台跑起来
    _ensure_agent_tools()
    from . import agent as ag

    def runner():
        goalmod.run_goal(cfg, g, lambda c, s, m: ag.run_turn(c, s, m))

    threading.Thread(target=runner, daemon=True).start()
    return {"ok": True, "goal": {"id": g["id"], "desc": g["desc"],
                                 "state": g["state"]}}


@app.get("/api/goals/{gid}")
def goal_get(gid: str, _=Depends(auth)):
    from . import goal as goalmod
    g = goalmod.load(gid)
    if not g:
        raise HTTPException(404, "not found")
    return g


@app.post("/api/goals/{gid}/stop")
def goal_stop(gid: str, _=Depends(auth)):
    from . import goal as goalmod
    g = goalmod.load(gid)
    if not g:
        raise HTTPException(404, "not found")
    return {"ok": True, **goalmod.stop(g)}


@app.post("/api/goals/{gid}/resume")
def goal_resume(gid: str, _=Depends(auth)):
    from . import goal as goalmod
    g = goalmod.load(gid)
    if not g:
        raise HTTPException(404, "not found")
    if goalmod.is_running(gid):
        return {"ok": False, "error": "已在运行"}
    g["state"] = "running"
    g["budget"]["started_at"] = time.time()
    goalmod.save(g)
    _ensure_agent_tools()
    from . import agent as ag

    def runner():
        goalmod.run_goal(cfg, g, lambda c, s, m: ag.run_turn(c, s, m))

    threading.Thread(target=runner, daemon=True).start()
    return {"ok": True, "id": gid}


# ---------------- AI 管理 Agent ----------------
_agent_tools_ready = False


def _ensure_agent_tools():
    global _agent_tools_ready
    if _agent_tools_ready:
        return
    from . import agent_tools, goal as goalmod
    agent_tools.register({
        "db": db,
        "get_cfg": lambda: cfg,
        "cfgmod": cfgmod,
        "root": ROOT,
        "pipeline": pipeline,
        "reload_cfg": _reload_cfg,
    })
    goalmod.goal_tools({
        "get_cfg": lambda: cfg,
        "db": db,
        "root": ROOT,
    })
    _agent_tools_ready = True


def _reload_cfg():
    global cfg
    cfg = cfgmod.load()
    pipeline.cfg = cfg
    apply_schedule()


@app.get("/api/agent/sessions")
def agent_sessions(_=Depends(auth)):
    from . import agent
    return {"items": agent.list_sessions()}


class AgentNew(BaseModel):
    title: str = "新会话"


@app.post("/api/agent/sessions")
def agent_new(body: AgentNew, _=Depends(auth)):
    from . import agent
    s = agent.new_session(body.title)
    return {"ok": True, "session": s}


@app.get("/api/agent/sessions/{sid}")
def agent_get(sid: str, _=Depends(auth)):
    from . import agent
    s = agent.load_session(sid)
    if not s:
        raise HTTPException(404, "会话不存在")
    return s


@app.delete("/api/agent/sessions/{sid}")
def agent_del(sid: str, _=Depends(auth)):
    from . import agent
    return {"ok": agent.delete_session(sid)}


class AgentChat(BaseModel):
    message: str
    session_id: str | None = None
    max_steps: int = 8


@app.post("/api/agent/chat")
def agent_chat(body: AgentChat, _=Depends(auth)):
    from . import agent
    _ensure_agent_tools()
    if body.session_id:
        sess = agent.load_session(body.session_id)
        if not sess:
            sess = agent.new_session(body.message[:30])
    else:
        sess = agent.new_session(body.message[:30])
    res = agent.run_turn(cfg, sess, body.message, max_steps=body.max_steps)
    res["session_id"] = sess["id"]
    return res


@app.post("/api/agent/chat/stream")
async def agent_chat_stream(body: AgentChat, _=Depends(auth)):
    """SSE 流式返回思考/工具调用/最终回复。"""
    from fastapi.responses import StreamingResponse
    import asyncio
    from . import agent
    _ensure_agent_tools()

    if body.session_id:
        sess = agent.load_session(body.session_id)
        if not sess:
            sess = agent.new_session(body.message[:30])
    else:
        sess = agent.new_session(body.message[:30])

    events: list[dict] = []
    done = {"v": False, "res": None}

    def worker():
        try:
            def on_event(ev):
                events.append(ev)
            r = agent.run_turn(cfg, sess, body.message, on_event=on_event,
                               max_steps=body.max_steps)
            r["session_id"] = sess["id"]
            done["res"] = r
        except Exception as e:
            done["res"] = {"ok": False, "error": f"{type(e).__name__}: {e}",
                           "session_id": sess["id"]}
        finally:
            done["v"] = True

    import threading
    threading.Thread(target=worker, daemon=True).start()

    async def gen():
        sent = 0
        while True:
            while sent < len(events):
                ev = events[sent]
                sent += 1
                yield ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
            if done["v"] and sent >= len(events):
                yield ("data: " + json.dumps({"type": "done", "result": done["res"]},
                                             ensure_ascii=False) + "\n\n").encode()
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/agent/tools")
def agent_tools(_=Depends(auth)):
    _ensure_agent_tools()
    from . import agent
    return {"items": [
        {"name": t["name"], "desc": t["desc"],
         "params": list((t["params"] or {}).keys()),
         "readonly": t["readonly"]}
        for t in agent.TOOLS.values()
    ]}


@app.get("/api/agent/context")
def agent_context(_=Depends(auth)):
    from . import agent
    return {"path": str(agent.CONTEXT_FILE),
            "exists": agent.CONTEXT_FILE.exists(),
            "content": agent.CONTEXT_FILE.read_text(encoding="utf-8")
            if agent.CONTEXT_FILE.exists() else ""}


class ContextWrite(BaseModel):
    content: str


@app.post("/api/agent/context")
def agent_context_write(body: ContextWrite, _=Depends(auth)):
    from . import agent
    agent.CONTEXT_FILE.parent.mkdir(parents=True, exist_ok=True)
    agent.CONTEXT_FILE.write_text(body.content, encoding="utf-8")
    return {"ok": True, "bytes": len(body.content)}


# ---------------- 注册机 ----------------
@app.get("/api/mail/providers")
def mail_providers(_=Depends(auth)):
    from .mailpool import MailPool
    m = MailPool(cfg.get("register", {}).get("mail") or {})
    return {"available": m.available(),
            "all": ["mail.tm", "1secmail", "temp.tf"],
            "config": (cfg.get("register", {}).get("mail") or {})}


class MailCreate(BaseModel):
    provider: str = "auto"


@app.post("/api/mail/create")
def mail_create(body: MailCreate, _=Depends(auth)):
    from .mailpool import MailPool
    m = MailPool(cfg.get("register", {}).get("mail") or {})
    try:
        box = m.create(body.provider)
        return {"ok": True, **box.as_dict()}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class MailWait(BaseModel):
    provider: str
    address: str
    password: str = ""
    token: str = ""
    account_id: str = ""
    meta: dict = {}
    timeout: int = 150
    mode: str = "code"        # code / link / any


@app.post("/api/mail/wait")
def mail_wait(body: MailWait, _=Depends(auth)):
    from .mailpool import MailBox, MailPool
    m = MailPool(cfg.get("register", {}).get("mail") or {})
    box = MailBox(provider=body.provider, address=body.address,
                  password=body.password, token=body.token,
                  account_id=body.account_id, meta=body.meta or {})
    logs: list[str] = []
    if body.mode == "link":
        r = m.wait_link(box, timeout=body.timeout, on_log=logs.append)
        return {"ok": bool(r), "link": r, "logs": logs}
    if body.mode == "any":
        r = m.wait_any(box, timeout=body.timeout)
        return {"ok": bool(r), "messages": r, "logs": logs}
    r = m.wait_code(box, timeout=body.timeout, on_log=logs.append)
    return {"ok": bool(r), "code": r, "logs": logs}


@app.get("/api/captcha/status")
def captcha_status(_=Depends(auth)):
    from .captcha import CaptchaSolver
    s = CaptchaSolver(cfg.get("captcha") or {})
    c = cfg.get("captcha") or {}
    return {
        "enabled": bool(c.get("enabled", True)),
        "provider": c.get("provider"),
        "fallback": c.get("fallback") or [],
        "available": s.available(),
        "slots": ["none", "manual", "yescaptcha", "capsolver", "2captcha",
                  "anticaptcha", "custom"],
        "config": {k: ("***" if "key" in k.lower() and v else v)
                   for k, v in c.items() if not isinstance(v, dict)},
    }


class CaptchaTest(BaseModel):
    type: str = "turnstile"       # turnstile / recaptcha / hcaptcha
    site_key: str = ""
    url: str = ""


@app.post("/api/captcha/test")
def captcha_test(body: CaptchaTest, _=Depends(auth)):
    from .captcha import CaptchaSolver
    s = CaptchaSolver(cfg.get("captcha") or {})
    if body.type == "turnstile":
        return s.solve_turnstile(body.site_key, body.url)
    if body.type == "recaptcha":
        return s.solve_recaptcha(body.site_key, body.url)
    if body.type == "hcaptcha":
        return s.solve_hcaptcha(body.site_key, body.url)
    return {"ok": False, "error": "unknown type"}


@app.get("/api/recipes")
def list_recipes(_=Depends(auth)):
    from .registrar import RECIPE_DIR, load_recipes
    rs = load_recipes()
    out = []
    for r in rs:
        out.append({
            "file": r.get("_file"), "site": r.get("site"),
            "match_hosts": r.get("match_hosts") or [],
            "steps": len(r.get("steps") or []),
            "has_verify": bool(r.get("verify")),
        })
    return {"dir": str(RECIPE_DIR), "items": out}


@app.get("/api/recipes/raw")
def get_recipe(file: str = Query(...), _=Depends(auth)):
    from .registrar import RECIPE_DIR
    p = (RECIPE_DIR / file).resolve()
    if not str(p).startswith(str(RECIPE_DIR.resolve())) or not p.is_file():
        raise HTTPException(404, "not found")
    return {"file": file, "yaml": p.read_text(encoding="utf-8")}


class RecipeWrite(BaseModel):
    file: str
    yaml: str


@app.post("/api/recipes")
def save_recipe(body: RecipeWrite, _=Depends(auth)):
    from .registrar import RECIPE_DIR
    import yaml as _y
    try:
        doc = _y.safe_load(body.yaml) or {}
    except Exception as e:
        raise HTTPException(400, f"YAML 错误: {e}")
    if not doc.get("site"):
        raise HTTPException(400, "缺少 site 字段")
    RECIPE_DIR.mkdir(parents=True, exist_ok=True)
    p = (RECIPE_DIR / body.file).resolve()
    if not str(p).startswith(str(RECIPE_DIR.resolve())):
        raise HTTPException(400, "invalid file")
    p.write_text(body.yaml, encoding="utf-8")
    return {"ok": True, "file": body.file}


class RegisterRun(BaseModel):
    endpoint_id: int | None = None
    url: str = ""
    recipe_file: str | None = None
    dry_run: bool = False


@app.post("/api/register/run")
def register_run(body: RegisterRun, _=Depends(auth)):
    from .registrar import Registrar, find_recipe, load_recipes

    url = body.url
    if body.endpoint_id and not url:
        ep = db.one("SELECT * FROM endpoints WHERE id=?", (body.endpoint_id,))
        if not ep:
            raise HTTPException(404, "endpoint not found")
        url = ep["url"]

    recipes = load_recipes()
    recipe = None
    if body.recipe_file:
        recipe = next((r for r in recipes if r.get("_file") == body.recipe_file), None)
    if not recipe:
        recipe = find_recipe(url, recipes)
    if not recipe:
        return {"ok": False, "error": f"没有匹配 {url} 的注册配方",
                "known": [r.get("_file") for r in recipes]}

    reg = Registrar(cfg.get("register") or {})
    logs: list[str] = []
    if body.dry_run:
        return {"ok": True, "dry_run": True, "recipe": recipe.get("_file"),
                "site": recipe.get("site"), "steps": len(recipe.get("steps") or []),
                "mail": reg.mail.available(), "captcha": reg.captcha.available()}

    out = reg.run(recipe, on_log=logs.append)
    result = dict(out)
    result["logs"] = logs
    result["recipe"] = recipe.get("_file")

    # 回写端点
    if out.get("ok") and body.endpoint_id:
        key = out.get("key") or out.get("token") or ""
        db.execute(
            "UPDATE endpoints SET auth=?, meta=?, status='alive', last_ok=? WHERE id=?",
            ("apikey" if key else "session",
             json.dumps({"registered": True, "key": key,
                         "email": out.get("email"),
                         "cookies": out.get("cookies")}, ensure_ascii=False),
             time.strftime("%Y-%m-%dT%H:%M:%S"), body.endpoint_id))

    # 验证
    if out.get("ok") and recipe.get("verify"):
        result["verify"] = reg.verify(recipe, out)

    return result


@app.get("/api/register/queue")
def register_queue(limit: int = 100, _=Depends(auth)):
    rows = db.query(
        "SELECT e.id, e.url, e.kind, e.status, e.registered, e.meta, e.last_checked "
        "FROM endpoints e "
        "WHERE (e.kind IN ('register_flow','auto_register') OR e.auth='signup') "
        "AND e.status NOT IN ('dead','dead_marketing') "
        "ORDER BY e.score DESC LIMIT ?", (limit,))
    # 附带已有凭据
    creds = db.query(
        "SELECT id,platform,email,quota,quota_num,quota_type,reset_period,note,"
        "status,api_key IS NOT NULL AND api_key!='' AS has_key "
        "FROM credentials ORDER BY id DESC LIMIT 50")
    out = []
    for r in rows:
        try:
            m = json.loads(r.get("meta") or "{}")
        except Exception:
            m = {}
        out.append({
            "id": r["id"], "url": r["url"], "kind": r["kind"],
            "status": r["status"],
            "registered": r["registered"] == 1,
            "tried": r["registered"] == -1,
            "reg_mode": m.get("reg_mode") or m.get("mode"),
            "email": m.get("email") if m.get("email")
                     else next((c["email"] for c in creds
                                if c["platform"] in (r["url"] or "")), None),
            "has_key": any(c["has_key"] for c in creds
                           if c["platform"] in (r["url"] or "")),
            "quota_type": next((c["quota_type"] for c in creds
                                if c["platform"] in (r["url"] or "")), None),
            "reset_period": next((c["reset_period"] for c in creds
                                  if c["platform"] in (r["url"] or "")), None),
            "note": next((c["note"] for c in creds
                          if c["platform"] in (r["url"] or "")), None),
        })
    return {"items": out, "credentials": creds}


# ---------------- 反代实例 ----------------
@app.get("/api/instances")
def list_instances(_=Depends(auth)):
    from . import instances as inst
    rows = db.query(
        "SELECT i.*, e.url AS endpoint_url, e.kind AS endpoint_kind "
        "FROM instances i LEFT JOIN endpoints e ON e.id=i.endpoint_id "
        "ORDER BY i.id DESC")
    for r in rows:
        r["alive"] = inst.is_alive(int(r.get("pid") or 0))
    return {"items": rows}


class InstanceCreate(BaseModel):
    endpoint_id: int
    protocol: str = "openai"
    port: int | None = None
    admin_key: str | None = None
    auto_start: bool = True


@app.post("/api/instances")
def create_instance(body: InstanceCreate, _=Depends(auth)):
    from . import instances as inst
    ep = db.one("SELECT * FROM endpoints WHERE id=?", (body.endpoint_id,))
    if not ep:
        raise HTTPException(404, "endpoint not found")

    # 协议推断
    protocol = body.protocol or "openai"
    if protocol == "auto":
        meta = {}
        try:
            meta = json.loads(ep.get("meta") or "{}")
        except Exception:
            pass
        protocol = "ollama" if meta.get("protocol") == "ollama" or ep["kind"] == "ollama" else "openai"

    port = body.port
    if not port:
        pr = (cfg.get("runtime") or {}).get("port_range") or [2300, 2400]
        port = inst._free_port(int(pr[0]), int(pr[1]))

    key = body.admin_key
    if key is None:
        keys = (cfg.get("runtime") or {}).get("default_admin_keys") or []
        key = keys[0] if keys else ""

    iid = db.insert("instances", {
        "endpoint_id": body.endpoint_id,
        "port": port,
        "upstream": ep["api_base"] or ep["url"],
        "protocols": protocol,
        "admin_keys": key,
        "status": "stopped",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "meta": json.dumps({"endpoint_url": ep["url"], "kind": ep["kind"]},
                           ensure_ascii=False),
    })
    out = {"ok": True, "id": iid, "port": port, "protocol": protocol}
    if body.auto_start:
        out["start"] = inst.start(db, iid, cfg)
    return out


@app.post("/api/instances/{iid}/start")
def start_instance(iid: int, _=Depends(auth)):
    from . import instances as inst
    return inst.start(db, iid, cfg)


@app.post("/api/instances/{iid}/stop")
def stop_instance(iid: int, _=Depends(auth)):
    from . import instances as inst
    return inst.stop(db, iid)


@app.get("/api/instances/{iid}/status")
def instance_status(iid: int, _=Depends(auth)):
    from . import instances as inst
    return inst.status(db, iid)


@app.get("/api/instances/{iid}/log")
def instance_log(iid: int, _=Depends(auth)):
    from . import instances as inst
    return {"log": inst.log(iid)}


@app.delete("/api/instances/{iid}")
def delete_instance(iid: int, _=Depends(auth)):
    from . import instances as inst
    inst.stop(db, iid)
    db.execute("DELETE FROM instances WHERE id=?", (iid,))
    return {"ok": True}


# ---------------- 端点批量操作 ----------------
class BulkBody(BaseModel):
    ids: list[int]
    action: str          # recheck / enable / disable / delete / proxy
    protocol: str = "auto"


@app.post("/api/endpoints/bulk")
def bulk_endpoints(body: BulkBody, _=Depends(auth)):
    from . import instances as inst
    from . import adapters as ad

    results = []
    for eid in body.ids:
        ep = db.one("SELECT * FROM endpoints WHERE id=?", (eid,))
        if not ep:
            results.append({"id": eid, "ok": False, "error": "not found"})
            continue

        if body.action == "delete":
            db.execute("DELETE FROM endpoints WHERE id=?", (eid,))
            results.append({"id": eid, "ok": True})

        elif body.action == "enable":
            db.execute("UPDATE endpoints SET status='alive' WHERE id=?", (eid,))
            results.append({"id": eid, "ok": True})

        elif body.action == "disable":
            db.execute("UPDATE endpoints SET status='dead' WHERE id=?", (eid,))
            results.append({"id": eid, "ok": True})

        elif body.action == "recheck":
            models = []
            try:
                models = json.loads(ep.get("models") or "[]")
            except Exception:
                pass
            if not models:
                results.append({"id": eid, "ok": False, "error": "no models"})
                continue
            meta = {}
            try:
                meta = json.loads(ep.get("meta") or "{}")
            except Exception:
                pass
            proto = meta.get("protocol") or ("ollama" if ep["kind"] == "ollama" else "openai")
            res = ad.chat_test(ep["api_base"] or ep["url"], models[0], protocol=proto)
            db.execute(
                "UPDATE endpoints SET status=?, fail_count=?, last_ok=?, last_checked=? WHERE id=?",
                ("alive" if res.get("ok") else "dead",
                 0 if res.get("ok") else (ep.get("fail_count") or 0) + 1,
                 time.strftime("%Y-%m-%dT%H:%M:%S") if res.get("ok") else ep.get("last_ok"),
                 time.strftime("%Y-%m-%dT%H:%M:%S"), eid))
            results.append({"id": eid, "ok": bool(res.get("ok")), "ms": res.get("ms"),
                            "error": res.get("error")})

        elif body.action == "proxy":
            proto = body.protocol or "auto"
            if proto == "auto":
                meta = {}
                try:
                    meta = json.loads(ep.get("meta") or "{}")
                except Exception:
                    pass
                proto = "ollama" if (meta.get("protocol") == "ollama" or ep["kind"] == "ollama") else "openai"
            pr = (cfg.get("runtime") or {}).get("port_range") or [2300, 2400]
            port = inst._free_port(int(pr[0]), int(pr[1]))
            keys = (cfg.get("runtime") or {}).get("default_admin_keys") or []
            key = keys[0] if keys else ""
            iid = db.insert("instances", {
                "endpoint_id": eid, "port": port,
                "upstream": ep["api_base"] or ep["url"],
                "protocols": proto, "admin_keys": key, "status": "stopped",
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "meta": json.dumps({"endpoint_url": ep["url"]}, ensure_ascii=False),
            })
            st = inst.start(db, iid, cfg)
            results.append({"id": eid, "ok": st.get("ok"), "instance_id": iid,
                            "port": port, "protocol": proto, "error": st.get("error")})
        else:
            results.append({"id": eid, "ok": False, "error": f"unknown action {body.action}"})

    return {"results": results}


# ---------------- Playground ----------------
class ChatBody(BaseModel):
    endpoint_id: int | None = None
    instance_id: int | None = None
    model: str
    messages: list[dict]
    max_tokens: int = 512
    temperature: float = 0.7


@app.post("/api/playground/chat")
def playground_chat(body: ChatBody, _=Depends(auth)):
    from . import adapters as ad

    if body.instance_id:
        row = db.one("SELECT * FROM instances WHERE id=?", (body.instance_id,))
        if not row:
            raise HTTPException(404, "instance not found")
        target = f"http://127.0.0.1:{row['port']}"
        proto = (row.get("protocols") or "openai").split(",")[0]
    elif body.endpoint_id:
        row = db.one("SELECT * FROM endpoints WHERE id=?", (body.endpoint_id,))
        if not row:
            raise HTTPException(404, "endpoint not found")
        target = row["api_base"] or row["url"]
        meta = {}
        try:
            meta = json.loads(row.get("meta") or "{}")
        except Exception:
            pass
        proto = meta.get("protocol") or ("ollama" if row["kind"] == "ollama" else "openai")
    else:
        raise HTTPException(400, "need endpoint_id or instance_id")

    t0 = time.time()
    if proto == "ollama":
        prompt = "\n".join(
            (f"{m.get('role')}: {m.get('content')}" if m.get("role") != "user"
             else str(m.get("content")))
            for m in body.messages)
        r = requests.post(target.rstrip("/") + "/api/chat", timeout=180, verify=False, json={
            "model": body.model,
            "messages": body.messages,
            "stream": False,
            "options": {"num_predict": body.max_tokens, "temperature": body.temperature},
        })
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            return {"ok": False, "ms": ms, "error": (r.text or "")[:400]}
        d = r.json()
        content = (d.get("message") or {}).get("content") or d.get("response") or ""
        return {"ok": True, "ms": ms, "content": content,
                "usage": {"prompt": d.get("prompt_eval_count"),
                          "completion": d.get("eval_count")}}
    else:
        r = requests.post(target.rstrip("/") + "/chat/completions", timeout=180,
                          verify=False, json={
                              "model": body.model, "messages": body.messages,
                              "max_tokens": body.max_tokens,
                              "temperature": body.temperature, "stream": False,
                          })
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            return {"ok": False, "ms": ms, "error": (r.text or "")[:400]}
        d = r.json()
        try:
            content = d["choices"][0]["message"]["content"]
        except Exception:
            return {"ok": False, "ms": ms, "error": "bad shape", "raw": str(d)[:300]}
        return {"ok": True, "ms": ms, "content": content, "usage": d.get("usage")}


@app.get("/api/endpoints/{eid}/models")
def endpoint_models(eid: int, _=Depends(auth)):
    ep = db.one("SELECT * FROM endpoints WHERE id=?", (eid,))
    if not ep:
        raise HTTPException(404, "not found")
    try:
        models = json.loads(ep.get("models") or "[]")
    except Exception:
        models = []
    meta = {}
    try:
        meta = json.loads(ep.get("meta") or "{}")
    except Exception:
        pass
    return {"models": models,
            "protocol": meta.get("protocol") or ("ollama" if ep["kind"] == "ollama" else "openai"),
            "api_base": ep.get("api_base") or ep.get("url")}


# ---------------- 知识库 ----------------
@app.get("/api/kb")
def kb_tree(_=Depends(auth)):
    kb = ROOT / "kb"
    if not kb.exists():
        return {"files": []}
    out = []
    for f in sorted(kb.rglob("*")):
        if f.is_file():
            out.append({
                "path": str(f.relative_to(kb)).replace("\\", "/"),
                "size": f.stat().st_size,
                "mtime": f.stat().st_mtime,
            })
    return {"root": str(kb), "files": out}


@app.get("/api/kb/file")
def kb_read(path: str = Query(...), _=Depends(auth)):
    kb = (ROOT / "kb").resolve()
    p = (kb / path).resolve()
    if not str(p).startswith(str(kb)) or not p.is_file():
        raise HTTPException(404, "not found")
    return {"path": path, "content": p.read_text(encoding="utf-8", errors="replace")}


class KbWrite(BaseModel):
    path: str
    content: str


@app.post("/api/kb/file")
def kb_write(body: KbWrite, _=Depends(auth)):
    kb = (ROOT / "kb").resolve()
    p = (kb / body.path).resolve()
    if not str(p).startswith(str(kb)):
        raise HTTPException(400, "invalid path")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body.content, encoding="utf-8")
    return {"ok": True, "path": body.path}


# ---------------- 通知测试 ----------------
@app.post("/api/notify/test")
def notify_test(_=Depends(auth)):
    try:
        from notify.qqbot import QQNotifier
        n = QQNotifier.from_config(cfg)
        res = n.send_markdown(
            "# 🔔 WildHunt 测试\n\n"
            "通知通道正常。\n\n"
            f"- 目标：{len(n.targets)} 个\n"
            f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        )
        ok = any(r.get("ok") for r in res)
        db.insert("notifications", {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "channel": "qqbot",
            "target": json.dumps([t.label for t in n.targets], ensure_ascii=False),
            "ok": 1 if ok else 0, "title": "test",
            "body": "WildHunt 测试", "resp": json.dumps(res, ensure_ascii=False)[:4000],
        })
        return {"ok": ok, "results": res}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ---------------- 采集预估 ----------------
class EstimateBody(BaseModel):
    queries: list[str]


@app.post("/api/collect/estimate")
def collect_estimate(body: EstimateBody, _=Depends(auth)):
    from .collectors import FofaCollector
    col = FofaCollector(cfg.get("fofa") or {})
    if not col.accounts:
        raise HTTPException(400, "FOFA 未配置账号")
    items = []
    for q in body.queries[:30]:
        c = col.count(q)
        items.append({"query": q, "count": c if c >= 0 else 0,
                      "error": None if c >= 0 else "查询失败"})
    return {"items": items}


# ---------------- 调度 ----------------
def apply_schedule():
    try:
        if scheduler.get_job("daily"):
            scheduler.remove_job("daily")
    except Exception:
        pass
    sc = cfg.get("schedule") or {}
    if not sc.get("enabled"):
        return
    cron = sc.get("cron") or "0 0 * * *"
    try:
        minute, hour, dom, mon, dow = cron.split()
        scheduler.add_job(
            _do_run, CronTrigger(minute=minute, hour=hour, day=dom,
                                 month=mon, day_of_week=dow,
                                 timezone=sc.get("timezone", "Asia/Shanghai")),
            id="daily", replace_existing=True, max_instances=1,
        )
    except Exception as e:
        print(f"schedule error: {e}")


@app.get("/api/schedule")
def get_schedule(_=Depends(auth)):
    j = scheduler.get_job("daily")
    return {"enabled": bool(j), "cron": (cfg.get("schedule") or {}).get("cron"),
            "next_run": j.next_run_time.isoformat() if j and j.next_run_time else None}


@app.on_event("startup")
def on_start():
    try:
        from . import instances as inst
        fixed = inst.reconcile(db)
        if fixed:
            print(f"reconciled {fixed} dead instances")
    except Exception as e:
        print(f"reconcile error: {e}")
    apply_schedule()
    if not scheduler.running:
        scheduler.start()


@app.on_event("shutdown")
def on_stop():
    try:
        scheduler.shutdown(wait=False)
    except Exception:
        pass


# ---------------- 静态 UI ----------------
WEB = ROOT / "web"
if WEB.exists():
    app.mount("/assets", StaticFiles(directory=str(WEB / "assets")), name="assets")

    @app.get("/")
    def index():
        return FileResponse(str(WEB / "index.html"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=cfg.get("ui", {}).get("host", "0.0.0.0"),
                port=int(cfg.get("ui", {}).get("port", 8080)))
