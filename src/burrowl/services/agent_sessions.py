"""各家 agent 的专有知识都收在这里（设计稿 18 D-34 至 D-36），其他模块不写死某一家；认不出的 agent 走通用做法。

1. 认得的 agent 的说明文件与上下文文件在哪里（KNOWN）。
2. agent 自己的对话：标题与分叉来源。只读 agent 在本机留下的文件，不写、不存进账本。
- Claude Code：`~/.claude/projects/<项目>/<对话号>.jsonl`。标题是 `custom-title`（没有时用 `ai-title`）行的最后一条；
  分叉出来的对话文件开头是从原对话复制来的行，带着原对话号，之后才是自己的号。
- Codex：`~/.codex/session_index.jsonl` 的 `thread_name`（同一对话取最后一条）。
找不到、读不了、格式变了都当作没有，不报错。其他 agent 的标题由 AI 在 reading_open / reading_resume 里报。
"""
import json
import os
import re
import time
from pathlib import Path

# 名字前缀 → 用户目录、用户级说明文件、常见的上下文文件。前缀对照 MCP 客户端报的名字：
# 同一厂商的别的客户端（如 Claude 桌面版 claude-ai）不读这个文件，不能算进来
KNOWN = {
    "claude-code": (".claude", "CLAUDE.md", "Claude Code：项目与用户级 CLAUDE.md、~/.claude/projects/<项目>/memory/、"
                    "计划文件、对话记录 ~/.claude/projects/<项目>/<会话>.jsonl"),
    "codex": (".codex", "AGENTS.md", "Codex：AGENTS.md（项目与 ~/.codex/）、~/.codex/sessions/ 下的对话记录"),
}
COMMON_LOCATIONS = [
    "你每次都会加载的说明文件、规则文件（项目级与用户级，如 AGENTS.md）；你的记忆目录；对话记录（知道位置时）",
    "你在维护的 handoff / progress / plan / todo 等文件；用户为本次任务指定的上下文文件",
]


def known_agent(name: str | None) -> str | None:
    """agent 或 MCP 客户端报的名字 → KNOWN 里的键；认不出时为 None。"""
    norm = re.sub(r"[\s_]+", "-", (name or "").strip().lower())
    return next((k for k in KNOWN if norm == k or norm.startswith(k + "-")), None)


def locations(name: str | None) -> list[str]:
    key = known_agent(name)
    return [*COMMON_LOCATIONS, *([KNOWN[key][2]] if key else [])]


SAFE_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{7,127}")  # 对话号来自 AI，要拼进文件名：不能带路径
SESSION_ID = re.compile(rb'"sessionId"\s*:\s*"([0-9A-Za-z_-]+)"')
TAIL = 512 * 1024  # 标题行会反复写出，只看末尾；末尾没有再看开头
MISS_TTL = 60  # 没找到对话文件时，隔这么多秒再找
TITLE_MAX = 200

_paths: dict[tuple[str, str], tuple[Path | None, float]] = {}
_titles: dict[Path, tuple[tuple, object]] = {}


def agent_home() -> Path:
    return Path(os.environ.get("BURROWL_AGENT_HOME") or Path.home())


def _claude_file(home: Path, agent_session: str, *, retry: bool = False) -> Path | None:
    """retry：上次没找到也再找（刚分叉的对话，文件可能刚写出来）。"""
    key = (str(home), agent_session)
    path, at = _paths.get(key, (None, 0.0))
    if (path and path.exists()) or (path is None and at and not retry and time.monotonic() - at < MISS_TTL):
        return path
    root = home / ".claude" / "projects"
    path = next((f for d in root.iterdir() if (f := d / f"{agent_session}.jsonl").is_file()), None) \
        if root.is_dir() else None
    _paths[key] = (path, time.monotonic())
    return path


def _cached(path: Path, read) -> object:
    """按大小与修改时间缓存：工作台每几秒刷新一次。"""
    stat = path.stat()
    stamp = (stat.st_size, stat.st_mtime_ns)
    if path not in _titles or _titles[path][0] != stamp:
        _titles[path] = (stamp, read(path, stat.st_size))
    return _titles[path][1]


def _lines(blob: bytes) -> list[dict]:
    out = []
    for raw in blob.splitlines():
        try:
            d = json.loads(raw)
        except ValueError:  # 截断的首尾行
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _claude_title(path: Path, size: int) -> str | None:
    def pick(blob: bytes) -> str | None:
        rows = _lines(b"\n".join(x for x in blob.splitlines() if b'-title"' in x))
        for kind, field in (("custom-title", "customTitle"), ("ai-title", "aiTitle")):
            own = [r[field] for r in rows if r.get("type") == kind and r.get(field)
                   and r.get("sessionId", path.stem) == path.stem]  # 分叉复制来的行是原对话的标题
            if own:
                return str(own[-1])
        return None
    with path.open("rb") as fh:
        fh.seek(max(0, size - TAIL))
        found = pick(fh.read())
        if found is None and size > TAIL:
            fh.seek(0)
            found = pick(fh.read(TAIL))
    return found


def _codex_titles(path: Path, _size: int) -> dict[str, str]:
    return {str(d["id"]): str(d["thread_name"]) for d in _lines(path.read_bytes())
            if d.get("id") and d.get("thread_name")}


def title(agent_session: str) -> str | None:
    """这个 agent 对话现在的标题；改名后下次读取就是新的。"""
    if not SAFE_ID.fullmatch(agent_session or ""):
        return None
    home = agent_home()
    try:
        path = _claude_file(home, agent_session)
        found = _cached(path, _claude_title) if path else None
        index = home / ".codex" / "session_index.jsonl"
        if not found and index.is_file():
            found = _cached(index, _codex_titles).get(agent_session)
    except OSError:
        return None
    return str(found).strip()[:TITLE_MAX] or None if found else None


def forked_from(agent_session: str, transcript: str | None = None) -> str | None:
    """这个对话是从哪个对话分叉出来的（原对话号）；不是分叉、或看不出来时为 None。"""
    if not SAFE_ID.fullmatch(agent_session or ""):
        return None
    parent = None
    try:
        path = Path(transcript) if transcript else _claude_file(agent_home(), agent_session, retry=True)
        if not path or not path.is_file():
            return None
        with path.open("rb") as fh:
            for line in fh:  # 自己的第一行之前，最近的那个别的号就是原对话（分叉的分叉也对）
                for m in SESSION_ID.finditer(line):
                    found = m.group(1).decode()
                    if found == agent_session:
                        return parent
                    parent = found
                    break
    except OSError:
        return None
    return parent
