"""说明文件里的固定文字（设计稿 18 D-23）：agent 每次都会加载、压缩后也会重新加载的用户级说明文件里，
写一小段 burrowl 阅读会话的规程，作为没有钩子时的兜底。

默认写入、写后提示（用户决定，是"动用户系统之前先确认"的例外）。只写用户级文件，不写进项目仓库：
`~/.claude/CLAUDE.md`（存在 `~/.claude/` 时）、`~/.codex/AGENTS.md`（存在 `~/.codex/` 时）。
用标记块包起来，重复写入只替换这一块；删除这一块即可移除。家目录可用 BURROWL_AGENT_HOME 指定（测试用）。
"""
import os
from pathlib import Path

BEGIN, END = "<!-- burrowl:begin -->", "<!-- burrowl:end -->"
STUB = f"""{BEGIN}
## burrowl 阅读会话（由 burrowl 写入；删除这一块即可移除）

本任务用过 burrowl 的 MCP 工具时：
- 第一次用 burrowl 时调用 reading_open（写目的，登记你实际在用的上下文文件）；从已有阅读会话分叉出来的会话用
  reading_open(forked_from=原会话号)。把返回的会话号（ses_…）记进你的任务列表或进度文件。
- 上下文被压缩、会话恢复或 MCP 重启之后，先调用 reading_resume(session_id=会话号, reason=compact/resume/restart)，
  按返回的工作集与规程核对，再用 context_check 提交；工作集与你的记忆或摘要冲突时以工作集为准。
- 用户在对话里提出的约束、目标的变化、得到的经验教训，用 context_update 改成当前最终状态。
{END}
"""


def agent_home() -> Path:
    return Path(os.environ.get("BURROWL_AGENT_HOME") or Path.home())


def targets(home: Path | None = None) -> list[Path]:
    """要写的用户级说明文件：只在对应 agent 的用户目录存在时写。"""
    home = home or agent_home()
    out = []
    for folder, name in ((".claude", "CLAUDE.md"), (".codex", "AGENTS.md")):
        if (home / folder).is_dir():
            out.append(home / folder / name)
    return out


def _merged(text: str) -> str:
    if BEGIN in text and END in text:
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        return head + STUB.rstrip("\n") + tail
    sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    return text + sep + STUB


def write(path: Path) -> str:
    """写入或替换标记块。返回 written（新写入）/ updated（替换了旧内容）/ unchanged。"""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    new = _merged(old)
    if new == old:
        return "unchanged"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new, encoding="utf-8")
    return "updated" if BEGIN in old else "written"


def ensure(home: Path | None = None) -> dict:
    """检查并补写。返回 {written: [...], present: [...], none_found: bool}。"""
    written, present = [], []
    found = targets(home)
    for path in found:
        try:
            action = write(path)
        except OSError:
            continue
        (present if action == "unchanged" else written).append({"path": str(path), "action": action})
    return {"written": written, "present": present, "none_found": not found}


def notice(result: dict) -> str | None:
    if result["written"]:
        paths = "、".join(w["path"] for w in result["written"])
        return (f"已把 burrowl 阅读会话的规程写进你的用户级说明文件：{paths}（标记块 burrowl:begin…end，"
                "删除这一块即可移除）。请把这件事告诉用户。")
    if result["none_found"]:
        return ("没有找到 Claude Code 或 Codex 的用户目录，规程没有写进说明文件；如果你的 agent 有每次都会加载的"
                "说明文件，请把 `burrowl agent-setup --print` 输出的那段文字加进去（先告诉用户）。")
    return None
