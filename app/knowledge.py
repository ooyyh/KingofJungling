# -*- coding: utf-8 -*-
"""经验沉淀：把每次学到的东西自动写进知识库 kb/。

设计原则:
    沉淀 ≠ 日志。日志记「发生了什么」，沉淀记「下次怎么做得更好」。

    每条经验必须有:
    - 场景（什么站/什么模式）
    - 教训（成功的关键 or 失败的原因）
    - 可复用动作（下次遇到同样情况该怎么做）

自动触发的时机:
    1. 注册成功   → 新配方学到了 / 新注册模式 / 字段自适应技巧
    2. 注册失败   → 踩坑记录（什么类型的站会失败，为什么）
    3. 邮箱渠道   → 新 provider 可用性 / 被封记录 / 切换策略
    4. 逆向发现   → 新的 API 端点模式 / 新协议特征 / 新绕法
    5. 探活/验证  → 新的存活特征 / 新的死站模式
    6. 调度       → 额度耗尽模式 / 风控触发条件

存哪:
    kb/findings/<date>.md           按天归档的原始发现
    kb/register/techniques.md       注册技巧（累积，去重）
    kb/register/failures.md         踩坑记录（累积）
    kb/mail/providers.md            邮箱渠道经验
    kb/reverse/techniques.md        逆向技巧
    kb/scheduling/lessons.md        调度经验

防重复:
    同一条经验按「指纹」（场景+动作的 hash）去重，
    已存在的不重写，只更新 last_seen 和 count。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
KB = ROOT / "kb"

SECTIONS = {
    "register_technique": KB / "register" / "techniques.md",
    "register_failure": KB / "register" / "failures.md",
    "mail_provider": KB / "mail" / "providers.md",
    "reverse_technique": KB / "reverse" / "techniques.md",
    "sched_lesson": KB / "scheduling" / "lessons.md",
    "probe_finding": KB / "reverse" / "probe-findings.md",
}

_HEADERS = {
    "register_technique": "# 注册技巧库\n\n> 每次注册成功自动沉淀。同指纹去重，count 累积。\n",
    "register_failure": "# 注册踩坑记录\n\n> 失败是常态，记录原因避免重复撞墙。\n",
    "mail_provider": "# 邮箱渠道经验\n\n> 各临时邮箱渠道的可用性/封禁/切换策略。\n",
    "reverse_technique": "# 逆向技巧库\n\n> 新发现的 API 模式/协议特征/绕法。\n",
    "sched_lesson": "# 调度经验\n\n> 额度/风控/限流的行为模式。\n",
    "probe_finding": "# 探活发现\n\n> 存活/死站特征的新发现。\n",
}


def _fp(scenario: str, lesson: str) -> str:
    h = hashlib.md5(f"{scenario}|{lesson}".encode()).hexdigest()[:10]
    return h


def _ensure_files() -> None:
    for p in SECTIONS.values():
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            key = {v: k for k, v in SECTIONS.items()}[p]
            p.write_text(_HEADERS[key], encoding="utf-8")


def _fmt_entry(scenario: str, lesson: str, action: str, meta: dict) -> str:
    lines = [f"## {scenario}", ""]
    if meta:
        for k, v in meta.items():
            if v is not None:
                lines.append(f"- **{k}**: {v}")
        lines.append("")
    lines.append(f"**教训**: {lesson}")
    if action:
        lines.append("")
        lines.append(f"**下次**: {action}")
    lines.append("")
    return "\n".join(lines)


def record(section: str, scenario: str, lesson: str, action: str = "",
           meta: dict | None = None, update_fp: str = "") -> dict:
    """写一条经验。同指纹（scenario+lesson）只更新计数。

    section: register_technique / register_failure / mail_provider /
             reverse_technique / sched_lesson / probe_finding
    """
    _ensure_files()
    p = SECTIONS.get(section)
    if not p:
        return {"ok": False, "error": f"未知 section: {section}"}

    fp = update_fp or _fp(scenario, lesson)
    text = p.read_text(encoding="utf-8")

    # 已存在 → 更新 count / last_seen
    pat = re.compile(
        rf"(## {re.escape(scenario)}\n.*?)(?=\n## |\Z)", re.S)
    m = pat.search(text)
    if m:
        block = m.group(1)
        cm = re.search(r"- \*\*count\*\*: (\d+)", block)
        if cm:
            n = int(cm.group(1)) + 1
            block = re.sub(r"- \*\*count\*\*: \d+",
                           f"- **count**: {n}", block)
            block = re.sub(r"- \*\*last_seen\*\*: [0-9\- :]+",
                           f"- **last_seen**: {time.strftime('%Y-%m-%d %H:%M')}",
                           block)
            text = text[:m.start(1)] + block + text[m.end(1):]
            p.write_text(text, encoding="utf-8")
            return {"ok": True, "updated": True, "fp": fp, "count": n}
        # 同场景但教训不同 → 新条目（fallthrough）

    entry = _fmt_entry(scenario, lesson, action, meta or {})
    meta_lines = [f"- **count**: 1",
                  f"- **first_seen**: {time.strftime('%Y-%m-%d %H:%M')}",
                  f"- **last_seen**: {time.strftime('%Y-%m-%d %H:%M')}",
                  f"- **fp**: `{fp}`"]
    entry += "\n".join(meta_lines) + "\n\n"
    p.write_text(text + "\n" + entry, encoding="utf-8")
    return {"ok": True, "updated": False, "fp": fp, "file": str(p)}


def daily_finding(title: str, detail: dict | str) -> dict:
    """按天归档的发现（kb/findings/YYYY-MM-DD.md）。"""
    d = KB / "findings"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{time.strftime('%Y-%m-%d')}.md"
    text = p.read_text(encoding="utf-8") if p.exists() else \
        f"# {time.strftime('%Y-%m-%d')} 打野发现\n\n"
    entry = f"\n## {time.strftime('%H:%M')} {title}\n\n"
    if isinstance(detail, dict):
        entry += "```json\n" + json.dumps(detail, ensure_ascii=False, indent=1,
                                          default=str)[:2000] + "\n```\n"
    else:
        entry += str(detail)[:2000] + "\n"
    p.write_text(text + entry, encoding="utf-8")
    return {"ok": True, "file": str(p)}


# ============================================================
# 高层沉淀入口（业务代码调这些）
# ============================================================
def on_register_success(url: str, mode: str, profile: dict, result: dict) -> None:
    """注册成功 → 沉淀技巧。"""
    host = url.split("//")[-1].split("/")[0]
    detail = {
        "mode": mode,
        "字段": list((profile or {}).keys()),
    }
    if mode == "email_code":
        scenario = f"邮箱码注册（{host}）"
        lesson = f"注册端点 {(profile or {}).get('register')}，"
        lesson += f"发码 {(profile or {}).get('send_code')}，无图形验证码，可全自动"
        action = "同站直接复用 recipes/learned/；同类站按此模式探测"
        record("register_technique", scenario, lesson, action,
               meta={"mode": mode, "url": url})
        record("reverse_technique",
               f"Rust 系网关注册 API（{host}）",
               f"POST {profile.get('send_code')} {{email}} → 204 即邮箱码模式；"
               f"注册字段 name/email/password/code，422 报错会提示缺哪个字段",
               "探测时先 POST code 端点，204/200 = 可全自动",
               meta={"url": url})
    elif mode == "direct":
        scenario = f"直接注册（{host}）"
        lesson = "new-api 系面板，POST /api/user/register {username,password}"
        action = "登录后 POST /api/token/ 建 sk- 令牌"
        record("register_technique", scenario, lesson, action,
               meta={"mode": mode, "url": url})
    daily_finding(f"注册成功 {host}",
                  {"email": result.get("email"), "mode": mode,
                   "models": len((result.get("test") or {}).get("model_list") or []),
                   "key": bool(result.get("api_key"))})


def on_register_failure(url: str, mode: str, step: str, error: str,
                        profile: dict | None = None) -> None:
    """注册失败 → 踩坑记录。"""
    host = url.split("//")[-1].split("/")[0]
    scenario = f"{step} 失败（{host}）"
    lesson = error[:200]
    action = ""
    if step == "send_code":
        if "403" in error or "captcha" in error.lower() or "turnstile" in error.lower():
            action = "先换代理 IP 重试（很多站按 IP 出验证码）；仍不行走打码通道"
        elif "429" in error:
            action = "发码限流，等 10 分钟或换邮箱渠道"
    elif step == "wait_code":
        action = "换邮箱渠道（mail.tm↔1secmail）；检查垃圾箱逻辑；加长超时"
    elif step == "register":
        if "422" in error:
            action = "读 missing field 报错补字段（脚本已自动做，仍失败说明字段类型特殊）"
        elif "exists" in error.lower() or "已注册" in error:
            action = "同邮箱已注册，换邮箱重试"
    elif step == "profile":
        if mode == "unknown":
            action = "无法识别注册流程 → 需要 Playwright 兜底或人工看一眼表单结构"
    record("register_failure", scenario, lesson, action,
           meta={"mode": mode, "url": url, "step": step})
    daily_finding(f"注册失败 {host}", {"mode": mode, "step": step,
                                       "error": error[:300]})


def on_mail_event(provider: str, event: str, detail: str = "") -> None:
    """邮箱渠道事件（可用/被封/慢）。"""
    scenario = f"{provider} · {event}"
    lesson = detail[:200]
    action = {
        "可用": "继续用，优先级保持",
        "被封": "降优先级，切下一个 provider",
        "慢": "收码超时阈值调大",
        "失败": "自动切换（MailChannel 已内置 mail.tm↔1secmail 互切）",
    }.get(event, "")
    record("mail_provider", scenario, lesson, action,
           meta={"provider": provider, "event": event,
                 "ts": time.strftime("%Y-%m-%d %H:%M")})


def on_reverse_finding(title: str, detail: str, action: str = "",
                       url: str = "") -> None:
    """逆向新发现（新端点模式/协议特征/绕法）。"""
    record("reverse_technique", title, detail, action, meta={"url": url})


def on_sched_lesson(pattern: str, detail: str, action: str = "") -> None:
    """调度经验（额度行为/风控条件）。"""
    record("sched_lesson", pattern, detail, action)


def stats() -> dict:
    """知识库统计。"""
    _ensure_files()
    out = {}
    for k, p in SECTIONS.items():
        if p.exists():
            text = p.read_text(encoding="utf-8")
            out[k] = {
                "file": str(p.relative_to(ROOT)),
                "entries": len(re.findall(r"^## ", text, re.M)),
                "bytes": len(text),
            }
    fd = KB / "findings"
    if fd.exists():
        out["findings"] = {
            "files": len(list(fd.glob("*.md"))),
            "latest": max((f.name for f in fd.glob("*.md")), default=""),
        }
    return out


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
