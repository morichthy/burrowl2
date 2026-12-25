"""长对话的上下文管理（设计稿 18）：会话号、工作集、上下文文件清单、边界与核对、钩子、说明文件里的固定文字。"""
import asyncio
import json

import pytest

from burrowl.core.actor import Actor
from burrowl.core.errors import BurrowlError
from burrowl.interfaces import agent_setup, hooks, runtime
from burrowl.interfaces.mcp import build_server
from burrowl.interfaces.registry import Ctx, call
from burrowl.services import reading_rules
from burrowl.services.reading import estimate_tokens


def _mcp(ws, sid=None):
    return Ctx(ws=ws, actor=runtime.actor_for("mcp", session_id=sid), channel="mcp")


def _http(ws, human):
    return Ctx(ws=ws, actor=human, channel="http")


# ---------- A 会话号（AC-01） ----------
def _tools(ws, script):
    """经真实 MCP 客户端调用：script(t) 里用 await t(工具名, **参数)。同一个 client 就是同一个连接、同一个进程。"""
    async def run():
        from mcp.client import Client
        async with Client(build_server(ws)) as client:
            async def t(name, **args):
                return json.loads((await client.call_tool(name, args)).content[0].text)
            return await script(t)
    return asyncio.run(run())


def test_every_call_names_its_session_even_with_one_task(ws, pump_log):
    """没有"当前会话"：只有一个任务、甚至还没有任务打开会话时，不指明会话的调用也一律拒绝（D-27）。"""
    async def script(t):
        before = await t("artifact_read", artifact_id=pump_log["id"])
        first = await t("reading_open", purpose="任务一")
        other = await t("search", query="泵压")  # 另一个还没打开会话的任务，第一个任务还没带过会话号
        resume = await t("reading_resume")
        second = await t("reading_open", purpose="任务二")
        return first, second, (before, other, resume)

    first, second, refused = _tools(ws, script)
    assert {r["error"]["code"] for r in refused} == {"SESSION_REQUIRED"}
    assert first["session_id"] != second["session_id"] and second["working_set"]["items"] == []
    view = ws.reading.get(first["session_id"])
    assert view["materials"] == view["searches"] == []


def test_concurrent_tasks_in_one_process_do_not_mix(ws, pump_log):
    """一个 MCP 进程里两个任务交替调用（2.6.0 及以前按进程归属会互相串，D-27）。"""
    async def script(t):
        a = (await t("reading_open", purpose="任务A"))["session_id"]
        await t("context_update", set=[{"kind": "constraint", "text": "不要停泵"}], reading_session=a)
        early = await t("search", query="泵压")  # B 还没打开会话就调用：不能记到 A 名下
        b = (await t("reading_open", purpose="任务B"))["session_id"]
        await t("artifact_read", artifact_id=pump_log["id"], reading_session=a)
        await t("context_update", set=[{"kind": "constraint", "text": "可以停泵"}], reading_session=b)
        await t("reading_resume", session_id=a, reason="compact")  # A 接回不影响 B
        await t("context_update", set=[{"key": "C-1", "text": "停泵不超过 2 分钟"}], reading_session=b)
        wrote = await t("judgment_write", kind="thought", subkind="question", text="A 的思路：先查入口阀", reading_session=a)
        refused = await t("judgment_write", kind="thought", subkind="question", text="B 改写 A 的", revises=wrote["id"], revise_reason="x", reading_session=b)
        before = len(ws.ledger.query("SELECT id FROM events"))
        omitted = await t("context_update", set=[{"kind": "goal", "text": "归属不明"}])
        assert len(ws.ledger.query("SELECT id FROM events")) == before  # 被拒绝的调用什么都没写
        free = [await t("reading_list"), await t("system_status"), await t("reading_get", session_id=b)]
        return a, b, early, wrote, refused, omitted, free

    a, b, early, wrote, refused, omitted, free = _tools(ws, script)
    assert early["error"]["code"] == omitted["error"]["code"] == "SESSION_REQUIRED"
    assert refused["ok"] is False and "error" not in free[1] and free[2]["purpose"] == "任务B"
    va, vb = ws.reading.get(a), ws.reading.get(b)
    assert [i["text"] for i in va["working_set"]["items"]] == ["不要停泵"]
    assert [i["text"] for i in vb["working_set"]["items"]] == ["停泵不超过 2 分钟"]
    assert [r["id"] for r in va["materials"]] == [pump_log["id"]] and vb["materials"] == []
    assert [w["id"] for w in va["written"]] == [wrote["id"]] and vb["written"] == []
    assert len(va["reports"]) == 1 and vb["reports"] == []
    assert va["shared_process"] == [{"session_id": b, "title": "任务B", "may_mix": False}]


def test_parallel_calls_keep_their_own_session(ws):
    async def script(t):
        opened = await asyncio.gather(*(t("reading_open", purpose=f"任务{i}") for i in range(4)))
        ids = [o["session_id"] for o in opened]
        await asyncio.gather(*(t("context_update", set=[{"kind": "goal", "text": f"{i}-{n}"}], reading_session=sid)
                               for n in range(5) for i, sid in enumerate(ids)))
        return ids

    ids = _tools(ws, script)
    assert len(set(ids)) == 4
    for i, sid in enumerate(ids):
        assert ws.reading.get(sid)["purpose"] == f"任务{i}"
        assert {x["text"] for x in ws.reading.state(sid)["items"].values()} == {f"{i}-{n}" for n in range(5)}


def test_explicit_session_works_after_restart_and_is_checked(ws, ai, monkeypatch):
    ws.reading.open(ai, purpose="别的身份")
    mine = Actor("ai:mcp", "ai", "ses_01JC000000000000000000000A")
    ws.reading.open(mine, purpose="重启前的任务")

    async def script(t):
        return [await t("context_update", set=[{"kind": "goal", "text": "继续"}], reading_session=sid)
                for sid in (mine.session_id, ai.session_id, "ses_nope", 3)]

    ok, other, missing, bad = _tools(ws, script)
    assert ok["session_id"] == mine.session_id
    assert [r["error"]["code"] for r in (other, missing, bad)] == ["FORBIDDEN", "NOT_FOUND", "INVALID_ARGUMENT"]
    monkeypatch.setenv("BURROWL_SESSION", "ses_fixed")
    monkeypatch.setattr(runtime, "_PROCESS_SESSION", "ses_fixed")
    (switched, *_) = _tools(ws, script)
    assert switched["error"]["code"] == "INVALID_ARGUMENT"  # burrowl 启动的 agent 会话号固定


def test_resuming_two_sessions_does_not_merge_one_into_the_other(ws):
    """前一个会话只有零散记录、没有 reading.open 时，后一个任务接回自己的会话不能把它并走。"""
    a, b = (Actor("ai:mcp", "ai", f"ses_01JC000000000000000000000{x}") for x in "AB")
    ws.capture.log(a, "measure", input={}, output="A 的记录")
    ws.reading.open(b, purpose="B")

    async def script(t):
        for s in (a, b):
            await t("reading_resume", session_id=s.session_id)

    _tools(ws, script)
    assert ws.reading.members(b.session_id) == [b.session_id]
    assert ws.reading.resolve(a.session_id) == a.session_id
    # 旧版写下的 attach（from 指向上一个任务的会话）读取时也不再并入
    ws.capture.log(b, "reading.attach", input={"from": a.session_id}, source_class="inferred")
    assert ws.reading.members(b.session_id) == [b.session_id]


def test_agent_session_maps_after_resume_and_duplicate_open_is_flagged(ws):
    async def script(t):
        first = await t("reading_open", purpose="x", agent_session="cc-1")
        again = await t("reading_open", purpose="x", agent_session="cc-1")
        await t("reading_resume", session_id=first["session_id"], reason="resume", agent_session="cc-2")
        return first, again

    first, again = _tools(ws, script)
    assert "existing_session" not in first and again["existing_session"] == first["session_id"]
    assert ws.reading.by_agent_session("cc-2") == first["session_id"]
    assert ws.reading.get(first["session_id"])["agent_sessions"] == ["cc-1", "cc-2"]


