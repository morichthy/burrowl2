"""agent 钩子的通用入口（设计稿 18 D-25）：`burrowl hook <事件>`，从标准输入读 JSON。

不逐个 agent 适配：Claude Code、Codex 的钩子输入都带 agent 会话号（`session_id`），起因叫 `source` 或 `trigger`；
按 agent 会话号找 `reading_open(agent_session=…)` 记下的阅读会话。钩子的标准输出会被注入 agent 的上下文，
所以只在有用时输出：会话开始、压缩后放回一次完整内容，
用户发消息时只在人改了约定时提示；压缩后（post-compact，给能唤醒空闲 AI 的客户端）与回答结束时（stop）
要求 AI 核对（D-66、D-67），stop 每次压缩最多一次；任何错误都不影响 agent（调用方吞掉异常、退出码 0）。
"""
import json

from ..core.actor import Actor
from ..services import agent_sessions, reading_rules
from ..services.reading import KIND_ORDER

EVENTS = ("session-start", "pre-compact", "post-compact", "compact-summary", "prompt", "stop")
SUMMARY_KEYS = ("compact_summary", "compactSummary", "summary")
HOOK_ACTOR = Actor("system:hook", "system", "ses_hook")
LABEL = {"goal": "目标", "constraint": "约束", "decision": "决定", "lesson": "经验教训", "finding": "认知"}


def _agent_session(payload: dict) -> str | None:
    for key in ("session_id", "sessionId", "thread_id", "conversation_id"):
        if payload.get(key):
            return str(payload[key])
    return None


def render_working_set(ws_view: dict) -> str:
    lines = [f"## 约定 v{ws_view['version']}" + (f"｜目的：{ws_view['purpose']}" if ws_view.get("purpose") else "")]
    for kind in KIND_ORDER:
        items = [i for i in ws_view["items"] if i["kind"] == kind]
        if items:
            lines.append(f"{LABEL[kind]}：")
            lines += [f"- {i['key']} {i['text']}" + ("（用户确认过）" if i.get("confirmed") else "") for i in items]
    return "\n".join(lines if len(lines) > 1 else [*lines, "还没有写约定。"])


def render_materials(brief: dict) -> str:
    lines = ["## 材料索引（按需重读，不要一次全读）"]
    for m in brief["items"]:
        about = [f"段落 {'、'.join(m['anchors'])}"] if m.get("anchors") else []
        about += [f"支撑 {'、'.join(m['supports'])}"] if m.get("supports") else []
        about += [f"用来说明：{m['use']}"] if m.get("use") else []
        about += ["压缩前读的，引用前重读"] if m.get("stale") else []
        lines.append(f"- {m['id']} {m.get('title') or ''}" + (f"（{'；'.join(about)}）" if about else ""))
    lines += [f"- {brief['more']}"] if brief.get("more") else []
    lines += [f"搜过：{'；'.join(brief['searched'])}"] if brief.get("searched") else []
    lines += [f"当时没搜到：{'；'.join(brief['not_found_then'])}"] if brief.get("not_found_then") else []
    return "\n".join(lines) if len(lines) > 1 else ""


def render_loaded(ws, sid: str, state: dict) -> str:
    """压缩、恢复后放回的完整内容，与 reading_resume 返回的一致（D-58）。"""
    changed = [f"- {f['path']}（{'找不到' if f['drift'] == 'missing' else '有变化'}）"
               for f in ws.reading._files_view(state) if f["active"] and f["drift"]]  # noqa: SLF001
    parts = ["## 接回后的核对步骤\n" + "\n".join(reading_rules.RECHECK),
             render_working_set(ws.reading._working_set(state)),  # noqa: SLF001 - 同一套折叠，钩子只做展示
             render_materials(ws.reading.materials.brief(sid, state)),
             "## 上次确认后有变化的上下文文件\n" + "\n".join(changed) if changed else "",
             "## 交互规则\n" + reading_rules.FULL]
    return "\n\n".join(p for p in parts if p)


def _keep_summary(ws, payload: dict, sid: str, agent_sid: str) -> None:
    """客户端把压缩摘要交给钩子时存下来（D-70）；存不下不影响这条钩子本来的作用。"""
    text = next((payload[k] for k in SUMMARY_KEYS if isinstance(payload.get(k), str)), "")
    try:
        ws.reading.keep_summary(HOOK_ACTOR, sid, text, agent_sid)
    except Exception:  # noqa: BLE001, S110 - 见上
        pass


