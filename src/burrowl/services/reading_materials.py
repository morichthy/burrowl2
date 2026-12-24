"""材料索引（设计稿 18 D-48 至 D-51）：这个阅读会话读过、引用过、搜过什么，各自支撑什么。

全部读时从读取记录、判断的引用、约定的 refs 和检索记录算出，不另存；AI 只能补一句"用来说明什么"。
AI 接回会话时拿到的是精简的索引（brief），原文按需重读；工作台看全部（full）。
"""
from ..core.errors import BurrowlError
from ..core.ids import kind_of

BRIEF_MAX, ANCHORS_MAX, SEARCH_MAX, TITLE_MAX = 10, 6, 5, 60
USABLE = ("artifact", "judgment", "record", "page")  # 能写用途的条目


def base_of(ref: str) -> str:
    return ref.split("#", 1)[0].split("@", 1)[0]


def _anchor(ref: str) -> str | None:
    return ref.split("#", 1)[1] if "#" in ref else None


def anchors_of(read: dict) -> list[str]:
    d = read["data"] or {}
    return d.get("anchors") or [f"seg-{n}" for n in d.get("segments", [])]


class Materials:
    def __init__(self, reading):
        self.reading = reading
        self.ws = reading.ws

    def check(self, raw: list[dict] | None) -> list[dict]:
        """AI 补的用途：[{ref, use}]；use 留空表示去掉。"""
        out = []
        for m in raw or []:
            if not isinstance(m, dict) or not isinstance(m.get("ref"), str):
                raise BurrowlError("INVALID_ARGUMENT", "materials 的每项是 {ref, use}")
            base = base_of(m["ref"])
            if kind_of(base) not in USABLE or not self.ws.get(base):
                raise BurrowlError("NOT_FOUND", "materials 里有不存在的条目", {"ref": m["ref"]})
            out.append({"ref": m["ref"][:200], "use": " ".join(str(m.get("use") or "").split())[:100]})
        return out

    def items(self, state: dict, reads: list[dict], written: list[dict]) -> list[dict]:
        """每份材料一项，支撑约定的在前，其次是判断引用过的，再是只读过的；同一档里新近的在前。"""
        found: dict[str, dict] = {}

        def slot(base: str, at: str) -> dict:
            s = found.setdefault(base, {"id": base, "read": [], "stale": [], "cited": [], "supports": [],
                                        "times": 0, "last_read_at": None, "at": at})
            s["at"] = max(s["at"], at)
            return s

        for r in reads:
            s, anchors = slot(r["artifact_id"], r["created_at"]), anchors_of(r)
            s["times"] += 1
            s["last_read_at"] = r["created_at"]
            s["read"] = list(dict.fromkeys([*s["read"], *anchors]))
            if r["before"]:
                s["stale"] = list(dict.fromkeys([*s["stale"], *(anchors or ["*"])]))
            elif anchors:
                s["stale"] = [a for a in s["stale"] if a not in anchors and a != "*"]
            else:  # 整份重读过
                s["stale"] = []

        def cite(ref: str, by: str, at: str) -> None:
            s = slot(base_of(ref), at)
            if by not in s["supports"]:
                s["supports"].append(by)
            if (a := _anchor(ref)) and a not in s["cited"]:
                s["cited"].append(a)

        for j in written:
            for rel in self.ws.ledger.relations_from(j["id"], "cites", version=j["version"]):
                cite(rel["object"], j["id"], j["at"])
        for i in state["items"].values():
            for ref in i.get("refs") or []:
                cite(ref, i["key"], i["at"])
        for ref, u in state["uses"].items():
            slot(base_of(ref), u["at"]).setdefault("uses", []).append({"ref": ref, "use": u["use"]})

        def tier(s: dict) -> int:
            return 0 if any("_" not in b for b in s["supports"]) else 1 if s["supports"] else 2

        out = sorted(found.values(), key=lambda s: s["at"], reverse=True)
        out.sort(key=tier)
        for s in out:
            entry = self.ws.get(s["id"]) or {}
            title = entry.get("title") or (entry.get("data") or {}).get("title") or entry.get("text") or ""
            s["title"] = " ".join(str(title).split())[:TITLE_MAX] or None
            s["tier"] = ("agreement", "cited", "read")[tier(s)]
        return out

    @staticmethod
    def searches(events: list[dict]) -> list[dict]:
        """搜过什么：同样的查询只留最近一次，新的在前。"""
        out: dict[str, dict] = {}
        for e in events:
            if e["op"] == "search":
                d = (e["data"] or {}).get("input") or {}
                query = d.get("query", "")
                out.pop(query, None)
                out[query] = {"query": query, "hits": len(d.get("hits") or []), "at": e["created_at"]}
        return [s for s in reversed(out.values()) if s["query"]]

    def brief(self, sid: str, state: dict) -> dict:
        """给 AI 的索引：最多 10 份，不含原文。"""
        items = self.items(state, self.reading._reads(sid, state),  # noqa: SLF001 - 同一套折叠
                           self.reading.written(sid))
        out: dict = {"items": []}
        for s in items[:BRIEF_MAX]:
            anchors = s["cited"] or s["read"]
            row = {"id": s["id"], "title": s["title"], "anchors": anchors[:ANCHORS_MAX]}
            if len(anchors) > ANCHORS_MAX:
                row["more_anchors"] = len(anchors) - ANCHORS_MAX
            if s["supports"]:
                row["supports"] = s["supports"][:ANCHORS_MAX]
            if s.get("uses"):
                row["use"] = "；".join(u["use"] for u in s["uses"])[:200]
            if s["stale"]:
                row["stale"] = True
            out["items"].append({k: v for k, v in row.items() if v})
        if len(items) > BRIEF_MAX:
            out["more"] = f"另有 {len(items) - BRIEF_MAX} 份，用 reading_get 看全"
        searched = self.searches(self.reading._events(sid))  # noqa: SLF001
        if hit := [s["query"][:80] for s in searched if s["hits"]][:SEARCH_MAX]:
            out["searched"] = hit
        if miss := [s["query"][:80] for s in searched if not s["hits"]][:SEARCH_MAX]:
            out["not_found_then"] = miss
        return out
