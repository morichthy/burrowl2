"""说明文件里的固定文字（设计稿 18 D-23、D-36）：agent 每次都会加载、压缩后也会重新加载的说明文件里，
写一小段 burrowl 阅读会话的规程，作为没有钩子时的兜底。

按"谁在调用"处理，不看本机装过什么：
- 认得的 agent（services/agent_sessions.KNOWN）：默认写进它自己的用户级说明文件、写后提示
  （用户决定，是"动用户系统之前先确认"的例外）；
- 其他 agent：不猜它的文件在哪里，也不动别家的文件；告诉它怎样用 `agent-setup --file` 写进自己的说明文件。
用标记块包起来，重复写入只替换这一块。写过的文件记在安装记录里：升级时刷新；用户删掉这一块就不再写回。
家目录可用 BURROWL_AGENT_HOME 指定（测试用）。
"""
from pathlib import Path

from ..core.errors import BurrowlError
from ..services.agent_sessions import KNOWN, agent_home, known_agent
from . import install

BEGIN, END = "<!-- burrowl:begin -->", "<!-- burrowl:end -->"
STUB = f"""{BEGIN}
## burrowl 阅读会话（由 burrowl 写入；删除这一块即可移除）

本任务用过 burrowl 的 MCP 工具时：
- 第一次用 burrowl 时调用 reading_open（写目的，登记你实际在用的上下文文件）。把返回的会话号（ses_…）记进你的任务列表
  或进度文件。
- 这个对话是从别的对话分叉（fork / branch）出来的：上下文里的会话号属于原对话，不要接着用；先调用
  reading_open(forked_from=那个会话号) 开自己的，之后用新返回的会话号。
- 之后每次调用 burrowl 都带 reading_session=你自己的会话号；返回 SESSION_REQUIRED 表示没有执行，带上会话号重试。
- 上下文被压缩、会话恢复或 MCP 重启之后，先调用 reading_resume(session_id=会话号, reason=compact/resume/restart)，
  按返回的工作集与规程核对，再用 context_check 提交；工作集与你的记忆或摘要冲突时以工作集为准。
- 用户在对话里提出的约束、目标的变化、得到的经验教训，用 context_update 改成当前最终状态。
{END}
"""


def _merged(text: str) -> str:
    if BEGIN in text and END in text:
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        return head + STUB.rstrip("\n") + tail
    sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    return text + sep + STUB


def write(path: Path, client: str = "", *, force: bool = False) -> str:
    """写入或替换标记块。返回 written（新写入）/ updated（替换了旧内容）/ unchanged / removed（用户删掉了，不写回）。"""
    record = install.load_record()
    files = record.setdefault("agent_files", {})
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if str(path) in files and BEGIN not in old and not force:
        return "removed"
    new = _merged(old)
    if new != old:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new, encoding="utf-8")
    if files.get(str(path)) != client:
        files[str(path)] = client
        install.save_record(record)
    return "unchanged" if new == old else "updated" if BEGIN in old else "written"


def _apply(paths: list[tuple[Path, str]], *, force: bool = False) -> dict:
    written, present, removed = [], [], []
    for path, client in paths:
        try:
            action = write(path, client, force=force)
        except (OSError, UnicodeDecodeError):
            continue
        {"unchanged": present, "removed": removed}.get(action, written).append({"path": str(path), "action": action})
    return {"written": written, "present": present, "removed": removed}


def _known_path(key: str) -> Path | None:
    """认得的 agent 的说明文件；它的用户目录不存在时为 None。"""
    folder = agent_home() / KNOWN[key][0]
    return folder / KNOWN[key][1] if folder.is_dir() else None


def ensure(client: str | None = None) -> dict:
    """reading_open 时：只管调用者自己的说明文件。找不到时 manual=true，由 notice 说明怎么办。"""
    key = known_agent(client)
    if key and (path := _known_path(key)):
        return {**_apply([(path, key)]), "client": client, "manual": False}
    name = _clean(client)
    mine = [(Path(p), c) for p, c in install.load_record().get("agent_files", {}).items() if name and c == name]
    result = _apply(mine)
    return {**result, "client": client, "manual": not any(result.values())}


def setup() -> dict:
    """人运行 agent-setup 时：给本机所有认得的 agent 写好，刷新登记过的其他文件，并说明别的 agent 怎么接。"""
    known = [(path, key) for key in KNOWN if (path := _known_path(key))]
    paths = {str(p) for p, _ in known}
    custom = [(Path(p), c) for p, c in install.load_record().get("agent_files", {}).items() if p not in paths]
    done, other = _apply(known, force=True), _apply(custom)
    return {**{k: done[k] + other[k] for k in done}, "others": GUIDE}


def add_file(path: str, client: str | None = None) -> dict:
    """任何 agent：把规程写进它每次都会加载的说明文件，并登记，升级时一起刷新。"""
    target = Path(path).expanduser()
    if not target.is_absolute() or target.is_dir() or not target.parent.is_dir():
        raise BurrowlError("INVALID_ARGUMENT", "--file 要填说明文件的绝对路径，所在目录要已存在", {"file": path})
    try:
        action = write(target, _clean(client), force=True)
    except (OSError, UnicodeDecodeError) as exc:
        raise BurrowlError("INVALID_ARGUMENT", f"写不了这个文件（要是 UTF-8 文本）：{exc}", {"file": path}) from exc
    return {"path": str(target), "action": action, "client": _clean(client)}


def refresh() -> dict:
    """升级后刷新登记过的说明文件里的那一块；用户删掉的不写回。"""
    return _apply([(Path(p), c) for p, c in install.load_record().get("agent_files", {}).items() if Path(p).exists()])


def _clean(client: str | None) -> str:
    """客户端报的名字要拼进命令行提示：去掉引号等字符。"""
    return "".join(ch for ch in client or "" if ch.isalnum() or ch in " ._-/")[:80].strip()


GUIDE = ("其他 agent（任何支持 MCP 的客户端）：找到它每次都会加载的说明文件，运行 "
         "`burrowl agent-setup --file <绝对路径> --agent <客户端名>`；只能在界面里填系统提示词的，用 "
         "`burrowl agent-setup --print` 取出文字粘贴进去。两样都没有也能用，但上下文被压缩后要由你提醒 AI 接回阅读会话"
         "（工作台会话页有\"复制接回会话提示\"按钮）。支持钩子的 agent 另见 README 的\"接入 AI 客户端\"")


def notice(result: dict) -> str | None:
    """reading_open 给 AI 的一句话。"""
    if result["written"]:
        paths = "、".join(w["path"] for w in result["written"])
        return (f"已把 burrowl 阅读会话的规程写进你的用户级说明文件：{paths}（标记块 burrowl:begin…end，"
                "删除这一块即可移除）。请把这件事告诉用户。")
    if result.get("manual"):
        name = _clean(result.get("client"))
        return (f"burrowl 不知道你的客户端{f'（{name}）' if name else ''}的说明文件在哪里，"
                "规程没有写进去，压缩后你可能会忘掉会话号。"
                "如果你有每次都会加载的说明文件，征得用户同意后运行 `burrowl agent-setup --file <它的绝对路径> "
                f"--agent \"{name or '客户端名'}\"`；没有就把会话号和目的记进你的任务列表，并告诉用户：压缩或分叉对话后"
                "需要提醒你接回或另开阅读会话。")
    return None