def test_old_process_bound_sessions_are_marked_as_possibly_mixed(ws):
    a, b, c = (Actor("ai:mcp", "ai", f"ses_01JC000000000000000000000{x}") for x in "ABC")
    ws.capture.log(a, "reading.open", input={"process_session": a.session_id, "purpose": "A"}, source_class="inferred")
    ws.capture.log(b, "reading.open", input={"process_session": a.session_id, "purpose": "B"}, source_class="inferred")
    ws.reading.open(c, purpose="另一个进程")
    assert ws.reading.get(a.session_id)["shared_process"] == [{"session_id": b.session_id, "title": "B", "may_mix": True}]
    assert ws.reading.get(c.session_id)["shared_process"] == []


def test_tool_schema_requires_reading_session(ws):
    async def run():
        from mcp.client import Client
        async with Client(build_server(ws)) as client:
            return (await client.list_tools()).tools

    for tool in asyncio.run(run()):
        schema = tool.input_schema
        own = tool.name in ("reading_open", "reading_resume")
        free = tool.name in ("reading_list", "server_info", "system_status", "vocab_get", "workspace_list",
                             "reading_get", "session_events")
        assert ("reading_session" in schema["properties"]) == (not own)
        assert ("reading_session" in schema.get("required", [])) == (not own and not free), tool.name


def test_resume_after_restart_records_process_once(ws, monkeypatch):
    sid = call(_mcp(ws), "reading.open", {"purpose": "核对泵压"})["session_id"]
    monkeypatch.setattr(runtime, "_PROCESS_SESSION", "ses_01JC00000000000000000NEW1")  # 模拟 MCP 重启
    for reason in ("restart", "compact"):
        out = call(_mcp(ws), "reading.resume", {"session_id": sid, "reason": reason})
        assert out["session_id"] == sid and out["recheck"] and out["rules"]
    view = ws.reading.get(sid)
    assert len(view["attaches"]) == 1 and len(view["reports"]) == 2
    assert [s["session_id"] for s in ws.reading.sessions()] == [sid]


def test_old_process_records_still_merge_on_read(ws, ai, pump_log):
    """旧版（2.6.0 及以前）接回前记在进程会话号下的零散记录，读取时仍并入。"""
    ws.reading.open(ai, purpose="核对泵压")
    loose = Actor(ai.id, "ai", "ses_01JC00000000000000000NEW1")
    ws.artifacts.read(loose, pump_log["id"], None)
    ws.reading.resume(loose, ai.session_id, reason="restart")
    assert [r["id"] for r in ws.reading.get(ai.session_id)["materials"]] == [pump_log["id"]]
    assert ws.reading.get(loose.session_id)["session_id"] == ai.session_id


def test_resume_refuses_other_ai_identity_and_unknown_session(ws, ai):
    ws.reading.open(ai, purpose="别人的会话")
    other = Actor("ai:other", "ai", "ses_01JC0000000000000000000009")
    with pytest.raises(BurrowlError) as e:
        ws.reading.resume(other, ai.session_id, reason="resume")
    assert e.value.code == "FORBIDDEN"
    with pytest.raises(BurrowlError) as e:
        ws.reading.resume(other, "ses_nope", reason="resume")
    assert e.value.code == "NOT_FOUND"


def test_fixed_session_does_not_switch(ws, ai, monkeypatch):
    monkeypatch.setenv("BURROWL_SESSION", ai.session_id)
    ws.reading.open(ai, purpose="一")
    again = ws.reading.open(ai, purpose="二", fixed=True)
    assert again["session_id"] == ai.session_id
    ws.reading.open(Actor(ai.id, "ai", "ses_01JC0000000000000000000005"), purpose="另一个")
    with pytest.raises(BurrowlError) as e:
        ws.reading.resume(ai, "ses_01JC0000000000000000000005", fixed=True)
    assert e.value.code == "INVALID_ARGUMENT"


def test_fork_copies_working_set(ws, ai):
    ws.reading.open(ai, purpose="原任务")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不动 3 号泵"}])
    child = Actor(ai.id, "ai", "ses_01JC0000000000000000000007")
    out = ws.reading.open(child, forked_from=ai.session_id)
    assert out["forked_from"] == ai.session_id
    assert [(i["key"], i["text"]) for i in out["working_set"]["items"]] == [("C-1", "不动 3 号泵")]
    assert out["working_set"]["purpose"] == "原任务"
    ws.reading.update(child, set=[{"key": "C-1", "text": "3 号泵只读不写"}])
    assert ws.reading.state(ai.session_id)["items"]["C-1"]["text"] == "不动 3 号泵"  # 不影响来源会话


def _transcript(home, agent_sid, *rows):
    """仿 Claude Code 的对话记录：rows 是 (对话号, 标题或 None)。"""
    folder = home / ".claude" / "projects" / "proj"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{agent_sid}.jsonl"
    path.write_text("".join(json.dumps({"type": "custom-title", "customTitle": title, "sessionId": sid} if title else
                                       {"type": "user", "sessionId": sid}, ensure_ascii=False) + "\n"
                            for sid, title in rows), encoding="utf-8")
    return path


def test_forked_conversation_opens_its_own_session(ws, ai, agent_home):
    """agent 里分叉对话（D-34）：新对话号查不到阅读会话，钩子按对话记录找到原会话，要求另开一个。"""
    ws.reading.open(ai, purpose="原任务", agent_session="chat-parent")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不动 3 号泵"}])
    start = {"session_id": "chat-child-1", "source": "fork"}
    text = hooks.run(ws, "session-start", start)  # 对话记录还没写出来：不知道原会话号，让 AI 用上下文里的那个
    assert "forked_from=" in text and ai.session_id not in text and "不要接着用" in text
    path = _transcript(agent_home, "chat-child-1", ("chat-parent", None), ("chat-child-1", None))
    want = f'reading_open(forked_from="{ai.session_id}", agent_session="chat-child-1")'
    assert want in hooks.run(ws, "prompt", {"session_id": "chat-child-1", "transcript_path": str(path)})
    assert hooks.run(ws, "prompt", {"session_id": "chat-child-1"}) == ""  # 只补提醒一次
    assert want in hooks.run(ws, "session-start", start)
    assert want in ws.reading.resume(ai, agent_session="chat-child-1")["fork_note"]  # AI 直接接回原会话时也提示

    child = ws.reading.open(ai, forked_from=ai.session_id, agent_session="chat-child-1")
    assert child["session_id"] != ai.session_id and "fork_note" not in child
    assert [i["text"] for i in child["working_set"]["items"]] == ["不动 3 号泵"]
    assert child["session_id"] in hooks.run(ws, "session-start", {"session_id": "chat-child-1", "source": "resume"})
    assert ai.session_id in hooks.run(ws, "session-start", {"session_id": "chat-parent", "source": "resume"})
    assert [f["session_id"] for f in ws.reading.get(ai.session_id)["forks"]] == [child["session_id"]]
    assert "fork_note" not in ws.reading.resume(Actor(ai.id, "ai", child["session_id"]), agent_session="chat-child-1")


def test_unforked_conversation_gets_no_fork_hint(ws, ai, agent_home):
    ws.reading.open(ai, purpose="x", agent_session="chat-parent")
    _transcript(agent_home, "chat-plain", ("chat-plain", None), ("chat-parent", None))  # 自己的行在最前：不是分叉
    assert hooks.run(ws, "prompt", {"session_id": "chat-plain"}) == ""
    assert "分叉出来的新对话" not in hooks.run(ws, "session-start", {"session_id": "chat-plain", "source": "startup"})