def _fork_step(parent: str | None, agent_sid: str) -> str:
    """分叉出的对话要开自己的阅读会话（D-34）：它的上下文是复制来的，里面的会话号属于原对话。"""
    which = f"原对话的阅读会话是 {parent}" if parent else "上下文里如果有 burrowl 的会话号（ses_…），它属于原对话"
    source = parent or "原会话号"
    return (f"burrowl：这是从另一个对话分叉出来的新对话。{which}，不要接着用它；要用 burrowl 时先调用 "
            f"reading_open(forked_from=\"{source}\", agent_session=\"{agent_sid}\") 开自己的阅读会话"
            "（会复制原来的约定），之后每次调用都带 reading_session=新返回的会话号。"
            + ("" if parent else "原对话没用过 burrowl 就不填 forked_from。"))


def _fork_parent(ws, payload: dict, agent_sid: str) -> str | None:
    """这个对话分叉自哪个阅读会话：按对话记录找原对话号，再找它的阅读会话。"""
    parent = agent_sessions.forked_from(agent_sid, payload.get("transcript_path"))
    return ws.reading.by_agent_session(parent) if parent else None


def run(ws, event: str, payload: dict) -> str:
    """返回要输出的文字（可能为空）。"""
    agent_sid = _agent_session(payload)
    sid = ws.reading.by_agent_session(agent_sid) if agent_sid else None
    source = str(payload.get("source") or payload.get("trigger") or "")
    if sid and event in ("session-start", "post-compact", "compact-summary"):
        _keep_summary(ws, payload, sid, agent_sid)
    if event == "compact-summary":  # 只存摘要、没有输出：给拿得到摘要但唤醒不了 AI 的客户端
        return ""
    if event == "session-start":
        if not sid:
            if not agent_sid:
                return ""
            parent = _fork_parent(ws, payload, agent_sid)
            if parent or source == "fork":
                if parent:
                    ws.reading.fork_hinted(HOOK_ACTOR, agent_sid, mark=True)
                return _fork_step(parent, agent_sid)
            return (f"burrowl：本 agent 会话号 {agent_sid}。这次任务要用 burrowl 时调用 "
                    f"reading_open(agent_session=\"{agent_sid}\")；如果是接着已有的阅读会话，"
                    f"用 reading_resume(session_id=ses_…, agent_session=\"{agent_sid}\") 接回"
                    "（分叉出来的用 reading_open 的 forked_from）。之后每次调用都带 reading_session=返回的会话号。")
        reason = {"compact": "上下文刚被压缩", "resume": "会话刚恢复",
                  "clear": "上下文刚被清空"}.get(source, "会话开始")
        if source == "fork":  # 有的 agent 分叉后仍报原对话号
            return _fork_step(sid, agent_sid)
        state = ws.reading.boundary(HOOK_ACTOR, sid, "compact" if source == "compact" else "resume", agent_sid)
        return (f"burrowl：{reason}；本任务的阅读会话是 {sid}，之后每次调用都带 reading_session=\"{sid}\"。"
                "以下就是 reading_resume 会返回的内容，不必再调用它；请现在按核对步骤核对，用 context_check 提交。\n\n"
                + render_loaded(ws, sid, state))
    if event == "pre-compact":
        if sid:
            ws.reading.compact(HOOK_ACTOR, sid, source or "auto", agent_sid)
        return ""
    if event == "post-compact":  # 与 session-start 可能同时运行：不记边界，边界由它们记
        return reading_rules.CHECK_NOW.format(sid=sid) if sid else ""
    if event == "stop":
        if sid and ws.reading.check_due(sid, "stop", agent_sid):
            return json.dumps({"decision": "block", "reason": reading_rules.CHECK_NOW.format(sid=sid)},
                              ensure_ascii=False)
        return ""
    if event == "prompt":
        if not sid:
            # 会话开始时对话记录可能还没写出来、看不出原对话：第一次发消息时补提醒一次
            if not agent_sid or ws.reading.fork_hinted(HOOK_ACTOR, agent_sid):
                return ""
            parent = _fork_parent(ws, payload, agent_sid)
            if not parent:
                return ""
            ws.reading.fork_hinted(HOOK_ACTOR, agent_sid, mark=True)
            return _fork_step(parent, agent_sid)
        state = ws.reading.state(sid)
        seen = ws.reading.seen_by(state, agent_sid)
        if state["human_version"] > seen:
            return (f"burrowl：人在工作台把阅读会话 {sid} 的约定改到了 v{state['version']}；"
                    f"请调用 context_get(since_version={seen}, reading_session=\"{sid}\", "
                    f"agent_session=\"{agent_sid}\") 拉取改动；与用户最新说的话冲突时以用户为准。")
        return ""
    raise ValueError(event)
