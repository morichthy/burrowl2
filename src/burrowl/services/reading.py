"""阅读会话：一个 agent 任务会话对应一个会话号（设计稿 18，修订设计稿 13）。

人能看到 AI 这次用了 burrowl 的哪些东西、它当前的工作集（目的、目标、约束、决定、经验教训、认知），
以及 agent 自己用来管理上下文的文件；压缩或恢复之后，AI 用 `resume` 拿回工作集并核对。

不新增表（ARCHITECTURE 的"状态由谁负责"）：全部写成账本 `events` 里只追加的过程事件，读时折叠出当前状态。
- `reading.open / attach / resume / compact`：开会话、接回会话、上下文边界（压缩、恢复、MCP 重启）；
- `context.update`：工作集的改动（AI 写在自己会话下；人从工作台写时在 `input.session` 指明目标会话）；
- `context.files`：上下文文件清单的登记、撤销、确认（带指纹；handoff、plan、progress 三类带内容快照）；
- `context.check`：边界之后 AI 的核对（冲突进人的待处理队列）；`context.dismiss`：人忽略一条冲突；
  `context.seen`：AI 拉取了人改后的工作集；
- `reading.note`：设计稿 13 的旧笔记，读时并入（D-26）。
这些都是过程内容，不能作为依据（I11）。"读了什么"不另存，读时从读取记录、检索命中、本会话写的判断算出。
"""
import hashlib
import math
from datetime import UTC, datetime
from pathlib import Path

from ..core.actor import Actor
from ..core.errors import BurrowlError
from ..core.ids import new_id
from . import agent_sessions

EVENTS_WITH_ROW = ("SELECT e.*, v.rowid AS row_order FROM events e "
                   "JOIN event_versions v ON v.id = e.id AND v.version = e.version")
ORDERING = ("order", "last_read")  # 只用于判断先后，不给工作台
LIST_LIMIT = 30
MAX_ITEMS_PER_CALL = 30
ITEM_MAX = 300
DEFAULT_BUDGET = 2000
LIVE_SUFFIXES = (".md", ".markdown", ".txt", ".jsonl", ".json", ".yaml", ".yml", ".toml", ".log")
LIVE_MAX_BYTES = 512 * 1024
KINDS = {"goal": "G", "constraint": "C", "decision": "D", "lesson": "L", "finding": "F"}
KIND_ORDER = list(KINDS)
FILE_KINDS = ("rules", "memory", "plan", "progress", "handoff", "transcript", "other")
SNAPSHOT_KINDS = ("handoff", "plan", "progress")
REASONS = ("compact", "resume", "restart", "unknown")
WORKING_SET_RULE = "工作集与你的记忆或压缩摘要冲突时，以工作集为准；发现冲突用 context_check 报给人。"
PROCEDURE = [
    "1. 对照工作集与你当前的上下文：目的、目标、约束、决定、经验教训是否一致，有没有遗漏或冲突。",
    "2. 对照文件清单：有变化的文件按需重读；清单不完整就用 context_files 补登记，然后 confirm=true 确认。",
    "3. stale_reads 是边界前读过、之后没再读的原件段落：要用于动手、决策或写判断时先用 artifact_read 重读。",
    "4. 用 context_check 提交核对结果（没有冲突也提交）；工作集该改的用 context_update 改成当前最终状态。",
]
HINT_OPEN = ("这个会话还没有打开阅读会话：请调用 reading_open 写下目的并登记你的上下文文件"
             "（规则、记忆、计划、进度、交接、对话记录）；人在工作台的\"阅读会话\"里看。")


def _clip(text: object, limit: int) -> str:
    return str(text or "").strip()[:limit]


def estimate_tokens(text: str) -> int:
    """粗估 token：中日韩文字 1 字约 1 token，其余 4 个字符约 1 token。"""
    wide = sum(1 for ch in text if "⺀" <= ch <= "鿿" or "가" <= ch <= "힯" or "＀" <= ch <= "￯")
    return wide + math.ceil((len(text) - wide) / 4)