def test_title_is_the_first_purpose_and_only_humans_change_it(ws, ai, human):
    """AI 每轮改写目的，标题不跟着变；人改的标题不动工作集版本、不提示 AI（D-37）。"""
    sid = call(_mcp(ws, ai.session_id), "reading.open", {"purpose": "核对 3 号泵"})["session_id"]
    for text in ("读日志", "写报告"):
        call(_mcp(ws, sid), "context.update", {"purpose": text})
    http = _http(ws, human)

    def shown():
        view = call(http, "reading.get", {"session_id": sid})
        row = next(s for s in call(http, "reading.list", {}) if s["session_id"] == sid)
        assert (view["title"], view["purpose"]) == (row["title"], row["purpose"])
        return view["title"], view["purpose"]
    assert shown() == ("核对 3 号泵", "写报告")
    version = ws.reading.state(sid)["version"]
    call(http, "context.rename", {"session_id": sid, "title": "三号泵"})
    call(_mcp(ws, sid), "context.update", {"purpose": "收尾", "base_version": version})
    assert shown() == ("三号泵", "收尾") and ws.reading.notice(_mcp(ws, sid).actor) is None
    child = call(_mcp(ws, ai.session_id), "reading.open", {"forked_from": sid})["session_id"]
    own = call(_mcp(ws, ai.session_id), "reading.open", {"forked_from": sid, "purpose": "换个思路"})["session_id"]
    assert (ws.reading.state(child)["title"], ws.reading.state(own)["title"]) == ("三号泵", "换个思路")
    call(http, "context.rename", {"session_id": sid, "title": ""})  # 清空恢复成第一次写的目的
    assert shown()[0] == "核对 3 号泵"
    with pytest.raises(BurrowlError):
        call(_mcp(ws, sid), "context.rename", {"session_id": sid, "title": "AI 改名"})
    with pytest.raises(BurrowlError):
        call(http, "context.rename", {"session_id": "ses_01JC0000000000000000000099", "title": "x"})


def test_workbench_shows_titles_of_bound_conversations(ws, ai, human, agent_home):
    """标题读 agent 本机文件里的现名，读不到用 AI 报的；只给工作台（D-35）。"""
    _transcript(agent_home, "chat-claude", ("chat-parent", "原对话标题"), ("chat-claude", "旧名"), ("chat-claude", "新名"))
    (agent_home / ".codex").mkdir()
    (agent_home / ".codex" / "session_index.jsonl").write_text(
        '{"id":"chat-codex","thread_name":"Codex 对话"}\n坏行\n', encoding="utf-8")
    ws.reading.open(ai, purpose="x", agent_session="chat-claude", agent_title="AI 报的")
    ws.reading.resume(ai, agent_session="chat-codex")
    ws.reading.resume(ai, agent_session="chat-other", agent_title="别的 agent")
    ws.reading.resume(ai, agent_session="../../secret")
    want = ["新名", "Codex 对话", "别的 agent", None]
    view = call(_http(ws, human), "reading.get", {"session_id": ai.session_id})
    assert [c["title"] for c in view["agent_chats"]] == want
    assert [c["title"] for c in call(_http(ws, human), "reading.list", {})[0]["agent_chats"]] == want
    for name, args in (("reading.get", {"session_id": ai.session_id}), ("reading.list", {})):
        assert "新名" not in json.dumps(call(_mcp(ws, ai.session_id), name, args), ensure_ascii=False)
    _transcript(agent_home, "chat-claude", ("chat-claude", "又改了名字"))
    assert call(_http(ws, human), "reading.list", {})[0]["agent_chats"][0]["title"] == "又改了名字"


# ---------- B 工作集（AC-02） ----------
def test_working_set_keeps_only_current_state(ws, ai, pump_log):
    ws.reading.open(ai, purpose="核对泵压")
    out = ws.reading.update(ai, set=[{"kind": "goal", "text": "核对 2 号泵出口压力"},
                                     {"kind": "constraint", "text": "不要停泵", "said": "别停泵"},
                                     {"kind": "lesson", "text": "压力表读数要等 5 分钟稳定", "refs": [pump_log["id"]]}])
    assert out["keys"] == ["G-1", "C-1", "L-1"] and out["version"] == 1
    ws.reading.update(ai, set=[{"key": "C-1", "text": "可以短暂停泵，但不超过 2 分钟"}], remove=["G-1"])
    ws.reading.update(ai, set=[{"kind": "goal", "text": "核对入口阀"}])
    items = ws.reading.get_working_set(ai)["working_set"]["items"]
    assert [(i["key"], i["text"]) for i in items] == [("G-2", "核对入口阀"), ("C-1", "可以短暂停泵，但不超过 2 分钟"),
                                                      ("L-1", "压力表读数要等 5 分钟稳定")]
    assert items[1]["said"] == "别停泵"  # 改写正文时原话沿用
    diff = ws.reading.get_working_set(ai, since_version=1)
    assert {i["key"] for i in diff["changed"]} == {"C-1", "G-2"} and diff["removed"] == ["G-1"]
    assert len(ws.reading.get(ai.session_id)["history"]) == 3  # 历史在第三层可查


def test_working_set_validation(ws, ai, human):
    ws.reading.open(ai, purpose="x")
    cases = [({"set": [{"kind": "wish", "text": "x"}]}, "INVALID_ARGUMENT"),
             ({"set": [{"kind": "goal", "text": " "}]}, "INVALID_ARGUMENT"),
             ({"set": [{"key": "G-9", "text": "x"}]}, "NOT_FOUND"),
             ({"set": [{"kind": "goal", "text": "x", "refs": ["art_nope"]}]}, "NOT_FOUND"),
             ({"remove": ["C-9"]}, "NOT_FOUND"), ({}, "INVALID_ARGUMENT")]
    for kwargs, code in cases:
        with pytest.raises(BurrowlError) as e:
            ws.reading.update(ai, **kwargs)
        assert e.value.code == code, kwargs
    with pytest.raises(BurrowlError):
        ws.reading.update(human, set=[{"kind": "goal", "text": "x"}])  # 人要指明会话


def test_over_budget_warns_and_enters_pending(ws, ai):
    ws.reading.open(ai, purpose="x")
    ws.config.setdefault("reading", {})["working_set_budget"] = 50
    out = ws.reading.update(ai, set=[{"kind": "finding", "text": "很长的认知" * 20}])
    assert out["tokens"] > 50 and "OVER_BUDGET" in out["warnings"][0]
    assert [p["type"] for p in ws.reading.get(ai.session_id)["pending"]] == ["over_budget"]


def test_human_edit_reaches_ai_as_notice_once_pulled(ws, human):
    sid = call(_mcp(ws), "reading.open", {"purpose": "x"})["session_id"]
    call(_mcp(ws, sid), "context.update", {"set": [{"kind": "constraint", "text": "周五前完成"}]})
    assert ws.reading.notice(runtime.actor_for("mcp", session_id=sid)) is None
    call(_http(ws, human), "context.edit", {"session_id": sid, "set": [{"key": "C-1", "text": "周四前完成"}]})
    notice = ws.reading.notice(runtime.actor_for("mcp", session_id=sid))
    assert "v2" in notice and "since_version=1" in notice
    diff = call(_mcp(ws, sid), "context.get", {"since_version": 1})
    assert [i["text"] for i in diff["changed"]] == ["周四前完成"]
    assert ws.reading.notice(runtime.actor_for("mcp", session_id=sid)) is None
    with pytest.raises(BurrowlError):  # MCP 不能用人的编辑操作
        call(_mcp(ws, sid), "context.edit", {"session_id": sid, "remove": ["C-1"]})


