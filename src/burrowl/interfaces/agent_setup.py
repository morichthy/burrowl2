"""说明文件里的固定文字（设计稿 18 D-23、D-36）：agent 每次都会加载、压缩后也会重新加载的说明文件里，
写 burrowl 阅读会话的短规则（services/reading_rules.SHORT），作为没有钩子时的兜底。

按"谁在调用"处理，不看本机装过什么：
- 认得的 agent（services/agent_sessions.KNOWN）：默认写进它自己的用户级说明文件、写后提示
  （用户决定，是"动用户系统之前先确认"的例外）；
- 其他 agent：不猜它的文件在哪里，也不动别家的文件；告诉它怎样用 `agent-setup --file` 写进自己的说明文件。
- 项目说明文件（在 Git 仓库里，或带 --project）：可能进版本库、影响同事，只在人明确运行时写一次，不登记、升级时不刷新；
- 有没有加载成功由 AI 报告（reading_open 的 rules_version），不按路径猜（D-62）。
用标记块包起来，重复写入只替换这一块。写过的文件记在安装记录里：升级时刷新；用户删掉这一块就不再写回。
家目录可用 BURROWL_AGENT_HOME 指定（测试用）。
"""
import json
import sys
from pathlib import Path

from ..core.errors import BurrowlError
from ..services import reading_rules
from ..services.agent_sessions import KNOWN, agent_home, known_agent
from . import install

BEGIN, END = "<!-- burrowl:begin -->", "<!-- burrowl:end -->"
STUB = f"""{BEGIN}
## burrowl 阅读会话的交互规则（版本 {reading_rules.VERSION}；由 burrowl 写入，删除这一块即可移除）

本任务用到 burrowl 的 MCP 工具时，全程遵守；调用 reading_open 时填 rules_version={reading_rules.VERSION}：
{reading_rules.bullets()}
- {reading_rules.POINTER}
{END}
"""


def _merged(text: str) -> str:
    if BEGIN in text and END in text:
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        return head + STUB.rstrip("\n") + tail
    sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    return text + sep + STUB


def _in_repo(path: Path) -> bool:
    """在 Git 仓库里（worktree 的 .git 是文件）。用户目录本身是仓库时不算：那里放的是用户级文件。"""
    for folder in path.parents:
        if folder == Path.home():
            return False
        if (folder / ".git").exists():
            return True
    return False


def _registered(skip: set[str] = frozenset()) -> list[tuple[Path, str]]:
    """登记过、可以自动刷新的说明文件；2.7.0 登记过的项目文件不再自动动它（D-63）。"""
    files = install.load_record().get("agent_files", {})
    return [(Path(p), c) for p, c in files.items() if p not in skip and not _in_repo(Path(p))]


def write(path: Path, client: str = "", *, force: bool = False, register: bool = True) -> str:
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
    if not register:
        if files.pop(str(path), None) is not None:
            install.save_record(record)
    elif files.get(str(path)) != client:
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
    """reading_open 时：只管调用者自己的说明文件。认得的 known=true；其他的由 notice 按 AI 报告的版本说明怎么办。"""
    key = known_agent(client)
    if key and (path := _known_path(key)):
        return {**_apply([(path, key)]), "client": client, "known": True}
    name = _clean(client)
    mine = [(p, c) for p, c in _registered() if name and c == name]
    return {**_apply(mine), "client": client, "known": False}


def setup() -> dict:
    """人运行 agent-setup 时：给本机所有认得的 agent 写好，刷新登记过的其他文件，并说明别的 agent 怎么接。"""
    known = [(path, key) for key in KNOWN if (path := _known_path(key))]
    paths = {str(p) for p, _ in known}
    done, other = _apply(known, force=True), _apply(_registered(paths))
    return {**{k: done[k] + other[k] for k in done}, "others": GUIDE}


def add_file(path: str, client: str | None = None, project: bool = False) -> dict:
    """任何 agent：把短规则写进它每次都会加载的说明文件。用户级的登记下来，升级时一起刷新；项目文件只写这一次。"""
    target = Path(path).expanduser()
    if not target.is_absolute() or target.is_dir() or not target.parent.is_dir():
        raise BurrowlError("INVALID_ARGUMENT", "--file 要填说明文件的绝对路径，所在目录要已存在", {"file": path})
    try:
        project = project or _in_repo(target)
        action = write(target, _clean(client), force=True, register=not project)
    except (OSError, UnicodeDecodeError) as exc:
        raise BurrowlError("INVALID_ARGUMENT", f"写不了这个文件（要是 UTF-8 文本）：{exc}", {"file": path}) from exc
    out = {"path": str(target), "action": action, "client": _clean(client), "project": project}
    if project:
        out["note"] = ("这是项目说明文件：提交到版本库会影响同事，客户端支持不入库的个人说明文件时优先用那个。"
                       "升级时不会自动刷新，版本旧了 AI 打开会话时会提示；每个项目要各写一次")
    return out


