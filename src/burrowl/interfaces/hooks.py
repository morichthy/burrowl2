"""agent 钩子的通用入口（设计稿 18 D-25）：`burrowl hook <session-start|pre-compact|prompt>`，从标准输入读 JSON。

不逐个 agent 适配：Claude Code、Codex 的钩子输入都带 agent 会话号（`session_id`），起因叫 `source` 或 `trigger`；
按 agent 会话号找 `reading_open(agent_session=…)` 记下的阅读会话。钩子的标准输出会被注入 agent 的上下文，
所以只在有用时输出、尽量短；任何错误都不影响 agent（调用方吞掉异常、退出码 0）。
"""
from ..core.actor import Actor
from ..services import agent_sessions
from ..services.reading import KIND_ORDER, WORKING_SET_RULE

EVENTS = ("session-start", "pre-compact", "prompt")
HOOK_ACTOR = Actor("system:hook", "system", "ses_hook")
LABEL = {"goal": "目标", "constraint": "约束", "decision": "决定", "lesson": "经验教训", "finding": "认知"}


def _agent_session(payload: dict) -> str | None:
    for key in ("session_id", "sessionId", "thread_id", "conversation_id"):
        if payload.get(key):
            return str(payload[key])
    return None


def render_working_set(ws_view: dict) -> str:
    lines = [f"工作集 v{ws_view['version']}" + (f"｜目的：{ws_view['purpose']}" if ws_view.get("purpose") else "")]
    for kind in KIND_ORDER:
        items = [i for i in ws_view["items"] if i["kind"] == kind]
        if items:
            lines.append(f"{LABEL[kind]}：")
            lines += [f"- {i['key']} {i['text']}" for i in items]
    return "\n".join(lines)


def _fork_step(parent: str | None, agent_sid: str) -> str:
    """分叉出的对话要开自己的阅读会话（D-34）：它的上下文是复制来的，里面的会话号属于原对话。"""
    which = f"原对话的阅读会话是 {parent}" if parent else "上下文里如果有 burrowl 的会话号（ses_…），它属于原对话"
    source = parent or "原会话号"
    return (f"burrowl：这是从另一个对话分叉出来的新对话。{which}，不要接着用它；要用 burrowl 时先调用 "
            f"reading_open(forked_from=\"{source}\", agent_session=\"{agent_sid}\") 开自己的阅读会话"
            "（会复制原来的工作集），之后每次调用都带 reading_session=新返回的会话号。"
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
        state = ws.reading.state(sid)
        reason = {"compact": "上下文刚被压缩", "resume": "会话刚恢复",
                  "clear": "上下文刚被清空"}.get(source, "会话开始")
        if source == "fork":  # 有的 agent 分叉后仍报原对话号
            return _fork_step(sid, agent_sid)
        r = "compact" if source == "compact" else "resume"
        step = (f"请先调用 reading_resume(session_id=\"{sid}\", reason=\"{r}\")，"
                f"按返回的规程核对后用 context_check 提交；之后每次调用都带 reading_session=\"{sid}\"。")
        view = ws.reading._working_set(state)  # noqa: SLF001 - 同一套折叠，钩子只做展示
        return f"burrowl：{reason}；本任务的阅读会话是 {sid}。{step}\n{WORKING_SET_RULE}\n\n{render_working_set(view)}"
    if event == "pre-compact":
        if sid:
            ws.reading.compact(HOOK_ACTOR, sid, source or "auto")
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
            return (f"burrowl：人在工作台把阅读会话 {sid} 的工作集改到了 v{state['version']}；"
                    f"请调用 context_get(since_version={seen}, reading_session=\"{sid}\", "
                    f"agent_session=\"{agent_sid}\") 拉取改动。")
        return ""
    raise ValueError(event)