def test_ai_cannot_silently_overwrite_unseen_human_edit(ws, ai, human):
    """人改了工作集、AI 还没拉取（D-30）：AI 写别的项后提示仍在；改人改过的项被拒绝，拉取后才能改。"""
    ws.reading.open(ai, purpose="x")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "周五前完成"}, {"kind": "goal", "text": "目标"}])
    ws.reading.update(human, set=[{"key": "C-1", "text": "周四前完成"}], purpose="人改的目的", session_id=ai.session_id)
    ws.reading.update(ai, set=[{"key": "G-1", "text": "新目标"}])
    assert "since_version=1" in ws.reading.notice(ai)
    for change in ({"set": [{"key": "C-1", "text": "周五前完成"}]}, {"remove": ["C-1"]}, {"purpose": "AI 的目的"}):
        with pytest.raises(BurrowlError) as e:
            ws.reading.update(ai, **change)
        assert e.value.code == "WORKING_SET_CHANGED" and e.value.details["since_version"] == 1
    assert "周四前完成" in str(ws.reading.get_working_set(ai, since_version=1)["changed"])
    assert ws.reading.notice(ai) is None
    ws.reading.update(ai, set=[{"key": "C-1", "text": "周四中午前完成"}])
    assert ws.reading.state(ai.session_id)["items"]["C-1"]["text"] == "周四中午前完成"


def test_two_conversations_on_one_session_do_not_overwrite_each_other(ws, ai):
    """两个对话同时用一个阅读会话（D-32）：各带 base_version，改到对方改过的项被拒绝，改别的项时带回漏看的改动。"""
    ws.reading.open(ai, purpose="x")
    base = ws.reading.update(ai, set=[{"kind": "constraint", "text": "周五前完成"},
                                      {"kind": "goal", "text": "目标"}])["version"]
    ws.reading.update(ai, set=[{"key": "C-1", "text": "周四前完成"}], base_version=base)  # 对话一
    with pytest.raises(BurrowlError) as e:  # 对话二手上还是旧版
        ws.reading.update(ai, set=[{"key": "C-1", "text": "周六前完成"}], base_version=base)
    assert e.value.code == "WORKING_SET_CHANGED" and e.value.details["since_version"] == base
    out = ws.reading.update(ai, set=[{"key": "G-1", "text": "新目标"}], base_version=base)
    assert [i["text"] for i in out["missed"]["changed"]] == ["周四前完成"]
    assert "missed" not in ws.reading.update(ai, remove=["C-1"], base_version=out["version"])
    with pytest.raises(BurrowlError) as e:
        ws.reading.update(ai, remove=["G-1"], base_version=99)
    assert e.value.code == "INVALID_ARGUMENT"


def test_base_version_does_not_bypass_unseen_human_edit(ws, ai, human):
    ws.reading.open(ai, purpose="x")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "a"}, {"kind": "goal", "text": "g"}])
    ws.reading.update(human, set=[{"key": "C-1", "text": "b"}], session_id=ai.session_id)
    newest = ws.reading.update(ai, set=[{"key": "G-1", "text": "g2"}])["version"]
    with pytest.raises(BurrowlError) as e:
        ws.reading.update(ai, set=[{"key": "C-1", "text": "c"}], base_version=newest)
    assert e.value.code == "WORKING_SET_CHANGED"


def test_prompt_hook_tracks_each_conversation(ws, ai, human):
    """一个对话拉取了人的改动，用同一阅读会话的另一个对话仍会收到提示（D-32）。"""
    ws.reading.open(ai, purpose="x", agent_session="cc-1")
    ws.reading.resume(ai, agent_session="cc-2")
    ws.reading.update(human, set=[{"kind": "goal", "text": "人加的"}], session_id=ai.session_id)
    ask = {n: hooks.run(ws, "prompt", {"session_id": n}) for n in ("cc-1", "cc-2")}
    assert all(f'agent_session="{n}"' in text for n, text in ask.items())
    ws.reading.get_working_set(ai, 0, "cc-1")
    assert "context_get" not in hooks.run(ws, "prompt", {"session_id": "cc-1"})
    assert "context_get" in hooks.run(ws, "prompt", {"session_id": "cc-2"})
    ws.reading.get_working_set(ai, 0, "cc-2")
    assert "context_get" not in hooks.run(ws, "prompt", {"session_id": "cc-2"})


def test_mcp_result_carries_notice_only_when_human_changed(ws, human):
    async def run(calls):
        from mcp.client import Client
        async with Client(build_server(ws)) as client:
            return [json.loads((await client.call_tool(n, a)).content[0].text) for n, a in calls]

    opened, plain = asyncio.run(run([("reading_open", {"purpose": "x"}), ("system_status", {})]))
    assert "notice" not in plain
    ws.reading.update(human, set=[{"kind": "goal", "text": "人加的目标"}], session_id=opened["session_id"])
    (status,) = asyncio.run(run([("system_status", {"reading_session": opened["session_id"]})]))
    assert "context_get" in status["notice"]


# ---------- C 文件清单（AC-03） ----------
def test_files_register_confirm_drift_and_snapshots(ws, ai, human, tmp_path):
    ws.reading.open(ai, purpose="x")
    plan, rules = tmp_path / "PLAN.md", tmp_path / "CLAUDE.md"
    plan.write_text("# 计划 v1", encoding="utf-8")
    rules.write_text("# 规则", encoding="utf-8")
    ws.reading.files(ai, register=[{"path": str(plan), "kind": "plan"}, {"path": str(rules), "kind": "rules"}],
                     confirm=True)
    view = ws.reading.get(ai.session_id)
    assert view["status"]["files_confirmed"] and view["status"]["drift"] == 0
    plan_view = next(f for f in view["files"] if f["kind"] == "plan")
    assert len(plan_view["snapshots"]) == 1
    assert not next(f for f in view["files"] if f["kind"] == "rules")["snapshots"]  # 规则类只留指纹

    plan.write_text("# 计划 v2", encoding="utf-8")
    rules.unlink()
    view = ws.reading.get(ai.session_id)
    drift = {f["kind"]: f["drift"] for f in view["files"]}
    assert drift == {"plan": "changed", "rules": "missing"} and not view["status"]["files_confirmed"]
    ws.reading.files(ai, unregister=[str(rules)], confirm=True)
    view = ws.reading.get(ai.session_id)
    assert view["status"]["files_confirmed"] and view["status"]["drift"] == 0
    snaps = next(f for f in view["files"] if f["kind"] == "plan")["snapshots"]
    assert len(snaps) == 2

    http = _http(ws, human)
    live = call(http, "reading.file", {"session_id": ai.session_id, "path": str(plan)})
    assert live["text"] == "# 计划 v2"
    old = call(http, "reading.file", {"session_id": ai.session_id, "path": str(plan), "snapshot": snaps[0]["sha256"]})
    assert old["text"] == "# 计划 v1"
    other = tmp_path / "secret.md"
    other.write_text("x", encoding="utf-8")
    assert call(http, "reading.file", {"session_id": ai.session_id, "path": str(other)})["available"] is False
    with pytest.raises(BurrowlError) as e:  # MCP 不能用它读本机文件
        call(Ctx(ws=ws, actor=ai, channel="mcp"), "reading.file", {"session_id": ai.session_id, "path": str(plan)})
    assert e.value.code == "FORBIDDEN"


def test_files_rules_and_big_file_tail(ws, ai, tmp_path):
    ws.reading.open(ai, purpose="x")
    with pytest.raises(BurrowlError):
        ws.reading.files(ai, register=[{"path": "relative.md", "kind": "plan"}])
    with pytest.raises(BurrowlError):
        ws.reading.files(ai, register=[{"path": str(tmp_path / "a.md"), "kind": "diary"}])
    big = tmp_path / "talk.jsonl"
    big.write_bytes(b"a" * (512 * 1024) + b"END")
    ws.reading.files(ai, register=[{"path": str(big), "kind": "transcript"}])
    out = ws.reading.read_file(ai.session_id, str(big))
    assert out["text"].endswith("END") and "末尾" in out["truncated"]
    key = tmp_path / "id.pem"
    key.write_text("K", encoding="utf-8")
    ws.reading.files(ai, register=[{"path": str(key), "kind": "other"}])
    assert ws.reading.read_file(ai.session_id, str(key))["available"] is False


