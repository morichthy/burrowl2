"""接口一致性、身份、agent 运行器、导出导入（DESIGN §4：test_ops_interfaces、test_agent_runner）。"""
import json
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from burrowl.core.errors import BurrowlError
from burrowl.interfaces.http import create_app
from burrowl.interfaces.mcp import build_server, visible_ops
from burrowl.interfaces.registry import Ctx, call, load
from burrowl.interfaces.runtime import actor_for
from burrowl.services.workspace import Workspace


def test_mcp_hides_user_and_admin_ops():
    names = {s.name for s in visible_ops()}
    for user_op in ("entry.correct", "entry.version_state", "framework.review", "term.decide", "agent.start", "agent.terminal_input",
                    "models.cancel", "data.export", "judgment.title"):
        assert user_op in load() and user_op not in names
    assert "judgment.write" in names and "search" in names


def test_mcp_channel_is_ai_and_cannot_call_user_ops(ws, monkeypatch):
    monkeypatch.delenv("BURROWL_ACTOR_ID", raising=False)
    ctx = Ctx(ws=ws, actor=actor_for("mcp"), channel="mcp")
    j = call(ctx, "judgment.write", {"kind": "conclusion", "text": "压缩机出口温度偏高"})
    assert j["author_kind"] == "ai"
    with pytest.raises(BurrowlError) as e:
        call(ctx, "entry.version_state", {"id": j["id"], "action": "withdraw", "reason": "x"})
    assert e.value.code == "FORBIDDEN"
    monkeypatch.setenv("BURROWL_ACTOR_ID", "ai:claude:run_x")
    assert actor_for("cli").kind == "ai"  # agent 在子进程里调用命令行，仍记为 AI


def test_cli_ai_must_name_its_session(ws, human, monkeypatch):
    """命令行以 AI 身份调用（设计稿 18 D-31）：同一终端里的两个任务各带自己的会话号，不带就拒绝、什么都不写。"""
    from typer.testing import CliRunner

    from burrowl.interfaces.cli import app

    def run(*args):
        out = CliRunner().invoke(app, ["call", *args, "--data", str(ws.root)])
        return json.loads(out.stdout)

    monkeypatch.setenv("BURROWL_ACTOR_ID", "ai:script")
    a, b = (run("reading.open", f"purpose={p}")["session_id"] for p in ("任务A", "任务B"))
    assert a != b
    before = ws.ledger.query("SELECT COUNT(*) AS n FROM events")[0]["n"]
    assert run("search", "query=泵压")["code"] == "SESSION_REQUIRED"
    assert run("reading.resume")["code"] == "SESSION_REQUIRED"
    assert run("search", "query=泵压", "--reading-session", "ses_nope")["code"] == "NOT_FOUND"
    assert ws.ledger.query("SELECT COUNT(*) AS n FROM events")[0]["n"] == before
    run("search", "query=泵压", "--reading-session", a)
    run("reading.resume", f"session_id={a}", "reason=resume")
    assert len(ws.reading.get(a)["searches"]) == 1 and ws.reading.get(b)["searches"] == []
    monkeypatch.setenv("BURROWL_ACTOR_ID", "ai:other")
    assert run("search", "query=泵压", "--reading-session", a)["code"] == "FORBIDDEN"
    monkeypatch.delenv("BURROWL_ACTOR_ID")
    assert "code" not in run("search", "query=泵压")  # 人不受影响
    assert run("search", "query=泵压", "--reading-session", a)["code"] == "INVALID_ARGUMENT"


def test_arguments_validated_all_at_once(ws, human):
    ctx = Ctx(ws=ws, actor=human, channel="cli")
    with pytest.raises(BurrowlError) as e:
        call(ctx, "judgment.write", {"kind": 1, "bogus": True})
    assert e.value.code == "INVALID_ARGUMENT" and len(e.value.details["errors"]) >= 2


def test_mcp_server_builds(ws):
    server = build_server(ws)
    assert server.name == "burrowl"


