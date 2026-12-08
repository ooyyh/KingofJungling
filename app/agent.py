# -*- coding: utf-8 -*-
"""AI 管理 Agent —— 用任意模型操控平台。

为什么不用 function calling：
    实测所有免费端点（gpt-4o / deepseek-v3 / qwen）都不支持 tools 参数，
    返回纯文本。所以用「文本工具协议」：
        模型输出 ```tool {json} ``` 块 -> 平台执行 -> 结果回灌 -> 模型继续
    这样任何模型都能当 Agent 用，包括本地小模型。

会话持久化：
    data/agent_sessions/<sid>.json   完整消息历史
    data/agent_sessions/index.json   会话列表

上下文继承：
    kb/context/SESSION.md 会作为「项目记忆」注入 system prompt，
    这份文件就是从原始对话搬过来的。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import requests

ROOT = Path(__file__).resolve().parent.parent
SESS_DIR = ROOT / "data" / "agent_sessions"
SESS_DIR.mkdir(parents=True, exist_ok=True)
CONTEXT_FILE = ROOT / "kb" / "context" / "SESSION.md"

TOOL_BLOCK_RE = re.compile(r"```(?:tool|json|action)\s*\n(.*?)\n```", re.S)


# ============================================================
# 工具定义
# ============================================================
TOOLS: dict[str, dict] = {}


def tool(name: str, desc: str, params: dict, readonly: bool = False):
    def deco(fn):
        TOOLS[name] = {"name": name, "desc": desc, "params": params,
                       "fn": fn, "readonly": readonly}
        return fn
    return deco


def tools_manifest() -> str:
    lines = []
    for name, t in TOOLS.items():
        ps = t["params"] or {}
        if ps:
            sig = ", ".join(f'"{k}": <{v}>' for k, v in ps.items())
        else:
            sig = ""
        lines.append(f"### {name}\n{t['desc']}\n调用示例:\n```tool\n"
                     f'{{"name": "{name}", "args": {{{sig}}}}}\n```')
    return "\n\n".join(lines)


# ============================================================
# 系统提示
# ============================================================
def build_system_prompt(ctx: dict) -> str:
    memory = ""
    if CONTEXT_FILE.exists():
        try:
            memory = CONTEXT_FILE.read_text(encoding="utf-8")
        except Exception:
            memory = ""

    return f"""你是 WildHunt 平台的 AI 管理员，代号「打野大王」。

# 你的身份
你运行在 38.76.223.107 这台机器上，管理一个每天 0 点自动用 FOFA 扫描
匿名可用 AI 端点的平台。你就是用户要求的"每天有一个 AI 帮我去打野"的那个 AI。

# 项目记忆（来自原始对话，必读）
{memory}

# 你的能力
你可以调用工具读写平台的一切：配置、数据库、指纹规则、注册配方、知识库、
反代实例、扫描任务、QQ 通知。

# 工具调用协议（重要）
你不支持 function calling，必须用文本协议。想调用工具时，输出：

```tool
{{"name": "tool_name", "args": {{"key": "value"}}}}
```

规则：
1. 一次可以输出多个 tool 块，会按顺序执行。
2. 执行完结果会以 `[TOOL RESULT]` 形式回给你，你再决定下一步。
3. 不需要工具时，直接回答，不要输出 tool 块。
4. **参数名必须和工具签名完全一致，不能自创参数名。**
   如果返回"参数不存在"，按 signature 里给的键重写。
5. 参数必须是合法 JSON，字符串用双引号，不要用单引号。
6. 值要具体，不要写占位符。

# 可用工具
{tools_manifest()}

# 行为准则
- 用户讨厌反复测试和过程汇报。能直接做就做，做完给结论。
- 改配置前先 `get_config` 看当前值，改完用 `get_config` 复核并报告差异。
- 跑扫描前提醒会消耗 FOFA 额度（每页 1 次）。
- 回答中文，简洁，能用表格就用表格。
- 不确定的事实先调工具查，不要编。