# ---------- D 边界与核对（AC-04） ----------
def test_resume_lists_stale_reads_and_check_feeds_pending(ws, ai, human, pump_log):
    ctx = Ctx(ws=ws, actor=ai, channel="mcp")
    ws.reading.open(ai, purpose="核对泵压")
    read = call(ctx, "artifact.read", {"artifact_id": pump_log["id"]})
    out = ws.reading.resume(ai, reason="compact")
    stale = out["materials"]["items"]
    assert [s["id"] for s in stale] == [pump_log["id"]] and stale[0]["anchors"] and stale[0]["stale"]

    j = call(ctx, "judgment.write", {"kind": "conclusion", "text": "2号泵出口压力 0.82 MPa",
                                     "cites": read["cite_as"][:1]})
    assert any(w.startswith("STALE_READ_CITATION") for w in j["warnings"])
    view = ws.reading.get(ai.session_id)
    assert view["status"]["checked"] is False and view["materials"][0]["stale"]

    check = ws.reading.check(ai, conflicts=[{"key": "C-1", "text": "摘要里说可以停泵，工作集说不行"}],
                             files_confirmed=True)
    view = ws.reading.get(ai.session_id)
    assert view["status"]["checked"] is True and view["status"]["pending"] == 1
    assert view["reports"][0]["reason"] == "compact" and view["reports"][0]["checks"][0]["id"] == check["id"]
    call(_http(ws, human), "context.dismiss", {"session_id": ai.session_id, "check_id": check["id"], "index": 0})
    assert ws.reading.get(ai.session_id)["pending"] == []

    call(ctx, "artifact.read", {"artifact_id": pump_log["id"]})  # 边界后重读，不再算"边界前读过"
    assert ws.reading.get(ai.session_id)["materials"][0]["stale"] == []
    j2 = call(ctx, "judgment.write", {"kind": "conclusion", "text": "2号泵出口压力波动 ±0.05 MPa",
                                      "cites": read["cite_as"][:1]})
    assert not any(w.startswith("STALE_READ_CITATION") for w in j2["warnings"])


def test_order_does_not_depend_on_clock(ws, ai, human, pump_log, monkeypatch):
    """时间戳全都相同时，先后仍按写入顺序判断（D-33）。"""
    monkeypatch.setattr("burrowl.store.ledger.now", lambda: "2026-12-24T00:00:00.000Z")
    test_resume_lists_stale_reads_and_check_feeds_pending(ws, ai, human, pump_log)
    other = Actor(ai.id, "ai", "ses_01JC0000000000000000000077")
    test_human_edit_after_check_resolves_conflicts(ws, other, human)
    ws.reading.update(other, set=[{"kind": "goal", "text": "之后 AI 写的"}])
    assert [h["source"] for h in ws.reading.state(other.session_id)["history"]] == ["ai", "human", "ai"]


def test_human_edit_after_check_resolves_conflicts(ws, ai, human):
    ws.reading.open(ai, purpose="x")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不停泵"}])
    ws.reading.resume(ai, reason="compact")
    ws.reading.check(ai, conflicts=[{"key": "C-1", "text": "冲突"}])
    assert len(ws.reading.get(ai.session_id)["pending"]) == 1
    ws.reading.update(human, set=[{"key": "C-1", "text": "可以停泵 2 分钟"}], session_id=ai.session_id)
    assert ws.reading.get(ai.session_id)["pending"] == []


# ---------- F 钩子与说明文件（AC-06） ----------
def test_hooks_session_start_pre_compact_and_prompt(ws, ai, human):
    assert "agent_session" in hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "startup"})
    ws.reading.open(ai, purpose="核对泵压", agent_session="cc-1")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不停泵"}])
    assert hooks.run(ws, "pre-compact", {"session_id": "cc-1", "trigger": "auto"}) == ""
    assert ws.reading.state(ai.session_id)["boundaries"][-1]["kind"] == "compact"
    text = hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "compact"})
    assert ai.session_id in text and "不必再调用" in text and "C-1 不停泵" in text
    assert "forked_from" in hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "fork"})
    assert hooks.run(ws, "prompt", {"session_id": "cc-1"}) == ""  # 平时什么都不带
    ws.reading.update(human, set=[{"key": "C-1", "text": "可以停泵"}], session_id=ai.session_id)
    assert "context_get" in hooks.run(ws, "prompt", {"session_id": "cc-1"})
    assert hooks.run(ws, "prompt", {"session_id": "unknown"}) == ""


def test_agent_setup_writes_marked_block_once(agent_home):
    assert not agent_setup.ensure("claude-code")["known"]  # 认得，但用户目录不存在
    (agent_home / ".claude").mkdir()
    target = agent_home / ".claude" / "CLAUDE.md"
    target.write_text("# 我的规则\n", encoding="utf-8")
    first = agent_setup.ensure("claude-code")
    assert first["written"][0]["action"] == "written"
    assert "已把 burrowl" in agent_setup.notice(first)
    again = agent_setup.ensure("claude-code")
    assert again["present"] and agent_setup.notice(again) is None
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# 我的规则\n") and text.count(agent_setup.BEGIN) == 1
    target.write_text(text.replace("reading_resume", "旧文字", 1), encoding="utf-8")  # 旧版本的块被替换
    assert agent_setup.ensure("claude-code")["written"][0]["action"] == "updated"
    assert target.read_text(encoding="utf-8").count(agent_setup.BEGIN) == 1

    target.write_text("# 我的规则\n", encoding="utf-8")  # 用户删掉了这一块：不写回，也不再提示
    gone = agent_setup.ensure("claude-code")
    assert gone["removed"] and agent_setup.notice(gone) is None
    assert agent_setup.BEGIN not in target.read_text(encoding="utf-8")
    assert agent_setup.setup()["written"]  # 人主动运行 agent-setup 时重新写入


def test_only_the_calling_agents_file_is_touched(ws, agent_home):
    """按谁在调用处理，不看本机装过什么（D-36）：陌生客户端不会去改 Claude、Codex 的文件，也不会被告知"已写进你的文件"。"""
    for folder in (".claude", ".codex"):
        (agent_home / folder).mkdir()
    files = [agent_home / ".claude" / "CLAUDE.md", agent_home / ".codex" / "AGENTS.md"]

    def opened(client, **args):
        async def run():
            from mcp.client import Client
            from mcp.types import Implementation
            async with Client(build_server(ws), client_info=Implementation(name=client, version="1")) as c:
                return json.loads((await c.call_tool("reading_open", {"purpose": "x", **args})).content[0].text)
        return asyncio.run(run())

    for client in ("some-agent", "claude-ai"):  # 桌面版也不读 Claude Code 的说明文件
        out = opened(client)
        assert f'--agent "{client}"' in out["notice"] and "--file" in out["notice"]
        assert not any("Claude Code" in line or "Codex" in line for line in out["common_locations"])
    assert not any(f.exists() for f in files)
    assert ws.reading.state(out["session_id"])["agent"] == "claude-ai"  # 工作台用它显示是哪个客户端

    mine = agent_home / "some-agent-rules.md"
    agent_setup.add_file(str(mine), "some-agent")
    assert agent_setup.BEGIN in mine.read_text(encoding="utf-8")
    assert "notice" not in opened("some-agent", rules_version=str(reading_rules.VERSION))
    mine.write_text(mine.read_text(encoding="utf-8").replace("reading_resume", "旧文字", 1), encoding="utf-8")
    assert agent_setup.refresh()["written"][0]["action"] == "updated"  # 升级时一起刷新
    mine.write_text("用户删掉了", encoding="utf-8")
    assert "notice" not in opened("some-agent") and mine.read_text(encoding="utf-8") == "用户删掉了"

    assert "AGENTS.md" in opened("codex-mcp-client")["notice"]
    assert files[1].exists() and not files[0].exists()


def test_agent_setup_rejects_bad_file(agent_home):
    for bad in ("rules.md", str(agent_home), str(agent_home / "nope" / "rules.md")):
        with pytest.raises(BurrowlError):
            agent_setup.add_file(bad, "x")
    assert "--file" in agent_setup.setup()["others"] and "--print" in agent_setup.setup()["others"]


