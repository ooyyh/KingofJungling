# -*- coding: utf-8 -*-
"""Goal 模式 —— 长期自主任务（借鉴 ARTEX planner/worker 闭环）。

区别于普通对话（一问一答）:
    /goal 注册 20 个能用的免费渠道
    ↓
    Agent 拆解成 intents（意图）
    ↓
    逐个执行 intent，每个 intent 独立一轮 LLM + 工具调用
    ↓
    写回进度，未完成就派下一个 intent（闭环）
    ↓
    直到 prove_goal 判定完成，或预算耗尽

设计（对应 ARTEX 的 exploration graph，简化成 JSON）:
    goal
     ├─ intent 1  [done] 扫描 auto_register 站点
     ├─ intent 2  [done] 预筛
     ├─ intent 3  [running] 注册 chenyii.com
     ├─ intent 4  [pending] 验证 + 入池
     └─ fact: chenyii 邮箱码模式无验证码
    └─ budget: 50 步 / 30 分钟

持久化: data/goals/<gid>.json
QQ 命令:
    /goal <描述>      新建目标并开始跑
    /goals            列出目标
    /goalstatus       当前目标进度
    /stop             停止当前目标
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
GOAL_DIR = ROOT / "data" / "goals"
GOAL_DIR.mkdir(parents=True, exist_ok=True)

# 默认预算
DEFAULT_BUDGET_STEPS = 40
DEFAULT_BUDGET_MINUTES = 30

_running: dict[str, bool] = {}
_lock = threading.Lock()


def _path(gid: str) -> Path:
    return GOAL_DIR / f"{gid}.json"


def new_goal(desc: str, budget_steps: int = DEFAULT_BUDGET_STEPS,
             budget_minutes: int = DEFAULT_BUDGET_MINUTES) -> dict:
    gid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    g = {
        "id": gid,
        "desc": desc,
        "state": "planning",       # planning/running/waiting/done/failed/stopped
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "budget": {"steps": budget_steps, "minutes": budget_minutes,
                   "used_steps": 0, "started_at": time.time()},
        "intents": [],             # [{id,desc,state,result,ts}]
        "facts": [],               # [{text,ts}] 执行中学到的事实
        "result": None,
        "history": [],             # 每轮的简要记录
    }
    save(g)
    return g


def load(gid: str) -> dict | None:
    p = _path(gid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def save(g: dict) -> None:
    g["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _path(g["id"]).write_text(json.dumps(g, ensure_ascii=False, indent=1),
                              encoding="utf-8")


def list_goals(limit: int = 20) -> list[dict]:
    out = []
    for p in sorted(GOAL_DIR.glob("*.json"), key=lambda x: -x.stat().st_mtime):
        try:
            g = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append({
            "id": g.get("id"), "desc": (g.get("desc") or "")[:60],
            "state": g.get("state"),
            "intents": f"{sum(1 for i in g.get('intents') or [] if i.get('state') == 'done')}"
                       f"/{len(g.get('intents') or [])}",
            "updated": g.get("updated"),
        })
        if len(out) >= limit:
            break
    return out


def budget_left(g: dict) -> dict:
    b = g.get("budget") or {}
    steps_left = int(b.get("steps", 0)) - int(b.get("used_steps", 0))
    minutes_left = int(b.get("minutes", 0)) - int(
        (time.time() - float(b.get("started_at") or time.time())) / 60)
    return {"steps": max(0, steps_left), "minutes": max(0, minutes_left)}


def status_summary(g: dict) -> str:
    """给 QQ/Agent 看的进度摘要。"""
    if not g:
        return "无目标"
    left = budget_left(g)
    done = [i for i in g.get("intents") or [] if i.get("state") == "done"]
    run = [i for i in g.get("intents") or [] if i.get("state") == "running"]
    pend = [i for i in g.get("intents") or [] if i.get("state") == "pending"]
    lines = [
        f"🎯 {g.get('desc')}",
        f"状态: {g.get('state')} · 意图 {len(done)}/{len(g.get('intents') or [])} 完成"
        f" · 预算剩 {left['steps']} 步 / {left['minutes']} 分钟",
    ]
    if run:
        lines.append(f"▶ 正在: {run[0].get('desc')}")
    if pend:
        lines.append(f"⏭ 下一步: {pend[0].get('desc')}")
    for f in (g.get("facts") or [])[-5:]:
        lines.append(f"  · {f.get('text')}")
    if g.get("result"):
        lines.append(f"✅ 结果: {str(g.get('result'))[:200]}")
    return "\n".join(lines)


def stop(g: dict) -> dict:
    g["state"] = "stopped"
    save(g)
    return g


def is_running(gid: str) -> bool:
    return bool(_running.get(gid))


# ============================================================
# 执行引擎（闭环）
# ============================================================
def run_goal(cfg: dict, g: dict, agent_run_turn: Callable,
             on_event: Callable | None = None,
             on_done: Callable | None = None) -> dict:
    """跑一个 goal 到完成/预算耗尽。

    agent_run_turn(cfg, session, message) -> {ok, reply, tools_used}
    每轮把 goal 状态作为上下文喂给 Agent，让它派下一个 intent。
    """
    emit = on_event or (lambda ev: None)
    gid = g["id"]

    with _lock:
        if _running.get(gid):
            return {"ok": False, "error": "已在运行"}
        _running[gid] = True

    # goal 专属会话
    from .agent import load_session, new_session, save_session
    sess = load_session("goal-" + gid) or new_session("goal-" + g["desc"][:20])
    sess["id"] = "goal-" + gid

    try:
        while True:
            b = budget_left(g)
            if b["steps"] <= 0:
                g["state"] = "waiting"
                g["result"] = f"步数预算耗尽（{g['budget']['steps']} 步）。用 /goal 继续。"
                save(g)
                break
            if b["minutes"] <= 0:
                g["state"] = "waiting"
                g["result"] = f"时间预算耗尽（{g['budget']['minutes']} 分钟）。用 /goal 继续。"
                save(g)
                break
            if g.get("state") in ("stopped", "done", "failed"):
                break

            # ---- 构造本轮指令 ----
            if g.get("state") == "planning" and not g.get("intents"):
                prompt = f"""[GOAL MODE] 目标：{g['desc']}

