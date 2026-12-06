"""长对话的上下文管理（设计稿 18）：会话号、工作集、上下文文件清单、边界与核对、钩子、说明文件里的固定文字。"""
import asyncio
import json

import pytest

from burrowl.core.actor import Actor
from burrowl.core.errors import BurrowlError
from burrowl.interfaces import agent_setup, hooks, runtime
from burrowl.interfaces.mcp import build_server
from burrowl.interfaces.registry import Ctx, call


def _mcp(ws):
    return Ctx(ws=ws, actor=runtime.actor_for("mcp"), channel="mcp")


def _http(ws, human):
    return Ctx(ws=ws, actor=human, channel="http")


# ---------- A 会话号（AC-01） ----------
def test_open_attaches_this_process_and_second_open_starts_new_session(ws):
    first = call(_mcp(ws), "reading.open", {"purpose": "任务一"})
    assert runtime.actor_for("mcp").session_id == first["session_id"]
    call(_mcp(ws), "context.update", {"set": [{"kind": "goal", "text": "核对泵压"}]})
    second = call(_mcp(ws), "reading.open", {"purpose": "任务二"})  # 同一进程里的新任务（如 /clear 之后）
    assert second["session_id"] != first["session_id"]
    assert runtime.actor_for("mcp").session_id == second["session_id"]
    assert second["working_set"]["items"] == []
    assert call(_mcp(ws), "reading.get", {})["purpose"] == "任务二"


def test_restart_resume_attaches_back_and_merges_pre_attach_records(ws, pump_log, monkeypatch):
    opened = call(_mcp(ws), "reading.open", {"purpose": "核对泵压"})
    sid = opened["session_id"]
    # 模拟 MCP 重启：新进程、新会话号，AI 先读了一次原件，然后接回
    monkeypatch.setattr(runtime, "_attached", None)
    monkeypatch.setattr(runtime, "_PROCESS_SESSION", "ses_01JC00000000000000000NEW1")
    call(_mcp(ws), "artifact.read", {"artifact_id": pump_log["id"]})
    out = call(_mcp(ws), "reading.resume", {"session_id": sid, "reason": "restart"})
    assert out["session_id"] == sid and runtime.actor_for("mcp").session_id == sid
    assert "procedure" in out and out["rule"]
    view = ws.reading.get(sid)
    assert [r["id"] for r in view["read"]] == [pump_log["id"]]  # 接回前的读取并入
    assert view["attaches"][0]["from"] == "ses_01JC00000000000000000NEW1"
    assert [s["session_id"] for s in ws.reading.sessions()] == [sid]  # 进程会话号不单独列出
    assert ws.reading.get("ses_01JC00000000000000000NEW1")["session_id"] == sid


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
    call(_mcp(ws), "context.update", {"set": [{"kind": "constraint", "text": "周五前完成"}]})
    assert ws.reading.notice(runtime.actor_for("mcp")) is None
    call(_http(ws, human), "context.edit", {"session_id": sid, "set": [{"key": "C-1", "text": "周四前完成"}]})
    notice = ws.reading.notice(runtime.actor_for("mcp"))
    assert "v2" in notice and "since_version=1" in notice
    diff = call(_mcp(ws), "context.get", {"since_version": 1})
    assert [i["text"] for i in diff["changed"]] == ["周四前完成"]
    assert ws.reading.notice(runtime.actor_for("mcp")) is None
    with pytest.raises(BurrowlError):  # MCP 不能用人的编辑操作
        call(_mcp(ws), "context.edit", {"session_id": sid, "remove": ["C-1"]})


def test_mcp_result_carries_notice_only_when_human_changed(ws, human):
    async def run(calls):
        from mcp.client import Client
        async with Client(build_server(ws)) as client:
            return [json.loads((await client.call_tool(n, a)).content[0].text) for n, a in calls]

    opened, plain = asyncio.run(run([("reading_open", {"purpose": "x"}), ("system_status", {})]))
    assert "notice" not in plain
    ws.reading.update(human, set=[{"kind": "goal", "text": "人加的目标"}], session_id=opened["session_id"])
    (status,) = asyncio.run(run([("system_status", {})]))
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
    stale = out["stale_reads"]
    assert [s["artifact_id"] for s in stale] == [pump_log["id"]] and stale[0]["anchors"]

    j = call(ctx, "judgment.write", {"kind": "conclusion", "text": "2号泵出口压力 0.82 MPa",
                                     "cites": read["cite_as"][:1]})
    assert any(w.startswith("STALE_READ_CITATION") for w in j["warnings"])
    view = ws.reading.get(ai.session_id)
    assert view["status"]["checked"] is False and view["read"][0]["before_boundary"]

    check = ws.reading.check(ai, conflicts=[{"key": "C-1", "text": "摘要里说可以停泵，工作集说不行"}],
                             files_confirmed=True)
    view = ws.reading.get(ai.session_id)
    assert view["status"]["checked"] is True and view["status"]["pending"] == 1
    assert view["reports"][0]["reason"] == "compact" and view["reports"][0]["checks"][0]["id"] == check["id"]
    call(_http(ws, human), "context.dismiss", {"session_id": ai.session_id, "check_id": check["id"], "index": 0})
    assert ws.reading.get(ai.session_id)["pending"] == []

    call(ctx, "artifact.read", {"artifact_id": pump_log["id"]})  # 边界后重读，不再算"边界前读过"
    assert ws.reading.stale_reads(ai.session_id) == []
    j2 = call(ctx, "judgment.write", {"kind": "conclusion", "text": "2号泵出口压力波动 ±0.05 MPa",
                                      "cites": read["cite_as"][:1]})
    assert not any(w.startswith("STALE_READ_CITATION") for w in j2["warnings"])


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
    assert ai.session_id in text and "reading_resume" in text and "C-1 不停泵" in text
    assert "forked_from" in hooks.run(ws, "session-start", {"session_id": "cc-1", "source": "fork"})
    assert hooks.run(ws, "prompt", {"session_id": "cc-1"}) == ""
    ws.reading.update(human, set=[{"key": "C-1", "text": "可以停泵"}], session_id=ai.session_id)
    assert "context_get" in hooks.run(ws, "prompt", {"session_id": "cc-1"})
    assert hooks.run(ws, "prompt", {"session_id": "unknown"}) == ""


def test_agent_setup_writes_marked_block_once(agent_home):
    assert agent_setup.ensure()["none_found"]
    (agent_home / ".claude").mkdir()
    target = agent_home / ".claude" / "CLAUDE.md"
    target.write_text("# 我的规则\n", encoding="utf-8")
    first = agent_setup.ensure()
    assert first["written"][0]["action"] == "written"
    assert "已把 burrowl" in agent_setup.notice(first)
    assert agent_setup.ensure()["present"] and agent_setup.notice(agent_setup.ensure()) is None
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# 我的规则\n") and text.count(agent_setup.BEGIN) == 1
    target.write_text(text.replace("reading_resume", "旧文字", 1), encoding="utf-8")  # 旧版本的块被替换
    assert agent_setup.ensure()["written"][0]["action"] == "updated"
    assert target.read_text(encoding="utf-8").count(agent_setup.BEGIN) == 1


def test_open_over_mcp_writes_stub_and_tells_ai(ws, agent_home):
    (agent_home / ".codex").mkdir()
    out = call(_mcp(ws), "reading.open", {"purpose": "x"})
    assert "AGENTS.md" in out["notice"]
    assert agent_setup.BEGIN in (agent_home / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
