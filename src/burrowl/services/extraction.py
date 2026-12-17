"""抽取层（设计稿 01 D-10 至 D-17）：原件的可读文本属于原件本身，按单元组织，随时可重建。

- 原件字节始终原样；抽取写在 extractions 表（只追加），当前抽取层 = 每个单元最新的一条 content。
- 文本类原件的抽取就是原样复制，是确定的，不写抽取记录（虚拟抽取层，与 2.0.0a9 的分段完全一致）。
- 检索索引、工作台显示、读取、引用都来自当前抽取层，所以"看到的"和"搜到的"一致。
- 可信度档（D-12）：copy 原样复制 > parsed 解析文字层 > manual 人工转写 > ocr > ai 模型识别；
  任何一档都可以被人确认（verification）。引用 ocr / ai 档且未确认的段落会得到提示。
- 重建（D-13）：单元文本指纹不变的，引用照常；变化或消失的，引用它的判断进入待复核，并沿框架传播"输入已变化"。

段落定位（D-14）：文本文件与 DOCX 正文写 `seg-N`（N 从 0 开始，与旧版一致）；
其余单元写 `<单元>-<K>`（K 从 1 开始），如 `p3-2` 第 3 页第 2 段、`img-1`、`img2-1`、`av-4`。
补抽其他单元不改变已有编号。
"""
import copy
import json
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager

from ..core.actor import SYSTEM, Actor
from ..core.errors import BurrowlError
from ..core.hashing import sha256_bytes, sha256_text
from ..index.segment import _split_long, segment_text
from . import extractors as ex

FIDELITY_ORDER = ("copy", "parsed", "manual", "ocr", "ai")
LOW_FIDELITY = ("ocr", "ai")
FIDELITY_LABEL = {"copy": "原样复制", "parsed": "解析文字层", "manual": "人工转写", "ocr": "OCR 识别",
                  "ai": "AI 识别"}
SUBMIT_METHODS = {"manual": "manual", "ocr": "ocr", "ai": "ai"}
AUTO_FORMATS = ("pdf", "pptx", "docx", "xlsx")  # 本地即可可靠抽取的格式；图片与音视频默认不抽取
SNAPSHOT_FORMATS = ("pptx", "docx", "xlsx")
LATEX_MAX = 4000  # 一条公式 LaTeX 的长度上限
_ANCHOR = re.compile(r"^(?:seg-(\d+)|([a-z]+\d*)-(\d+))$")
EXTRACTOR = Actor("system:extractor", "system", "ses_system")
SEGMENT_CACHE_BUDGET = 256 * 1024 * 1024  # 跨请求分段缓存的估算内存上限（字节），超出时丢掉最久没用的原件


class FrozenSegment(dict):
    """缓存里的段落在请求之间共享，只读：改动直接报错，免得一次请求的改动带到别的请求。要改先 dict(seg) 复制。"""
    __slots__ = ()

    def _read_only(self, *args, **kwargs):
        raise TypeError("段落在分段缓存里共享，只读；要改先 dict(seg) 复制")

    __setitem__ = __delitem__ = __ior__ = setdefault = update = pop = popitem = clear = _read_only

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        return copy.deepcopy(dict(self), memo)

    def __reduce__(self):
        return (dict, (dict(self),))


class _Entry:
    """一份原件一个版本的分段结果：段落、带未确认低可信度 LaTeX 的块 (单元, 块序号)、估算内存。"""
    __slots__ = ("segments", "by_anchor", "low_latex", "cost")

    def __init__(self, segments: list[dict], low_latex: frozenset):
        self.segments = tuple(FrozenSegment(s) for s in segments)
        self.by_anchor: dict[str, FrozenSegment] = {}
        for seg in self.segments:
            self.by_anchor.setdefault(seg["anchor"], seg)
        self.low_latex = low_latex
        self.cost = 512 + sum(400 + 2 * len(s.get("text") or "") for s in segments)


class SegmentCache:
    """跨请求的分段缓存（H-28）：每份原件每个版本一项，记着算它时的指纹；取用时指纹对不上就重算。

    指纹覆盖分段依赖的全部状态（见 ExtractionService._fingerprint），所以别的进程（MCP、命令行）写入、
    外部原件被改、彻底删除都会让旧结果失效，不需要谁记得去清缓存。按估算内存做 LRU。"""

    def __init__(self, budget: int = SEGMENT_CACHE_BUDGET):
        self.budget = budget
        self._items: OrderedDict[tuple, tuple[tuple, _Entry]] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: tuple, fingerprint: tuple) -> "_Entry | None":
        with self._lock:
            item = self._items.get(key)
            if item is None or item[0] != fingerprint:
                return None
            self._items.move_to_end(key)
            return item[1]

    def put(self, key: tuple, fingerprint: tuple, entry: _Entry) -> None:
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._size -= old[1].cost
            if entry.cost > self.budget:
                return
            self._items[key] = (fingerprint, entry)
            self._size += entry.cost
            while self._size > self.budget:
                _, (_, dropped) = self._items.popitem(last=False)
                self._size -= dropped.cost

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._size = 0

    def stats(self) -> dict:
        with self._lock:
            return {"artifacts": len(self._items), "bytes": self._size, "budget": self.budget}


def _md_heading(text: str) -> int | None:
    m = re.match(r"^(#{1,6})\s", text)
    return len(m.group(1)) if m else None


def _block_heading(block: dict) -> int | None:
    """标题级别（设计稿 06 D-04 的机械上下文用）：heading 块带 level；幻灯片标题算 1 级。"""
    if block.get("type") == "heading":
        return int(block.get("level") or 1)
    return 1 if block.get("type") == "title" else None


def anchor_of(locator: str) -> str:
    return locator.replace("seg:", "seg-", 1) if locator.startswith("seg:") else locator


def _covers(read: dict, sha: str, anchor: str, version: int | None) -> bool:
    """一条读取记录覆盖了被引的段落：段落指纹相同；或锚点相同且读的是同一版原件（没给版本时只比锚点）。"""
    d = read["data"]
    if sha in d.get("segment_sha256", []):
        return True
    return anchor in d.get("anchors", []) and (version is None or read.get("artifact_version") == version)


