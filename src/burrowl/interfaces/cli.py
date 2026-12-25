"""命令行入口 `burrowl`。

数据目录：--data（兼容旧写法 --data-dir）→ 环境变量 BURROWL_DATA → 已登记的默认数据目录（burrowl init）。

    burrowl init <目录>                 建立数据目录并登记为默认
    burrowl data list | default <名称> | add <目录> | remove <名称> | copy <目标>   管理、复制数据目录
    burrowl start | stop | restart | status | open   后台运行工作台 / 停止 / 重启 / 状态 / 打开浏览器
                                        整个安装只有一个工作台，管理所有登记的数据目录；
                                        start / open 带 --data 时顺带登记它，并打开到它
    burrowl serve [--port P]            前台运行工作台
    burrowl mcp                         stdio MCP 服务，供 agent 客户端拉起
                                        不带 --data 时每次调用连接当时的默认数据目录；带 --data 固定连它
    burrowl mcp-config [--data D]       输出标准的 MCP stdio 配置
    burrowl call OP [参数…]             调用任意操作，参数可以写成：
                                          key=value …   例如 burrowl call search query=压力 limit=5
                                                        （值能按 JSON 解析就按 JSON，否则当字符串）
                                          @文件          从 UTF-8 的 JSON 文件读
                                          -              从标准输入读 JSON
                                          一个 JSON 对象  例如 '{"query":"压力"}'
                                                        （在 cmd / PowerShell 里容易被拆坏，建议用前三种）
                                        以 AI 身份（BURROWL_ACTOR_ID=ai:…）调用时加 --reading-session ses_…
    burrowl ops                         列出操作
    burrowl hook <事件>                  agent 钩子入口（事件见 hooks.EVENTS），从标准输入读 JSON
    burrowl agent-setup                 把阅读会话的交互规则写进 agent 的说明文件（设计稿 18 D-23、D-36）；
                                        任何 agent 都可以用 --file <说明文件> --agent <客户端名>，或 --print 取文字
    burrowl skills install <目录>       把 Skill 装到 agent 客户端的 Skill 目录
    burrowl upgrade                     刷新所有装过 Skill 的目录（安装脚本切换版本后自动调用）
    burrowl version                     版本与自检
"""
import json
import sys
from pathlib import Path

import typer

from .. import FORMAT_VERSION, __version__
from ..core.actor import Actor
from ..core.errors import BurrowlError
from ..services.workspace import Workspace
from . import install
from .registry import Ctx, call, load
from .runtime import actor_for, data_dir, session_for

app = typer.Typer(add_completion=False, no_args_is_help=True, help="burrowl：AI 原生的研发记录与记忆")
skills_app = typer.Typer(help="Skill 安装")
app.add_typer(skills_app, name="skills")
data_app = typer.Typer(help="登记的数据目录：一个工作台可以切换多个数据目录，其中一个是默认")
app.add_typer(data_app, name="data")
DATA = typer.Option(None, "--data", "--data-dir", help="数据目录（默认 BURROWL_DATA 或 burrowl init 登记的默认目录）")


def _print(value) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _workspace(data: str | None) -> Workspace:
    try:
        return Workspace(data_dir(data))
    except BurrowlError as exc:
        _print({"ok": False, **exc.problem()})
        raise typer.Exit(2) from exc


@app.command("init")
def init_cmd(path: Path, make_default: bool = typer.Option(True, help="登记为默认数据目录")):
    """建立数据目录并登记。"""
    ws = _workspace(str(path))
    state = install.register_workspace(ws.root, make_default)
    _print({"data": str(ws.root), "default": state["default"],
            "next": "接入 AI：把 burrowl agent-setup --prompt 输出的那段话发给你的 AI"})


def _run(fn):
    try:
        return fn()
    except BurrowlError as exc:
        _print({"ok": False, **exc.problem()})
        raise typer.Exit(2) from exc


@data_app.command("list")
def data_list_cmd():
    """列出登记的数据目录。"""
    _print(install.workspaces())


@data_app.command("default")
def data_default_cmd(name: str):
    """把一个已登记的数据目录（名称或路径）设为默认。"""
    _run(lambda: install.set_default_workspace(name))
    _print(install.workspaces())


@data_app.command("add")
def data_add_cmd(path: Path, name: str | None = typer.Option(None, help="显示名称，默认取目录名"),
                 make_default: bool = typer.Option(False, "--default", help="同时设为默认")):
    """登记一个数据目录（不存在时新建）。"""
    ws = _workspace(str(path))
    ws.close()
    install.register_workspace(ws.root, make_default, name)
    _print(install.workspaces())