def test_mcp_failures_are_ok_false_results_not_protocol_errors(ws):
    """有的 agent 客户端遇到 isError 只说"工具出错"、不给模型看错误正文：失败要作为 isError=false 的结果，
    带 ok=false、错误码、说明和逐项参数错误（含参数类型不对，不能是 SDK 的英文校验错误）。成功结果不加外壳（D-112）。"""
    import asyncio

    from mcp.client import Client

    calls = [("entry_get", {"id": "jdg_nope"}), ("entry_get", {}), ("search", {"query": 123, "limit": "x"}),
             ("system_status", {})]

    async def run():
        async with Client(build_server(ws)) as client:
            opened = await client.call_tool("reading_open", {"purpose": "x"})
            sid = json.loads(opened.content[0].text)["session_id"]
            return [await client.call_tool(name, {**args, "reading_session": sid}) for name, args in calls]

    missing, no_arg, bad_type, fine = asyncio.run(run())
    assert not any(r.is_error for r in (missing, no_arg, bad_type, fine))
    body = json.loads(missing.content[0].text)
    assert body["ok"] is False and body["error"]["code"] == "NOT_FOUND" and body["error"]["details"]["id"] == "jdg_nope"
    body = json.loads(no_arg.content[0].text)
    assert body["error"]["code"] == "INVALID_ARGUMENT" and body["error"]["errors"][0]["path"] == "/id"
    body = json.loads(bad_type.content[0].text)
    assert {e["path"] for e in body["error"]["errors"]} == {"/query", "/limit"}
    assert "error" not in json.loads(fine.content[0].text)


def test_http_matches_registry(ws):
    client = TestClient(create_app(ws, "tok"))
    assert client.get("/api/ops").status_code == 403
    r = client.post("/api/ops/judgment.write", headers={"x-burrowl-token": "tok"},
                    json={"kind": "conclusion", "text": "现场看到冷却塔风机停转", "local_observation": True})
    body = r.json()
    assert body["ok"] and body["result"]["author_kind"] == "human"
    assert body["result"]["data"]["local_observation"] is True
    r = client.post("/api/ops/entry.get", headers={"x-burrowl-token": "tok"}, json={"id": body["result"]["id"]})
    assert r.json()["result"]["coordinates"]["sources"] == ["local"]
    assert client.post("/api/ops/vocab.get", headers={"x-burrowl-token": "tok"}, json={}).json()["result"][
        "predicates"]["cites"]["inverse"] == "被依据"
    r = client.post("/api/ops/entry.get", headers={"x-burrowl-token": "tok"}, json={"id": "jdg_bad"})
    assert r.status_code == 404 or not r.json()["ok"]


def test_agent_runner_keeps_output_out_of_ledger(ws, human, tmp_path):
    script = tmp_path / "fake_agent.py"
    script.write_text("import os, sys\nprint('收到任务:', sys.argv[1][-6:])\n"
                      "print('actor=' + os.environ['BURROWL_ACTOR_ID'][:9])\n", encoding="utf-8")
    ws.config["agents"]["fake"] = {"command": [sys.executable, str(script), "{prompt}"]}
    run = ws.agents.start(human, agent="fake", prompt="检查 2号泵", preamble=False)
    done = ws.agents.wait(run["id"], timeout=20)
    assert done["status"] == "done", done
    out = ws.agents.output(run["id"])
    assert any("收到任务" in line for line in out["lines"])
    assert any("actor=ai:fake:" in line for line in out["lines"])
    assert "artifact_id" not in done["data"]
    assert not ws.ledger.query("SELECT id FROM artifacts WHERE session_id = ?", (run["session_id"],))
    assert "收到任务" in (ws.root / "runs" / run["id"] / "output.log").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="浏览器终端使用 Windows ConPTY")