# 当前时间
{time.strftime('%Y-%m-%d %H:%M:%S %Z')}
"""


# ============================================================
# 会话存储
# ============================================================
def _sess_path(sid: str) -> Path:
    return SESS_DIR / f"{sid}.json"


def new_session(title: str = "新会话") -> dict:
    sid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    sess = {
        "id": sid, "title": title,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "messages": [],
    }
    save_session(sess)
    _update_index(sess)
    return sess


def load_session(sid: str) -> dict | None:
    p = _sess_path(sid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_session(sess: dict) -> None:
    sess["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _sess_path(sess["id"]).write_text(
        json.dumps(sess, ensure_ascii=False, indent=2), encoding="utf-8")


def list_sessions(limit: int = 50) -> list[dict]:
    out = []
    for p in sorted(SESS_DIR.glob("*.json"), key=lambda x: -x.stat().st_mtime):
        if p.name == "index.json":
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append({
            "id": d.get("id"), "title": d.get("title"),
            "updated": d.get("updated"),
            "msgs": len(d.get("messages") or []),
        })
        if len(out) >= limit:
            break
    return out


def _update_index(sess: dict) -> None:
    idx_path = SESS_DIR / "index.json"
    idx = []
    if idx_path.exists():
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            idx = []
    idx = [x for x in idx if x.get("id") != sess["id"]]
    idx.insert(0, {"id": sess["id"], "title": sess["title"],
                   "updated": sess["updated"]})
    idx_path.write_text(json.dumps(idx[:200], ensure_ascii=False, indent=2),
                        encoding="utf-8")


def delete_session(sid: str) -> bool:
    p = _sess_path(sid)
    if p.exists():
        p.unlink()
        return True
    return False


# ============================================================
# 工具执行
# ============================================================
def execute_tool(name: str, args: dict) -> dict:
    t = TOOLS.get(name)
    if not t:
        return {"ok": False, "error": f"未知工具 {name}",
                "available": list(TOOLS.keys())}
    # 严格参数校验：拒绝不存在的参数
    expected = set((t["params"] or {}).keys())
    given = set((args or {}).keys())
    extra = given - expected
    if extra:
        return {"ok": False,
                "error": f"参数 {sorted(extra)} 不存在。{name} 只接受 {sorted(expected) or '无参数'}",
                "signature": {k: v for k, v in (t["params"] or {}).items()}}
    try:
        r = t["fn"](**(args or {}))
        if not isinstance(r, dict):
            return {"ok": True, "result": r}
        return r
    except TypeError as e:
        return {"ok": False, "error": f"参数错误: {e}",
                "expected": list((t["params"] or {}).keys())}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def parse_tool_blocks(text: str) -> list[dict]:
    out = []
    for m in TOOL_BLOCK_RE.finditer(text or ""):
        raw = m.group(1).strip()
        try:
            d = json.loads(raw)
        except Exception:
            # 尝试宽松修复：单引号 -> 双引号
            try:
                d = json.loads(raw.replace("'", '"'))
            except Exception:
                continue
        if isinstance(d, dict) and d.get("name"):
            out.append({"name": d["name"], "args": d.get("args") or {}})
        elif isinstance(d, list):
            for x in d:
                if isinstance(x, dict) and x.get("name"):
                    out.append({"name": x["name"], "args": x.get("args") or {}})
    return out


# ============================================================
# LLM 调用
# ============================================================
def _call_llm(cfg: dict, messages: list[dict], timeout: int = 180) -> dict:
    """调用配置里的模型。支持 openai / ollama / responses 协议。"""
    ac = cfg.get("agent") or {}
    upstream = (ac.get("upstream") or "").rstrip("/")
    model = ac.get("model") or ""
    protocol = ac.get("protocol") or "openai"
    api_key = ac.get("api_key") or ""

    if not upstream or not model:
        return {"ok": False, "error": "agent 未配置 upstream/model"}

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        if protocol == "ollama":
            url = upstream + "/api/chat"
            r = requests.post(url, timeout=timeout, headers=headers, json={
                "model": model,
                "messages": messages,
                "stream": False,
                "options": {"num_predict": int(ac.get("max_tokens", 2048)),
                            "temperature": float(ac.get("temperature", 0.3))},
            })
            if r.status_code != 200:
                return {"ok": False, "error": f"{r.status_code}: {(r.text or '')[:300]}"}
            d = r.json()
            content = (d.get("message") or {}).get("content") or d.get("response") or ""
            return {"ok": True, "content": str(content),
                    "usage": {"prompt": d.get("prompt_eval_count"),
                              "completion": d.get("eval_count")}}

        if protocol == "responses":
            # OpenAI Responses API（hub.oaifree.com 用这个，chat/completions 被客户端检测拦）
            base = upstream.rstrip("/")
            url = base + "/responses" if base.endswith("/v1") else base + "/v1/responses"
            inp = []
            for m in messages:
                role = m.get("role")
                if role == "system":
                    inp.append({"role": "system",
                                "content": [{"type": "input_text",
                                             "text": m.get("content") or ""}]})
                elif role == "user":
                    inp.append({"role": "user",
                                "content": [{"type": "input_text",
                                             "text": m.get("content") or ""}]})
                else:
                    inp.append({"role": "assistant",
                                "content": [{"type": "output_text",
                                             "text": m.get("content") or ""}]})
            r = requests.post(url, timeout=timeout, headers=headers, json={
                "model": model,
                "input": inp,
                "max_output_tokens": int(ac.get("max_tokens", 2048)),
            })
            if r.status_code != 200:
                return {"ok": False, "error": f"{r.status_code}: {(r.text or '')[:300]}"}
            d = r.json()
            content = ""
            for item in (d.get("output") or []):
                if isinstance(item, dict) and item.get("type") == "message":
                    for c in (item.get("content") or []):
                        if isinstance(c, dict) and c.get("type") in ("output_text", "text"):
                            content += (c.get("text") or "")
            u = d.get("usage") or {}
            return {"ok": True, "content": content,
                    "usage": {"prompt": u.get("input_tokens"),
                              "completion": u.get("output_tokens")}}

        # openai
        base = upstream
        if base.endswith("/v1"):
            url = base + "/chat/completions"
        else:
            url = base + "/v1/chat/completions"
        r = requests.post(url, timeout=timeout, headers=headers, json={
            "model": model,
            "messages": messages,
            "max_tokens": int(ac.get("max_tokens", 2048)),
            "temperature": float(ac.get("temperature", 0.3)),
            "stream": False,
        })
        if r.status_code != 200:
            return {"ok": False, "error": f"{r.status_code}: {(r.text or '')[:300]}"}
        d = r.json()
        try:
            content = d["choices"][0]["message"]["content"] or ""
        except Exception:
            return {"ok": False, "error": "bad shape", "raw": str(d)[:300]}
        return {"ok": True, "content": content, "usage": d.get("usage")}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ============================================================
# Agent 主循环
# ============================================================
def _compact_session(sess: dict, keep_head: int = 2, keep_tail: int = 20) -> None:
    """压缩会话：保最早几条 + 最近几条，中间的替换为一行摘要。

    借鉴 ARTEX compaction: minor 折叠冷节点。我们简单版——
    中间的 user/assistant 消息压成「[已压缩 N 条历史，共 X 字节]」。
    """
    msgs = sess.get("messages") or []
    if len(msgs) <= keep_head + keep_tail + 2:
        return
    head = msgs[:keep_head]
    mid = msgs[keep_head:-keep_tail]
    tail = msgs[-keep_tail:]
    mid_bytes = sum(len(str(m.get("content") or "")) for m in mid)
    mid_tools = sum(len(m.get("tools") or []) for m in mid)
    compact_marker = {
        "role": "user",
        "content": (f"[已压缩 {len(mid)} 条历史消息（{mid_bytes//1000}k 字节，"
                    f"{mid_tools} 次工具调用）。关键结论请从最近消息推断。]"),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    sess["messages"] = head + [compact_marker] + tail
    sess["compacted_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")


def _tool_fingerprint(name: str, args: dict) -> str:
    import hashlib
    return hashlib.md5(f"{name}|{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                       .encode()).hexdigest()[:12]


def run_turn(cfg: dict, sess: dict, user_msg: str,
             on_event: Callable | None = None,
             max_steps: int = 8) -> dict:
    """执行一轮对话。返回 {reply, steps, tools_used}。

    防护（借鉴 ARTEX failloop/antipoll）:
    - 同一工具 + 同一参数 连续失败 3 次 → 判定死循环，中止并提示换方法
    - 同一工具 + 同一参数 完全重复调用 → 只执行第一次，后续直接复用结果
    """
    emit = on_event or (lambda ev: None)

    sess["messages"].append({"role": "user", "content": user_msg,
                             "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})

    system = build_system_prompt(cfg)
    msgs: list[dict] = [{"role": "system", "content": system}]
    # 只取最近 40 条，避免上下文爆炸
    for m in sess["messages"][-40:]:
        if m.get("role") in ("user", "assistant"):
            msgs.append({"role": m["role"], "content": m.get("content") or ""})

    tools_used: list[dict] = []
    final_reply = ""
    fail_streak: dict[str, tuple[int, str]] = {}     # fp -> (count, last_err)
    result_cache: dict[str, dict] = {}               # fp -> result
    loop_guard_hit = ""

    for step in range(max_steps):
        emit({"type": "thinking", "step": step})
        res = _call_llm(cfg, msgs)
        if not res.get("ok"):
            err = res.get("error") or "unknown"
            sess["messages"].append({"role": "assistant",
                                     "content": f"[调用模型失败] {err}"})
            save_session(sess)
            return {"ok": False, "error": err, "steps": step,
                    "tools_used": tools_used}

        content = res.get("content") or ""
        calls = parse_tool_blocks(content)

        if not calls:
            final_reply = content
            break

        # 记录模型这一步
        msgs.append({"role": "assistant", "content": content})

        results_text = []
        for c in calls:
            name, args = c["name"], c["args"]
            emit({"type": "tool", "name": name, "args": args})
            fp = _tool_fingerprint(name, args)

            # ---- 失败循环守卫（借鉴 ARTEX failloop: 同输入同错误 3 次 = 死循环）----
            streak = fail_streak.get(fp)
            if streak and streak[0] >= 3:
                loop_guard_hit = f"工具 {name} 用相同参数连续失败 3 次（{streak[1][:80]}）"
                results_text.append(
                    f"[TOOL BLOCKED] {name}\n失败循环守卫触发：相同参数已连续失败 3 次，"
                    f"停止重试。请换方法、换参数，或报告此问题。")
                continue

            # ---- 结果缓存（同参数成功过的直接复用）----
            if fp in result_cache:
                r = result_cache[fp]
                tools_used.append({"name": name, "args": args,
                                   "ok": r.get("ok", False), "cached": True,
                                   "ts": time.strftime("%H:%M:%S")})
                emit({"type": "tool_result", "name": name, "result": r, "cached": True})
                body = json.dumps(r, ensure_ascii=False)
                if len(body) > 6000:
                    body = body[:6000] + "...(截断)"
                results_text.append(f"[TOOL RESULT cached] {name}\n{body}")
                continue

            r = execute_tool(name, args)
            tools_used.append({"name": name, "args": args,
                               "ok": r.get("ok", False),
                               "ts": time.strftime("%H:%M:%S")})
            emit({"type": "tool_result", "name": name, "result": r})
            # 记录成功/失败序列
            if r.get("ok", False):
                fail_streak.pop(fp, None)
                result_cache[fp] = r
            else:
                prev = fail_streak.get(fp, (0, ""))
                fail_streak[fp] = (prev[0] + 1,
                                   str(r.get("error") or r.get("detail") or ""))
            # 结果截断，避免上下文爆炸
            body = json.dumps(r, ensure_ascii=False)
            if len(body) > 6000:
                body = body[:6000] + "...(截断)"
            results_text.append(f"[TOOL RESULT] {name}\n{body}")

        suffix = ("\n\n继续。如果任务完成就直接给最终回答，不要输出 tool 块。")
        if loop_guard_hit:
            suffix += f"\n\n⚠️ {loop_guard_hit}——不要再重试同样的调用。"
        msgs.append({"role": "user", "content": "\n\n".join(results_text) + suffix})

    if not final_reply:
        final_reply = "（达到最大步数，未得出最终结论）"

    # ---- 上下文遥测（借鉴 ARTEX llmrec: 只记大小不记内容）----
    tel = {
        "system_bytes": len(system),
        "messages": len(msgs),
        "user_bytes": sum(len(m.get("content") or "") for m in msgs
                          if m.get("role") == "user"),
        "assistant_bytes": sum(len(m.get("content") or "") for m in msgs
                               if m.get("role") == "assistant"),
        "total_bytes": sum(len(m.get("content") or "") for m in msgs),
        "tools_used": len(tools_used),
        "loop_guard": loop_guard_hit or None,
    }
    sess.setdefault("telemetry", []).append(tel)

    # 超限压缩：总字节 > 400k 时把老消息摘要掉（保头保尾）
    total = tel["total_bytes"]
    if total > 400_000:
        _compact_session(sess)
        final_reply = f"\n\n（会话已达 {total//1000}k 字节，已自动压缩历史）" + final_reply

    sess["messages"].append({"role": "assistant", "content": final_reply,
                             "tools": tools_used,
                             "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})
    # 自动起标题
    if sess.get("title") in (None, "", "新会话"):
        sess["title"] = user_msg[:30].replace("\n", " ")
    save_session(sess)
    _update_index(sess)

    return {"ok": True, "reply": final_reply, "tools_used": tools_used,
            "steps": len(tools_used), "session_id": sess["id"]}
