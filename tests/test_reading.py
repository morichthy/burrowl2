"""阅读会话的"读了什么"与旧版笔记（设计稿 13；设计稿 18 D-26 的兼容）。工作集、文件清单、边界见 test_context.py。"""
import pytest

from burrowl.core.errors import BurrowlError
from burrowl.interfaces.registry import Ctx, call


def _ctx(ws, actor):
    return Ctx(ws=ws, actor=actor, channel="mcp")


def test_reading_view_collects_reads_hits_and_written(ws, ai, pump_log):
    ctx = _ctx(ws, ai)
    call(ctx, "reading.open", {"purpose": "核对泵压"})
    call(ctx, "search", {"query": "2号泵 出口压力"})
    read = call(ctx, "artifact.read", {"artifact_id": pump_log["id"]})
    j = call(ctx, "judgment.write", {"kind": "conclusion", "text": "2号泵出口压力 0.82 MPa",
                                     "cites": read["cite_as"][:1]})
    call(ctx, "context.update", {"set": [{"kind": "finding", "text": "出口压力 0.82", "refs": [j["id"]]}]})

    sessions = call(ctx, "reading.list", {})
    assert [s["session_id"] for s in sessions] == [ai.session_id]
    s = sessions[0]
    assert (s["purpose"], s["findings"], s["items"]) == ("核对泵压", 1, 1)
    assert s["searches"] == 1 and s["artifacts_read"] == 1

    view = call(ctx, "reading.get", {})
    assert view["purpose"] == "核对泵压"
    assert [r["id"] for r in view["materials"] if r["times"]] == [pump_log["id"]]
    assert any(h["id"] == pump_log["id"] and h["read"] for h in view["returned"])
    assert [w["id"] for w in view["written"]] == [j["id"]]
    assert view["working_set"]["items"][0]["refs"] == [j["id"]]


def test_returned_but_not_read_is_distinguished(ws, ai, pump_log):
    ctx = _ctx(ws, ai)
    call(ctx, "search", {"query": "2号泵"})
    view = call(ctx, "reading.get", {})
    assert view["materials"] == []
    assert view["returned"] and not any(h["read"] for h in view["returned"])


def test_legacy_note_still_works_and_maps_into_working_set(ws, ai, tmp_path):
    """D-26：旧 reading.note 的目的、认知、handoff_source、handoff 快照照常显示。"""
    f = tmp_path / "HANDOFF.md"
    f.write_text("# 交接", encoding="utf-8")
    out = ws.reading.note(ai, purpose="旧目的", findings=[{"text": "认知一"}, {"text": "认知二"}],
                          handoff="# 快照", handoff_source=str(f))
    assert "reading_open" in out["notice"]
    ws.reading.note(ai, findings=[{"text": "只剩这一条"}])  # 旧语义：整份替换
    view = ws.reading.get(ai.session_id)
    assert view["purpose"] == "旧目的"
    assert [(i["key"], i["text"]) for i in view["working_set"]["items"]] == [("F-3", "只剩这一条")]
    assert view["legacy_handoff"]["text"] == "# 快照"
    assert [(x["path"], x["kind"]) for x in view["files"]] == [(str(f), "handoff")]


def test_note_rules(ws, ai, human):
    with pytest.raises(BurrowlError) as e:
        ws.reading.note(human, purpose="x")
    assert e.value.code == "FORBIDDEN"
    with pytest.raises(BurrowlError) as e:
        ws.reading.note(ai)
    assert e.value.code == "INVALID_ARGUMENT"
    with pytest.raises(BurrowlError) as e:
        ws.reading.note(ai, findings=[{"text": "x", "refs": ["art_nope"]}])
    assert e.value.code == "NOT_FOUND"
    assert ws.reading.sessions() == []


def test_search_hints_open_once_and_not_after_open(ws, ai, pump_log):
    """D-22：没打开阅读会话时第一次检索提醒一次，之后不再每次提醒；打开后不提醒。"""
    ctx = _ctx(ws, ai)
    assert any("reading_open" in h for h in call(ctx, "search", {"query": "2号泵"})["hints"])
    assert not any("reading_open" in h for h in call(ctx, "search", {"query": "2号泵"})["hints"])
    call(ctx, "reading.open", {"purpose": "核对泵压"})
    assert not any("reading_open" in h for h in call(ctx, "search", {"query": "2号泵"})["hints"])


def test_human_search_gets_no_hint_and_no_session(ws, human, pump_log):
    out = call(Ctx(ws=ws, actor=human, channel="http"), "search", {"query": "2号泵"})
    assert not any("reading_open" in h for h in out["hints"])
    assert ws.reading.sessions() == []


def test_unknown_session(ws):
    with pytest.raises(BurrowlError) as e:
        ws.reading.get("ses_none")
    assert e.value.code == "NOT_FOUND"
