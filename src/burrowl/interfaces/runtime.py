"""入口共用：数据目录与调用者身份的确定。

身份规则（草图 §13；DESIGN §2）：
- MCP 入口一律是 AI；身份取 BURROWL_ACTOR_ID（agent 运行器会设置），否则为 ai:mcp；
- 工作台（HTTP）是人；
- 命令行默认是人；但 BURROWL_ACTOR_ID 以 ai: 开头时（agent 在子进程里调用命令行）记为 AI。
会话取 BURROWL_SESSION，否则由 AI 在每次调用里指明：MCP 用参数 reading_session，命令行用 --reading-session
（设计稿 18 D-27、D-31，见 session_for）。本模块不保存"当前会话"：几个并发任务可能共用一个 MCP 进程或一个终端，
进程不能代表任务。身份（AI 还是人）不受影响。
"""
import os
from pathlib import Path
from typing import Any

from ..core.actor import Actor
from ..core.errors import BurrowlError
from ..core.ids import new_id
from .install import default_workspace


def data_dir(explicit: str | None = None) -> Path:
    """--data → BURROWL_DATA → burrowl init 登记的默认数据目录；都没有时报错，不猜一个位置。"""
    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get("BURROWL_DATA"):
        return Path(os.environ["BURROWL_DATA"]).expanduser()
    default = default_workspace()
    if default is None:
        raise BurrowlError("NO_DATA_DIR", "没有指定数据目录：用 --data，或先运行 burrowl init <目录> 登记默认数据目录")
    return default


_PROCESS_SESSION = os.environ.get("BURROWL_SESSION") or new_id("ses")


def session_fixed() -> bool:
    """会话号由环境变量固定（burrowl 启动的 agent）：不再接到别的会话。"""
    return bool(os.environ.get("BURROWL_SESSION"))


def process_session() -> str:
    """本进程的编号，启动后不变：burrowl 启动的 agent 用它作会话号；其他 MCP 进程只用它标记"哪些会话用过同一个进程"。"""
    return _PROCESS_SESSION


SESSION_ARG = "reading_session"
OWN_SESSION = ("reading.open", "reading.resume")  # 自己决定会话，不接受 reading_session
# 不读写会话内容的操作可以不带会话号：让 AI 能查到自己的会话号、看系统状态
SESSION_FREE = ("reading.list", "server.info", "system.status", "vocab.get", "workspace.list")
SESSION_TARGET = ("reading.get", "session.events")  # 参数 session_id 已指明看哪个会话


def session_for(ws, channel: str, name: str, value: Any, session_id: str | None = None) -> str:
    """AI 的这次调用记到哪个阅读会话（设计稿 18 D-27、D-31）。value 是调用者指明的会话号，session_id 是操作自己的参数。
    没指明就拒绝，不猜。"""
    process = process_session()
    how = "reading_session=" if channel == "mcp" else "--reading-session "
    if value is not None:
        if name in OWN_SESSION:
            raise BurrowlError("INVALID_ARGUMENT", "reading.open / reading.resume 自己决定会话，不接受 reading_session",
                               {SESSION_ARG: value})
        if not isinstance(value, str) or not value.strip():
            raise BurrowlError("INVALID_ARGUMENT", "reading_session 要填会话号（ses_…）", {SESSION_ARG: value})
        value = value.strip()
        if session_fixed():
            if value != process:
                raise BurrowlError("INVALID_ARGUMENT", "本进程的会话号由 BURROWL_SESSION 固定，不能用别的会话",
                                   {SESSION_ARG: value})
            return value
        with ws.lock:
            return ws.reading.bind(actor_for(channel), value)
    if (session_fixed() or name == "reading.open" or name in SESSION_FREE
            or (name in (*SESSION_TARGET, "reading.resume") and session_id)):
        return process
    raise BurrowlError("SESSION_REQUIRED", f"没有指明阅读会话，没有执行：请带上 {how}你自己的会话号"
                       "（reading_open / reading_resume 返回的 ses_…）重新调用；reading_resume 用 session_id。"
                       "你的任务还没有阅读会话就先调用 reading_open；忘了会话号用 reading_list 按目的找，不要猜")


def actor_for(channel: str, human_id: str = "human:cli", session_id: str | None = None) -> Actor:
    """session_id：AI 的这次调用已确定的会话号（session_for）。"""
    env_id = os.environ.get("BURROWL_ACTOR_ID")
    if channel == "mcp":
        return Actor(env_id or "ai:mcp", "ai", session_id or _PROCESS_SESSION)
    if channel == "cli" and env_id and env_id.startswith("ai:"):
        return Actor(env_id, "ai", session_id or _PROCESS_SESSION)
    return Actor(human_id, "human", _PROCESS_SESSION)