def test_windows_agent_terminal_accepts_input_and_keeps_output(ws):
    """真实的 Windows 控制台进程。以 HTTP 操作写入输入，验证断开后仍可读取运行记录。"""
    script = ("import sys; assert sys.stdin.isatty(); "
              "print('READY', repr(sys.argv[1]), flush=True); print('RESULT', input(), flush=True)")
    client = TestClient(create_app(ws, "tok"))
    headers = {"x-burrowl-token": "tok"}

    def op(name, **args):
        response = client.post(f"/api/ops/{name}", json=args, headers=headers).json()
        assert response["ok"], response
        return response["result"]

    saved = op("agent.save_command", agent="demo", command=[sys.executable, "{prompt}"],
               terminal_args=["-u", "-c", script, "{prompt}"])
    assert saved["terminal_available"]
    run = op("agent.start", agent="demo", prompt="初始\n第二行", preamble=False, terminal=True)
    run_id = run["id"]
    try:
        for _ in range(100):
            output = op("agent.output", run_id=run_id)
            if "READY" in "".join(output["lines"]):
                break
            time.sleep(0.05)
        assert "READY '初始\\n第二行'" in "".join(output["lines"])
        assert run["data"]["terminal"] is True
        op("agent.terminal_input", run_id=run_id, text="第二轮\r", cols=96, rows=30)
        assert ws.agents.wait(run_id, timeout=8)["status"] == "done"
        log = (ws.root / "runs" / run_id / "output.log").read_bytes().decode()
        assert "RESULT 第二轮" in log
        assert "\x1b[" in log and "\r\n" in log
        replay = client.get(f"/api/agent/{run_id}/stream", headers={**headers, "Last-Event-ID": str(output["offset"])})
        assert "RESULT" in replay.text and "READY" not in replay.text and "event: end" in replay.text
    finally:
        if ws.agents.output(run_id)["running"]:
            op("agent.cancel", run_id=run_id)
            ws.agents.wait(run_id, timeout=8)

    stopped = op("agent.start", agent="demo", prompt="停止测试", preamble=False, terminal=True)
    op("agent.cancel", run_id=stopped["id"])
    assert ws.agents.wait(stopped["id"], timeout=8)["status"] == "cancelled"
    mcp_cfg = json.loads((ws.root / "runs" / run["id"] / "mcp.json").read_text(encoding="utf-8"))
    assert mcp_cfg["mcpServers"]["burrowl"]["env"]["BURROWL_SESSION"] == run["session_id"]


def test_export_import_roundtrip(ws, human, ai, pump_log, tmp_path):
    j = ws.judgments.write(ai, kind="conclusion", text="2号泵压力 0.82 MPa", cites=[pump_log["id"]])
    ent = ws.frameworks.entity_upsert(human, kind="device", name="2号泵")
    ws.frameworks.page_write(human, type="entity", title="2号泵", body=f"压力见 [[{j['id']}]]", subject_id=ent["id"])
    manifest = ws.portability.export(str(tmp_path / "out"))
    assert manifest["files"]["ledger/judgment_versions.jsonl"]["rows"] == 1
    assert manifest["files"]["ledger/relations.jsonl"]["rows"] >= 1
    assert (tmp_path / "out" / "vault" / "2号泵.md").read_text(encoding="utf-8").startswith("---")
    other = Workspace(tmp_path / "other")
    other.portability.import_(str(tmp_path / "out"))
    assert other.ledger.get(j["id"])["data"]["text"] == "2号泵压力 0.82 MPa"
    assert other.artifacts.segments(pump_log["id"])
    assert other.retrieval.search("0.82")["hits"]
    assert other.coordinates.of(j["id"]) == ws.coordinates.of(j["id"])
    other.close()


def test_cli_parses_arguments_without_json_quoting(tmp_path, monkeypatch):
    """Windows 上 cmd.exe 会拆坏整段 JSON，所以支持 key=value、@文件、-（H-12）。"""
    import io

    from burrowl.interfaces.cli import parse_arguments
    assert parse_arguments(["query=2号泵 压力", "limit=5", "objects=a", "objects=b"]) == {
        "query": "2号泵 压力", "limit": 5, "objects": ["a", "b"]}
    assert parse_arguments(['{"query":', '"压力"}']) == {"query": "压力"}   # 被空格拆开的 JSON 拼回
    f = tmp_path / "args.json"
    f.write_text('{"query": "阀门"}', encoding="utf-8")
    assert parse_arguments([f"@{f}"]) == {"query": "阀门"}
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"limit": 3}')))
    assert parse_arguments(["-"]) == {"limit": 3}
    with pytest.raises(ValueError):
        parse_arguments(["query"])


@pytest.fixture
def two_workspaces(tmp_path, monkeypatch):
    from burrowl.interfaces import install
    monkeypatch.setenv("BURROWL_HOME", str(tmp_path / "root" / "current"))  # 安装根目录指到临时目录
    monkeypatch.delenv("BURROWL_DATA", raising=False)
    main, trial = Workspace(tmp_path / "main"), Workspace(tmp_path / "trial")
    install.register_workspace(main.root, True)
    install.register_workspace(trial.root, False)
    yield main, trial
    main.close()
    trial.close()