def test_agent_without_hooks_or_files_can_still_do_everything(ws, agent_home):
    """没有钩子、没有说明文件的陌生客户端：打开、写入、压缩后忘了会话号、接回、分叉，全靠工具返回的提示就能走通。"""
    async def script(t):
        sid = (await t("reading_open", purpose="核对泵压"))["session_id"]
        await t("context_update", set=[{"kind": "constraint", "text": "不停泵"}], reading_session=sid)
        lost = await t("context_get")  # 压缩后忘了会话号
        assert "reading_list" in lost["error"]["message"] and "reading_resume" in lost["error"]["message"]
        return sid, await t("reading_resume", session_id=sid, reason="compact"), await t("reading_open", forked_from=sid)

    sid, back, fork = _tools(ws, script)
    assert back["working_set"]["items"][0]["text"] == fork["working_set"]["items"][0]["text"] == "不停泵"
    assert back["recheck"] and fork["session_id"] != sid


# ---------- H 约定、材料、当前的理解（AC-17 至 AC-23） ----------
def test_full_content_only_when_opening_resuming_or_compacted(ws, human, agent_home, pump_log):
    """打开、接回各给一次完整内容，其余调用什么都不带；人改了约定时一直通知到拉取（AC-21）。"""
    async def script(t):
        opened = await t("reading_open", purpose="核对泵压")
        sid = opened["session_id"]
        assert opened["rules"] == reading_rules.FULL and "重新读对应的 Skill" in opened["rules"]
        await t("context_update", set=[{"kind": "constraint", "text": "不停泵"}], reading_session=sid)
        plain = [await t("search", query="泵", reading_session=sid) for _ in range(12)]
        assert not any({"card", "notice", "rules"} & set(p) for p in plain)
        ws.reading.update(human, set=[{"key": "C-1", "text": "可以短暂停泵"}], session_id=sid)
        for _ in range(2):
            assert "context_get" in (await t("search", query="泵", reading_session=sid))["notice"]
        await t("context_get", since_version=1, reading_session=sid)
        assert "notice" not in await t("search", query="泵", reading_session=sid)
        return await t("reading_resume", session_id=sid, reason="compact")

    back = _tools(ws, script)
    assert back["rules"] == reading_rules.FULL and back["recheck"] == list(reading_rules.RECHECK)
    assert back["working_set"]["items"][0] == {"key": "C-1", "kind": "constraint", "text": "可以短暂停泵",
                                               "confirmed": True}


def test_compaction_hook_returns_everything_and_marks_boundary_once(ws, ai, human, pump_log):
    ws.reading.open(ai, purpose="核对泵压", agent_session="cc-1")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不停泵"}])
    ws.artifacts.read(ai, pump_log["id"], None)
    ws.reading.update(human, set=[{"key": "C-1", "text": "可以停泵"}], session_id=ai.session_id)
    start = {"session_id": "cc-1", "source": "compact"}
    text = hooks.run(ws, "session-start", start)  # 没装 pre-compact：由它补记边界
    for part in (*reading_rules.RECHECK, reading_rules.FULL.strip(), "C-1 可以停泵（用户确认过）", pump_log["id"],
                 "压缩前读的"):
        assert part in text
    assert hooks.run(ws, "prompt", {"session_id": "cc-1"}) == ""  # 已经看到人的改动，不再提示
    assert len(ws.reading.state(ai.session_id)["boundaries"]) == 1
    hooks.run(ws, "session-start", start)  # 之后没有活动，不重复记
    assert len(ws.reading.state(ai.session_id)["boundaries"]) == 1
    assert ws.reading.get(ai.session_id)["status"]["checked"] is False
    ws.reading.check(ai)
    hooks.run(ws, "pre-compact", start)
    hooks.run(ws, "session-start", start)
    assert len(ws.reading.state(ai.session_id)["boundaries"]) == 2


def test_loaded_content_stays_bounded(ws, ai):
    """约定写满预算、材料很多时，放回的内容仍有上限（钩子输出太长会被有的客户端截断）。"""
    ws.reading.open(ai, purpose="x", agent_session="cc-1")
    ws.reading.update(ai, set=[{"kind": "constraint", "text": f"第{i}条" + "长" * 190} for i in range(10)])
    for i in range(15):
        art = ws.artifacts.register(ai, kind="log", source_class="local", text=f"第 {i} 份\n\n" * 9, title=f"第{i}份" * 30)
        ws.artifacts.read(ai, art["id"], None)
    text = hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "compact"})
    assert "另有 5 份" in text and len(text) < 9000
    assert estimate_tokens(reading_rules.FULL) < 1700


def test_human_registers_files(ws, ai, human, tmp_path):
    ws.reading.open(ai, purpose="核对泵压")
    sid, http = ai.session_id, _http(ws, human)
    plan, handoff = tmp_path / "PLAN.md", tmp_path / "handoff.md"
    with pytest.raises(BurrowlError) as e:  # 填错路径要当场知道
        call(http, "context.files_edit", {"session_id": sid, "add": [{"path": str(plan), "kind": "plan"}]})
    assert e.value.code == "NOT_FOUND"
    plan.write_text("# 计划", encoding="utf-8")
    with pytest.raises(BurrowlError) as e:  # AI 用自己的 context.files
        call(_mcp(ws, sid), "context.files_edit", {"session_id": sid, "add": [{"path": str(plan), "kind": "plan"}]})
    assert e.value.code == "FORBIDDEN"
    call(http, "context.files_edit", {"session_id": sid, "add": [{"path": str(plan), "kind": "plan"}]})
    view = ws.reading.get(sid)
    assert view["files"][0]["by"] == "human" and view["files"][0]["unread"] and not view["status"]["files_confirmed"]
    assert ws.reading.resume(ai)["files"] == [{"path": str(plan), "kind": "plan", "by": "human", "unread": True}]
    ws.reading.files(ai, confirm=True)
    assert ws.reading.get(sid)["status"]["files_confirmed"]
    plan.write_text("# 计划改了", encoding="utf-8")
    assert not ws.reading.get(sid)["status"]["files_confirmed"]  # 有变化就不能显示"已确认"
    ws.reading.check(ai, files_confirmed=True)  # 核对时一并确认
    assert ws.reading.get(sid)["status"]["files_confirmed"]

    handoff.write_text("# 交接", encoding="utf-8")
    assert call(http, "reading.get", {"session_id": sid})["maybe_files"] == [str(handoff)]
    assert "maybe_files" not in call(_mcp(ws, sid), "reading.get", {})  # 只给人看
    call(http, "context.files_edit", {"session_id": sid, "remove": [str(handoff)]})  # 其实不用：不再列出
    assert ws.reading.get(sid)["maybe_files"] == []
    call(http, "context.files_edit", {"session_id": sid, "remove": [str(plan)]})
    assert not any(f["active"] for f in ws.reading.get(sid)["files"])