@data_app.command("copy")
def data_copy_cmd(target: Path, data: str | None = DATA,
                  skip_over_mb: float | None = typer.Option(None, help="跳过超过这么多 MB 的文件（瘦副本）"),
                  index: bool = typer.Option(True, help="是否复制索引；--no-index 时副本第一次打开会重建"),
                  verify: str = typer.Option("all", help="核对文件内容：all / sample / none")):
    """把数据目录复制到另一个目录（设计稿 20）：运行中也一致，中断后再执行一次接着做；进度打印在标准错误。"""
    from ..store.filecopy import Progress  # noqa: PLC0415

    ws = _workspace(data)

    def show(state: dict) -> None:
        mb = 1048576
        done, total, speed = state["bytes_done"] / mb, (state["bytes_total"] or 1) / mb, state.get("speed", 0) / mb
        sys.stderr.write(f"\r{state['phase']}  {done:.1f}/{total:.1f} MB  "
                         f"{state['files_done']}/{state['files_total']} 个  {speed:.1f} MB/s   ")
        sys.stderr.flush()

    try:
        report = _run(lambda: ws.transfer.copy(str(target), skip_over_mb=skip_over_mb, include_index=index,
                                               verify=verify, progress=Progress("copy", str(target), show)))
    finally:
        sys.stderr.write("\n")
        ws.close()
    _print(report)


@data_app.command("remove")
def data_remove_cmd(name: str):
    """从登记表移除（不删除数据）。"""
    _run(lambda: install.unregister_workspace(name))
    _print(install.workspaces())


@app.command("call")
def call_cmd(name: str,
             arguments: list[str] | None = typer.Argument(
                 None, help="key=value …、@JSON 文件、- （标准输入）或一个 JSON 对象"),
             data: str | None = DATA,
             reading_session: str | None = typer.Option(
                 None, "--reading-session", help="以 AI 身份调用时必填：你的阅读会话号（ses_…）")):
    """调用一个操作。"""
    try:
        parsed = parse_arguments(arguments or [])
    except (ValueError, OSError) as exc:
        _print({"ok": False, "code": "INVALID_ARGUMENT", "message": f"参数无法解析：{exc}"})
        raise typer.Exit(2) from exc
    ws = _workspace(data)
    try:
        ctx = Ctx(ws=ws, actor=_call_actor(ws, name, reading_session, parsed), channel="cli")
        _print(call(ctx, name, parsed))
    except BurrowlError as exc:
        _print({"ok": False, **exc.problem()})
        raise typer.Exit(2) from exc
    except json.JSONDecodeError as exc:
        _print({"ok": False, "code": "INVALID_ARGUMENT", "message": f"参数不是合法 JSON：{exc}"})
        raise typer.Exit(2) from exc


def _call_actor(ws: Workspace, name: str, reading_session: str | None, parsed: dict) -> Actor:
    """人直接调用；以 AI 身份调用时和 MCP 一样要指明阅读会话（设计稿 18 D-31）。"""
    actor = actor_for("cli", ws.config.get("human_id", "human:cli"))
    spec = load().get(name)
    if actor.kind != "ai":
        if reading_session:
            raise BurrowlError("INVALID_ARGUMENT", "--reading-session 只用于以 AI 身份调用（BURROWL_ACTOR_ID=ai:…）")
        return actor
    if spec is None or spec.effect not in ("read", "write"):
        return actor  # 没有这个操作，或 AI 不能用：由 registry.call 报错
    return actor_for("cli", session_id=session_for(ws, "cli", name, reading_session, parsed.get("session_id")))


def parse_arguments(items: list[str]) -> dict:
    """把命令行参数变成参数对象。

    Windows 上经 burrowl.cmd 转发时，cmd.exe 会按空格和引号重新拆分参数，整段 JSON 常被拆坏；
    所以优先支持不需要引号的 key=value，以及 @文件、-（标准输入）。
    key=value 的值先按 JSON 解析（数字、true、列表、对象），失败就当字符串；同一个 key 出现多次时合成列表。
    """
    if not items:
        return {}
    if len(items) == 1 and items[0] == "-":
        return _as_object(sys.stdin.buffer.read().decode("utf-8-sig"))
    if len(items) == 1 and items[0].startswith("@"):
        return _as_object(Path(items[0][1:]).read_text(encoding="utf-8-sig"))
    if items[0].lstrip().startswith("{"):
        return _as_object(" ".join(items))  # 被拆开的 JSON 先按空格拼回再试
    out: dict = {}
    for item in items:
        key, sep, raw = item.partition("=")
        if not sep or not key:
            raise ValueError(f"{item!r} 不是 key=value 形式")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        if key in out:
            out[key] = (out[key] if isinstance(out[key], list) else [out[key]]) + [value]
        else:
            out[key] = value
    return out


