"""数据目录迁移（设计稿 20）：复制、续传、瘦副本与补齐、导出补齐、路径映射、切换数据目录。"""
import json
import threading

import pytest

from burrowl.core.errors import BurrowlError
from burrowl.interfaces import install
from burrowl.interfaces.registry import Ctx, call
from burrowl.services import transfer as transfer_mod
from burrowl.services.workspace import Workspace
from burrowl.store.filecopy import Progress


def _ctx(ws, actor):
    return Ctx(ws=ws, actor=actor, channel="cli")


def _big(ws, human, mb: float = 1.5, title: str = "大文件"):
    data = (b"0123456789abcdef" * 65536 * 4)[: int(mb * 1024 * 1024)]
    return ws.artifacts.register(human, kind="dataset", source_class="local", text=data.decode("ascii"), title=title)


def test_copy_makes_an_openable_consistent_copy(ws, human, ai, pump_log, tmp_path):
    j = ws.judgments.write(ai, kind="conclusion", text="2号泵出口压力 0.82 MPa", cites=[pump_log["id"]])
    ent = ws.frameworks.entity_upsert(human, kind="device", name="2号泵")
    ws.frameworks.page_write(human, type="entity", title="2号泵", body=f"压力见 [[{j['id']}]]", subject_id=ent["id"])
    ws.save_config({"models": {"llm_key": "sk-secret"}})
    (ws.root / "undo" / "u1").mkdir(parents=True)
    (ws.root / "undo" / "u1" / "manifest.json").write_text("{}", encoding="utf-8")
    (ws.root / "runs" / "r1").mkdir(parents=True)
    (ws.root / "runs" / "r1" / "mcp.json").write_text("{}", encoding="utf-8")
    (ws.root / "runs" / "r1" / "output.log").write_text("输出", encoding="utf-8")

    report = ws.transfer.copy(str(tmp_path / "copy"))
    out = tmp_path / "copy"
    assert report["verify"]["ok"], report["verify"]
    assert not (out / transfer_mod.COPY_MARKER).exists()
    assert json.loads((out / "copy-report.json").read_text(encoding="utf-8"))["source"] == str(ws.root)
    assert (out / "undo" / "u1" / "manifest.json").exists()
    assert (out / "runs" / "r1" / "output.log").exists() and not (out / "runs" / "r1" / "mcp.json").exists()
    other = Workspace(out)
    try:
        assert other.ledger.get(j["id"])["data"]["text"] == "2号泵出口压力 0.82 MPa"
        assert other.artifacts.content(other.ledger.get(pump_log["id"])) == ws.artifacts.content(pump_log)
        assert other.framework.pages()
        assert other.config["models"]["llm_key"] == "sk-secret"  # 本机复制保留密钥（导出才去掉）
        assert other.retrieval.search("0.82")["hits"]
    finally:
        other.close()


def test_copy_while_writing_stays_consistent(ws, human, ai, tmp_path):
    for i in range(20):
        ws.artifacts.register(human, kind="log", source_class="local", text=f"记录 {i} " * 200, title=f"记录{i}")
    stop = threading.Event()

    def writer():
        i = 0
        while not stop.is_set():
            with ws.lock:
                art = ws.artifacts.register(human, kind="log", source_class="local", text=f"并发 {i}", title=f"并发{i}")
                ws.judgments.write(ai, kind="conclusion", text=f"并发结论 {i}", cites=[art["id"]])
            i += 1

    t = threading.Thread(target=writer)
    t.start()
    try:
        report = ws.transfer.copy(str(tmp_path / "copy"))
    finally:
        stop.set()
        t.join()
    assert report["verify"]["ok"], report["verify"]
    other = Workspace(tmp_path / "copy")
    try:  # 副本里每条判断引用的原件都在、内容可读
        for jd in other.ledger.query("SELECT id FROM judgments"):
            for rel in other.ledger.relations_from(jd["id"]):
                art = other.ledger.get(rel["object_id"].split("#")[0])
                assert art is not None
                other.artifacts.content(art)
    finally:
        other.close()


def test_copy_resumes_after_cancel(ws, human, tmp_path):
    for i in range(3):
        _big(ws, human, 0.6, f"大文件{i}")
    out = tmp_path / "copy"

    def stop_in_blobs(state):
        if state["phase"] == "blobs" and state["files_done"] >= 4:  # 3 个库 + 1 个文件之后停下
            p.cancel.set()

    p = Progress("copy", str(out), stop_in_blobs, min_interval=0)
    with pytest.raises(transfer_mod.Cancelled):
        ws.transfer.copy(str(out), progress=p)
    assert (out / transfer_mod.COPY_MARKER).exists()
    assert not list(out.rglob("*.part"))
    report = ws.transfer.copy(str(out))  # 非空，但有未完成标记：允许续传
    assert report["verify"]["ok"] and report["blobs"]["already_there"] >= 1
    assert not (out / transfer_mod.COPY_MARKER).exists()