def _fingerprint(path: Path) -> dict:
    """文件指纹：存在时 sha256（≤ 512 KB 时）、大小、修改时间。"""
    try:
        stat = path.stat()
    except OSError:
        return {"exists": False}
    fp = {"exists": True, "size": stat.st_size,
          "mtime": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")}
    if path.is_file() and stat.st_size <= LIVE_MAX_BYTES:
        try:
            fp["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            pass
    return fp


def _same(a: dict | None, b: dict | None) -> bool:
    if not a or not b:
        return False
    if a.get("sha256") and b.get("sha256"):
        return a["sha256"] == b["sha256"]
    return (a.get("exists"), a.get("size"), a.get("mtime")) == (b.get("exists"), b.get("size"), b.get("mtime"))


class ReadingService:
    def __init__(self, ws):
        self.ws = ws

    # ---------- 会话号 ----------
    def _q(self, sql: str, params: tuple = ()) -> list[dict]:
        return self.ws.ledger.query(sql, params)

    def _attached_from(self, session_id: str) -> list[str]:
        """接到这个会话上的进程会话号（attach 之前它们下面可能有少量记录，读时并入）。"""
        rows = self._q("SELECT data FROM events WHERE session_id = ? AND op = 'reading.attach'", (session_id,))
        out = []
        for r in rows:
            src = ((r["data"] or {}).get("input") or {}).get("from")
            if src and src != session_id and not self._opened(src):
                out.append(src)
        return out

    def members(self, session_id: str) -> list[str]:
        return [session_id, *self._attached_from(session_id)]

    def _opened(self, session_id: str) -> bool:
        """是任务自己的阅读会话（打开过、接回过或写过旧笔记），不是只有零散记录的进程会话号：不能并进别的会话。"""
        return bool(self._q("SELECT 1 FROM events WHERE session_id = ? "
                            "AND op IN ('reading.open', 'reading.resume', 'reading.note') "
                            "LIMIT 1", (session_id,)))

    def resolve(self, session_id: str) -> str:
        """被 attach 并入别的会话的进程会话号 → 它所并入的会话。"""
        rows = self._q("SELECT session_id FROM events WHERE op = 'reading.attach' "
                       "AND json_extract(data, '$.input.from') = ? ORDER BY created_at DESC LIMIT 1", (session_id,))
        if rows and not self._opened(session_id):
            return rows[0]["session_id"]
        return session_id

    def _events(self, session_id: str) -> list[dict]:
        """一个会话的全部过程事件：本会话号与并入的进程会话号下的，加上人从工作台写给它的（input.session）。"""
        ids = self.members(session_id)
        marks = ",".join("?" * len(ids))
        rows = self._q(f"{EVENTS_WITH_ROW} WHERE e.session_id IN ({marks})", tuple(ids))
        rows += self._q(f"{EVENTS_WITH_ROW} WHERE e.op LIKE 'context.%' AND e.session_id NOT IN "
                        f"({marks}) AND json_extract(e.data, '$.input.session') = ?", (*ids, session_id))
        # 时间戳会相同（Windows 时钟约 15 毫秒一跳），seq 又只在一个会话号内可比，所以同一时刻按写入顺序排（D-33）
        rows.sort(key=lambda e: (e["created_at"], e["row_order"]))
        for n, e in enumerate(rows, 1):
            e["order"] = n
        return rows

    def _ai_actor_ids(self, session_id: str) -> set[str]:
        ids = {e["actor_id"] for e in self._events(session_id) if e["actor_kind"] == "ai"}
        ids |= {r["actor_id"] for r in self._q("SELECT actor_id FROM reads WHERE session_id = ?", (session_id,))}
        return ids

    def _as(self, actor: Actor, session_id: str) -> Actor:
        return Actor(actor.id, actor.kind, session_id)

    def _log(self, actor: Actor, op: str, data: dict, output: str | None = None) -> dict:
        return self.ws.capture.log(actor, op, input=data, output=output, source_class="inferred")

    def _require_ai(self, actor: Actor, what: str) -> None:
        if actor.kind != "ai":
            raise BurrowlError("FORBIDDEN", f"{what}由 AI 维护；人在工作台的会话页编辑工作集", {"actor": actor.id})

    def open(self, actor: Actor, *, purpose: str | None = None, agent: str | None = None,
             agent_session: str | None = None, forked_from: str | None = None, fixed: bool = False,
             process: str | None = None, agent_title: str | None = None) -> dict:
        """开一个阅读会话。会话号还只是 MCP 进程编号（process）、或已打开过时新开一个号，否则就用调用者的会话号。
        fixed：会话号由环境变量固定（burrowl 启动的 agent），这时只更新目的，不新开。"""
        self._require_ai(actor, "阅读会话")
        sid = actor.session_id
        if (sid == process or self._opened(sid)) and not fixed:
            sid = new_id("ses")
        target = self._as(actor, sid)
        data: dict = {"process_session": process or actor.session_id}
        if process:
            data["per_call"] = True  # 归属按每次调用决定（D-27）；没有这个标记的是旧版按进程归属的记录
        if purpose:
            data["purpose"] = _clip(purpose, 500)
        if agent:
            data["agent"] = _clip(agent, 80)
        if agent_session:
            data["agent_session"] = _clip(agent_session, 200)
        if agent_title:
            data["agent_title"] = _clip(agent_title, 200)
        existing = self.by_agent_session(data["agent_session"], actor.id) if agent_session else None
        if forked_from:
            parent = self.resolve(forked_from)
            if not self._events(parent):
                raise BurrowlError("NOT_FOUND", "没有这个阅读会话", {"forked_from": forked_from})
            data["forked_from"] = parent
        self._log(target, "reading.open", data)
        if forked_from:  # D-04：复制来源会话当时的工作集为第一版
            state = self.state(data["forked_from"])
            items = [{k: i[k] for k in ("key", "kind", "text", "refs", "said") if i.get(k)}
                     for i in state["items"].values()]
            if items or state["purpose"]:
                copy: dict = {"set": items, "fork": data["forked_from"]}
                if state["purpose"] and not purpose:
                    copy["purpose"], copy["title"] = state["purpose"], state["title"]
                self._log(target, "context.update", copy)
        out = self._loaded(target, sid, reason=None)
        if existing and existing != sid and not forked_from:
            out["existing_session"] = existing
            out["existing_note"] = (f"这个 agent 会话之前已打开过阅读会话 {existing}：如果还是同一个任务，"
                                    f"请改用 reading_resume(session_id=\"{existing}\") 接回；是新任务就继续用新的")
        elif agent_session and not forked_from:
            out.update(self._fork_note(data["agent_session"], sid))
        return out

    def _fork_note(self, agent_session: str, sid: str) -> dict:
        """这个对话其实是从用着某个阅读会话的对话分叉出来的：提示另开一个，不拦（D-34）。"""
        parent = agent_sessions.forked_from(agent_session)
        source = self.by_agent_session(parent) if parent else None
        if not source or self.state(sid)["forked_from"]:
            return {}
        return {"fork_note": f"这个对话是从另一个对话分叉出来的，{source} 是原对话的阅读会话：不要接着用它，请调用 "
                             f"reading_open(forked_from=\"{source}\", agent_session=\"{agent_session}\") 开自己的"}

    def bind(self, actor: Actor, session_id: str) -> str:
        """核对这个 AI 能不能用这个会话号（D-03、D-27）：会话要存在，且属于同一 AI 身份。返回并入后的会话号。"""
        self._require_ai(actor, "阅读会话")
        sid = self.resolve(session_id)
        if sid == actor.session_id:
            return sid
        for table, kind in (("events", " AND actor_kind = 'ai'"), ("reads", "")):  # 每次调用都要核对，先走快路
            if self._q(f"SELECT 1 FROM {table} WHERE session_id = ? AND actor_id = ?{kind} LIMIT 1", (sid, actor.id)):
                return sid
        if not self._events(sid):
            raise BurrowlError("NOT_FOUND", "当前数据目录里没有这个阅读会话（会话号写错，或默认数据目录被切换了，"
                               "可用 system_status 查看）", {"session_id": sid})
        owners = self._ai_actor_ids(sid)
        if owners and actor.id not in owners:
            raise BurrowlError("FORBIDDEN", "只能使用同一 AI 身份的阅读会话", {"session_id": sid, "actor": actor.id})
        return sid

    def resume(self, actor: Actor, session_id: str | None = None, *, reason: str = "unknown",
               fixed: bool = False, agent_session: str | None = None, process: str | None = None,
               agent_title: str | None = None) -> dict:
        """接回一个阅读会话（压缩、恢复、MCP 重启之后）：记一条上下文边界，
        返回工作集、文件清单、边界前读过的段落与规程。
        经 MCP（给了进程编号 process）时每次调用都有明确归属，没有零散记录可并；其他入口仍并入接回前的零散记录。"""
        self._require_ai(actor, "阅读会话")
        if reason not in REASONS:
            raise BurrowlError("INVALID_ARGUMENT", "reason 取 compact / resume / restart / unknown", {"reason": reason})
        sid = self.resolve(session_id or actor.session_id)
        if sid != actor.session_id:
            if fixed:
                raise BurrowlError("INVALID_ARGUMENT", "本进程的会话号由 BURROWL_SESSION 固定，不能接到别的会话",
                                   {"session_id": sid})
            self.bind(actor, sid)
            if process is None:
                self._log(self._as(actor, sid), "reading.attach", {"from": actor.session_id})
            elif not self._q("SELECT 1 FROM events WHERE session_id = ? AND op IN ('reading.open', 'reading.attach') "
                             "AND json_extract(data, '$.input.process_session') = ? LIMIT 1", (sid, process)):
                self._log(self._as(actor, sid), "reading.attach", {"process_session": process, "per_call": True})
        target = self._as(actor, sid)
        data = {"reason": reason, "version": self.state(sid)["version"], **self._last_read(sid)}
        if agent_session:
            data["agent_session"] = _clip(agent_session, 200)
        if agent_title:
            data["agent_title"] = _clip(agent_title, 200)
        self._log(target, "reading.resume", data)
        out = self._loaded(target, sid, reason=reason)
        return {**out, **self._fork_note(data["agent_session"], sid)} if agent_session else out

    def _loaded(self, actor: Actor, sid: str, *, reason: str | None) -> dict:
        state = self.state(sid)
        out = {"session_id": sid, "working_set": self._working_set(state), "files": self._files_view(state),
               "rule": WORKING_SET_RULE,
               "session_rule": f"之后每次调用 burrowl 都带 reading_session=\"{sid}\"；只用自己任务的会话号"}
        if reason is None:
            out["common_locations"] = agent_sessions.locations(state["agent"])
            out["next"] = ("登记本次实际在用的上下文文件（context_files，路径用绝对路径，确认后 confirm=true）；"
                           "把会话号记进你的任务列表或进度文件，压缩或恢复后用 reading_resume 接回。")
        else:
            out["stale_reads"] = self.stale_reads(sid, state)
            out["procedure"] = PROCEDURE
        if state["forked_from"]:
            out["forked_from"] = state["forked_from"]
        return out

    # ---------- 折叠状态 ----------
    def state(self, session_id: str) -> dict:
        st: dict = {"session_id": session_id, "purpose": None, "first_purpose": None, "renamed": None,
                    "items": {}, "version": 0, "history": [],
                    "counters": {}, "files": {}, "files_confirmed_at": None, "boundaries": [], "checks": [],
                    "dismissed": set(), "human_version": 0, "ai_version": 0, "opened": None, "forked_from": None,
                    "human_order": 0, "files_confirmed_order": 0, "opened_order": 0, "seen_by": {},
                    "agent": None, "agent_session": None, "agent_sessions": [],
                    "agent_titles": {}, "legacy_handoff": None, "attaches": []}
        for e in self._events(session_id):
            op, d = e["op"], ((e["data"] or {}).get("input") or {})
            if op in ("reading.open", "reading.resume") and (agent_sid := d.get("agent_session")):
                st["agent_session"] = agent_sid
                if agent_sid not in st["agent_sessions"]:
                    st["agent_sessions"].append(agent_sid)
                st["seen_by"][agent_sid] = st["version"]
            if op in ("reading.open", "reading.resume") and d.get("agent_title"):
                st["agent_titles"][d.get("agent_session") or ""] = d["agent_title"]
            if op == "reading.open":
                st["opened"] = st["opened"] or e["created_at"]
                st["opened_order"] = st["opened_order"] or e["order"]
                st["forked_from"] = d.get("forked_from") or st["forked_from"]
                st["agent"] = d.get("agent") or st["agent"]
                if d.get("purpose"):
                    self._set_purpose(st, d["purpose"])
                st["ai_version"] = st["version"]
            elif op == "reading.attach":
                st["attaches"].append({"at": e["created_at"], "from": d.get("from")})
            elif op in ("reading.resume", "reading.compact"):
                st["boundaries"].append({"id": e["id"], "at": e["created_at"], "order": e["order"],
                                         "last_read": d.get("last_read"), "kind": op.split(".")[1],
                                         "reason": d.get("reason") or d.get("trigger") or "compact",
                                         "version": d.get("version", st["version"]), "by": e["actor_id"]})
                if op == "reading.resume":
                    st["ai_version"] = st["version"]
            elif op == "context.update":
                self._apply_update(st, e, d)
            elif op == "context.seen":
                st["ai_version"] = max(st["ai_version"], int(d.get("version") or 0))
                if d.get("agent_session"):
                    st["seen_by"][d["agent_session"]] = int(d.get("version") or 0)
            elif op == "context.files":
                self._apply_files(st, e, d)
            elif op == "context.check":
                st["checks"].append({"id": e["id"], "at": e["created_at"], "order": e["order"],
                                     "conflicts": d.get("conflicts") or [],
                                     "files_confirmed": bool(d.get("files_confirmed")), "note": d.get("note")})
                if d.get("files_confirmed"):
                    st["files_confirmed_at"], st["files_confirmed_order"] = e["created_at"], e["order"]
            elif op == "context.rename":
                st["renamed"] = d.get("title") or None
            elif op == "context.dismiss":
                st["dismissed"].add((d.get("check"), int(d.get("index", -1))))
            elif op == "reading.note":  # 设计稿 13 的旧笔记（D-26）
                self._apply_note(st, e, d)
        st["title"] = st["renamed"] or st["first_purpose"]
        return st

    @staticmethod
    def _set_purpose(st: dict, purpose: str | None) -> None:
        """目的总取最新一次；第一次写的留作会话标题，AI 之后改目的不影响它（D-37）。"""
        st["purpose"] = purpose or None
        st["first_purpose"] = st["first_purpose"] or st["purpose"]

    def _bump(self, st: dict, e: dict, changed: list[str], removed: list[str], source: str) -> None:
        st["version"] += 1
        st["history"].append({"version": st["version"], "at": e["created_at"], "by": e["actor_id"],
                              "source": source, "changed": changed, "removed": removed, "event": e["id"]})
        if e["actor_kind"] == "human":
            st["human_version"], st["human_order"] = st["version"], e["order"]
        elif e["actor_kind"] == "ai" and st["ai_version"] == st["version"] - 1:
            st["ai_version"] = st["version"]  # 还有没拉取的人的改动时不前移，否则提示会消失（D-30）

    def _apply_update(self, st: dict, e: dict, d: dict) -> None:
        changed, removed = [], []
        if "purpose" in d:
            if d.get("fork") and d.get("title"):  # 没写自己的目的的分叉沿用来源会话的标题
                st["first_purpose"] = st["first_purpose"] or d["title"]
            self._set_purpose(st, d["purpose"])
            changed.append("purpose")
        for key in d.get("remove") or []:
            if st["items"].pop(key, None) is not None:
                removed.append(key)
        for item in d.get("set") or []:
            key = item["key"]
            prefix, _, num = key.partition("-")
            if num.isdigit():
                st["counters"][prefix] = max(st["counters"].get(prefix, 0), int(num))
            st["items"][key] = {**item, "at": e["created_at"], "by": e["actor_kind"]}
            changed.append(key)
        self._bump(st, e, changed, removed, "fork" if d.get("fork") else e["actor_kind"])

    def _apply_note(self, st: dict, e: dict, d: dict) -> None:
        if "purpose" in d:
            self._set_purpose(st, d["purpose"])
        if "findings" in d:
            removed = [k for k, i in st["items"].items() if i["kind"] == "finding"]
            for k in removed:
                st["items"].pop(k)
            changed = []
            for f in d["findings"] or []:
                n = st["counters"].get("F", 0) + 1
                st["counters"]["F"] = n
                st["items"][f"F-{n}"] = {"key": f"F-{n}", "kind": "finding", "text": f.get("text", ""),
                                         "refs": f.get("refs") or [], "at": e["created_at"], "by": "ai"}
                changed.append(f"F-{n}")
            self._bump(st, e, changed, removed, "note")
        if d.get("handoff_source"):
            path = d["handoff_source"]
            st["files"].setdefault(path, {"path": path, "kind": "handoff", "note": "旧版 handoff_source",
                                          "registered_at": e["created_at"], "active": True, "fp": None,
                                          "snapshots": [], "confirmed_fp": None})
        handoff = self.ws.capture.output_of(e)
        if handoff:
            st["legacy_handoff"] = {"text": handoff, "at": e["created_at"]}

    def _apply_files(self, st: dict, e: dict, d: dict) -> None:
        for f in d.get("register") or []:
            slot = st["files"].get(f["path"]) or {"path": f["path"], "registered_at": e["created_at"],
                                                  "snapshots": [], "confirmed_fp": None}
            slot.update(kind=f.get("kind", "other"), note=f.get("note"), active=True, fp=f.get("fp"),
                        updated_at=e["created_at"])
            if f.get("snapshot"):
                if not slot["snapshots"] or slot["snapshots"][-1]["sha256"] != f["snapshot"]:
                    slot["snapshots"].append({"sha256": f["snapshot"], "at": e["created_at"]})
            st["files"][f["path"]] = slot
        for path in d.get("unregister") or []:
            if path in st["files"]:
                st["files"][path]["active"] = False
                st["files"][path]["unregistered_at"] = e["created_at"]
        if d.get("confirm"):
            st["files_confirmed_at"], st["files_confirmed_order"] = e["created_at"], e["order"]
            for f in d.get("confirmed") or []:
                if f["path"] in st["files"]:
                    st["files"][f["path"]]["confirmed_fp"] = f.get("fp")
                    if f.get("snapshot"):
                        snaps = st["files"][f["path"]]["snapshots"]
                        if not snaps or snaps[-1]["sha256"] != f["snapshot"]:
                            snaps.append({"sha256": f["snapshot"], "at": e["created_at"]})

    # ---------- 工作集 ----------
    def budget(self) -> int:
        try:
            return int((self.ws.config.get("reading") or {}).get("working_set_budget") or DEFAULT_BUDGET)
        except (TypeError, ValueError):
            return DEFAULT_BUDGET

    def _sorted_items(self, state: dict) -> list[dict]:
        def order(i: dict) -> tuple:
            prefix, _, num = i["key"].partition("-")
            return (KIND_ORDER.index(i["kind"]) if i["kind"] in KIND_ORDER else 99, int(num) if num.isdigit() else 0)
        return sorted(state["items"].values(), key=order)

    def _tokens(self, state: dict) -> int:
        return estimate_tokens((state["purpose"] or "") + "".join(i["text"] for i in state["items"].values()))

    def _working_set(self, state: dict) -> dict:
        items = [{k: i[k] for k in ("key", "kind", "text", "refs", "said") if i.get(k)}
                 for i in self._sorted_items(state)]
        return {"version": state["version"], "purpose": state["purpose"], "items": items,
                "tokens": self._tokens(state), "budget": self.budget()}

    def update(self, actor: Actor, *, set: list[dict] | None = None, remove: list[str] | None = None,  # noqa: A002
               purpose: str | None = None, session_id: str | None = None, base_version: int | None = None) -> dict:
        """改工作集（D-06 至 D-09）：set 里带 key 的改写那一项，不带的新增；remove 删除；只写当前最终状态。
        base_version：调用者手上的版本（D-32），之后别人改过同一项就拒绝；改过别的项就在结果的 missed 里带上。
        AI 改自己会话的；人从工作台改时给 session_id。"""
        if actor.kind == "human":
            if not session_id:
                raise BurrowlError("INVALID_ARGUMENT", "人编辑工作集要指明会话")
            sid = self.resolve(session_id)
            if not self._events(sid):
                raise BurrowlError("NOT_FOUND", "没有这个阅读会话", {"session_id": session_id})
        elif actor.kind == "ai":
            sid = self.resolve(actor.session_id)
        else:
            raise BurrowlError("FORBIDDEN", "工作集由 AI 或人维护", {"actor": actor.id})
        if not set and not remove and purpose is None:
            raise BurrowlError("INVALID_ARGUMENT", "set、remove、purpose 至少给一个")
        if len(set or []) > MAX_ITEMS_PER_CALL:
            raise BurrowlError("INVALID_ARGUMENT", f"一次最多改 {MAX_ITEMS_PER_CALL} 项")
        state = self.state(sid)
        if base_version is not None and not 0 <= base_version <= state["version"]:
            raise BurrowlError("INVALID_ARGUMENT", f"base_version 不对：当前版本是 v{state['version']}",
                               {"base_version": base_version, "version": state["version"]})
        if actor.kind == "ai":
            touched = [i.get("key") for i in set or [] if isinstance(i, dict)] + list(remove or [])
            self._guard_unseen(state, sid, [*touched, *(["purpose"] if purpose is not None else [])],
                               base_version)
        counters = dict(state["counters"])
        clean, missing = [], []
        for raw in set or []:
            if not isinstance(raw, dict):
                raise BurrowlError("INVALID_ARGUMENT", "set 的每项是 {key?, kind, text, refs?, said?}")
            key = _clip(raw.get("key"), 20) or None
            old = state["items"].get(key) if key else None
            if key and old is None:
                missing.append(key)
                continue
            kind = raw.get("kind") or (old or {}).get("kind")
            if kind not in KINDS:
                raise BurrowlError("INVALID_ARGUMENT", "kind 取 goal / constraint / decision / lesson / finding",
                                   {"kind": kind})
            text = _clip(raw.get("text") if raw.get("text") is not None else (old or {}).get("text"), ITEM_MAX)
            if not text:
                raise BurrowlError("INVALID_ARGUMENT", "工作集的每项要有 text", {"key": key})
            refs = raw.get("refs") if raw.get("refs") is not None else (old or {}).get("refs") or []
            refs = [str(r) for r in refs][:10]
            bad = [r for r in refs if not self.ws.get(r)]
            if bad:
                raise BurrowlError("NOT_FOUND", "refs 里有不存在的条目", {"refs": bad})
            if not key:
                prefix = KINDS[kind]
                counters[prefix] = counters.get(prefix, 0) + 1
                key = f"{prefix}-{counters[prefix]}"
            item = {"key": key, "kind": kind, "text": text, "refs": refs}
            said = raw.get("said") if "said" in raw else (old or {}).get("said")
            if said:
                item["said"] = _clip(said, ITEM_MAX)
            clean.append(item)
        if missing:
            raise BurrowlError("NOT_FOUND", "工作集里没有这些编号；新增的项不要带 key", {"keys": missing})
        gone = [k for k in (remove or []) if k not in state["items"]]
        if gone:
            raise BurrowlError("NOT_FOUND", "工作集里没有这些编号", {"keys": gone})
        data: dict = {"set": clean, "remove": list(remove or [])}
        if purpose is not None:
            data["purpose"] = _clip(purpose, 500)
        if actor.kind == "human":
            data["session"] = sid
            self._log(actor, "context.update", data)
        else:
            self._log(self._as(actor, sid), "context.update", data)
        after = self.state(sid)
        out = {"session_id": sid, "version": after["version"], "keys": [i["key"] for i in clean],
               "tokens": self._tokens(after), "budget": self.budget(),
               "purpose": after["purpose"]}  # 带上目的：填错成别的任务的会话号时 AI 能看出来
        if base_version is not None and base_version < state["version"]:
            out["missed"] = self._diff(state, base_version)  # 他手上版本之后别人的改动：不带上就会以为自己是最新的
        if out["tokens"] > out["budget"]:
            out["warnings"] = [f"OVER_BUDGET：工作集约 {out['tokens']} token，超过预算 {out['budget']}；"
                               "请合并或删除不再需要的项（已完成的目标、被吸收进教训的细节）。已进入人的待处理队列"]
        return out

    def _guard_unseen(self, state: dict, sid: str, keys: list, base_version: int | None = None) -> None:
        """AI 不能盖掉自己还没看到的改动：人的（D-30），以及给了 base_version 时同一会话里另一个对话的（D-32）。"""
        since = state["ai_version"] if base_version is None else min(base_version, state["ai_version"])
        unseen = {k for h in state["history"] for k in (*h["changed"], *h["removed"])
                  if (h["source"] == "human" and h["version"] > state["ai_version"])
                  or (base_version is not None and h["version"] > base_version)}
        if hit := sorted(unseen.intersection(str(k) for k in keys if k)):
            raise BurrowlError("WORKING_SET_CHANGED", f"{'、'.join(hit)} 在你看到的版本之后被改过"
                               "（人，或用同一个阅读会话的另一个对话），"
                               f"这次没有写入：先调用 context_get(since_version={since}, "
                               f"reading_session=\"{sid}\") 拉取改动，以拉到的为准，再决定要不要改",
                               {"keys": hit, "since_version": since})

    def _diff(self, state: dict, since_version: int) -> dict:
        """since_version 之后的改动：改过的项（当前状态）、删除的编号、改过的目的。"""
        changed: dict[str, None] = {}
        removed: dict[str, None] = {}
        for h in state["history"]:
            if h["version"] > since_version:
                for k in h["changed"]:
                    changed[k] = None
                    removed.pop(k, None)
                for k in h["removed"]:
                    removed[k] = None
                    changed.pop(k, None)
        items = [{k: v for k, v in state["items"][key].items() if k in ("key", "kind", "text", "refs", "said")}
                 for key in changed if key in state["items"]]
        out = {"changed": items, "removed": [k for k in removed if k not in state["items"]]}
        if "purpose" in changed:
            out["purpose"] = state["purpose"]
        return out

    def seen_by(self, state: dict, agent_session: str | None) -> int:
        """这个 agent 对话看到的工作集版本（D-32）。会话只对应过一个对话时，不带对话号的拉取也算它的。"""
        if len(state["agent_sessions"]) <= 1:
            return state["ai_version"]
        return state["seen_by"].get(agent_session, state["ai_version"])

    def get_working_set(self, actor: Actor, since_version: int | None = None,
                        agent_session: str | None = None) -> dict:
        """AI 拉取工作集；since_version 给了只返回之后的改动。拉到人改过的版本时记一条 context.seen。"""
        self._require_ai(actor, "工作集")
        sid = self.resolve(actor.session_id)
        state = self.state(sid)
        agent_session = _clip(agent_session, 200) or None
        seen = min(state["ai_version"], self.seen_by(state, agent_session) if agent_session else state["ai_version"])
        if state["human_version"] > seen:
            data = {"version": state["version"], **({"agent_session": agent_session} if agent_session else {})}
            self._log(self._as(actor, sid), "context.seen", data)
        if since_version is None:
            return {"session_id": sid, "working_set": self._working_set(state), "rule": WORKING_SET_RULE}
        return {"session_id": sid, "version": state["version"], "since_version": since_version,
                **self._diff(state, since_version), "rule": WORKING_SET_RULE}

    def notice(self, actor: Actor) -> str | None:
        """人在工作台改了工作集、AI 还没拉取时，给 AI 的一行提示（D-21，事件触发，不是每次都带）。"""
        if actor.kind != "ai":
            return None
        sid = self.resolve(actor.session_id)
        if not self._q("SELECT 1 FROM events WHERE op = 'context.update' AND actor_kind = 'human' "
                       "AND json_extract(data, '$.input.session') = ? LIMIT 1", (sid,)):
            return None
        state = self.state(sid)
        if state["human_version"] > state["ai_version"]:
            return (f"工作集已被人修改到 v{state['version']}（你拿到的是 v{state['ai_version']}）："
                    f"请调用 context_get(since_version={state['ai_version']}, reading_session=\"{sid}\") "
                    "拉取改动，以工作集为准。")
        return None

    def hint(self, actor: Actor) -> str | None:
        """还没打开阅读会话的 AI 第一次检索时提醒一次（D-22）。"""
        if actor.kind != "ai":
            return None
        sid = self.resolve(actor.session_id)
        if any(self._opened(s) for s in self.members(sid)):
            return None
        n = self._q("SELECT COUNT(*) AS n FROM events WHERE session_id = ? AND op = 'search'", (sid,))[0]["n"]
        return HINT_OPEN if n == 1 else None

    # ---------- 文件清单 ----------
    def files(self, actor: Actor, *, register: list[dict] | None = None, unregister: list[str] | None = None,
              confirm: bool = False) -> dict:
        """登记、撤销、确认上下文文件（D-11 至 D-13）。"""
        self._require_ai(actor, "上下文文件清单")
        if not register and not unregister and not confirm:
            raise BurrowlError("INVALID_ARGUMENT", "register、unregister、confirm 至少给一个")
        sid = self.resolve(actor.session_id)
        state = self.state(sid)
        clean = []
        for raw in register or []:
            if not isinstance(raw, dict) or not raw.get("path"):
                raise BurrowlError("INVALID_ARGUMENT", "register 的每项是 {path, kind, note?}")
            path = Path(str(raw["path"])).expanduser()
            if not path.is_absolute():
                raise BurrowlError("INVALID_ARGUMENT", "上下文文件要用绝对路径", {"path": raw["path"]})
            kind = raw.get("kind") or "other"
            if kind not in FILE_KINDS:
                raise BurrowlError("INVALID_ARGUMENT", "kind 取 " + " / ".join(FILE_KINDS), {"kind": kind})
            entry = {"path": str(path), "kind": kind, "fp": _fingerprint(path)}
            if raw.get("note"):
                entry["note"] = _clip(raw["note"], 200)
            if kind in SNAPSHOT_KINDS and (snap := self._snapshot(path)):
                entry["snapshot"] = snap
            clean.append(entry)
        known = {**state["files"], **{f["path"]: f for f in clean}}
        drop = []
        for p in unregister or []:
            key = str(Path(str(p)).expanduser())
            if key not in known:
                raise BurrowlError("NOT_FOUND", "清单里没有这个文件", {"path": p})
            drop.append(key)
        data: dict = {"register": clean, "unregister": drop}
        if confirm:
            data["confirm"] = True
            confirmed = []
            for path, f in known.items():
                if path in drop or not (f.get("active", True)):
                    continue
                c = {"path": path, "fp": _fingerprint(Path(path))}
                if f.get("kind") in SNAPSHOT_KINDS and (snap := self._snapshot(Path(path))):
                    c["snapshot"] = snap
                confirmed.append(c)
            data["confirmed"] = confirmed
        self._log(self._as(actor, sid), "context.files", data)
        return {"session_id": sid, "files": self._files_view(self.state(sid))}

    def _snapshot(self, path: Path) -> str | None:
        try:
            if path.is_file() and path.stat().st_size <= LIVE_MAX_BYTES:
                return self.ws.blobs.put(path.read_bytes())
        except OSError:
            return None
        return None

    def _files_view(self, state: dict) -> list[dict]:
        out = []
        for f in state["files"].values():
            mapped = self.ws.map_path(f["path"])  # 设计稿 20 D-14：换机器后按路径映射找文件
            current = _fingerprint(mapped)
            base = f.get("confirmed_fp") or f.get("fp")
            if not current.get("exists"):
                drift = "missing"
            elif base and not _same(base, current):
                drift = "changed"
            else:
                drift = None
            out.append({"path": f["path"], "kind": f.get("kind"), "note": f.get("note"),
                        "active": f.get("active", True), "registered_at": f.get("registered_at"),
                        "snapshots": f.get("snapshots", []), "drift": drift if f.get("active", True) else None,
                        "size": current.get("size"), "modified_at": current.get("mtime"),
                        **({"mapped_path": str(mapped)} if str(mapped) != str(Path(f["path"])) else {})})
        return sorted(out, key=lambda f: (not f["active"], FILE_KINDS.index(f["kind"])
                                          if f["kind"] in FILE_KINDS else 99, f["path"]))

    def read_file(self, session_id: str, path: str, snapshot: str | None = None) -> dict:
        """工作台查看一个登记过的上下文文件（D-14）：只读这个会话登记过的路径；snapshot 给了读当时的快照。"""
        sid = self.resolve(session_id)
        state = self.state(sid)
        f = state["files"].get(path)
        if f is None:
            return {"available": False, "path": path, "reason": "这个会话没有登记这个文件"}
        if snapshot:
            if snapshot not in {s["sha256"] for s in f.get("snapshots", [])}:
                return {"available": False, "path": path, "reason": "没有这份快照"}
            text = self.ws.blobs.get(snapshot).decode("utf-8", errors="replace")
            at = next(s["at"] for s in f["snapshots"] if s["sha256"] == snapshot)
            return {"available": True, "path": path, "text": text, "snapshot": snapshot, "snapshot_at": at}
        p = self.ws.map_path(path)
        if p.suffix.lower() not in LIVE_SUFFIXES:
            return {"available": False, "path": path, "reason": "只读文本类文件（" + " ".join(LIVE_SUFFIXES) + "）"}
        try:
            p = p.resolve(strict=True)
            if not p.is_file():
                return {"available": False, "path": path, "reason": "不是文件"}
            stat = p.stat()
            tail = stat.st_size > LIVE_MAX_BYTES
            with p.open("rb") as fh:
                if tail:
                    fh.seek(stat.st_size - LIVE_MAX_BYTES)
                text = fh.read(LIVE_MAX_BYTES).decode("utf-8", errors="replace")
        except OSError as exc:
            return {"available": False, "path": path, "reason": f"读取失败：{exc.strerror or exc}"}
        modified = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        out = {"available": True, "path": str(p), "text": text, "modified_at": modified, "size": stat.st_size}
        if tail:
            out["truncated"] = "文件超过 512 KB，只显示末尾 512 KB"
        return out

    # ---------- 边界与核对 ----------
    def _reads(self, session_id: str, state: dict | None = None) -> list[dict]:
        """读取记录，按写入顺序；给了 state 时标出 before：最近一次边界之前读的。
        读取和边界在两张表里，时间戳又可能相同，所以边界记下当时最后一条读取（last_read，D-33）；旧边界没有，只比时间。"""
        ids = self.members(session_id)
        marks = ",".join("?" * len(ids))
        rows = self._q("SELECT r.* FROM reads r JOIN read_versions v ON v.id = r.id AND v.version = r.version "
                       f"WHERE r.session_id IN ({marks}) ORDER BY r.created_at, v.rowid", tuple(ids))
        boundary = state["boundaries"][-1] if state and state["boundaries"] else None
        last = next((n for n, r in enumerate(rows) if boundary and r["id"] == boundary["last_read"]), -1)
        for n, r in enumerate(rows):
            r["before"] = bool(boundary) and (r["created_at"] < boundary["at"]
                                              or (r["created_at"] == boundary["at"] and n <= last))
        return rows

    def _last_read(self, session_id: str) -> dict:
        rows = self._reads(session_id)
        return {"last_read": rows[-1]["id"]} if rows else {}

    def stale_reads(self, session_id: str, state: dict | None = None) -> list[dict]:
        """最近一次边界之前读过、之后没再读的原件段落（D-16）。"""
        state = state or self.state(session_id)
        if not state["boundaries"]:
            return []
        before: dict[str, dict] = {}
        after: dict[str, set] = {}
        for r in self._reads(session_id, state):
            d = r["data"] or {}
            anchors = d.get("anchors") or [f"seg-{n}" for n in d.get("segments", [])]
            if r["before"]:
                slot = before.setdefault(r["artifact_id"], {"artifact_id": r["artifact_id"], "anchors": [],
                                                            "last_at": r["created_at"]})
                slot["anchors"] = list(dict.fromkeys([*slot["anchors"], *anchors]))
                slot["last_at"] = r["created_at"]
            else:
                after.setdefault(r["artifact_id"], set()).update(anchors or ["*"])
        out = []
        for art, slot in before.items():
            seen = after.get(art, set())
            if "*" in seen:
                continue
            left = [a for a in slot["anchors"] if a not in seen]
            if left or not slot["anchors"]:
                art_row = self.ws.ledger.get(art) or {}
                out.append({**slot, "anchors": left, "title": (art_row.get("data") or {}).get("title")})
        return out

    def stale_citations(self, actor: Actor, cites: list) -> list[str]:
        """判断引用了边界前读过、边界后没重读的段落（D-18 的 STALE_READ_CITATION，只提示）。"""
        if actor.kind != "ai" or not cites:
            return []
        sid = self.resolve(actor.session_id)
        state = self.state(sid)
        if not state["boundaries"]:
            return []
        reads = self._reads(sid, state)
        out = []
        for c in cites:
            ref = c.get("ref") if isinstance(c, dict) else c
            if not isinstance(ref, str) or not ref.startswith("art_"):
                continue
            base = ref.split("#", 1)[0].split("@", 1)[0]
            anchor = ref.split("#", 1)[1] if "#" in ref else None
            mine = [r for r in reads if r["artifact_id"] == base
                    and (anchor is None or anchor in ((r["data"] or {}).get("anchors") or []))]
            if mine and all(r["before"] for r in mine):
                out.append(ref)
        return out

    def check(self, actor: Actor, *, conflicts: list[dict] | None = None, files_confirmed: bool = False,
              note: str | None = None) -> dict:
        """边界之后的核对（D-17）：冲突进人的待处理队列；没有冲突也提交。"""
        self._require_ai(actor, "上下文核对")
        sid = self.resolve(actor.session_id)
        clean = []
        for c in conflicts or []:
            text = _clip(c.get("text") if isinstance(c, dict) else c, ITEM_MAX)
            if text:
                clean.append({"text": text, **({"key": _clip(c.get("key"), 20)} if isinstance(c, dict)
                                                and c.get("key") else {})})
        data: dict = {"conflicts": clean[:20], "files_confirmed": bool(files_confirmed)}
        if note:
            data["note"] = _clip(note, 500)
        event = self._log(self._as(actor, sid), "context.check", data)
        return {"session_id": sid, "id": event["id"], "conflicts": len(data["conflicts"]),
                "pending_for_human": len(data["conflicts"])}

    def dismiss(self, actor: Actor, session_id: str, check_id: str, index: int) -> dict:
        actor.require_human("忽略工作集冲突")
        sid = self.resolve(session_id)
        if not any(c["id"] == check_id for c in self.state(sid)["checks"]):
            raise BurrowlError("NOT_FOUND", "没有这次核对", {"check": check_id})
        self._log(actor, "context.dismiss", {"session": sid, "check": check_id, "index": int(index)})
        return {"session_id": sid, "dismissed": [check_id, index]}

    def rename(self, actor: Actor, session_id: str, title: str) -> dict:
        """人给会话改标题（D-37）；清空就恢复成第一次写的目的。不是工作集的内容，不动版本号，也不提示 AI。"""
        actor.require_human("修改阅读会话的标题")
        sid = self.resolve(session_id)
        if not self._events(sid):
            raise BurrowlError("NOT_FOUND", "没有这个阅读会话", {"session_id": session_id})
        self._log(actor, "context.rename", {"session": sid, "title": _clip(title, 200)})
        return {"session_id": sid, "title": self.state(sid)["title"]}

    def compact(self, actor: Actor, session_id: str, trigger: str | None = None) -> dict:
        """钩子记下的压缩边界（执行者 system:hook）。"""
        sid = self.resolve(session_id)
        event = self._log(Actor(actor.id, "system", sid), "reading.compact",
                          {"trigger": trigger or "auto", **self._last_read(sid)})
        return {"session_id": sid, "id": event["id"]}

    def by_agent_session(self, agent_session: str, actor_id: str | None = None) -> str | None:
        """这个 agent 会话最近打开或接回的阅读会话；给了 actor_id 时只看同一 AI 身份的。"""
        rows = self._q(f"{EVENTS_WITH_ROW} WHERE e.op IN ('reading.open', 'reading.resume') "
                       "AND json_extract(e.data, '$.input.agent_session') = ? AND (? IS NULL OR e.actor_id = ?) "
                       "ORDER BY e.created_at DESC, v.rowid DESC LIMIT 1",  # seq 跨会话不可比（D-33）
                       (agent_session, actor_id, actor_id))
        return rows[0]["session_id"] if rows else None

    def fork_hinted(self, actor: Actor, agent_session: str, *, mark: bool = False) -> bool:
        """这个分叉出的对话是否已由钩子提醒过开新会话（D-34）：只提醒一次。mark 记下已提醒。"""
        if self._q("SELECT 1 FROM events WHERE op = 'reading.fork_hint' "
                   "AND json_extract(data, '$.input.agent_session') = ? LIMIT 1", (agent_session,)):
            return True
        if mark:
            self._log(actor, "reading.fork_hint", {"agent_session": agent_session})
        return False

    def forks(self, session_id: str) -> list[dict]:
        """从这个会话分叉出去的阅读会话。"""
        rows = self._q("SELECT session_id, data FROM events WHERE op = 'reading.open' "
                       "AND json_extract(data, '$.input.forked_from') = ? ORDER BY created_at", (session_id,))
        return [{"session_id": sid, "title": self.state(sid)["title"]}
                for sid in dict.fromkeys(r["session_id"] for r in rows)]

    @staticmethod
    def with_titles(view: dict) -> dict:
        """给会话补上 agent 对话的标题（D-35）：agent 本机文件里的现名优先，其次是 AI 报的。只给工作台。"""
        told = view.pop("told_titles", {})
        view["agent_chats"] = [{"id": a, "title": agent_sessions.title(a) or told.get(a)}
                               for a in view.get("agent_sessions") or []]
        if told.get(""):  # 只报了标题、没有对话号
            view["agent_chats"].append({"id": None, "title": told[""]})
        return view

    def shared_process(self, session_id: str) -> list[dict]:
        """和这个会话用过同一个 MCP 进程的其他阅读会话（D-28）。may_mix：有一方是旧版按进程归属的记录，可能互相混入。"""
        info: dict[str, dict] = {}
        for r in self._q("SELECT session_id, data FROM events WHERE op IN ('reading.open', 'reading.attach') "
                         "ORDER BY created_at, seq"):
            d = (r["data"] or {}).get("input") or {}
            slot = info.setdefault(r["session_id"], {"process": set(), "old": False})
            slot["process"] |= {p for p in (d.get("process_session"), d.get("from")) if p}
            slot["old"] |= not d.get("per_call")
        me = info.get(session_id)
        if not me:
            return []
        mine = me["process"] | {session_id}
        return [{"session_id": sid, "title": self.state(sid)["title"], "may_mix": me["old"] or s["old"]}
                for sid, s in info.items() if sid != session_id and (s["process"] | {sid}) & mine]

    def pending(self, state: dict) -> list[dict]:
        """人的待处理队列（D-20）：核对报出的冲突（之后人改过工作集或忽略了的不算）、工作集超出预算。"""
        out = []
        for c in state["checks"]:
            if state["human_order"] > c["order"]:
                continue
            for i, conflict in enumerate(c["conflicts"]):
                if (c["id"], i) not in state["dismissed"]:
                    out.append({"type": "conflict", "check": c["id"], "index": i, "at": c["at"], **conflict})
        tokens, budget = self._tokens(state), self.budget()
        if tokens > budget:
            out.append({"type": "over_budget", "tokens": tokens, "budget": budget,
                        "text": f"工作集约 {tokens} token，超过预算 {budget}：请删除或合并几项"})
        return out

    def _status(self, state: dict) -> dict:
        boundary = state["boundaries"][-1] if state["boundaries"] else None
        start = boundary["order"] if boundary else state["opened_order"]
        confirmed = state["files_confirmed_at"]
        files = self._files_view(state)
        drift = [f for f in files if f["active"] and f["drift"]]
        return {"files_confirmed": bool(confirmed and state["files_confirmed_order"] >= start) and not any(
                    f["drift"] == "missing" for f in drift),
                "files_confirmed_at": confirmed, "drift": len(drift),
                "checked": None if not boundary else any(c["order"] > boundary["order"] for c in state["checks"]),
                "last_boundary": boundary and {k: v for k, v in boundary.items() if k not in ORDERING},
                "pending": len(self.pending(state))}

    # ---------- 工作台读 ----------
    def sessions(self, limit: int = LIST_LIMIT) -> list[dict]:
        """最近的 AI 会话（打开过阅读会话、用过检索、读过原件的）：目的、状态灯、用了多少、最后活跃时间。"""
        q = self._q
        seen: dict[str, dict] = {}

        def merge(rows: list[dict], field: str | None) -> None:
            for r in rows:
                sid = self.resolve(r["session_id"])
                s = seen.setdefault(sid, {"session_id": sid, "actor": r["actor_id"], "first_at": r["first"],
                                          "last_at": r["last"], "searches": 0, "artifacts_read": 0})
                s["first_at"], s["last_at"] = min(s["first_at"], r["first"]), max(s["last_at"], r["last"])
                if field:
                    s[field] += r["n"]

        merge(q("SELECT session_id, actor_id, MIN(created_at) AS first, MAX(created_at) AS last, COUNT(*) AS n "
                "FROM events WHERE actor_kind = 'ai' AND op = 'search' GROUP BY session_id "
                "ORDER BY last DESC LIMIT ?", (limit * 2,)), "searches")
        merge(q("SELECT session_id, actor_id, MIN(created_at) AS first, MAX(created_at) AS last, COUNT(*) AS n "
                "FROM events WHERE actor_kind = 'ai' AND (op LIKE 'reading.%' OR op LIKE 'context.%') "
                "GROUP BY session_id ORDER BY last DESC LIMIT ?", (limit * 2,)), None)
        merge(q("SELECT session_id, actor_id, MIN(created_at) AS first, MAX(created_at) AS last, "
                "COUNT(DISTINCT artifact_id) AS n FROM reads WHERE actor_id LIKE 'ai:%' AND session_id IS NOT NULL "
                "GROUP BY session_id ORDER BY last DESC LIMIT ?", (limit * 2,)), "artifacts_read")
        out = sorted(seen.values(), key=lambda s: s["last_at"], reverse=True)[:limit]
        for s in out:
            state = self.state(s["session_id"])
            s.update(title=state["title"], purpose=state["purpose"],
                     items=len(state["items"]), version=state["version"],
                     findings=sum(1 for i in state["items"].values() if i["kind"] == "finding"),
                     files=sum(1 for f in state["files"].values() if f.get("active", True)),
                     has_handoff=bool(state["legacy_handoff"]) or any(
                         f.get("kind") == "handoff" and f.get("active", True) for f in state["files"].values()),
                     boundaries=len(state["boundaries"]), agent=state["agent"], forked_from=state["forked_from"],
                     agent_sessions=state["agent_sessions"], told_titles=state["agent_titles"],
                     status=self._status(state))
        return out

    def get(self, session_id: str) -> dict:
        """一个阅读会话：概要与状态灯、工作集、待处理、文件清单、边界与核对、读了什么、工作集历史。"""
        sid = self.resolve(session_id)
        events = self._events(sid)
        state = self.state(sid)
        reads_rows = self._reads(sid, state)
        if not events and not reads_rows:
            raise BurrowlError("NOT_FOUND", "没有这个会话的记录", {"session_id": session_id})

        read: dict[str, dict] = {}
        for r in reads_rows:
            d = r["data"] or {}
            anchors = d.get("anchors") or [f"seg-{n}" for n in d.get("segments", [])]
            slot = read.setdefault(r["artifact_id"], {"id": r["artifact_id"], "anchors": [], "times": 0,
                                                       "first_at": r["created_at"], "last_at": r["created_at"]})
            slot["anchors"] = list(dict.fromkeys([*slot["anchors"], *anchors]))
            slot["times"] += 1
            slot["last_at"], slot["before_boundary"] = r["created_at"], r["before"]

        searches, hit_ids = [], {}
        for e in events:
            if e["op"] != "search":
                continue
            d = (e["data"] or {}).get("input") or {}
            hits = d.get("hits") or []
            searches.append({"at": e["created_at"], "query": d.get("query", ""), "mode": d.get("mode", ""),
                             "via": d.get("via", "search"), "hits": [h["id"] for h in hits]})
            for h in hits:
                hit_ids.setdefault(h["id"], e["created_at"])
        returned = [{"id": i, "at": at, "read": i in read} for i, at in hit_ids.items()]

        ids = self.members(sid)
        marks = ",".join("?" * len(ids))
        written = [{"id": j["id"], "version": j["version"], "kind": j["kind"], "at": j["created_at"]}
                   for j in self._q(f"SELECT id, version, kind, created_at FROM judgments WHERE session_id IN "
                                    f"({marks}) ORDER BY created_at", tuple(ids))]
        stamps = [e["created_at"] for e in events] + [r["created_at"] for r in reads_rows]
        actor = next((e["actor_id"] for e in events if e["actor_kind"] == "ai"),
                     reads_rows[0]["actor_id"] if reads_rows else None)
        reports = []
        for i, b in enumerate(state["boundaries"]):
            end = state["boundaries"][i + 1]["order"] if i + 1 < len(state["boundaries"]) else math.inf
            checks = [{k: v for k, v in c.items() if k not in ORDERING} for c in state["checks"]
                      if b["order"] < c["order"] < end]
            reports.append({**{k: v for k, v in b.items() if k not in ORDERING}, "checks": checks})
        return {"session_id": sid, "actor": actor, "started_at": min(stamps), "last_at": max(stamps),
                "agent": state["agent"], "agent_session": state["agent_session"],
                "agent_sessions": state["agent_sessions"], "told_titles": state["agent_titles"],
                "shared_process": self.shared_process(sid), "forks": self.forks(sid),
                "forked_from": state["forked_from"], "attaches": state["attaches"],
                "title": state["title"], "purpose": state["purpose"], "working_set": self._working_set(state),
                "status": self._status(state), "pending": self.pending(state),
                "files": self._files_view(state), "reports": reports, "stale_reads": self.stale_reads(sid, state),
                "history": list(reversed(state["history"])), "legacy_handoff": state["legacy_handoff"],
                "read": list(read.values()), "returned": returned, "searches": searches, "written": written}

    # ---------- 旧版笔记（设计稿 13，D-26） ----------
    def note(self, actor: Actor, *, purpose: str | None = None, findings: list[dict] | None = None,
             handoff: str | None = None, handoff_source: str | None = None) -> dict:
        self._require_ai(actor, "阅读会话笔记")
        purpose = _clip(purpose, 500) or None
        handoff = (handoff or "").strip() or None
        if purpose is None and findings is None and handoff is None:
            raise BurrowlError("INVALID_ARGUMENT", "purpose、findings、handoff 至少给一个")
        clean = None
        if findings is not None:
            if len(findings) > MAX_ITEMS_PER_CALL:
                raise BurrowlError("INVALID_ARGUMENT", f"findings 最多 {MAX_ITEMS_PER_CALL} 条，请合并后再提交")
            clean = []
            for f in findings:
                text = _clip(f.get("text") if isinstance(f, dict) else f, ITEM_MAX)
                if not text:
                    continue
                refs = [str(r) for r in ((f.get("refs") if isinstance(f, dict) else None) or [])][:10]
                bad = [r for r in refs if not self.ws.get(r)]
                if bad:
                    raise BurrowlError("NOT_FOUND", "refs 里有不存在的条目", {"refs": bad})
                clean.append({"text": text, "refs": refs})
        data: dict = {}
        if purpose is not None:
            data["purpose"] = purpose
        if clean is not None:
            data["findings"] = clean
        if handoff_source:
            data["handoff_source"] = _clip(handoff_source, 500)
        sid = self.resolve(actor.session_id)
        event = self._log(self._as(actor, sid), "reading.note", data, output=handoff)
        updated = sorted({*data, *(["handoff"] if handoff else [])})
        return {"id": event["id"], "session_id": sid, "updated": updated,
                "notice": "reading_note 已由 reading_open、context_update、context_files 代替，请改用它们"}