def _as_object(text: str) -> dict:
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("参数必须是 JSON 对象")
    return value


@app.command("ops")
def ops_cmd():
    """列出全部操作及其 effect。"""
    for spec in load().values():
        sys.stdout.write(f"{spec.name:22} {spec.effect:6} {spec.summary}\n")


@app.command("mcp")
def mcp_cmd(data: str | None = DATA, mode: str | None = typer.Option(None, "--mode", help="兼容旧版登记的参数，忽略")):
    """以 stdio 运行 MCP 服务。不带 --data（也没有 BURROWL_DATA）时，每次调用连接当时的默认数据目录。"""
    import os  # noqa: PLC0415

    from .mcp import run_stdio  # noqa: PLC0415 - 只在需要时加载 MCP SDK
    from .pool import WorkspacePool  # noqa: PLC0415
    pinned = data or os.environ.get("BURROWL_DATA")
    run_stdio(_workspace(pinned) if pinned else WorkspacePool())


@app.command("mcp-config")
def mcp_config_cmd(data: str | None = DATA, name: str | None = typer.Option(None, help="登记名；默认 burrowl")):
    """输出标准的 MCP stdio 服务配置，由 agent 客户端按自己的规范登记。

    不带 --data：连接默认数据目录，在工作台改默认后跟着变。
    带 --data：固定连这个目录；要同时连多个目录就各登记一条，登记名各不相同（默认 burrowl-<名称>）。
    """
    _print(install.mcp_config(data_dir(data) if data else None, name))


@app.command("serve")
def serve_cmd(data: str | None = DATA, port: int | None = typer.Option(None, help="端口；默认沿用上次"),
              wait: bool = typer.Option(False, "--wait", help="先等端口空出来（重启时由旧进程调用）")):
    """前台运行工作台：管理所有登记的数据目录（--data 会先登记它）。"""
    import os  # noqa: PLC0415
    from datetime import UTC, datetime  # noqa: PLC0415

    import uvicorn  # noqa: PLC0415

    from . import server  # noqa: PLC0415
    from .http import create_app, server_state, settle_port, write_state  # noqa: PLC0415
    from .pool import WorkspacePool  # noqa: PLC0415
    _ensure_registered(data)
    pool = WorkspacePool()
    _run(pool.default_root)  # 一个登记的数据目录都没有时直接报错
    if wait:  # 重启：等旧进程让出自己的端口，不换端口
        state = server_state()
        port = port or state["port"]
        server.wait_port_free(port)
    elif port:
        state = server_state()
    else:
        state, reason = settle_port()
        port = state["port"]
        if reason:
            sys.stdout.write(f"{reason}，改用端口 {port}\n")
    started = datetime.now(UTC).isoformat(timespec="seconds")
    write_state({**state, "port": port, "pid": os.getpid(), "started_at": started})
    sys.stdout.write(f"工作台：http://127.0.0.1:{port}/?token={state['token']}\n")
    sys.stdout.flush()
    pool.start_schedule()  # 定时检查所有登记数据目录的外部原件，只在工作台进程里运行
    uvicorn.run(create_app(pool, state["token"]), host="127.0.0.1", port=port, log_level="warning")


def _ensure_registered(data: str | None) -> str | None:
    """--data 指定的目录先登记（已有默认时不改默认），返回它的名称，用来打开到它。"""
    if not data:
        return None
    ws = _workspace(data)
    ws.close()
    install.register_workspace(ws.root, make_default=False)
    return install.name_of(ws.root)


@app.command("start")
def start_cmd(data: str | None = DATA):
    """在后台启动工作台。--data：顺带登记这个目录，返回的网址打开到它。"""
    from . import server  # noqa: PLC0415
    from .http import server_state  # noqa: PLC0415
    name = _ensure_registered(data)
    result = server.start()
    if result.get("running") and name:
        result["url"] = server.url(server_state(), name)
    _print(result)


@app.command("stop")
def stop_cmd(data: str | None = DATA):
    """停止后台工作台（--data 已不需要，只为兼容旧写法保留）。"""
    from . import server  # noqa: PLC0415
    _print(server.stop())