def test_thin_copy_and_fill_in(ws, human, pump_log, tmp_path):
    big = _big(ws, human, 1.5)
    out = tmp_path / "thin"
    report = ws.transfer.copy(str(out), skip_over_mb=1)
    assert report["blobs"]["skipped"] == 1 and report["verify"]["ok"]
    other = Workspace(out)
    try:
        with pytest.raises(BurrowlError) as e:
            other.artifacts.content(other.ledger.get(big["id"]))
        assert e.value.code == "NOT_IN_COPY"
        audit = other.transfer.blob_audit()
        assert audit["not_in_copy"] == 1 and audit["lost"] == 0
        assert other.artifacts.content(other.ledger.get(pump_log["id"]))
        # 原件页直接说明（试用时发现：否则只有点"打开原件"才看到一页错误）
        note = other.extraction.layer(big["id"])["not_in_copy"]
        assert note["reason"] == "skip_over_mb" and note["size"] > 1024 * 1024
        assert other.extraction.layer(pump_log["id"])["not_in_copy"] is None
    finally:
        other.close()
    report = ws.transfer.copy(str(out))  # 补齐：不带跳过条件再复制一次
    assert report["blobs"]["skipped"] == 0 and not (out / "missing-blobs.json").exists()
    other = Workspace(out)
    try:
        assert other.artifacts.content(other.ledger.get(big["id"])) == ws.artifacts.content(big)
        assert other.extraction.layer(big["id"])["not_in_copy"] is None
    finally:
        other.close()


def test_blob_audit_reports_real_loss(ws, human, pump_log):
    assert ws.transfer.blob_audit()["lost"] == 0
    ws.blobs.path(pump_log["sha256"]).unlink()
    audit = ws.transfer.blob_audit()
    assert audit["lost"] == 1 and audit["lost_items"] == [pump_log["sha256"]]