【第一轮必须做的事】
现在立刻调用 write_goal_intents 工具，把这个目标拆成 3-6 个意图。
除了这个工具调用，不要输出任何其他内容。

示例（照这个格式）：
```tool
{{"name": "write_goal_intents", "args": {{"goal_id": "{gid}", "intents": ["意图1", "意图2", "意图3"]}}}}
```"""
            else:
                pend = [i for i in g.get("intents") or []
                        if i.get("state") in ("pending", "running")]
                nxt = pend[0] if pend else None
                done_list = "\n".join(
                    f"- {'✓' if i.get('state')=='done' else i.get('state')}"
                    f" {i.get('desc')}" for i in (g.get("intents") or []))
                facts = "\n".join(f"- {f.get('text')}"
                                  for f in (g.get("facts") or [])[-8:])
                if nxt is None:
                    prompt = f"""[GOAL MODE] 目标：{g['desc']}

## 已完成意图
{done_list}

所有意图已执行完。现在调用 finish_goal 工具写最终结论（success 按实际情况填 true/false）。
除了这个工具调用，不要输出其他内容。

```tool
{{"name": "finish_goal", "args": {{"goal_id": "{gid}", "result": "结论写这里", "success": true}}}}
```"""
                else:
                    prompt = f"""[GOAL MODE] 目标：{g['desc']}

## 已完成意图
{done_list}

## 已知事实
{facts or '（无）'}

## 当前意图（现在执行它）
{nxt.get('desc')}