def refresh() -> dict:
    """升级后刷新登记过的说明文件里的那一块；用户删掉的不写回。"""
    return _apply([(p, c) for p, c in _registered() if p.exists()])


def _clean(client: str | None) -> str:
    """客户端报的名字要拼进命令行提示：去掉引号等字符。"""
    return "".join(ch for ch in client or "" if ch.isalnum() or ch in " ._-/")[:80].strip()


def _command() -> str:
    """钩子与说明里用的 burrowl 命令：安装后是启动器的完整路径（正斜杠，Git Bash 也认）；开发环境没有启动器。"""
    shim = install.install_root() / "bin" / "burrowl.cmd"
    if not shim.exists():
        return f'uv run --directory "{install.skills_source().parent.as_posix()}" burrowl'
    path = shim.as_posix()
    return f'"{path}"' if " " in path else path


def guide() -> str:
    """给 AI 的接入步骤（docs/AGENT_INSTALL.md），填好本机路径。各客户端的差别由 AI 自己查清，这里不猜。"""
    root = install.skills_source().parent
    text = (root / "docs" / "AGENT_INSTALL.md").read_text(encoding="utf-8")
    command = _command()
    for key, value in {"burrowl": command, "burrowl_json": json.dumps(command, ensure_ascii=False)[1:-1],
                       "python": sys.executable,
                       "python_json": json.dumps(sys.executable, ensure_ascii=False)[1:-1],
                       "rules": str(root / "skills" / "RULES.md"),
                       "mcp_config": json.dumps(install.mcp_config(), ensure_ascii=False, indent=2)}.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def prompt() -> str:
    """用户复制给 AI 的一段话：安装程序结束时显示。"""
    return (f"请把 burrowl 接入你自己。先运行 `{_command()} agent-setup --guide`，按输出的步骤做："
            "查清你这个客户端的 MCP 配置、Skill 目录、说明文件和钩子，先告诉我打算改哪些文件、各加什么，"
            "我同意后再动手；以前接入过的，按\"升级之后\"一节逐项核对。做完逐项验证，并告诉我哪些没做、为什么。")


GUIDE = ("其他 agent（任何支持 MCP 的客户端）：找到它每次都会加载的说明文件，运行 "
         "`burrowl agent-setup --file <绝对路径> --agent <客户端名>`；只有项目说明文件的加 --project，"
         "每个项目各写一次；只能在界面里填系统提示词的，用 "
         "`burrowl agent-setup --print` 取出文字粘贴进去。两样都没有也能用，但上下文被压缩后要由你提醒 AI 接回阅读会话"
         "（工作台会话页有\"复制接回会话提示\"按钮）。"
         "让 AI 自己接：把 `burrowl agent-setup --prompt` 输出的那段话发给它")


def notice(result: dict, rules_version: object = None) -> str | None:
    """reading_open 给 AI 的一句话。rules_version 是 AI 报告的、它上下文里标记块的版本。"""
    if result["written"]:
        paths = "、".join(w["path"] for w in result["written"])
        return (f"已把 burrowl 阅读会话的交互规则写进你的用户级说明文件：{paths}（标记块 burrowl:begin…end，"
                "删除这一块即可移除）。请把这件事告诉用户。")
    if reading_rules.is_current(rules_version) or result["removed"] or (result["known"] and result["present"]):
        return None  # 已加载；或用户自己删掉了；或认得的 agent 的用户级文件里就是现在这一版
    name = _clean(result.get("client"))
    file = f"`burrowl agent-setup --file <绝对路径> --agent \"{name or '客户端名'}\"`"
    state = "是旧版" if rules_version else ("没有出现在你的上下文里"
                                         "（如果其实有标记块 burrowl:begin，下次请填 rules_version）")
    return (f"burrowl 的常驻交互规则{state}，压缩后你可能会忘记接回会话。"
            f"征得用户同意后写进你每次都会加载的说明文件：用户级的运行 {file}；只有项目说明文件时加 --project"
            "（可能进版本库，优先用不入库的个人文件；每个项目各写一次）；"
            "只能填系统提示词时，请用户运行 `burrowl agent-setup --print` 并粘贴。"
            "都没有就把会话号和目的记进你的任务列表，并告诉用户：压缩或分叉对话后需要提醒你接回或另开阅读会话。")
