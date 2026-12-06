"""agent 钩子的通用入口（设计稿 18 D-25）：`burrowl hook <session-start|pre-compact|prompt>`，从标准输入读 JSON。

不逐个 agent 适配：Claude Code、Codex 的钩子输入都带 agent 会话号（`session_id`），起因叫 `source` 或 `trigger`；
按 agent 会话号找 `reading_open(agent_session=…)` 记下的阅读会话。钩子的标准输出会被注入 agent 的上下文，
所以只在有用时输出、尽量短；任何错误都不影响 agent（调用方吞掉异常、退出码 0）。
"""
from ..core.actor import Actor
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


def run(ws, event: str, payload: dict) -> str:
    """返回要输出的文字（可能为空）。"""
    agent_sid = _agent_session(payload)
    sid = ws.reading.by_agent_session(agent_sid) if agent_sid else None
    source = str(payload.get("source") or payload.get("trigger") or "")
    if event == "session-start":
        if not sid:
            if not agent_sid:
                return ""
            return (f"burrowl：本 agent 会话号 {agent_sid}。这次任务要用 burrowl 时调用 "
                    f"reading_open(agent_session=\"{agent_sid}\")；如果是接着已有的阅读会话，"
                    "用 reading_resume(session_id=ses_…) 接回（分叉出来的用 reading_open 的 forked_from）。")
        state = ws.reading.state(sid)
        reason = {"compact": "上下文刚被压缩", "resume": "会话刚恢复", "fork": "这是分叉出的会话",
                  "clear": "上下文刚被清空"}.get(source, "会话开始")
        if source == "fork":
            step = f"请调用 reading_open(forked_from=\"{sid}\") 开新的阅读会话。"
        else:
            r = "compact" if source == "compact" else "resume"
            step = (f"请先调用 reading_resume(session_id=\"{sid}\", reason=\"{r}\")，"
                    "按返回的规程核对后用 context_check 提交。")
        view = ws.reading._working_set(state)  # noqa: SLF001 - 同一套折叠，钩子只做展示
        return f"burrowl：{reason}；本任务的阅读会话是 {sid}。{step}\n{WORKING_SET_RULE}\n\n{render_working_set(view)}"
    if event == "pre-compact":
        if sid:
            ws.reading.compact(HOOK_ACTOR, sid, source or "auto")
        return ""
    if event == "prompt":
        if not sid:
            return ""
        state = ws.reading.state(sid)
        if state["human_version"] > state["ai_version"]:
            return (f"burrowl：人在工作台把阅读会话 {sid} 的工作集改到了 v{state['version']}；"
                    f"请调用 context_get(since_version={state['ai_version']}) 拉取改动。")
        return ""
    raise ValueError(event)