def test_copy_target_rules(ws, tmp_path, monkeypatch):
    with pytest.raises(BurrowlError) as e:
        ws.transfer.copy(str(ws.root / "inside"))
    assert e.value.code == "INVALID_ARGUMENT"
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "x.txt").write_text("别人的文件", encoding="utf-8")
    with pytest.raises(BurrowlError) as e:
        ws.transfer.copy(str(busy))
    assert e.value.code == "CONFLICT"
    monkeypatch.setattr(transfer_mod.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
    with pytest.raises(BurrowlError) as e:
        ws.transfer.copy(str(tmp_path / "small"))
    assert e.value.code == "CONFLICT" and "空间" in e.value.message


def test_copy_op_is_human_only_and_runs_in_background(ws, human, ai, pump_log, tmp_path):
    with pytest.raises(BurrowlError):
        call(_ctx(ws, ai), "data.copy", {"target": str(tmp_path / "x")})
    plan = call(_ctx(ws, human), "data.copy_plan", {})
    assert plan["blob_count"] >= 1 and "_blobs" not in plan
    started = call(_ctx(ws, human), "data.copy", {"target": str(tmp_path / "bg")})
    assert started["kind"] == "copy"
    done = ws.transfer.wait(30)
    assert done["state"] == "done", done
    assert call(_ctx(ws, human), "data.transfer_status", {})["job"]["result"]["verify"]["ok"]


def test_export_carries_config_without_secrets_and_undo(ws, human, pump_log, tmp_path):
    ws.save_config({"models": {"llm_key": "sk-secret", "llm_model": "m1"}, "viewer": {"onlyoffice_secret": "jwt"}})
    (ws.root / "undo" / "u1").mkdir(parents=True)
    (ws.root / "undo" / "u1" / "manifest.json").write_text("{}", encoding="utf-8")
    big = _big(ws, human, 1.5)
    manifest = ws.portability.export(str(tmp_path / "out"), skip_over_mb=1)
    cfg = json.loads((tmp_path / "out" / "config.json").read_text(encoding="utf-8"))
    assert cfg["models"]["llm_key"] == "" and cfg["models"]["llm_model"] == "m1"
    assert sorted(manifest["secrets_removed"]) == ["models.llm_key", "viewer.onlyoffice_secret"]
    assert manifest["blobs_skipped"] == 1 and (tmp_path / "out" / "undo" / "u1" / "manifest.json").exists()
    other = Workspace(tmp_path / "other")
    try:
        other.save_config({"models": {"llm_key": "own-key"}})
        counts = other.portability.import_(str(tmp_path / "out"))
        assert counts["secrets_to_refill"] == ["models.llm_key", "viewer.onlyoffice_secret"]
        assert other.config["models"]["llm_model"] == "m1" and other.config["models"]["llm_key"] == "own-key"
        assert (other.root / "undo" / "u1" / "manifest.json").exists()
        with pytest.raises(BurrowlError) as e:
            other.artifacts.content(other.ledger.get(big["id"]))
        assert e.value.code == "NOT_IN_COPY"
    finally:
        other.close()


def test_export_resumes_into_partial_directory(ws, human, pump_log, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / ".burrowl-export-partial").write_text("x", encoding="utf-8")
    (out / "leftover").write_text("上次没导完", encoding="utf-8")
    assert ws.portability.export(str(out))["format"] == "burrowl-export"
    assert not (out / ".burrowl-export-partial").exists()


def test_path_map_moves_external_sources(ws, human, tmp_path):
    old = tmp_path / "old" / "proj"
    old.mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (old / name).write_text(f"{name} 的内容", encoding="utf-8")
    arts = [ws.artifacts.register(human, kind="file", source_class="local", path=str(old / n), storage="referenced")
            for n in ("a.txt", "b.txt")]
    new = tmp_path / "new" / "proj"
    new.parent.mkdir()
    old.rename(new)
    ws.source_check.run()
    status = ws.source_check.status()
    assert status["missing"] == 2 and status["moved_prefix"] == str(old)
    rules = [{"from": str(old), "to": str(new)}]
    preview = ws.transfer.path_map_preview(rules)
    assert preview["affected"] == 2 and preview["found"] == 2 and preview["same"] == 2
    with pytest.raises(BurrowlError):
        call(_ctx(ws, human.__class__("ai:x", "ai", "ses_01JC0000000000000000000009")), "data.path_map_set", {"rules": rules})
    call(_ctx(ws, human), "data.path_map_set", {"rules": rules})
    result = ws.source_check.run()
    assert result["missing"] == 0 and result["changed"] == 0
    assert ws.ledger.get(arts[0]["id"])["data"]["path"] == str(old / "a.txt")  # 账本里的路径不变
    assert ws.artifacts.content(ws.ledger.get(arts[0]["id"])).decode("utf-8") == "a.txt 的内容"
    (new / "b.txt").write_text("改过了", encoding="utf-8")
    assert ws.source_check.run()["changed"] == 1  # 映射后路径对上，不代表内容没变（D-16）
    call(_ctx(ws, human), "data.path_map_set", {"rules": []})
    assert ws.source_check.run()["missing"] == 2


def test_path_map_rules_are_validated(ws):
    for bad in ([{"from": "rel/path", "to": "D:/x"}], [{"from": "D:/a"}],
                [{"from": "D:/a", "to": "E:/a"}, {"from": "d:\\a\\", "to": "F:/a"}]):
        with pytest.raises(BurrowlError):
            ws.transfer.path_map_set(bad)


@pytest.fixture
def install_root(tmp_path, monkeypatch):
    home = tmp_path / "root" / "versions" / "2.0.0a1"
    home.mkdir(parents=True)
    monkeypatch.setenv("BURROWL_HOME", str(home))
    monkeypatch.delenv("BURROWL_DATA", raising=False)
    return tmp_path / "root"


def test_switch_to_copied_directory(install_root, tmp_path, human):
    ws = Workspace(tmp_path / "data")
    try:
        install.register_workspace(ws.root, True, "main")
        ws.transfer.copy(str(tmp_path / "moved"))
        (tmp_path / "half").mkdir()
        with pytest.raises(transfer_mod.Cancelled):  # 中途停下：留着未完成标记
            ws.transfer.copy(str(tmp_path / "half"), progress=_cancel_at_once(tmp_path / "half"))
        res = call(_ctx(ws, human), "workspace.switch", {"path": str(tmp_path / "moved"), "name": "moved"})
        items = {i["name"]: i for i in install.workspaces()}
        assert items["moved"]["default"] and "main" not in items
        assert (tmp_path / "data" / "ledger.sqlite").exists()  # 旧目录的数据不删
        assert "--data" in res["mcp_config"]["mcpServers"]["burrowl-moved"]["args"]
        with pytest.raises(BurrowlError) as e:
            call(_ctx(ws, human), "workspace.switch", {"path": str(tmp_path / "half")})
        assert e.value.code in ("CONFLICT", "NOT_FOUND")
    finally:
        ws.close()


def _cancel_at_once(out):
    p = Progress("copy", str(out))

    def stop(state):
        if state["phase"] == "blobs":
            p.cancel.set()

    p._on_change = stop
    return p