@app.command("restart")
def restart_cmd(data: str | None = DATA):
    """重启后台工作台（升级后让新代码生效）。"""
    from . import server  # noqa: PLC0415
    server.stop()
    _print(server.start())


@app.command("status")
def status_cmd(data: str | None = DATA):
    """工作台是否在运行、网址，以及登记的数据目录。"""
    from . import server  # noqa: PLC0415
    from .http import server_state  # noqa: PLC0415
    _print({"running": server.running(), "url": server.url(server_state()), "workspaces": install.workspaces()})


@app.command("open")
def open_cmd(data: str | None = DATA):
    """打开工作台（没在运行就先在后台启动）。--data：打开到这个数据目录。"""
    from . import server  # noqa: PLC0415
    _print(server.open_workbench(_ensure_registered(data)))


@skills_app.command("install")
def skills_install_cmd(target: Path):
    """把 Skill 装到指定目录（你的 agent 读取 Skill 的目录）。只替换本程序写过、用户没改过的文件。"""
    _print(install.install_skills(target))


@app.command("upgrade")
def upgrade_cmd():
    """刷新安装记录中所有 Skill 目录，以及写过交互规则的 agent 说明文件。"""
    from . import agent_setup  # noqa: PLC0415
    _print(install.upgrade_skills())
    if files := agent_setup.refresh()["written"]:
        _print({"agent_files": files})


@app.command("hook")
def hook_cmd(event: str, data: str | None = DATA):
    """agent 钩子的通用入口（设计稿 18 D-25）：session-start / pre-compact / post-compact /
    compact-summary / prompt / stop，
    从标准输入读钩子的 JSON。输出会被注入 agent 的上下文；任何错误都不影响 agent（不输出、退出码 0）。
    post-compact 用来唤醒空闲的 AI：文字写到标准错误，退出码 2。"""
    from . import hooks  # noqa: PLC0415
    if event not in hooks.EVENTS:
        raise typer.BadParameter("事件取 " + " / ".join(hooks.EVENTS))
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        ws = Workspace(data_dir(data))  # 不用 _workspace：它出错时往标准输出写，会被注入 agent 的上下文
        try:
            text = hooks.run(ws, event, payload if isinstance(payload, dict) else {})
        finally:
            ws.close()
    except Exception:  # noqa: BLE001 - 钩子失败不能挡住 agent
        return
    if text and event == "post-compact":
        sys.stderr.write(text + "\n")
        raise typer.Exit(2)
    if text:
        sys.stdout.write(text + "\n")


@app.command("agent-setup")
def agent_setup_cmd(print_only: bool = typer.Option(False, "--print", help="只输出那段文字，不写文件"),
                    guide: bool = typer.Option(False, "--guide", help="输出给 AI 看的完整接入步骤，已填好本机路径"),
                    prompt: bool = typer.Option(False, "--prompt", help="输出一段话，复制给 AI 让它自己接入"),
                    file: str | None = typer.Option(None, "--file", help="它每次都会加载的说明文件（绝对路径）"),
                    agent: str | None = typer.Option(None, "--agent", help="配合 --file：客户端名"),
                    project: bool = typer.Option(False, "--project", help=(
                        "配合 --file：这是项目说明文件，只写一次，升级时不刷新（在 Git 仓库里的自动这样处理）"))):
    """把阅读会话的交互规则写进 agent 每次都会加载的说明文件。不带参数：写进本机认得的 agent 的用户级说明文件，
    并说明其他 agent 怎么接；--file：写进指定的文件。只替换标记块 burrowl:begin…end，删除这一块即可移除。"""
    from . import agent_setup  # noqa: PLC0415
    if print_only:
        sys.stdout.write(agent_setup.STUB)
    elif guide:
        sys.stdout.write(_run(agent_setup.guide))
    elif prompt:
        sys.stdout.write(agent_setup.prompt() + "\n")
    elif file:
        _print(_run(lambda: agent_setup.add_file(file, agent, project)))
    else:
        _print(agent_setup.setup())


@app.command("version")
def version_cmd():
    """版本、数据格式版本与自检。"""
    load()
    _print({"version": __version__, "format_version": FORMAT_VERSION, "install_root": str(install.install_root()),
            "default_data": str(install.default_workspace() or ""), "ops": len(load())})


def main() -> None:
    app()


if __name__ == "__main__":  # 旧版 MCP 登记用 `python -m burrowl.interfaces.cli`
    main()