class ExtractionService:
    def __init__(self, ws):
        self.ws = ws
        self._pinned: dict[str, str] = {}  # 读原件旧版时：原件 ID → 那一版的内容指纹
        self._memo = threading.local()  # 一次操作内的缓存（见 op_memo），按线程分开
        self.cache = SegmentCache()  # 跨请求的分段缓存（见 _entry）

    @contextmanager
    def op_memo(self):
        """一次操作内复用原件分段（H-28）。坐标、待复核、识别状态都要回到所引原件的段落，同一份原件在一次读取里
        会被用到几十上百次；跨请求缓存（SegmentCache）每次取用都要查一次指纹，操作内记住结果就只查一次。

        键里带账本连接的 total_changes：本次操作自己写了账本（新抽取、确认、撤销）之后重新查指纹。
        操作之间别的进程的写入，下一次操作查指纹时看到。可以嵌套，只有最外层建立和清掉。"""
        if getattr(self._memo, "cache", None) is not None:
            yield
            return
        self._memo.cache = {}
        try:
            yield
        finally:
            self._memo.cache = None

    def pinned(self, art: dict):
        """读原件某一版（不是当前版）的抽取层时使用：with ws.extraction.pinned(art): ..."""
        @contextmanager
        def _pin():
            if art.get("version") == art.get("head_version"):
                yield
                return
            self._pinned[art["id"]] = art["sha256"]
            try:
                yield
            finally:
                self._pinned.pop(art["id"], None)
        return _pin()

    # ---------- 读当前抽取层 ----------
    def format(self, artifact: dict) -> str:
        return ex.format_of(artifact)

    def _rows(self, artifact_id: str, kind: str, unit: str | None = None) -> list[dict]:
        """这份原件某一版的抽取记录：默认当前版（按内容指纹区分版本，设计稿 10 D-01）；读旧版时由 pinned 指定。"""
        sha = self._pinned.get(artifact_id)
        q, p = "SELECT * FROM extractions WHERE artifact_id = ? AND kind = ?", [artifact_id, kind]
        if sha:
            q, p = q + " AND artifact_sha256 = ?", [*p, sha]
        else:
            q += " AND artifact_sha256 = (SELECT sha256 FROM artifacts WHERE id = extractions.artifact_id)"
        if unit is not None:
            q, p = q + " AND unit = ?", [*p, unit]
        return self.ws.ledger.query(q + " ORDER BY created_at, id", p)

    def manifest(self, artifact_id: str) -> dict | None:
        rows = self._rows(artifact_id, "manifest")
        return rows[-1] if rows else None

    def current(self, artifact_id: str) -> dict[str, dict]:
        """每个单元最新的一条 content。在 op_memo 内同一版只查一次（识别状态要逐段落查它）。"""
        cache = getattr(self._memo, "cache", None)
        key = ("current", artifact_id, self._pinned.get(artifact_id), self.ws.ledger.conn.total_changes)
        if cache is not None and key in cache:
            return dict(cache[key])  # 调用方可以改这个字典，记录本身只读
        out: dict[str, dict] = {}
        for r in self._rows(artifact_id, "content"):
            out[r["unit"]] = r
        if cache is not None:
            cache[key] = out
            return dict(out)
        return out

    def verified(self, artifact_id: str) -> dict[str, dict]:
        """仍生效的 content ID → 确认记录。"""
        revoked = self.ws.reviews.revoked_ids(artifact_id)
        return {r["data"]["extraction_id"]: r for r in self._rows(artifact_id, "verification")
                if r["id"] not in revoked and r["data"].get("blocks") is None}

    def verified_blocks(self, artifact_id: str) -> dict[str, set[int]]:
        """逐块确认（只确认单元里的某几个块，例如一条公式）：content ID → 已确认的块序号。"""
        revoked = self.ws.reviews.revoked_ids(artifact_id)
        out: dict[str, set[int]] = {}
        for r in self._rows(artifact_id, "verification"):
            if r["id"] not in revoked and r["data"].get("blocks") is not None:
                out.setdefault(r["data"]["extraction_id"], set()).update(r["data"]["blocks"])
        return out

    def active_verification_ids(self, artifact_id: str) -> set[str]:
        revoked = self.ws.reviews.revoked_ids(artifact_id)
        return {r["id"] for r in self._rows(artifact_id, "verification") if r["id"] not in revoked}

    def snapshot_row(self, artifact_id: str) -> dict | None:
        rows = self._rows(artifact_id, "snapshot")
        return rows[-1] if rows else None

    def units(self, artifact: dict) -> list[dict]:
        """单元清单（按原件中的顺序），每项带当前抽取状态。"""
        fmt = self.format(artifact)
        if fmt == "text":
            return [{"unit": "doc", "label": "全文", "kind": "document", "status": "text", "fidelity": "copy",
                     "method": "原样复制", "verified": False, "virtual": True}]
        manifest = self.manifest(artifact["id"])
        if manifest is None:
            return []
        current, verified = self.current(artifact["id"]), self.verified(artifact["id"])
        out = []
        for u in manifest["data"]["units"]:
            row = current.get(u["unit"])
            item = {**u, "status": "not_extracted", "fidelity": None, "method": None, "verified": False}
            if row:
                d = row["data"]
                item.update(status=d["status"], fidelity=d.get("fidelity"), method=d.get("method"),
                            extraction_id=row["id"], extracted_by=row["actor_id"], extracted_at=row["created_at"],
                            verified=row["id"] in verified, text=d.get("text", ""), blocks=d.get("blocks", []),
                            meta=d.get("meta", {}))
            out.append(item)
        return out

    def layer(self, artifact_id: str) -> dict:
        """工作台原件页用：格式、单元清单（含文本与版式块）、覆盖情况、快照、可用的抽取方式。"""
        art = self.ws.artifacts._artifact(artifact_id)
        fmt = self.format(art)
        units = self.units(art)
        if fmt == "text":
            try:
                units[0]["text"] = self.ws.artifacts.text(art) or ""
            except BurrowlError as exc:
                units[0].update(status="unreadable", error=exc.message)
        manifest = self.manifest(artifact_id)
        snap = self.snapshot_row(artifact_id)
        counts: dict[str, int] = {}
        for u in units:
            counts[u["status"]] = counts.get(u["status"], 0) + 1
        return {
            "artifact_id": artifact_id, "format": fmt, "media_type": ex.media_type_of(art),
            "units": units, "counts": counts,
            "manifest": manifest["data"] if manifest else None,
            "manifest_error": (manifest or {}).get("data", {}).get("error"),
            "extracted": fmt == "text" or manifest is not None,
            "snapshot": ({"id": snap["id"], **snap["data"]} if snap else None),
            "snapshot_supported": fmt in SNAPSHOT_FORMATS,
            "auto_supported": fmt in AUTO_FORMATS,
            "derived_texts": self.derived_texts(art),
            # 瘦副本里跳过的受管文件（设计稿 20 D-07）：页面直接说明，不让人点开才看到错误
            "not_in_copy": (self.ws.blobs.not_in_copy().get(art["sha256"])
                            if art["storage"] == "managed" and not self.ws.blobs.has(art["sha256"]) else None),
        }

    def derived_texts(self, art: dict) -> dict:
        """旧数据：登记成独立原件的派生文本（metadata.derived_from），只用于显示两者的联系。"""
        meta = art["data"].get("metadata") or {}
        out = {"from": meta.get("derived_from") if str(meta.get("derived_from", "")).startswith("art_") else None,
               "texts": []}
        sql = "SELECT id FROM artifacts WHERE json_extract(data, '$.metadata.derived_from') = ?"
        for r in self.ws.ledger.query(sql, (art["id"],)):
            out["texts"].append(r["id"])
        return out

    # ---------- 分段（检索、读取、引用的共同来源） ----------
    def segments(self, art: dict) -> list[dict]:
        """这一版原件（art 是哪一版就按哪一版）的全部段落。段落是只读的 FrozenSegment（在请求之间共享）。"""
        with self.pinned(art):
            return list(self._entry(art).segments)

    def _entry(self, art: dict) -> _Entry:
        """分段结果：先看本次操作记住的，再看跨请求缓存（指纹一致才用），都没有才重新分段。调用时已 pinned。"""
        memo = getattr(self._memo, "cache", None)
        pin = self._pinned.get(art["id"])
        mkey = ("entry", art["id"], art.get("sha256"), pin, self.ws.ledger.conn.total_changes)
        if memo is not None and mkey in memo:
            return memo[mkey]
        fingerprint = self._fingerprint(art)
        key = (art["id"], art.get("sha256"), pin)
        entry = self.cache.get(key, fingerprint) if fingerprint is not None else None
        if entry is None:
            entry = _Entry(*self._segments_with_latex(art))
            if fingerprint is not None:
                self.cache.put(key, fingerprint, entry)
        if memo is not None:
            memo[mkey] = entry
        return entry

    def _fingerprint(self, art: dict) -> tuple | None:
        """分段依赖的全部状态，任何一项变了缓存就失效；返回 None 表示不缓存。

        - 文本原件：内容由版本指纹决定。外部文件每次重新读、核对指纹（大小与修改时间可能不变，不能只看它们），
          对不上就不用缓存，读取照旧报 CONFLICT；读文件、算一次指纹比重新分段便宜得多；
        - 其余格式：当前版的内容指纹（决定用哪一版的抽取记录）、这份原件的抽取记录（内容、清单、确认）与
          复核记录（撤销确认）的条数与最大 ID。这两张表只追加、ID 不重复使用，彻底删除只会让条数变少，
          所以两项都没变就说明没有变化；查的是数据库，别的进程的写入也看得到。"""
        if self.format(art) == "text":
            if art.get("storage") == "managed":
                return ("text", art["sha256"])
            try:
                data = self.ws.map_path(art["data"]["path"]).read_bytes()
            except (OSError, KeyError, TypeError):
                return None  # 文件不在：不缓存，读取时如实报错
            return ("text", art["sha256"]) if sha256_bytes(data) == art["sha256"] else None
        r = self.ws.ledger.conn.execute(
            "SELECT (SELECT sha256 FROM artifacts WHERE id = ?1), "
            "(SELECT COUNT(*) || ':' || COALESCE(MAX(id), '') FROM extractions WHERE artifact_id = ?1), "
            "(SELECT COUNT(*) || ':' || COALESCE(MAX(id), '') FROM reviews WHERE target_id = ?1)",
            (art["id"],)).fetchone()
        return (self.format(art), r[0], r[1], r[2])

    def _segments(self, art: dict) -> list[dict]:
        """不经缓存重新分段。"""
        return self._segments_with_latex(art)[0]

    def _segments_with_latex(self, art: dict) -> tuple[list[dict], frozenset]:
        """段落，以及带未经确认的低可信度 LaTeX 的块 (单元, 块序号)（_ai_latex 用，免得逐段落再查抽取记录）。"""
        fmt = self.format(art)
        if fmt == "text":
            text = self.ws.artifacts.text(art)
            if text is None:
                return [], frozenset()
            return [{"ordinal": s.ordinal, "locator": s.locator, "anchor": f"seg-{s.ordinal}", "unit": "doc",
                     "unit_label": "全文", "text": s.text, "lines": [s.line_start, s.line_end],
                     "sha256": sha256_text(s.text), "fidelity": "copy", "verified": False, "block": None,
                     "heading": _md_heading(s.text)}
                    for s in segment_text(text)], frozenset()
        out: list[dict] = []
        low_latex: set[tuple[str, int]] = set()
        block_ok = self.verified_blocks(art["id"])
        for u in self.units(art):
            if u["status"] != "text":
                continue
            for bi, block in enumerate(u.get("blocks") or []):
                if block.get("latex") and (block.get("latex_source") or {}).get("fidelity") in LOW_FIDELITY:
                    low_latex.add((u["unit"], bi))
            ok_blocks = block_ok.get(u.get("extraction_id"), set())
            single_flow = u["unit"] == "doc"  # DOCX 正文：与文本文件一样写 seg-N
            k = 0
            for bi, block in enumerate(u.get("blocks") or []):
                text = ex.block_text(block)
                if not text.strip():
                    continue
                for piece in _split_long(text):
                    anchor = f"seg-{k}" if single_flow else f"{u['unit']}-{k + 1}"
                    out.append({"ordinal": len(out), "locator": anchor.replace("seg-", "seg:", 1) if single_flow
                                else anchor, "anchor": anchor, "unit": u["unit"], "unit_label": u["label"],
                                "text": piece, "sha256": sha256_text(piece),
                                "fidelity": block.get("fidelity") or u["fidelity"],
                                "verified": u["verified"] or bi in ok_blocks, "method": u["method"],
                                "extraction_id": u.get("extraction_id"), "block": bi,
                                "heading": _block_heading(block),
                                **({"t": block["t"]} if "t" in block else {})})
                    k += 1
        return out, frozenset(low_latex)

    def find(self, art: dict, anchor: str) -> dict | None:
        with self.pinned(art):
            return self._entry(art).by_anchor.get(anchor_of(anchor))

    def select(self, art: dict, locator: str | None) -> list[dict]:
        """读取范围：省略为全部；seg:N / seg:N-M（旧写法）；段落 p3-2 / seg-3；段落范围 p3-8:p3-12；
        单元 p3；单元范围 p3:p5。"""
        segs = self.segments(art)
        if not segs:
            raise BurrowlError("UNREADABLE", self._unreadable_hint(art), {"artifact_id": art["id"]})
        if not locator:
            return segs
        if locator.startswith("seg:"):
            start, _, end = locator[4:].partition("-")
            try:
                a, b = int(start), int(end or start)
            except ValueError as exc:
                raise BurrowlError("INVALID_ARGUMENT", "locator 应为 seg:N 或 seg:N-M", {"locator": locator}) from exc
            chosen = [s for s in segs if s["anchor"].startswith("seg-") and a <= int(s["anchor"][4:]) <= b]
        elif ":" in locator and all(_ANCHOR.match(x) for x in locator.split(":", 1)):
            # 段落范围 p3-8:p3-12 / seg-3:seg-7（设计稿 06 D-16：检索结果的 read_as）
            first, _, last = locator.partition(":")
            order = [s["anchor"] for s in segs]
            if first not in order or last not in order or order.index(first) > order.index(last):
                raise BurrowlError("INVALID_ARGUMENT", "段落范围不存在或前后颠倒", {"locator": locator})
            chosen = segs[order.index(first):order.index(last) + 1]
        elif ":" in locator:
            first, _, last = locator.partition(":")
            order = [u["unit"] for u in self.units(art)]
            if first not in order or last not in order:
                raise BurrowlError("INVALID_ARGUMENT", "单元不存在", {"locator": locator, "units": order[:50]})
            wanted = set(order[order.index(first):order.index(last) + 1])
            chosen = [s for s in segs if s["unit"] in wanted]
        else:
            chosen = [s for s in segs if s["anchor"] == locator] or [s for s in segs if s["unit"] == locator]
            if not chosen:
                unit = next((u for u in self.units(art) if u["unit"] == locator), None)
                if unit is not None:
                    raise BurrowlError("UNREADABLE", self._unit_hint(unit), {"unit": locator})
        if not chosen:
            raise BurrowlError("INVALID_ARGUMENT", "locator 超出范围", {"locator": locator, "segments": len(segs)})
        return chosen

    def _unit_hint(self, unit: dict) -> str:
        if unit["status"] == "image":
            return (f"{unit['label']}是图片页，还没有抽取文本：用 artifact_view 看页面图像，"
                    "识别后用 artifact_extract（method=ai）提交")
        if unit["status"] == "not_extracted":
            return f"{unit['label']}还没有抽取：用 artifact_view 查看，或用 artifact_extract 提交识别的文本"
        return f"{unit['label']}没有文字"

    def _unreadable_hint(self, art: dict) -> str:
        fmt = self.format(art)
        if fmt in ("image", "av"):
            return "这份原件是图片或音视频，默认不抽取；用 artifact_view 查看，再用 artifact_extract 提交识别的文本"
        if fmt in AUTO_FORMATS and self.manifest(art["id"]) is None:
            return "这份原件还没有抽取；用 artifact_extract（method=auto）抽取"
        if fmt == "binary":
            return "这类文件没有抽取器；可以用 artifact_extract（method=manual 或 ai）提交文本"
        return "这份原件还没有可读的文本；用 artifact_view 查看各单元"

    # ---------- 写入 ----------
    def on_register(self, actor: Actor, art: dict) -> dict | None:
        """登记后的默认抽取（D-11）：按设置自动抽取 PDF / PPTX / DOCX；图片与音视频只登记单元。"""
        fmt = self.format(art)
        policy = self.ws.config.get("extraction", {})
        # PDF 选 mineru 时也先做内置抽取，版面引擎的结果到了再决定是否换分段（设计稿 05 D-15）
        if fmt in AUTO_FORMATS and policy.get(fmt, "auto") in ("auto", "mineru"):
            out = self.auto(actor, art["id"], reason="登记时自动抽取")
            self.ws.models.after_extraction(art["id"])  # 本地版面引擎满足自动条件时排进队列（设计稿 05 D-03）
            return out
        if fmt in ("image", "av"):
            self._write(actor, art, "manifest", "", ex.media_manifest(fmt))
        return None

    def auto(self, actor: Actor, artifact_id: str, *, units: list[str] | None = None, reason: str = "") -> dict:
        """用内置抽取器（重新）抽取；units 省略时整份。文本相同的单元不写新记录。"""
        art = self.ws.artifacts._artifact(artifact_id)
        fmt = self.format(art)
        if fmt == "text":
            return {"artifact_id": artifact_id, "format": fmt, "written": [], "note": "文本原件按原样复制，不需要抽取"}
        if fmt not in AUTO_FORMATS:
            raise BurrowlError("INVALID_ARGUMENT", "这类原件没有内置抽取器，请用 method=ai / ocr / manual 提交文本",
                               {"format": fmt})
        data = self.ws.artifacts.content(art)
        try:
            result = ex.EXTRACTORS[fmt](data)
        except BurrowlError as exc:
            if self.manifest(artifact_id) is None:  # 记下失败，状态检查列出，不阻断登记
                self._write(actor, art, "manifest", "", {"format": fmt, "units": [], "error": exc.message})
            raise
        for sha, blob in result.images.items():
            self.ws.blobs.put(blob)
            assert sha == sha256_bytes(blob)
        manifest = {**result.manifest, "extractor_version": ex.EXTRACTOR_VERSION, "method": result.method}
        old = self.manifest(artifact_id)
        if (old is None or old["data"].get("units") != manifest["units"]
                or old["data"].get("extractor_version", 1) != ex.EXTRACTOR_VERSION):  # 抽取器升级后记下新版本号
            self._write(actor, art, "manifest", "", manifest)
        wanted = set(units) if units else None
        current = self.current(artifact_id)
        written = []
        for c in result.contents:
            if wanted is not None and c.unit not in wanted:
                continue
            cur = (current.get(c.unit) or {}).get("data", {})
            submitted = cur.get("fidelity") in SUBMIT_METHODS.values()
            engine = str(cur.get("method") or "").startswith("tool:")  # 采用了版面引擎分段的页（设计稿 05 D-16）
            if (submitted or engine) and (wanted is None or c.status != "text"):
                # 人工转写、OCR、AI 识别、版面引擎分段过的单元：整份重新抽取时保留；内置抽取器读不出文字时也不覆盖
                continue
            blocks = _carry_latex((current.get(c.unit) or {}).get("data", {}).get("blocks") or [], c.blocks)
            row = self._content(actor, art, c.unit, status=c.status, text=c.text, blocks=blocks, meta=c.meta,
                                method=result.method, fidelity="parsed" if c.status == "text" else None,
                                reason=reason)
            if row:
                written.append(c.unit)
        return self._after_write(actor, art, written)

    def submit(self, actor: Actor, artifact_id: str, *, method: str, content: list[dict], model: str | None = None,
               note: str = "") -> dict:
        """提交某些单元的文本：AI 识别（method=ai，填 model）、OCR 工具（ocr）、人工转写（manual，只有人）。

        content：[{unit, text, blocks?}]；视频的 text 可以写成 "[00:01:23] 文字" 一行一块。
        """
        if method not in SUBMIT_METHODS:
            raise BurrowlError("INVALID_ARGUMENT", "method 必须是 auto / ai / ocr / manual", {"method": method})
        if method == "manual":
            actor.require_human("提交人工转写（AI 识别请用 method=ai）")
        if method == "ai" and not model:
            raise BurrowlError("INVALID_ARGUMENT", "AI 识别请在 model 里写明模型（如 claude-opus-5-5）")
        art = self.ws.artifacts._artifact(artifact_id)
        fmt = self.format(art)
        if fmt == "text":
            raise BurrowlError("INVALID_ARGUMENT", "文本原件按原样复制，不接受另外提交的文本")
        if not content:
            raise BurrowlError("INVALID_ARGUMENT", "content 不能为空")
        if self.manifest(artifact_id) is None:
            base = ex.media_manifest(fmt) if fmt in ("image", "av") else \
                {"format": fmt, "units": [{"unit": "doc", "label": "全文", "kind": "document"}]}
            self._write(actor, art, "manifest", "", base)
        known = {u["unit"]: u for u in self.units(art)}
        label = f"{method}:{model}" if model else method
        written = []
        for item in content:
            unit, text = item.get("unit"), item.get("text") or ""
            if unit not in known:
                raise BurrowlError("INVALID_ARGUMENT", "单元不存在", {"unit": unit, "units": list(known)[:50]})
            blocks = item.get("blocks") or (ex.cues_from_text(text) if known[unit]["kind"] == "media"
                                            else ex.paragraphs_to_blocks(text))
            text = ex.text_of(blocks)
            if not text.strip():
                raise BurrowlError("INVALID_ARGUMENT", "提交的文本为空", {"unit": unit})
            row = self._content(actor, art, unit, status="text", text=text, blocks=blocks,
                                meta=known[unit].get("meta") or {}, method=label,
                                fidelity=SUBMIT_METHODS[method], reason=note)
            if row:
                written.append(unit)
        return self._after_write(actor, art, written)

    def submit_latex(self, actor: Actor, artifact_id: str, *, method: str, blocks: list[dict],
                     model: str | None = None, note: str = "") -> dict:
        """给公式块补充 LaTeX（设计稿 03 D-17）：[{anchor, latex}]，anchor 是公式块的段落锚点（如 p3-4）。

        写法：把那个单元当前的抽取复制一条，只在公式块上加 latex 与 latex_source（方法、可信度档、提交者）；
        块的文字、锚点、指纹都不变，所以引用它的判断不进待复核。人确认这个单元时一并确认 LaTeX。"""
        if method not in SUBMIT_METHODS:
            raise BurrowlError("INVALID_ARGUMENT", "method 必须是 ai / ocr / manual", {"method": method})
        if method == "manual":
            actor.require_human("人工填写公式（AI 识别请用 method=ai）")
        if method == "ai" and not model:
            raise BurrowlError("INVALID_ARGUMENT", "AI 识别请在 model 里写明模型（如 claude-opus-5-5）")
        if not blocks:
            raise BurrowlError("INVALID_ARGUMENT", "blocks 不能为空")
        art = self.ws.artifacts._artifact(artifact_id)
        segs = {s["anchor"]: s for s in self.segments(art)}
        current = self.current(artifact_id)
        label = f"{method}:{model}" if model else method
        changed: dict[str, list[dict]] = {}
        for item in blocks:
            anchor, latex = anchor_of(str(item.get("anchor") or "")), str(item.get("latex") or "").strip()
            seg = segs.get(anchor)
            if seg is None or seg.get("block") is None:
                raise BurrowlError("INVALID_ARGUMENT", "段落不存在", {"anchor": anchor})
            if not latex or len(latex) > LATEX_MAX:
                raise BurrowlError("INVALID_ARGUMENT", f"latex 不能为空，也不能超过 {LATEX_MAX} 个字符",
                                   {"anchor": anchor})
            unit = seg["unit"]
            target = changed.get(unit)
            if target is None:
                target = changed[unit] = json.loads(json.dumps(current[unit]["data"]["blocks"]))
            block = target[seg["block"]]
            if block.get("type") != "formula":
                raise BurrowlError("INVALID_ARGUMENT", "只有公式块（type=formula）可以补充 LaTeX；行内公式请看原件",
                                   {"anchor": anchor, "type": block.get("type")})
            block["latex"] = latex
            block["latex_source"] = {"method": label, "fidelity": SUBMIT_METHODS[method], "actor_id": actor.id,
                                     **({"note": note} if note else {})}
        written = []
        for unit, new_blocks in changed.items():
            d = current[unit]["data"]
            row = self._content(actor, art, unit, status=d["status"], text=d.get("text", ""), blocks=new_blocks,
                                meta=d.get("meta") or {}, method=d.get("method") or "", fidelity=d.get("fidelity"),
                                reason=note or f"补充公式 LaTeX（{label}）")
            if row:
                written.append(unit)
        return {"artifact_id": artifact_id, "written": written, "blocks": len(blocks),
                "note": "块的文字与锚点不变；这些单元需要人重新确认" if written else "与当前内容相同，没有写入"}

    def verify(self, actor: Actor, artifact_id: str, *, units: list[str] | None = None, note: str = "",
               anchors: list[str] | None = None) -> dict:
        """人确认当前抽取与原件一致（逐单元或整份）。只确认当前那一条；以后重新抽取需要重新确认。
        anchors：只确认这些段落所在的块（例如人核对过的一条公式），其余块仍未确认。"""
        actor.require_human("确认抽取结果")
        art = self.ws.artifacts._artifact(artifact_id)
        current, verified = self.current(artifact_id), self.verified(artifact_id)
        if anchors:
            by_unit: dict[str, set[int]] = {}
            for anchor in dict.fromkeys(anchors):
                seg = self.find(art, anchor)
                if seg is None or seg.get("block") is None:
                    raise BurrowlError("INVALID_ARGUMENT", "没有这个段落，或它不是抽取层的块", {"anchor": anchor})
                by_unit.setdefault(seg["unit"], set()).add(seg["block"])
            done_blocks = []
            for unit, blocks in by_unit.items():
                row = current[unit]
                if row["id"] in verified:
                    continue
                new = sorted(blocks - self.verified_blocks(artifact_id).get(row["id"], set()))
                if new:
                    self._write(actor, art, "verification", unit, {"extraction_id": row["id"], "note": note,
                                                                    "blocks": new})
                    done_blocks.append({"unit": unit, "blocks": new})
            return {"artifact_id": artifact_id, "verified": [], "blocks": done_blocks}
        targets = units or [u for u, r in current.items() if r["data"]["status"] == "text"]
        done = []
        for unit in dict.fromkeys(targets):
            row = current.get(unit)
            if row is None or row["data"]["status"] != "text":
                raise BurrowlError("INVALID_ARGUMENT", "这个单元还没有可确认的文本", {"unit": unit})
        for unit in dict.fromkeys(targets):
            row = current[unit]
            if row["id"] in verified:
                continue
            self._write(actor, art, "verification", unit, {"extraction_id": row["id"], "note": note})
            done.append(unit)
        return {"artifact_id": artifact_id, "verified": done}

    def snapshot(self, actor: Actor, artifact_id: str, *, force: bool = False) -> dict:
        """PPTX / DOCX / Excel 的页面快照（D-17）：用本机 Office 或 LibreOffice 转成 PDF，只用于显示。"""
        art = self.ws.artifacts._artifact(artifact_id)
        fmt = self.format(art)
        if fmt not in SNAPSHOT_FORMATS:
            raise BurrowlError("INVALID_ARGUMENT", "只有 PPTX、DOCX 和 Excel 需要页面快照", {"format": fmt})
        existing = self.snapshot_row(artifact_id)
        if existing and not force:
            return {"id": existing["id"], **existing["data"], "existing": True}
        preference = self.ws.config.get("extraction", {}).get("snapshot", "auto")
        if preference == "none":
            raise BurrowlError("SNAPSHOT_UNAVAILABLE", "设置里关闭了页面快照")
        data = self.ws.artifacts.content(art)
        with self.ws.unlocked():  # 转换要 5–20 秒，期间不挡住其他请求
            pdf, converter = ex.convert_to_pdf(data, art["data"]["suffix"], preference)
        existing = self.snapshot_row(artifact_id)
        if existing and not force:  # 转换期间别的请求已经生成了
            return {"id": existing["id"], **existing["data"], "existing": True}
        sha = self.ws.blobs.put(pdf)
        row = self._write(actor, art, "snapshot", "", {"converter": converter, "pdf_sha256": sha,
                                                         "pages": ex.pdf_page_count(pdf)})
        return {"id": row["id"], **row["data"]}

    def outdated(self, art: dict) -> bool:
        """内置抽取器升级后，这份原件的抽取层是旧版抽取器做的（设计稿 02 D-07）。"""
        manifest = self.manifest(art["id"])
        fmt = self.format(art)
        return (fmt in AUTO_FORMATS and manifest is not None and not manifest["data"].get("error")
                and manifest["data"].get("extractor_version", 1)
                < ex.FORMAT_VERSION_SINCE.get(fmt, ex.EXTRACTOR_VERSION))

    def backfill(self, actor: Actor) -> dict:
        """补抽：还没有抽取层的 PDF / PPTX / DOCX、图片、音视频补上抽取；内置抽取器升级后，
        把旧版抽取器做的抽取层按新版重建（人工、OCR、AI 提交过的单元保留，设计稿 01 D-19、02 D-07）。"""
        done, rebuilt, failed, queued = [], [], [], []
        for r in self.ws.ledger.query("SELECT id FROM artifacts ORDER BY created_at"):
            art = self.ws.ledger.get(r["id"])
            if self.format(art) in ("text", "binary"):
                continue
            try:
                if self.manifest(art["id"]) is None:
                    self.on_register(actor, art)
                    done.append(art["id"])
                elif self.outdated(art):
                    self.auto(actor, art["id"], reason=f"抽取器升级到第 {ex.EXTRACTOR_VERSION} 版")
                    rebuilt.append(art["id"])
                if self.ws.models.after_extraction(art["id"]):
                    queued.append(art["id"])
            except BurrowlError as exc:
                failed.append({"artifact_id": art["id"], "error": exc.message})
        return {"extracted": done, "rebuilt": rebuilt, "failed": failed, "model_queued": queued}

    def history(self, artifact_id: str, unit: str) -> list[dict]:
        verified = self.verified(artifact_id)
        return [{"id": r["id"], "created_at": r["created_at"], "actor_id": r["actor_id"],
                 "status": r["data"]["status"], "fidelity": r["data"].get("fidelity"),
                 "method": r["data"].get("method"), "text": r["data"].get("text", ""),
                 "reason": r["data"].get("reason"), "verified": r["id"] in verified}
                for r in reversed(self._rows(artifact_id, "content", unit))]

    # ---------- 看图（给 AI 识别、给工作台显示） ----------
    def page_image(self, artifact_id: str, page: int, *, source: str = "auto", scale: float = 1.5,
                   clip: tuple[float, float, float, float] | None = None) -> bytes:
        """PDF 原页，或 PPTX / DOCX 快照的第 page 页，渲染成 PNG（缓存在数据目录 cache/，可随时删除）。
        clip 为页面上的一块（块的 box），用于公式等的裁切图（设计稿 03 D-16）。"""
        art = self.ws.artifacts._artifact(artifact_id)
        fmt = self.format(art)
        if fmt == "pdf" and source in ("auto", "original"):
            pdf_sha = art["sha256"]
            loader = lambda: self.ws.artifacts.content(art)  # noqa: E731
        elif fmt in SNAPSHOT_FORMATS:
            snap = self.snapshot_row(artifact_id)
            if snap is None:
                raise BurrowlError("NOT_FOUND", "还没有页面快照，先生成快照")
            pdf_sha = snap["data"]["pdf_sha256"]
            loader = lambda: self.ws.blobs.get(pdf_sha)  # noqa: E731
        else:
            raise BurrowlError("INVALID_ARGUMENT", "这类原件没有页面图像", {"format": fmt})
        scale = min(max(scale, 0.5), 4.0)
        if clip is not None:
            if len(clip) != 4 or not all(0 <= v <= 1 for v in clip):
                raise BurrowlError("INVALID_ARGUMENT", "clip 是占页面比例的 x,y,宽,高（0–1）", {"clip": list(clip)})
            clip = tuple(round(v, 4) for v in clip)
        suffix = "" if clip is None else "-" + "_".join(f"{v:g}" for v in clip)
        cache = self.ws.root / "cache" / "pages" / pdf_sha / f"{page}@{scale:g}{suffix}.png"
        if cache.exists():
            return cache.read_bytes()
        png = ex.render_pdf_page(loader(), page, scale, clip)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(png)
        return png

    def snapshot_pdf(self, artifact_id: str) -> bytes:
        """PPTX / DOCX 页面快照的 PDF 字节，阅读模式用同一个 PDF 阅读器显示（设计稿 03 D-03）。"""
        snap = self.snapshot_row(artifact_id)
        if snap is None:
            raise BurrowlError("NOT_FOUND", "还没有页面快照，先生成快照")
        return self.ws.blobs.get(snap["data"]["pdf_sha256"])

    def view(self, artifact_id: str, unit: str, anchor: str | None = None) -> dict:
        """AI 识别用：返回单元的图像（PDF 页、PPT 页快照、图片、嵌入图片）与当前抽取状态。
        给 anchor（段落锚点）时只返回那一块在原件上的裁切图，用于识别公式（设计稿 03 D-17）。"""
        art = self.ws.artifacts._artifact(artifact_id)
        fmt = self.format(art)
        if anchor:
            return self._view_block(art, fmt, anchor)
        units = {u["unit"]: u for u in self.units(art)}
        u = units.get(unit)
        if u is None:
            raise BurrowlError("NOT_FOUND", "单元不存在", {"unit": unit, "units": list(units)[:50]})
        image, note = None, ""
        if u["kind"] in ("page", "slide"):
            if fmt == "pptx" and self.snapshot_row(artifact_id) is None:
                try:
                    self.snapshot(SYSTEM, artifact_id)
                except BurrowlError as exc:
                    note = f"没有页面快照（{exc.message}），只能给出抽取的文字"
            if not note:
                image = self.page_image(artifact_id, u["page"], scale=2.0)
        elif unit == "img":
            image, _ = ex.downscale_image(self.ws.artifacts.content(art))
        elif u["kind"] == "image":
            sha = self._embedded_sha(artifact_id, unit)
            if sha:
                image, _ = ex.downscale_image(self.ws.blobs.get(sha))
        elif u["kind"] == "media":
            note = "音视频不能以图像查看；请用外部工具转写后，用 artifact_extract 提交带时间戳的文本"
        out = {"artifact_id": artifact_id, "unit": unit, "label": u["label"], "status": u["status"],
               "fidelity": u.get("fidelity"), "text": u.get("text", ""), "note": note,
               "submit_hint": "识别后用 artifact_extract 提交：method=ai，model 写模型名，"
                              f"content=[{{unit: '{unit}', text: …}}]"}
        if image is not None:
            import base64  # noqa: PLC0415
            out["_image"] = {"mime": "image/png", "base64": base64.b64encode(image).decode()}
        return out

    def _view_block(self, art: dict, fmt: str, anchor: str) -> dict:
        seg = self.find(art, anchor)
        if seg is None:
            raise BurrowlError("NOT_FOUND", "段落不存在", {"anchor": anchor})
        unit = next(u for u in self.units(art) if u["unit"] == seg["unit"])
        block = (unit.get("blocks") or [])[seg["block"]] if seg.get("block") is not None else {}
        if not block.get("box") or not unit.get("page") or fmt not in ("pdf", "pptx"):
            raise BurrowlError("INVALID_ARGUMENT", "这一段没有页面位置，请用 unit 看整页", {"anchor": anchor})
        image = self.page_image(art["id"], unit["page"], source="original" if fmt == "pdf" else "snapshot",
                                scale=3.0, clip=crop_box(block))
        import base64  # noqa: PLC0415
        return {"artifact_id": art["id"], "unit": unit["unit"], "anchor": seg["anchor"], "type": block.get("type"),
                "text": seg["text"], "latex": block.get("latex"),
                "submit_hint": "识别公式后用 artifact_extract 提交：method=ai，model 写模型名，"
                               f"blocks=[{{anchor: '{seg['anchor']}', latex: '…'}}]（只写 LaTeX，不加 $）",
                "_image": {"mime": "image/png", "base64": base64.b64encode(image).decode()}}

    def _embedded_sha(self, artifact_id: str, unit: str) -> str | None:
        for u in self.units(self.ws.artifacts._artifact(artifact_id)):
            for b in u.get("blocks") or []:
                if b.get("type") == "image" and b.get("unit") == unit:
                    return b.get("sha256")
        return None

    def owns_blob(self, artifact_id: str, sha: str) -> bool:
        """工作台取嵌入图片时核对：这个 blob 确实来自这份原件的抽取或快照。"""
        rows = self.ws.ledger.query("SELECT 1 FROM extractions WHERE artifact_id = ? AND data LIKE ? LIMIT 1",
                                    (artifact_id, f"%{sha}%"))
        return bool(rows) and re.fullmatch(r"[0-9a-f]{64}", sha) is not None

    # ---------- 引用与复核（D-02、D-05、D-12、D-13） ----------
    def citation(self, actor: Actor, ref: str, *, same_session: bool = False) -> dict | None:
        """判断引用 art_…#段落 时：检查段落存在，返回段落指纹、可信度档、是否已确认和提示代码（notices）。

        未读先引（设计稿 14 D-01 至 D-03）只查 AI：人在工作台读原件不留读取记录，人的引用不提示。
        同一个 AI 在别的会话里读过也算读过；same_session=True（巡检发现、AI 复核）要求本会话读过。"""
        base, _, anchor = ref.partition("#")
        if not base.startswith("art_") or not anchor:
            return None
        art = self.ws.artifacts._artifact(base)
        base = art["id"]
        try:
            seg = self.find(art, anchor)
        except BurrowlError:
            seg = None
        if seg is None:
            raise BurrowlError("INVALID_REFERENCE",
                               "原件中没有这个段落；先用 artifact_segments 或 artifact_read 查看段落编号", {"ref": ref})
        notices = []
        part = None
        if seg["fidelity"] in LOW_FIDELITY and not seg["verified"]:
            notices.append("LOW_FIDELITY_CITATION")
            part = self._recognition_part(base, seg)
        elif not seg["verified"] and self._ai_latex(base, seg):  # AI / OCR 补的公式 LaTeX 未经确认（设计稿 04 D-06）
            notices.append("LOW_FIDELITY_CITATION")
            part = "latex"
        if actor.kind == "ai" and not self._was_read(actor, base, seg, version=art["version"],
                                                     same_session=same_session):
            notices.append("UNREAD_CITATION")
        out = {"ref": ref, "artifact_id": base, "anchor": seg["anchor"], "sha256": seg["sha256"],
               "fidelity": seg["fidelity"], "verified": seg["verified"], "unit": seg["unit"],
               "extraction_id": seg.get("extraction_id"), "notices": notices}
        if part:  # 设计稿 04 D-26：判断可信度按这一块识别的复核状态降级，而不是要求人逐块复核
            out["recognition"] = self.recognition_state(base, seg, part)
        return out

    def unverified_state(self, artifact_id: str, anchor: str) -> str | None:
        """原件当前版某段落若来自未经人确认的 OCR / AI 识别（含公式 LaTeX），返回它的复核状态
        （unchecked / ai_confirmed / ai_flagged / ai_unsure）；人已确认或不是识别文本时为 None（设计稿 10 D-14）。"""
        art = self.ws.ledger.get(artifact_id)
        if art is None:
            return None
        try:
            seg = self.find(art, anchor)
        except BurrowlError:
            return None
        if seg is None or seg["verified"]:
            return None
        if seg["fidelity"] in LOW_FIDELITY:
            return self.recognition_state(artifact_id, seg, self._recognition_part(artifact_id, seg, art))
        if self._ai_latex(artifact_id, seg, art):
            return self.recognition_state(artifact_id, seg, "latex")
        return None

    def _recognition_part(self, artifact_id: str, seg: dict, head: dict | None = None) -> str:
        """与 RecognitionReview.items 一致：带低可信度 LaTeX 的公式块按 latex 核对，其余按文字。"""
        return "latex" if self._ai_latex(artifact_id, seg, head) else "text"

    def recognition_state(self, artifact_id: str, seg: dict, part: str) -> str:
        """一块未经人确认的识别当前的复核状态：unchecked / ai_confirmed / ai_flagged / ai_unsure。"""
        check = self.ws.recognition.checks(artifact_id).get((seg["anchor"], part, seg.get("extraction_id") or ""))
        return {"confirm": "ai_confirmed", "reject": "ai_flagged", "unsure": "ai_unsure"}.get(
            check["verdict"] if check else "", "unchecked")

    def _ai_latex(self, artifact_id: str, seg: dict, head: dict | None = None) -> bool:
        """这一块的公式 LaTeX 是 AI / OCR 补的（按原件当前抽取层；head 是调用方已取到的当前版）。结果随分段一起缓存。"""
        if seg.get("block") is None:
            return False
        art = head or self.ws.ledger.get(artifact_id)
        if art is None:
            return False
        return (seg["unit"], seg["block"]) in self._entry(art).low_latex

    def _was_read(self, actor: Actor, artifact_id: str, seg: dict, *, version: int | None = None,
                  same_session: bool = False) -> bool:
        """这个读者读过被引的那一段没有：段落指纹相同，或锚点相同且读的是同一版原件（设计稿 14 D-04）。"""
        q = "SELECT data, session_id, artifact_version FROM read_versions WHERE artifact_id = ? AND actor_id = ?"
        for r in self.ws.ledger.query(q, (artifact_id, actor.id)):
            if same_session and actor.session_id and r["session_id"] and r["session_id"] != actor.session_id:
                continue
            if _covers(r, seg["sha256"], seg["anchor"], version):
                return True
        return False

    def cited_hashes(self, judgment: dict) -> list[dict]:
        """一条判断（这一版）依据的原件段落及写入时的指纹：段落指纹记在 cites 关系的限定里；
        引用读取记录时取读取记录里的段落指纹。"""
        out = []
        for r in self.ws.ledger.relations_from(judgment["id"], "cites", version=judgment.get("version")):
            ref = r["object"]
            if r["object_id"].startswith("art_") and r.get("object_anchor") and r["qualifiers"].get("sha256"):
                out.append({"ref": f"{r['object_id']}#{r['object_anchor']}", "pinned": ref, "rel": r["id"],
                            "artifact_id": r["object_id"],
                            "artifact_version": r["object_version"], "anchor": r["object_anchor"],
                            "sha256": r["qualifiers"]["sha256"], "unit": r["qualifiers"].get("unit")})
            elif r["object_id"].startswith("rd_"):
                rd = self.ws.ledger.get(ref)
                if rd:
                    anchors = rd["data"].get("anchors") or []
                    for i, sha in enumerate(rd["data"].get("segment_sha256", [])):
                        out.append({"ref": ref, "rel": r["id"], "artifact_id": rd["artifact_id"],
                                    "artifact_version": rd.get("artifact_version"),
                                    "anchor": anchors[i] if i < len(anchors) else None, "sha256": sha,
                                    "via_read": True})
        return out

    def is_cited(self, artifact_id: str) -> bool:
        """有没有判断依据过这份原件（直接引用段落或原件，或引用读过它的读取记录），设计稿 05 D-16。"""
        return bool(self.ws.ledger.query(
            "SELECT 1 FROM effective_relations WHERE predicate = 'cites' AND (object_id = ? "
            "OR object_id IN (SELECT id FROM read_versions WHERE artifact_id = ?)) LIMIT 1",
            (artifact_id, artifact_id)))

    def needs_recheck(self) -> list[dict]:
        """待复核（设计稿 01 D-13）：判断当前版依据的段落在当前抽取层里指纹已变或已消失，之后还没有人处理。

        只有人的新版本、撤回、替代或复核才让它离开列表（设计稿 04 D-09）；AI 写的关系都不算。
        AI 复核确认过的仍列出，带 ai_checked（首页"AI 已核对"分组，D-14）。"""
        out = []
        for j in self.ws.ledger.query(
                "SELECT DISTINCT subject_id AS id FROM effective_relations WHERE predicate = 'cites' "
                "AND subject_id LIKE 'jdg_%' AND (object_anchor != '' OR object_id LIKE 'rd_%')"):
            item = self.recheck_entry(j["id"])
            if item:
                out.append(item)
        return out

    def pending_recheck(self, judgment_id: str) -> bool:
        """这条判断正在待复核、且 AI 也没有核对过（设计稿 04 D-11 的 RECHECK_CITATION 用）。"""
        item = self.recheck_entry(judgment_id)
        return bool(item and not item.get("ai_checked"))

    def recheck_refs(self, judgment_id: str) -> dict[str, list[str]]:
        """按判断实际引用的条目，列出需要复核的原件段落坐标。"""
        item = self.recheck_entry(judgment_id)
        refs: dict[str, list[str]] = {}
        for part in item["changed"] if item else []:
            source = part["ref"]
            anchor = part.get("anchor")
            ref = f"{part['artifact_id']}#{anchor}" if anchor else source
            changed = refs.setdefault(source, [])
            if ref not in changed:
                changed.append(ref)
        return refs

    def recheck_entry(self, judgment_id: str) -> dict | None:
        judgment = self.ws.ledger.get(judgment_id.split("@", 1)[0])
        if judgment is None or judgment["entry_kind"] != "judgment":
            return None
        changed = []
        for c in self.cited_hashes(judgment):
            art = self.ws.ledger.get(c["artifact_id"])
            replaced = None
            # 已退役或已删除：有替代原件时按替代原件比对（设计稿 07 D-03）
            if art is None or self.ws.judgments.retirement_of(art["id"]):
                replaced = self.ws.judgments.replacement_info(c["artifact_id"])
                if replaced:
                    art = self.ws.ledger.get(replaced["new_id"])
            if art is None or (self.format(art) == "text" and not replaced):
                continue  # 文本原件不会重新抽取；新版本由"依据有变化"标记处理
            if not replaced and c.get("artifact_version") and c["artifact_version"] != art["version"]:
                continue  # 所引的是旧版原件：由"依据有变化"标记处理，不在这里比对
            current = {s["sha256"] for s in self._safe_segments(art)}
            if c["sha256"] not in current:
                at = replaced["at"] if replaced else self._unit_changed_at(art["id"], c.get("unit"))
                changed.append({**c, "changed_at": at, **({"replaced_by": art["id"]} if replaced else {})})
        if not changed:
            return None
        since = max((x["changed_at"] or "" for x in changed), default="")
        if judgment["created_at"] > since and judgment["version"] > 1 and judgment["author_kind"] == "human":
            return None  # 人在依据变化之后写了新版本
        handled = [r for r in self.ws.ledger.relations_to(judgment["id"], "supersedes") if r["created_at"] > since]
        withdrawn = self.ws.versions.state(judgment["ref"])["withdrawn"]
        withdrawal = self.ws.ledger.get(withdrawn) if withdrawn else None
        if withdrawal and withdrawal["created_at"] > since:
            handled.append(withdrawal)
        reviews = [r for r in self.ws.reviews.active_rows(judgment["id"]) if r["created_at"] > since]
        if handled or any(r["method"] == "human" and r["verdict"] in ("confirm", "reject") for r in reviews):
            return None
        ai = [r for r in reviews if r["method"] == "ai" and r["verdict"] in ("confirm", "reject")]
        return {"judgment_id": judgment["id"], "ref": judgment["ref"], "kind": judgment["kind"],
                "text": judgment["data"]["text"][:200], "changed": changed,
                **({"ai_checked": ai[-1]["id"]} if ai and ai[-1]["verdict"] == "confirm" else {})}

    def citation_issues(self) -> dict[str, list[dict]]:
        """状态检查用（读时推出，设计稿 10 D-05）：判断当前版的依据里未读先引的、引用未确认识别文本的、
        依据或佐证一条正在待复核的判断的。"""
        unread, low, recheck = [], [], []
        rows = self.ws.ledger.query(
            "SELECT r.*, j.kind AS j_kind, j.data AS j_data FROM effective_relations r JOIN judgments j "
            "ON j.id = r.subject_id AND j.version = r.subject_version WHERE r.predicate IN ('cites', 'supports') "
            "ORDER BY r.created_at DESC")
        pending: dict[str, bool] = {}
        coords = self.ws.coordinates  # 待复核、识别状态读内存图（与本服务的 SQL 版一致，tests/test_graph.py）
        reads: dict[tuple[str, str], list[dict]] = {}
        for rd in self.ws.ledger.query("SELECT artifact_id, actor_id, artifact_version, created_at, data "
                                       "FROM read_versions"):
            reads.setdefault((rd["artifact_id"], rd["actor_id"]), []).append(rd)
        chain = self._cite_chain()
        unread_by: dict[str, dict] = {}
        for r in rows:
            text = json.loads(r["j_data"])["text"][:160]
            obj = f"{r['object_id']}@{r['object_version']}" if r["object_version"] else r["object_id"]
            ref = f"{obj}#{r['object_anchor']}" if r["object_anchor"] else obj
            item = {"judgment_id": r["subject_id"], "kind": r["j_kind"], "ref": ref, "text": text}
            if r["predicate"] == "cites" and r["object_id"].startswith("art_") and r["object_anchor"]:
                if r["j_kind"] in ("conclusion", "thought"):
                    problem = self._unread_reason(self._cite_origin(r, chain), reads)
                    if problem:  # 一条判断一项，段落列在 refs 里（设计稿 14 D-06）
                        if r["subject_id"] not in unread_by:
                            unread_by[r["subject_id"]] = {**item, "refs": []}
                            unread.append(unread_by[r["subject_id"]])
                        unread_by[r["subject_id"]]["refs"].append({"ref": ref, **problem})
                if coords.unverified_state(r["object_id"], r["object_anchor"]) not in (None, "ai_confirmed"):
                    low.append(item)  # AI 已看图核对一致的不再需要人看（设计稿 04 D-26）
            if r["object_id"].startswith("jdg_"):
                if r["object_id"] not in pending:
                    pending[r["object_id"]] = coords.pending_recheck(r["object_id"])
                if pending[r["object_id"]]:
                    recheck.append(item)
        return {"unread": unread, "low": low, "recheck": recheck}

    def _cite_chain(self) -> dict[tuple, dict]:
        """判断各版本引用原件段落的关系，按 (判断, 版本, 原件, 原件版本, 锚点) 取最早写入的一条。"""
        out: dict[tuple, dict] = {}
        for r in self.ws.ledger.query(
                "SELECT subject_id, subject_version, object_id, object_version, object_anchor, asserted_by, "
                "created_at, qualifiers FROM effective_relations WHERE predicate = 'cites' "
                "AND subject_id LIKE 'jdg_%' AND object_id LIKE 'art_%' AND object_anchor IS NOT NULL "
                "ORDER BY created_at"):
            key = (r["subject_id"], r["subject_version"], r["object_id"], r["object_version"], r["object_anchor"])
            out.setdefault(key, r)
        return out

    @staticmethod
    def _cite_origin(rel: dict, chain: dict[tuple, dict]) -> dict:
        """一条引用最初由谁、在什么时候写下（设计稿 14 D-02）：判断改版时沿用的引用（同一原件版本、同一段落）
        往前一版一版找，直到某一版没有它；找到的那一条才是写引用的人。人改标题、改正文时沿用的引用不算人新写的。"""
        sid, ver = rel["subject_id"], rel["subject_version"]
        tail = (rel["object_id"], rel["object_version"], rel["object_anchor"])
        origin = chain.get((sid, ver, *tail), rel)
        while ver > 1 and (sid, ver - 1, *tail) in chain:
            ver -= 1
            origin = chain[(sid, ver, *tail)]
        return origin

    @staticmethod
    def _unread_reason(origin: dict, reads: dict[tuple[str, str], list[dict]]) -> dict | None:
        """写引用的 AI 在写之前读过被引的那一段没有（设计稿 14 D-01 至 D-05）。没问题返回 None；
        有问题返回 {reason, cited_by, cited_at}：unread 没读过，read_after 写完才读，unverifiable 无法核对。"""
        if not str(origin["asserted_by"]).startswith("ai:"):
            return None  # 人的引用不查：人在工作台读原件不留读取记录
        q = origin["qualifiers"]
        sha = (json.loads(q) if isinstance(q, str) else q or {}).get("sha256")
        info = {"cited_by": origin["asserted_by"], "cited_at": origin["created_at"]}
        if not sha:
            return {"reason": "unverifiable", **info}
        rows = [rd for rd in reads.get((origin["object_id"], origin["asserted_by"]), [])
                if _covers(rd, sha, origin["object_anchor"], origin["object_version"])]
        if any(rd["created_at"] <= origin["created_at"] for rd in rows):
            return None
        return {"reason": "read_after" if rows else "unread", **info}

    def _unit_changed_at(self, artifact_id: str, unit: str | None) -> str | None:
        rows = self._rows(artifact_id, "content", unit) if unit else self._rows(artifact_id, "content")
        return rows[-1]["created_at"] if rows else None

    def _safe_segments(self, art: dict) -> list[dict]:
        try:
            return self.segments(art)
        except BurrowlError:
            return []

    # ---------- 内部 ----------
    def _write(self, actor: Actor, art: dict, kind: str, unit: str, data: dict) -> dict:
        return self.ws.ledger.insert("extractions", "ex", {
            "artifact_id": art["id"], "artifact_sha256": art["sha256"], "kind": kind, "unit": unit,
            "actor_id": actor.id, "session_id": actor.session_id, "data": data})

    def _content(self, actor: Actor, art: dict, unit: str, *, status: str, text: str, blocks: list[dict],
                 meta: dict, method: str, fidelity: str | None, reason: str) -> dict | None:
        """写一条 content；与当前那条文本、版式和状态都相同时不写（重复提交不产生新记录）。"""
        blocks_sha = sha256_text(json.dumps(blocks, ensure_ascii=False, sort_keys=True))
        current = self.current(art["id"]).get(unit)
        if current and current["data"]["status"] == status and current["data"].get("blocks_sha256") == blocks_sha:
            return None
        return self._write(actor, art, "content", unit, {
            "status": status, "text": text, "text_sha256": sha256_text(text), "blocks": blocks,
            "blocks_sha256": blocks_sha, "meta": meta, "method": method, "fidelity": fidelity, "reason": reason})

    def _after_write(self, actor: Actor, art: dict, written: list[str]) -> dict:
        """抽取变化后：重建这份原件的索引，找出引用了已变化段落的判断并传播（D-13）。"""
        affected: list[str] = []
        marked: list[str] = []
        if written:
            self.ws.artifacts.index_artifact(art["id"])
            self.ws.linking.link_mentions(art["id"])
            current = {s["sha256"] for s in self._safe_segments(art)}
            ids = self.ws.judgments.citing(art["id"])
            for jid in ids:
                judgment = self.ws.ledger.get(jid)
                if any(c["artifact_id"] == art["id"] and c["sha256"] not in current
                       for c in self.cited_hashes(judgment)):
                    affected.append(jid)
            if affected:
                marked = self.ws.propagation.propagate(affected, reason=f"原件 {art['id']} 的抽取已变化")
            points = self._affected_points(art["id"], current)  # 设计稿 16 D-09：要点同样随段落变化
            if points:
                marked += self.ws.propagation.mark_pages(points, reason=f"原件 {art['id']} 的抽取已变化")
        return {"artifact_id": art["id"], "format": self.format(art), "written": written,
                "affected_judgments": affected, "marked": marked}

    def _affected_points(self, artifact_id: str, current: set[str]) -> list[str]:
        """引用了这份原件、而所引段落的指纹已不在当前抽取里的要点（当前版）。"""
        fw = self.ws.framework
        out = []
        for pid in self.ws.frameworks.points_citing(artifact_id):
            page = fw.page(pid)
            data = (fw.page_version(pid, page["head_version"]) or {}).get("data") or {}
            if any(c.get("sha256") and c["ref"].startswith(artifact_id) and c["sha256"] not in current
                   for c in data.get("cites") or []):
                out.append(pid)
        return out

    # ---------- 状态检查（D-05、D-12、D-13） ----------
    def status_report(self) -> dict:
        """抽取与引用的状态：未抽取或抽取失败的原件、待抽取的图片页、未读先引、引用未确认识别文本、待复核的判断。"""
        unextracted, failed, pending, outdated = [], [], [], []
        for r in self.ws.ledger.query("SELECT id FROM artifacts ORDER BY created_at"):
            art = self.ws.ledger.get(r["id"])
            fmt = self.format(art)
            if fmt in ("text", "binary"):
                continue
            manifest = self.manifest(art["id"])
            title = art["data"].get("title")
            if manifest is None:
                unextracted.append({"artifact_id": art["id"], "title": title, "format": fmt})
                continue
            if manifest["data"].get("error"):
                failed.append({"artifact_id": art["id"], "title": title, "error": manifest["data"]["error"]})
            elif self.outdated(art):
                outdated.append({"artifact_id": art["id"], "title": title, "format": fmt,
                                 "extractor_version": manifest["data"].get("extractor_version", 1)})
            if fmt in AUTO_FORMATS:
                waiting = [u["unit"] for u in self.units(art) if u["status"] == "image"]
                if waiting:
                    pending.append({"artifact_id": art["id"], "title": title, "units": waiting})
        issues = self.citation_issues()
        unread, low, recheck_cites = issues["unread"], issues["low"], issues["recheck"]
        recheck = self.ws.coordinates.needs_recheck()
        return {"unextracted": unextracted, "failed": failed, "image_pages": pending, "outdated": outdated,
                "retire_suggestions": self.retire_suggestions(), "unread_citations": unread,
                "low_fidelity_citations": low, "recheck_citations": recheck_cites,
                "needs_recheck": [r for r in recheck if not r.get("ai_checked")],
                "ai_checked_recheck": [r for r in recheck if r.get("ai_checked")]}

    def retire_suggestions(self) -> list[dict]:
        """建议退役（设计稿 02 D-15）：登记成独立原件的旧派生文本（metadata.derived_from），
        而它的源原件已经有自己的抽取层。只列出，由人确认后才写退役记录。"""
        retired = self.ws.judgments.retired_ids()
        out = []
        sql = ("SELECT id, json_extract(data, '$.metadata.derived_from') AS src FROM artifacts "
               "WHERE json_extract(data, '$.metadata.derived_from') LIKE 'art_%' ORDER BY created_at")
        for r in self.ws.ledger.query(sql):
            if r["id"] in retired or r["src"] in retired or self.manifest(r["src"]) is None:
                continue
            art, src = self.ws.ledger.get(r["id"]), self.ws.ledger.get(r["src"])
            if art is None or src is None:
                continue
            out.append({"artifact_id": r["id"], "title": art["data"].get("title"), "source_id": r["src"],
                        "source_title": src["data"].get("title"),
                        "reason": f"内容已由 {r['src']} 的抽取层取代"})
        return out

    def _now_verified(self, ref: str) -> bool:
        """这段识别现在不再需要人看：人已确认，或 AI 已看图核对一致（设计稿 04 D-26）。"""
        base, _, anchor = ref.partition("#")
        art = self.ws.ledger.get(base)
        seg = self.find(art, anchor) if art else None
        if not seg:
            return False
        if seg["verified"]:
            return True
        return self.recognition_state(base, seg, self._recognition_part(base, seg)) == "ai_confirmed"


def crop_box(block: dict) -> tuple[float, float, float, float]:
    """裁切图的范围（设计稿 05 D-22）：优先整条公式的 latex_box，四周各留块高的 15%（至少页面的 0.4%）。"""
    x, y, w, h = block.get("latex_box") or block["box"]
    m = max(0.15 * h, 0.004)
    x0, y0 = max(0.0, x - m), max(0.0, y - m)
    x1, y1 = min(1.0, x + w + m), min(1.0, y + h + m)
    return (round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4))


def _carry_latex(old: list[dict], new: list[dict]) -> list[dict]:
    """重新抽取时，文字相同的公式块保留已提交的 LaTeX（设计稿 03 D-17）。
    抽取器自己从原件结构转写的 LaTeX（Office 公式，可信度档 parsed，D-20）每次重新生成，不沿用旧的。"""
    kept = {b.get("text"): b for b in old if b.get("type") == "formula" and b.get("latex")
            and (b.get("latex_source") or {}).get("fidelity") != "parsed"}
    if not kept:
        return new
    out = []
    for b in new:
        prev = kept.get(b.get("text")) if b.get("type") == "formula" else None
        out.append({**b, "latex": prev["latex"], "latex_source": prev.get("latex_source")} if prev else b)
    return out