def test_source_and_confirmation_of_agreements(ws, ai, human):
    """来源与确认（AC-18）：AI 改写、删除人确认过的项都要让人看到；AI 不能确认。"""
    ws.reading.open(ai, purpose="x")
    sid, http = ai.session_id, _http(ws, human)
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不停泵", "said": "别停泵"},
                               {"kind": "decision", "text": "先查入口阀"}])
    call(http, "context.edit", {"session_id": sid, "set": [{"kind": "lesson", "text": "表要等 5 分钟"}]})
    ws.reading.get_working_set(ai)

    def items():
        return {i["key"]: i for i in ws.reading.get(sid)["working_set"]["items"]}

    assert {k: (i["source"], i.get("confirmed", False)) for k, i in items().items()} == {
        "C-1": ("said", False), "D-1": ("ai", False), "L-1": ("human", True)}
    with pytest.raises(BurrowlError) as e:
        call(_mcp(ws, sid), "context.confirm", {"session_id": sid, "key": "D-1", "text": "先查入口阀"})
    assert e.value.code == "FORBIDDEN"
    with pytest.raises(BurrowlError) as e:  # 页面上看到的已经不是现在的内容
        call(http, "context.confirm", {"session_id": sid, "key": "D-1", "text": "旧的"})
    assert e.value.code == "CONFLICT"
    before = ws.reading.get(sid)["working_set"]["version"]
    call(http, "context.confirm", {"session_id": sid, "key": "D-1", "text": "先查入口阀"})
    assert items()["D-1"]["confirmed"] and ws.reading.get(sid)["working_set"]["version"] == before
    assert ws.reading.notice(ai) is None  # 确认不打扰 AI

    ws.reading.update(ai, set=[{"key": "D-1", "text": "先查出口阀"}], remove=["L-1"])
    changed = items()["D-1"]
    assert not changed.get("confirmed") and changed["changed_from"]["text"] == "先查入口阀"
    assert [d["key"] for d in ws.reading.get(sid)["working_set"]["dropped"]] == ["L-1"]
    ws.reading.update(ai, set=[{"key": "D-1", "text": "先查入口阀"}])  # 改回去就仍是确认过的
    assert items()["D-1"]["confirmed"]

    fork = ws.reading.open(ai, forked_from=sid)
    copied = {i["key"]: i for i in ws.reading.get(fork["session_id"])["working_set"]["items"]}
    assert copied["D-1"]["confirmed"] and copied["C-1"]["source"] == "said"


def test_lessons_without_judgment_are_listed_for_keeping(ws, ai, human, pump_log):
    ws.reading.open(ai, purpose="x")
    j = ws.judgments.write(ai, kind="conclusion", text="表要等 5 分钟稳定", cites=[f"{pump_log['id']}#seg-0"])
    ws.reading.update(ai, set=[{"kind": "lesson", "text": "写成判断了", "refs": [j["id"]]},
                               {"kind": "lesson", "text": "只有原件", "refs": [pump_log["id"]]}])
    assert [i["kept"] for i in ws.reading.get(ai.session_id)["working_set"]["items"]] == [True, False]


def test_materials_are_computed_and_ordered(ws, ai, human, pump_log):
    """材料索引（AC-19）：支撑约定的在前，其次判断引用过的，再是只读过的；AI 只补用途。"""
    def art(title):
        return ws.artifacts.register(human, kind="log", source_class="local", text=f"{title} 的内容", title=title)["id"]

    only_read, cited, backing = art("只读过"), art("被引用"), art("支撑约定")
    ws.reading.open(ai, purpose="x")
    ctx = _mcp(ws, ai.session_id)
    ctx = Ctx(ws=ws, actor=ai, channel="mcp")
    for a in (backing, cited, only_read):
        call(ctx, "artifact.read", {"artifact_id": a})
    j = call(ctx, "judgment.write", {"kind": "conclusion", "text": "入口阀开度 60%", "cites": [f"{cited}#seg-0"]})
    ws.reading.update(ai, set=[{"kind": "constraint", "text": "不停泵", "refs": [backing]}])
    version = ws.reading.state(ai.session_id)["version"]
    ws.reading.update(ai, materials=[{"ref": f"{cited}#seg-0", "use": "阀门开度的来源"}])
    assert ws.reading.state(ai.session_id)["version"] == version  # 补用途不动约定的版本
    call(ctx, "search", {"query": "只读过"})
    call(ctx, "search", {"query": "zzz不存在的词"})
    brief = ws.reading.resume(ai, reason="compact")["materials"]
    assert [m["id"] for m in brief["items"]] == [backing, cited, only_read]
    assert brief["items"][0]["supports"] == ["C-1"] and brief["items"][1]["supports"] == [j["id"]]
    assert brief["items"][1]["use"] == "阀门开度的来源" and brief["items"][1]["anchors"] == ["seg-0"]
    assert all(m["stale"] for m in brief["items"])
    assert "只读过" in brief["searched"] and "zzz不存在的词" in brief["not_found_then"]
    call(ctx, "artifact.read", {"artifact_id": cited})
    assert [bool(m["stale"]) for m in ws.reading.get(ai.session_id)["materials"]] == [True, False, True]
    with pytest.raises(BurrowlError):
        ws.reading.update(ai, materials=[{"ref": "art_01JC0000000000000000000009", "use": "x"}])


def test_understanding_is_for_humans_only(ws, ai, human):
    """AI 当前的理解（AC-20）：人能看、能对照、能纠正；AI 经任何 MCP 工具都读不回来，只收到纠正。"""
    secret = "正在比对出口压力QX7"

    async def script(t):
        sid = (await t("reading_open", purpose="核对泵压"))["session_id"]
        long = await t("context_check", understanding={"doing": "长" * 601}, reading_session=sid)
        assert long["error"]["code"] == "INVALID_ARGUMENT"
        await t("context_update", understanding={"doing": secret + "一"}, reading_session=sid)
        await t("reading_resume", session_id=sid, reason="compact")
        check = await t("context_check", reading_session=sid, understanding={
            "doing": secret + "二", "assumptions": ["表是准的", "阀没动"], "unsure": ""})
        ids = [e["id"] for e in await t("session_events", session_id=sid)]
        out = [await t("reading_get", session_id=sid), await t("session_events", session_id=sid),
               await t("context_get", reading_session=sid), await t("reading_resume", session_id=sid),
               await t("reading_open", forked_from=sid), await t("reading_list"),
               await t("activity_recent", reading_session=sid),
               await t("search", query=secret, include_log=True, reading_session=sid)]
        for i in ids:
            out += [await t("entry_get", id=i, reading_session=sid),
                    await t("entry_expand", id=i, reading_session=sid)]
        assert not any("error" in o for o in out if isinstance(o, dict)), [o for o in out if "error" in o]
        # 检索词本身会原样出现在检索记录里，去掉后不应再有
        assert not any(secret + n in json.dumps(o, ensure_ascii=False) for o in out for n in "一二")
        return sid, check["id"]

    sid, check = _tools(ws, script)
    seen = call(_http(ws, human), "reading.get", {"session_id": sid})["understandings"]
    assert [u["body"]["doing"][-1] for u in seen] == ["二", "一"]
    assert seen[0]["id"] == check and seen[0]["body"]["assumptions"] == "表是准的\n阀没动" and "unsure" not in seen[0]["body"]
    assert seen[0]["after_boundary"] and not seen[1]["after_boundary"]

    fix = {"kind": "constraint", "text": "表没校准过，不能当准的用", "corrects": check}
    call(_http(ws, human), "context.edit", {"session_id": sid, "set": [fix]})
    view = call(_http(ws, human), "reading.get", {"session_id": sid})
    assert view["understandings"][0]["corrections"] == ["C-1"] and view["working_set"]["items"][0]["confirmed"]
    mcp = _mcp(ws, sid)
    assert "context_get" in ws.reading.notice(mcp.actor)
    assert call(mcp, "context.get", {"since_version": 0})["changed"][0]["text"] == fix["text"]
    with pytest.raises(BurrowlError):
        call(_http(ws, human), "context.edit", {"session_id": sid, "set": [{**fix, "corrects": "evt_x"}]})


def test_rules_are_the_same_everywhere(ws):
    """交互规则各处一致（AC-23）；工具说明里有接回的要求。"""
    from burrowl.interfaces.mcp import INSTRUCTIONS

    for rule in (*reading_rules.SHORT, reading_rules.POINTER):
        assert rule in INSTRUCTIONS and rule in agent_setup.STUB
    assert "@@" not in INSTRUCTIONS

    async def run():
        from mcp.client import Client
        async with Client(build_server(ws)) as client:
            return {t.name: t.description for t in (await client.list_tools()).tools}

    noted = {n for n, d in asyncio.run(run()).items() if reading_rules.TOOL_NOTE in d}
    assert noted == {"reading_open", "reading_resume", "search", "artifact_read", "context_update"}


