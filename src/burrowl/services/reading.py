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
COMMON_LOCATIONS = [
    "Claude Code：项目与用户级 CLAUDE.md、~/.claude/projects/<项目>/memory/、计划文件、"
    "对话记录 ~/.claude/projects/<项目>/<会话>.jsonl",
    "Codex：AGENTS.md（项目与 ~/.codex/）、~/.codex/sessions/ 下的对话记录",
    "通用：handoff / progress / plan / todo 等你在维护的文件；用户为本次任务指定的上下文文件",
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
        return bool(self._q("SELECT 1 FROM events WHERE session_id = ? AND op IN ('reading.open', 'reading.note') "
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
        rows = self._q(f"SELECT * FROM events WHERE session_id IN ({marks})", tuple(ids))
        rows += self._q("SELECT * FROM events WHERE op LIKE 'context.%' AND session_id NOT IN "
                        f"({marks}) AND json_extract(data, '$.input.session') = ?", (*ids, session_id))
        return sorted(rows, key=lambda e: (e["created_at"], e["seq"]))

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
             agent_session: str | None = None, forked_from: str | None = None, fixed: bool = False) -> dict:
        """开一个阅读会话。本进程会话号还没打开过就用它；已打开过（同一进程里的新任务）就新开一个号。
        fixed：会话号由环境变量固定（burrowl 启动的 agent），这时只更新目的，不新开。"""
        self._require_ai(actor, "阅读会话")
        sid = actor.session_id
        if self._opened(sid) and not fixed:
            sid = new_id("ses")
        target = self._as(actor, sid)
        data: dict = {"process_session": actor.session_id}
        if purpose:
            data["purpose"] = _clip(purpose, 500)
        if agent:
            data["agent"] = _clip(agent, 80)
        if agent_session:
            data["agent_session"] = _clip(agent_session, 200)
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
                    copy["purpose"] = state["purpose"]
                self._log(target, "context.update", copy)
        return self._loaded(target, sid, reason=None)

    def resume(self, actor: Actor, session_id: str | None = None, *, reason: str = "unknown",
               fixed: bool = False) -> dict:
        """接回一个阅读会话（压缩、恢复、MCP 重启之后）：记一条上下文边界，
        返回工作集、文件清单、边界前读过的段落与规程。"""
        self._require_ai(actor, "阅读会话")
        if reason not in REASONS:
            raise BurrowlError("INVALID_ARGUMENT", "reason 取 compact / resume / restart / unknown", {"reason": reason})
        sid = self.resolve(session_id or actor.session_id)
        if sid != actor.session_id:
            if fixed:
                raise BurrowlError("INVALID_ARGUMENT", "本进程的会话号由 BURROWL_SESSION 固定，不能接到别的会话",
                                   {"session_id": sid})
            if not self._events(sid):
                raise BurrowlError("NOT_FOUND", "没有这个阅读会话", {"session_id": sid})
            owners = self._ai_actor_ids(sid)
            if owners and actor.id not in owners:  # D-03：只能接回同一 AI 身份的会话
                raise BurrowlError("FORBIDDEN", "只能接回同一 AI 身份的阅读会话",
                                   {"session_id": sid, "actor": actor.id})
            self._log(self._as(actor, sid), "reading.attach", {"from": actor.session_id})
        target = self._as(actor, sid)
        self._log(target, "reading.resume", {"reason": reason, "version": self.state(sid)["version"]})
        return self._loaded(target, sid, reason=reason)

    def _loaded(self, actor: Actor, sid: str, *, reason: str | None) -> dict:
        state = self.state(sid)
        out = {"session_id": sid, "working_set": self._working_set(state), "files": self._files_view(state),
               "rule": WORKING_SET_RULE}
        if reason is None:
            out["common_locations"] = COMMON_LOCATIONS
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
        st: dict = {"session_id": session_id, "purpose": None, "items": {}, "version": 0, "history": [],
                    "counters": {}, "files": {}, "files_confirmed_at": None, "boundaries": [], "checks": [],
                    "dismissed": set(), "human_version": 0, "ai_version": 0, "opened": None, "forked_from": None,
                    "agent": None, "agent_session": None, "legacy_handoff": None, "attaches": []}
        for e in self._events(session_id):
            op, d = e["op"], ((e["data"] or {}).get("input") or {})
            if op == "reading.open":
                st["opened"] = st["opened"] or e["created_at"]
                st["forked_from"] = d.get("forked_from") or st["forked_from"]
                st["agent"] = d.get("agent") or st["agent"]
                st["agent_session"] = d.get("agent_session") or st["agent_session"]
                if d.get("purpose"):
                    st["purpose"] = d["purpose"]
                st["ai_version"] = st["version"]
            elif op == "reading.attach":
                st["attaches"].append({"at": e["created_at"], "from": d.get("from")})
            elif op in ("reading.resume", "reading.compact"):
                st["boundaries"].append({"id": e["id"], "at": e["created_at"], "kind": op.split(".")[1],
                                         "reason": d.get("reason") or d.get("trigger") or "compact",
                                         "version": d.get("version", st["version"]), "by": e["actor_id"]})
                if op == "reading.resume":
                    st["ai_version"] = st["version"]
            elif op == "context.update":
                self._apply_update(st, e, d)
            elif op == "context.seen":
                st["ai_version"] = max(st["ai_version"], int(d.get("version") or 0))
            elif op == "context.files":
                self._apply_files(st, e, d)
            elif op == "context.check":
                st["checks"].append({"id": e["id"], "at": e["created_at"], "conflicts": d.get("conflicts") or [],
                                     "files_confirmed": bool(d.get("files_confirmed")), "note": d.get("note")})
                if d.get("files_confirmed"):
                    st["files_confirmed_at"] = e["created_at"]
            elif op == "context.dismiss":
                st["dismissed"].add((d.get("check"), int(d.get("index", -1))))
            elif op == "reading.note":  # 设计稿 13 的旧笔记（D-26）
                self._apply_note(st, e, d)
        return st

    def _bump(self, st: dict, e: dict, changed: list[str], removed: list[str], source: str) -> None:
        st["version"] += 1
        st["history"].append({"version": st["version"], "at": e["created_at"], "by": e["actor_id"],
                              "source": source, "changed": changed, "removed": removed, "event": e["id"]})
        if e["actor_kind"] == "human":
            st["human_version"] = st["version"]
        elif e["actor_kind"] == "ai":
            st["ai_version"] = st["version"]

    def _apply_update(self, st: dict, e: dict, d: dict) -> None:
        changed, removed = [], []
        if "purpose" in d:
            st["purpose"] = d["purpose"] or None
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
            st["purpose"] = d["purpose"]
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
            st["files_confirmed_at"] = e["created_at"]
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
               purpose: str | None = None, session_id: str | None = None) -> dict:
        """改工作集（D-06 至 D-09）：set 里带 key 的改写那一项，不带的新增；remove 删除；只写当前最终状态。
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
               "tokens": self._tokens(after), "budget": self.budget()}
        if out["tokens"] > out["budget"]:
            out["warnings"] = [f"OVER_BUDGET：工作集约 {out['tokens']} token，超过预算 {out['budget']}；"
                               "请合并或删除不再需要的项（已完成的目标、被吸收进教训的细节）。已进入人的待处理队列"]
        return out

    def get_working_set(self, actor: Actor, since_version: int | None = None) -> dict:
        """AI 拉取工作集；since_version 给了只返回之后的改动。拉到人改过的版本时记一条 context.seen。"""
        self._require_ai(actor, "工作集")
        sid = self.resolve(actor.session_id)
        state = self.state(sid)
        if state["human_version"] > state["ai_version"]:
            self._log(self._as(actor, sid), "context.seen", {"version": state["version"]})
        if since_version is None:
            return {"session_id": sid, "working_set": self._working_set(state), "rule": WORKING_SET_RULE}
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
        out = {"session_id": sid, "version": state["version"], "since_version": since_version, "changed": items,
               "removed": [k for k in removed if k not in state["items"]], "rule": WORKING_SET_RULE}
        if "purpose" in changed:
            out["purpose"] = state["purpose"]
        return out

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
                    f"请调用 context_get(since_version={state['ai_version']}) 拉取改动，以工作集为准。")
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
    def _last_boundary(self, state: dict) -> str | None:
        return state["boundaries"][-1]["at"] if state["boundaries"] else None

    def _reads(self, session_id: str) -> list[dict]:
        ids = self.members(session_id)
        marks = ",".join("?" * len(ids))
        return self._q(f"SELECT * FROM reads WHERE session_id IN ({marks}) ORDER BY created_at", tuple(ids))

    def stale_reads(self, session_id: str, state: dict | None = None) -> list[dict]:
        """最近一次边界之前读过、之后没再读的原件段落（D-16）。"""
        state = state or self.state(session_id)
        boundary = self._last_boundary(state)
        if not boundary:
            return []
        before: dict[str, dict] = {}
        after: dict[str, set] = {}
        for r in self._reads(session_id):
            d = r["data"] or {}
            anchors = d.get("anchors") or [f"seg-{n}" for n in d.get("segments", [])]
            if r["created_at"] < boundary:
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
        boundary = self._last_boundary(state)
        if not boundary:
            return []
        reads = self._reads(sid)
        out = []
        for c in cites:
            ref = c.get("ref") if isinstance(c, dict) else c
            if not isinstance(ref, str) or not ref.startswith("art_"):
                continue
            base = ref.split("#", 1)[0].split("@", 1)[0]
            anchor = ref.split("#", 1)[1] if "#" in ref else None
            mine = [r for r in reads if r["artifact_id"] == base
                    and (anchor is None or anchor in ((r["data"] or {}).get("anchors") or []))]
            if mine and all(r["created_at"] < boundary for r in mine):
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

    def compact(self, actor: Actor, session_id: str, trigger: str | None = None) -> dict:
        """钩子记下的压缩边界（执行者 system:hook）。"""
        sid = self.resolve(session_id)
        event = self._log(Actor(actor.id, "system", sid), "reading.compact", {"trigger": trigger or "auto"})
        return {"session_id": sid, "id": event["id"]}

    def by_agent_session(self, agent_session: str) -> str | None:
        rows = self._q("SELECT session_id FROM events WHERE op = 'reading.open' "
                       "AND json_extract(data, '$.input.agent_session') = ? ORDER BY created_at DESC LIMIT 1",
                       (agent_session,))
        return rows[0]["session_id"] if rows else None

    def pending(self, state: dict) -> list[dict]:
        """人的待处理队列（D-20）：核对报出的冲突（之后人改过工作集或忽略了的不算）、工作集超出预算。"""
        out = []
        last_human = max((h["at"] for h in state["history"] if h["source"] == "human"), default="")
        for c in state["checks"]:
            if last_human > c["at"]:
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
        boundary = self._last_boundary(state)
        start = boundary or state["opened"]
        confirmed = state["files_confirmed_at"]
        files = self._files_view(state)
        drift = [f for f in files if f["active"] and f["drift"]]
        return {"files_confirmed": bool(confirmed and (not start or confirmed >= start)) and not any(
                    f["drift"] == "missing" for f in drift),
                "files_confirmed_at": confirmed, "drift": len(drift),
                "checked": None if not boundary else any(c["at"] >= boundary for c in state["checks"]),
                "last_boundary": state["boundaries"][-1] if state["boundaries"] else None,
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
            s.update(purpose=state["purpose"], items=len(state["items"]), version=state["version"],
                     findings=sum(1 for i in state["items"].values() if i["kind"] == "finding"),
                     files=sum(1 for f in state["files"].values() if f.get("active", True)),
                     has_handoff=bool(state["legacy_handoff"]) or any(
                         f.get("kind") == "handoff" and f.get("active", True) for f in state["files"].values()),
                     boundaries=len(state["boundaries"]), forked_from=state["forked_from"],
                     status=self._status(state))
        return out

    def get(self, session_id: str) -> dict:
        """一个阅读会话：概要与状态灯、工作集、待处理、文件清单、边界与核对、读了什么、工作集历史。"""
        sid = self.resolve(session_id)
        events = self._events(sid)
        reads_rows = self._reads(sid)
        if not events and not reads_rows:
            raise BurrowlError("NOT_FOUND", "没有这个会话的记录", {"session_id": session_id})
        state = self.state(sid)
        boundary = self._last_boundary(state)

        read: dict[str, dict] = {}
        for r in reads_rows:
            d = r["data"] or {}
            anchors = d.get("anchors") or [f"seg-{n}" for n in d.get("segments", [])]
            slot = read.setdefault(r["artifact_id"], {"id": r["artifact_id"], "anchors": [], "times": 0,
                                                       "first_at": r["created_at"], "last_at": r["created_at"]})
            slot["anchors"] = list(dict.fromkeys([*slot["anchors"], *anchors]))
            slot["times"] += 1
            slot["last_at"] = r["created_at"]
        for slot in read.values():
            slot["before_boundary"] = bool(boundary and slot["last_at"] < boundary)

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
            end = state["boundaries"][i + 1]["at"] if i + 1 < len(state["boundaries"]) else "￿"
            checks = [c for c in state["checks"] if b["at"] <= c["at"] < end]
            reports.append({**b, "checks": checks})
        return {"session_id": sid, "actor": actor, "started_at": min(stamps), "last_at": max(stamps),
                "agent": state["agent"], "agent_session": state["agent_session"],
                "forked_from": state["forked_from"], "attaches": state["attaches"],
                "purpose": state["purpose"], "working_set": self._working_set(state),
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