用工具执行当前意图（可用平台全部 40+ 个工具）。
执行完后调用 update_goal_intent 标记结果。
发现新事实用 record_goal_fact。
当前意图无法完成就标 failed 并给替代方案。
目标达成（或确认无法达成）就调 finish_goal。
一次输出可以包含多个 tool 块：先执行工具，再更新意图状态。"""

            # ---- 跑一轮 ----
            emit({"type": "goal_step", "goal": gid,
                  "step": g["budget"]["used_steps"] + 1})
            g["budget"]["used_steps"] += 1
            save(g)
            res = agent_run_turn(cfg, sess, prompt)
            if not res.get("ok"):
                g["state"] = "waiting"
                g["result"] = f"Agent 调用失败: {res.get('error')}"
                save(g)
                break

            g.setdefault("history", []).append({
                "step": g["budget"]["used_steps"],
                "ts": time.strftime("%H:%M:%S"),
                "reply": (res.get("reply") or "")[:500],
                "tools": [t.get("name") for t in (res.get("tools_used") or [])],
            })
            if g.get("state") not in ("stopped", "done", "failed"):
                g["state"] = "running"
            save(g)
            emit({"type": "goal_reply", "goal": gid,
                  "reply": (res.get("reply") or "")[:400]})
    finally:
        with _lock:
            _running.pop(gid, None)
        save(g)
        if on_done:
            try:
                on_done(g)
            except Exception:
                pass
    return {"ok": True, "goal": g}


# ============================================================
# Agent 工具（goal 操控）
# ============================================================
def goal_tools(ctx: dict) -> None:
    """注册 goal 相关工具到 agent.TOOLS。ctx: {get_cfg, db}"""
    from .agent import tool

    @tool("write_goal_intents", "GOAL模式: 写入目标拆解的意图列表",
          {"goal_id": "目标 id", "intents": "意图描述数组"})
    def _write_intents(goal_id: str = "", intents: list = []):
        g = load(goal_id) if goal_id else _current_goal(ctx)
        if not g:
            return {"ok": False, "error": "goal 不存在"}
        g["intents"] = [{"id": i + 1, "desc": str(d), "state": "pending",
                         "result": None,
                         "ts": time.strftime("%H:%M:%S")}
                        for i, d in enumerate(intents or [])]
        g["state"] = "running"
        save(g)
        return {"ok": True, "intents": len(g["intents"])}

    @tool("update_goal_intent", "GOAL模式: 更新意图状态",
          {"goal_id": "目标 id", "intent_id": "意图编号",
           "state": "done/failed/running/pending", "result": "结果说明"})
    def _upd_intent(goal_id: str = "", intent_id: int = 0,
                    state: str = "done", result: str = ""):
        g = load(goal_id) if goal_id else _current_goal(ctx)
        if not g:
            return {"ok": False, "error": "goal 不存在"}
        for i in g.get("intents") or []:
            if int(i.get("id") or 0) == int(intent_id):
                i["state"] = state
                i["result"] = (result or "")[:500]
                i["ts"] = time.strftime("%H:%M:%S")
                save(g)
                return {"ok": True}
        return {"ok": False, "error": f"intent {intent_id} 不存在"}

    @tool("record_goal_fact", "GOAL模式: 记录执行中学到的事实",
          {"goal_id": "目标 id", "text": "事实描述"})
    def _rec_fact(goal_id: str = "", text: str = ""):
        g = load(goal_id) if goal_id else _current_goal(ctx)
        if not g:
            return {"ok": False, "error": "goal 不存在"}
        g.setdefault("facts", []).append(
            {"text": (text or "")[:300], "ts": time.strftime("%H:%M:%S")})
        save(g)
        return {"ok": True, "facts": len(g["facts"])}

    @tool("finish_goal", "GOAL模式: 标记目标完成并写结论",
          {"goal_id": "目标 id", "result": "最终结论", "success": "是否达成"})
    def _finish(goal_id: str = "", result: str = "", success: bool = True):
        g = load(goal_id) if goal_id else _current_goal(ctx)
        if not g:
            return {"ok": False, "error": "goal 不存在"}
        g["state"] = "done" if success else "failed"
        g["result"] = (result or "")[:2000]
        save(g)
        # 沉淀经验
        try:
            from . import knowledge
            knowledge.record(
                "sched_lesson" if not success else "register_technique",
                f"GOAL {'达成' if success else '未达成'}: {g['desc'][:50]}",
                (result or "")[:200],
                "详见 data/goals/" + g["id"] + ".json")
        except Exception:
            pass
        return {"ok": True, "state": g["state"]}


def _current_goal(ctx: dict) -> dict | None:
    """最近一个未完结的 goal。"""
    for s in list_goals():
        if s.get("state") in ("planning", "running", "waiting"):
            return load(s["id"])
    return None