def test_one_workbench_switches_workspaces(two_workspaces):
    """一个工作台进程管理多个数据目录：按 x-burrowl-data 选，不带就是默认目录，互不串数据（D-18）。"""
    from burrowl.interfaces.pool import WorkspacePool
    main, trial = two_workspaces
    client = TestClient(create_app(WorkspacePool(), "tok"))
    head = {"x-burrowl-token": "tok"}
    body = {"kind": "conclusion", "text": "只写进试用目录的判断"}
    r = client.post("/api/ops/judgment.write", headers={**head, "x-burrowl-data": "trial"}, json=body).json()
    assert r["ok"]
    assert trial.ledger.get(r["result"]["id"]) and not main.ledger.get(r["result"]["id"])
    listed = client.post("/api/ops/workspace.list", headers=head).json()["result"]
    assert listed["current"] == "main" and [i["name"] for i in listed["items"]] == ["main", "trial"]
    assert client.post("/api/ops/server.info?db=trial", headers=head).json()["result"]["data_name"] == "trial"
    bad = client.post("/api/ops/workspace.list", headers={**head, "x-burrowl-data": "nope"})
    assert bad.status_code == 404
    # 改默认：之后不带目录的请求落到新默认
    client.post("/api/ops/workspace.set_default", headers=head, json={"name": "trial"})
    assert client.post("/api/ops/workspace.list", headers=head).json()["result"]["current"] == "trial"
    r = client.post("/api/ops/workspace.remove", headers=head, json={"name": "trial"})
    assert r.status_code == 409                                    # 默认目录不能移除


def test_workspace_add_needs_create_for_new_dir(two_workspaces, tmp_path, human):
    from burrowl.interfaces import install
    main, _ = two_workspaces
    ctx = Ctx(ws=main, actor=human, channel="http")
    with pytest.raises(BurrowlError) as e:
        call(ctx, "workspace.add", {"path": str(tmp_path / "fresh")})
    assert e.value.code == "NOT_FOUND"
    call(ctx, "workspace.add", {"path": str(tmp_path / "fresh"), "name": "main", "create": True})
    assert install.name_of(tmp_path / "fresh") == "main-2"        # 重名自动加后缀
    call(ctx, "workspace.remove", {"name": "main-2"})
    assert (tmp_path / "fresh" / "ledger.sqlite").exists()       # 只取消登记，数据还在
    ai_ctx = Ctx(ws=main, actor=actor_for("mcp"), channel="mcp")
    with pytest.raises(BurrowlError):
        call(ai_ctx, "workspace.set_default", {"name": "trial"})


def test_mcp_without_data_follows_default(two_workspaces):
    """不带 --data 的 MCP 每次调用都取当时的默认数据目录；带 --data 的固定不变。"""
    from burrowl.interfaces import install
    from burrowl.interfaces.pool import WorkspacePool
    main, trial = two_workspaces
    follow, pinned = WorkspacePool(), WorkspacePool(main.root)
    assert follow.resolve().root == main.root
    install.set_default_workspace("trial")
    assert follow.resolve().root == trial.root and pinned.resolve().root == main.root


def test_workbench_state_migrates_from_default_workspace(two_workspaces):
    """2.0.0a7 的状态存在各数据目录；升级后沿用默认目录的端口和 token，收藏的网址继续可用。"""
    from burrowl.interfaces import http
    main, _ = two_workspaces
    (main.root / "server.json").write_text(json.dumps({"port": 8799, "token": "old", "pid": 1}), encoding="utf-8")
    assert http.server_state() == {"port": 8799, "token": "old"}
    assert http.state_path().exists() and http.state_path().parent != main.root


def test_mcp_ignores_modules_in_the_project_directory(tmp_path):
    """客户端在用户的项目目录里启动 MCP：那里的 mcp.py 不能被当成 mcp 包加载。"""
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    from burrowl.interfaces import install  # noqa: PLC0415

    (tmp_path / "mcp.py").write_text("raise SystemExit('loaded from project')", encoding="utf-8")
    server = install.mcp_config()["mcpServers"]["burrowl"]
    done = subprocess.run([server["command"], "-c", "import mcp.types"], cwd=tmp_path, capture_output=True,
                          env={**os.environ, **server["env"]}, timeout=60)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")