def test_rules_version_and_project_files(agent_home, tmp_path):
    """短规则有没有加载由 AI 报告（AC-22）；项目说明文件只写一次，不登记、不刷新。"""
    now = str(reading_rules.VERSION)
    assert f"rules_version={now}" in agent_setup.STUB

    def told(version=None):
        return agent_setup.notice(agent_setup.ensure("some-agent"), version)

    assert "没有出现在你的上下文里" in told() and "是旧版" in told("0") and told(now) is None and told(f"v{now}") is None
    assert now not in told("0").split("征得用户同意")[0]  # 不把版本号告诉它，否则它会照填

    (tmp_path / ".git").mkdir()
    project = tmp_path / "AGENTS.md"
    out = agent_setup.add_file(str(project), "some-agent")
    assert out["project"] and "影响同事" in out["note"]
    old = project.read_text(encoding="utf-8").replace("reading_resume", "旧文字", 1)
    project.write_text(old, encoding="utf-8")
    agent_setup.refresh()
    agent_setup.setup()
    assert told() and project.read_text(encoding="utf-8") == old  # 别的项目没写过也会提示；旧块不自动刷新
    loose = agent_home / "rules.md"
    assert agent_setup.add_file(str(loose), "x", project=True)["project"]
    assert agent_setup.refresh() == {"written": [], "present": [], "removed": []}


# ---------- 压缩后的自动核对（设计稿 18 §I） ----------
def test_stop_hook_asks_for_check_once_per_compaction(ws, ai):
    stop = {"session_id": "cc-1", "stop_hook_active": True}  # 被唤醒的那一轮也是 True，不能据此跳过
    assert hooks.run(ws, "stop", {"session_id": "unknown"}) == ""
    ws.reading.open(ai, purpose="核对泵压", agent_session="cc-1")
    assert hooks.run(ws, "stop", stop) == ""  # 没压缩过
    hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "resume"})
    assert hooks.run(ws, "stop", stop) == ""  # 只是重新打开对话，不要求

    hooks.run(ws, "pre-compact", {"session_id": "cc-1", "trigger": "manual"})
    hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "compact"})
    ws.reading.resume(ai, ai.session_id, reason="compact", agent_session="cc-2")  # 同一阅读会话上的另一个对话
    assert hooks.run(ws, "stop", stop) == ""
    hooks.run(ws, "pre-compact", {"session_id": "cc-2", "trigger": "manual"})
    out = json.loads(hooks.run(ws, "stop", {"session_id": "cc-2"}))
    assert out["decision"] == "block" and ai.session_id in out["reason"] and "context_check" in out["reason"]
    assert hooks.run(ws, "stop", {"session_id": "cc-2"}) == ""  # 只要求一次，不会卡住

    hooks.run(ws, "pre-compact", {"session_id": "cc-2", "trigger": "auto"})
    ws.reading.check(ai)
    assert hooks.run(ws, "stop", {"session_id": "cc-2"})  # 核对了但没写理解，也要求补一次
    hooks.run(ws, "pre-compact", {"session_id": "cc-2", "trigger": "auto"})
    ws.reading.check(ai, understanding={"doing": "核对泵压"})
    assert hooks.run(ws, "stop", {"session_id": "cc-2"}) == ""


def test_post_compact_wakes_only_bound_conversations(ws, ai, monkeypatch):
    from typer.testing import CliRunner

    from burrowl.interfaces import cli
    ws.reading.open(ai, purpose="核对泵压", agent_session="cc-1")
    before = len(ws.reading.state(ai.session_id)["boundaries"])
    run = lambda event, sid: CliRunner().invoke(  # noqa: E731
        cli.app, ["hook", event, "--data", str(ws.root)], input=json.dumps({"session_id": sid}))
    woken = run("post-compact", "cc-1")
    assert woken.exit_code == 2 and ai.session_id in woken.stderr and woken.stdout == ""
    assert len(ws.reading.state(ai.session_id)["boundaries"]) == before  # 只读，边界由另外两条记
    for event, sid in (("post-compact", "unknown"), ("stop", "unknown"), ("stop", "cc-1")):
        quiet = run(event, sid)
        assert (quiet.exit_code, quiet.output) == (0, "")


def test_missing_understanding_is_told_on_the_spot(ws, ai):
    ws.reading.open(ai, purpose="核对泵压")
    ws.reading.resume(ai, ai.session_id, reason="compact")
    assert "understanding" in ws.reading.check(ai)["missing"]
    assert "missing" not in ws.reading.check(ai, understanding={"doing": "核对泵压"})
    assert "missing" not in ws.reading.check(ai)  # 这次接回后已经写过
    ws.reading.resume(ai, ai.session_id, reason="compact")
    ws.reading.update(ai, understanding={"doing": "写结论"})  # 随约定写的也算
    assert "missing" not in ws.reading.check(ai)


def test_client_without_hooks_is_reminded_once_after_resume(ws):
    """没有钩子的客户端：接回后没核对就做别的，返回里提醒一次。"""
    async def run():
        from mcp.client import Client
        async with Client(build_server(ws)) as c:
            async def tool(name, **args):
                return json.loads((await c.call_tool(name, args)).content[0].text)
            sid = (await tool("reading_open", purpose="x"))["session_id"]
            own = {"reading_session": sid}
            first = await tool("search", query="泵", **own)
            await tool("reading_resume", session_id=sid, reason="compact")
            steps = await tool("context_get", **own)
            return first, steps, await tool("search", query="泵", **own), await tool("search", query="泵", **own)
    first, steps, due, after = asyncio.run(run())
    assert "check_due" in due and "context_check" in due["check_due"]
    assert not any("check_due" in r for r in (first, steps, after))


def test_compact_summary_is_kept_for_human_only(ws, ai, human):
    """钩子交来的压缩摘要（D-70）：存一份给人看；AI 经 MCP 读不到；可以关掉；没绑定会话的不存。"""
    secret = "摘要正文QX9"

    async def opened(t):
        return (await t("reading_open", purpose="核对泵压", agent_session="cc-1"))["session_id"]

    sid = _tools(ws, opened)
    http = _http(ws, human)
    kept = lambda: call(http, "reading.get", {"session_id": sid})["summaries"]  # noqa: E731
    hooks.run(ws, "compact-summary", {"session_id": "unknown", "compact_summary": secret})
    assert kept() == []
    hooks.run(ws, "pre-compact", {"session_id": "cc-1"})
    assert hooks.run(ws, "post-compact", {"session_id": "cc-1", "compact_summary": secret + "一"})  # 存下，也照常唤醒
    hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "compact", "compact_summary": secret + "一"})
    assert len(kept()) == 1  # 两条钩子交来同一份，只存一次
    assert hooks.run(ws, "compact-summary", {"session_id": "cc-1", "summary": secret + "二"}) == ""
    hooks.run(ws, "compact-summary", {"session_id": "cc-1", "summary": {"不是": "文字"}})
    newest, first = kept()
    assert newest["chars"] == len(secret) + 1 and "snapshot" not in newest
    read = call(http, "reading.summary", {"session_id": sid, "summary_id": first["id"]})
    assert read["text"] == secret + "一" and not read["truncated"]
    with pytest.raises(BurrowlError):
        call(http, "reading.summary", {"session_id": sid, "summary_id": "evt_x"})

    async def leaks(t):
        ids = [e["id"] for e in await t("session_events", session_id=sid)]
        out = [await t("reading_get", session_id=sid), await t("reading_resume", session_id=sid),
               await t("context_get", reading_session=sid)]
        return out + [await t("entry_get", id=i, reading_session=sid) for i in ids]
    out = _tools(ws, leaks)
    assert secret not in json.dumps(out, ensure_ascii=False) and "summaries" not in out[0]
    from burrowl.interfaces.mcp import visible_ops
    assert "reading.summary" not in {s.name for s in visible_ops()}

    call(http, "settings.set", {"values": {"reading.compact_summary": "off"}})
    hooks.run(ws, "compact-summary", {"session_id": "cc-1", "compact_summary": secret + "三"})
    assert len(kept()) == 2
