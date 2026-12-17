"""数据目录迁移（设计稿 20）：复制整个数据目录、瘦副本与补齐、后台进度、blob 完整性、路径映射的预览。

- 复制（`copy`）：三个库用 SQLite 在线备份接口复制，顺序框架 → 账本 → 索引（框架引用账本，账本后复制就一定包含
  框架引用的条目，D-02）；blobs 在库之后按 sha256 增量复制（先写临时文件再改名，中断后再跑一次就是续传，D-03）；
  连同 config.json、checks.json、undo/、runs/（不含旧路径的 mcp.json）。不复制 cache/。
- 瘦副本（D-07）：跳过超过 N MB 的 blob，记进副本的 missing-blobs.json；读到时报 NOT_IN_COPY（store/blobs.py）。
  对同一目标不带跳过条件再复制一次就是补齐（D-08）。
- 后台任务（D-04）：复制、导出、导入在工作台进程的线程里执行，进度只在本进程内存里；重新执行即从已完成处续传。
  复制不取数据目录的锁：在线备份用独立连接，blobs 不会改写。
- 不写账本（I1）：复制与导出不是账本事件。
"""
import json
import re
import shutil
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .. import FORMAT_VERSION, __version__
from ..core.errors import BurrowlError
from ..core.hashing import sha256_file
from ..core.paths import map_path
from ..store.blobs import MISSING_FILE
from ..store.filecopy import (
    Cancelled,
    Progress,
    backup_db,
    blobs_in,
    copy_file,
    copy_tree,
    file_size,
    fmt_mb,
    tree_size,
)

COPY_MARKER = ".burrowl-copy-partial"  # 复制没完成时留在目标目录里：有它才允许对非空目录续传
REPORT_FILE = "copy-report.json"
DATABASES = ("framework.sqlite", "ledger.sqlite", "index.sqlite")  # 按引用方向：框架 → 账本 → 索引（D-02）
SIDE_FILES = ("config.json", "checks.json")
_SHA = re.compile(r"\b[0-9a-f]{64}\b")
_CHUNK = 1024 * 1024


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class TransferService:
    def __init__(self, ws):
        self.ws = ws
        self._job: Progress | None = None
        self._thread: threading.Thread | None = None
        self._guard = threading.Lock()

    # ---------- 后台任务（D-04） ----------
    def start(self, kind: str, target: str, fn: Callable[[Progress], dict]) -> dict:
        """在后台线程里执行一次复制、导出或导入。同一时间每个数据目录只做一件。"""
        with self._guard:
            if self._job and self._job.state["state"] == "running":
                raise BurrowlError("CONFLICT", "已有一项复制、导出或导入在进行", {"current": self.status()})
            job = Progress(kind, target)
            self._job = job

            def run():
                try:
                    job.state["result"] = fn(job)
                    # 总量是开始时的估计；完成时以实际为准，不显示"420 KB / 423 KB · 完成"
                    job.update(force=True, state="done", phase="完成", finished_at=_now(),
                               bytes_total=job.state["bytes_done"], files_total=job.state["files_done"])
                except Cancelled:
                    job.state.update(state="cancelled", phase="已取消", finished_at=_now())
                except Exception as exc:  # noqa: BLE001 —— 后台线程的异常记在状态里，状态栏能看到
                    msg = exc.message if isinstance(exc, BurrowlError) else f"{type(exc).__name__}: {exc}"
                    job.state.update(state="failed", finished_at=_now(), error=msg)

            self._thread = threading.Thread(target=run, name=f"burrowl-{kind}", daemon=True)
            self._thread.start()
        return self.status()

    def status(self) -> dict | None:
        """本进程里最近一次复制、导出或导入的进度；没有时为 None。"""
        job = self._job
        return None if job is None else dict(job.state)

    def cancel(self) -> dict | None:
        job = self._job
        if job and job.state["state"] == "running":
            job.cancel.set()
        return self.status()

    def wait(self, timeout: float | None = None) -> dict | None:
        """等后台任务结束（测试、命令行用）。"""
        if self._thread is not None:
            self._thread.join(timeout)
        return self.status()

    # ---------- 复制数据目录（D-01 至 D-05） ----------
    def check_target(self, target: str) -> Path:
        """目标必须是空目录、不存在的目录，或上次没复制完的目录（带标记）；不能是数据目录自己或在它里面。"""
        out = Path(target).expanduser()
        if not out.is_absolute():
            raise BurrowlError("INVALID_ARGUMENT", "请填写绝对路径", {"target": target})
        out = out.resolve()
        src = self.ws.root
        if out == src or src in out.parents:
            raise BurrowlError("INVALID_ARGUMENT", "目标不能是当前数据目录或它里面的目录", {"target": str(out)})
        if out.exists():
            if not out.is_dir():
                raise BurrowlError("INVALID_ARGUMENT", "目标不是目录", {"target": str(out)})
            if any(out.iterdir()) and not (out / COPY_MARKER).exists() and not (out / MISSING_FILE).exists():
                raise BurrowlError("CONFLICT", "目标目录必须为空（或是上次没复制完、瘦副本的目录）",
                                   {"target": str(out)})
        return out

    def plan(self, skip_over_mb: float | None = None, include_index: bool = True) -> dict:
        """复制前估算：各部分大小与将跳过的 blob（不复制任何东西）。"""
        dbs = [n for n in DATABASES if include_index or n != "index.sqlite"]
        db_bytes = sum(file_size(self.ws.root / n) + file_size(self.ws.root / f"{n}-wal") for n in dbs)
        blobs, skipped = [], []
        limit = None if skip_over_mb is None else int(skip_over_mb * 1024 * 1024)
        for sha, path, size in self._source_blobs():
            (skipped if limit is not None and size > limit else blobs).append((sha, path, size))
        other = sum(tree_size(self.ws.root / d) for d in ("undo", "runs")) + sum(
            file_size(self.ws.root / f) for f in SIDE_FILES)
        return {"databases": dbs, "db_bytes": db_bytes, "blob_count": len(blobs),
                "blob_bytes": sum(s for _, _, s in blobs), "skipped_count": len(skipped),
                "skipped_bytes": sum(s for _, _, s in skipped), "other_bytes": other,
                "_blobs": blobs, "_skipped": skipped}

    def copy(self, target: str, *, skip_over_mb: float | None = None, include_index: bool = True,
             verify: str = "all", progress: Progress | None = None) -> dict:
        """把当前数据目录复制到 target（D-01）。返回复制报告，同时写进目标的 copy-report.json。"""
        if verify not in ("all", "sample", "none"):
            raise BurrowlError("INVALID_ARGUMENT", "verify 取 all / sample / none", {"verify": verify})
        out = self.check_target(target)
        p = progress or Progress("copy", str(out))
        plan = self.plan(skip_over_mb, include_index)
        have = {sha for sha, _, _ in blobs_in(out / "blobs")} if (out / "blobs").exists() else set()
        todo = [b for b in plan["_blobs"] if b[0] not in have]
        need = plan["db_bytes"] + sum(s for _, _, s in todo) + plan["other_bytes"]
        out.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(out).free
        if free < need:
            raise BurrowlError("CONFLICT", f"目标磁盘剩余空间不够：还差 {fmt_mb(need - free)}",
                               {"need_bytes": need, "free_bytes": free})
        (out / COPY_MARKER).write_text(json.dumps({"source": str(self.ws.root), "started_at": _now()}),
                                       encoding="utf-8")
        p.update(force=True, bytes_total=need, files_total=len(plan["databases"]) + len(todo))
        counts: dict[str, dict] = {}
        for name in plan["databases"]:  # D-02：在线备份，工作台运行中也一致
            p.update(force=True, phase=f"数据库 {name}")
            counts[name] = backup_db(self.ws.root / name, out / name)
            p.add(file_size(self.ws.root / name), files=1)
        if not include_index:
            for suffix in ("", "-wal", "-shm"):
                (out / f"index.sqlite{suffix}").unlink(missing_ok=True)
        # D-03：库之后再列一次 blobs——复制库期间新写入的文件也要带上（库里引用的文件一定在这时已经存在）
        plan = self.plan(skip_over_mb, include_index)
        todo = [b for b in plan["_blobs"] if b[0] not in have]
        p.update(force=True, phase="blobs", bytes_total=p.state["bytes_done"] + sum(s for _, _, s in todo)
                 + plan["other_bytes"], files_total=p.state["files_done"] + len(todo))
        for sha, path, _ in todo:  # 增量、可续传
            copy_file(path, out / "blobs" / "sha256" / sha[:2] / sha[2:], p)
            p.add(files=1)
        p.update(force=True, phase="设置与恢复包")
        for name in SIDE_FILES:
            if (self.ws.root / name).exists():
                shutil.copy2(self.ws.root / name, out / name)
        copy_tree(self.ws.root / "undo", out / "undo", p)
        copy_tree(self.ws.root / "runs", out / "runs", p, skip=lambda f: f.name == "mcp.json")
        missing = self._write_missing(out, plan["_skipped"])
        p.update(force=True, phase="核对")
        check = self.verify_copy(out, mode=verify, progress=p)
        report = {"source": str(self.ws.root), "target": str(out), "program_version": __version__,
                  "format_version": FORMAT_VERSION, "started_at": p.state["started_at"], "finished_at": _now(),
                  "databases": counts, "include_index": include_index,
                  "blobs": {"copied": len(todo), "already_there": len(plan["_blobs"]) - len(todo),
                            "skipped": len(missing), "skipped_bytes": sum(m["size"] for m in missing),
                            "skip_over_mb": skip_over_mb},
                  "verify": check}
        (out / REPORT_FILE).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if check["ok"]:
            (out / COPY_MARKER).unlink(missing_ok=True)
        return report

    def _write_missing(self, out: Path, skipped: list[tuple[str, Path, int]]) -> list[dict]:
        """瘦副本的清单（D-07）：这次跳过的，加上以前跳过、这次仍不在目标里的；补齐后清单为空就删掉。"""
        path = out / MISSING_FILE
        old = {}
        if path.exists():
            old = {m["sha256"]: m for m in json.loads(path.read_text(encoding="utf-8")).get("items", [])}
        items = {sha: {"sha256": sha, "size": size, "reason": "skip_over_mb"} for sha, _, size in skipped}
        for sha, m in old.items():
            if sha not in items and not (out / "blobs" / "sha256" / sha[:2] / sha[2:]).exists():
                items[sha] = m
        if not items:
            path.unlink(missing_ok=True)
            return []
        path.write_text(json.dumps({"source": str(self.ws.root), "written_at": _now(),
                                    "items": sorted(items.values(), key=lambda m: m["sha256"])},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        return list(items.values())

    def verify_copy(self, out: Path, *, mode: str = "all", progress: Progress | None = None) -> dict:
        """复制后的核对（D-05）：库能打开、格式版本一致、quick_check 通过；账本引用的 blob 都在（清单里的除外）；
        blob 的 sha256 与文件名一致（all 全部 / sample 每 20 个抽 1 个 / none 不算）。"""
        problems: list[str] = []
        for name in DATABASES:
            path = out / name
            if not path.exists():
                if name != "index.sqlite":
                    problems.append(f"{name} 不存在")
                continue
            # 普通连接（不写任何东西）：只读连接关闭时删不掉 -wal / -shm，副本里会留下两个空文件
            conn = sqlite3.connect(path)
            try:
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    problems.append(f"{name} 未通过 quick_check")
                if name == "ledger.sqlite":
                    row = conn.execute("SELECT value FROM meta WHERE key = 'format_version'").fetchone()
                    if not row or int(row[0]) != FORMAT_VERSION:
                        problems.append("账本的格式版本与来源不一致")
            finally:
                conn.close()
        missing = _missing_set(out)
        referenced = referenced_blobs(out / "ledger.sqlite") if (out / "ledger.sqlite").exists() else set()
        store = out / "blobs" / "sha256"
        lost = sorted(s for s in referenced if s not in missing and not (store / s[:2] / s[2:]).exists())
        if lost:
            problems.append(f"账本引用的 {len(lost)} 个文件不在副本里（来源里也没有）")
        bad = []
        if mode != "none":
            for i, (sha, path, _) in enumerate(blobs_in(out / "blobs")):
                if mode == "sample" and i % 20:
                    continue
                if sha256_file(path) != sha:
                    bad.append(sha)
                if progress:
                    progress.update()
        if bad:
            problems.append(f"{len(bad)} 个文件的内容与文件名的 sha256 不一致")
        return {"ok": not problems, "mode": mode, "problems": problems, "lost": lost[:50], "corrupt": bad[:50],
                "missing_listed": len(missing)}

    # ---------- blob 完整性（D-09） ----------
    def blob_audit(self) -> dict:
        """当前数据目录的文件完整性：账本引用、却不在 blobs/ 的文件。瘦副本清单里的不算丢失，单独计数。"""
        referenced = referenced_blobs(self.ws.root / "ledger.sqlite", conn=self.ws.ledger_db)
        missing = _missing_set(self.ws.root)
        absent = [s for s in referenced if not self.ws.blobs.path(s).exists()]
        lost = sorted(s for s in absent if s not in missing)
        return {"referenced": len(referenced), "not_in_copy": sum(s in missing for s in absent),
                "lost": len(lost), "lost_items": lost[:50], "checked_at": _now()}

    def _source_blobs(self):
        return blobs_in(self.ws.blobs.root)

    # ---------- 后台入口：先同步检查参数，出错立即返回；通过后才进后台（D-04、D-11、D-12） ----------
    def start_copy(self, target: str, *, skip_over_mb: float | None = None, include_index: bool = True,
                   verify: str = "all") -> dict:
        out = self.check_target(target)
        if verify not in ("all", "sample", "none"):
            raise BurrowlError("INVALID_ARGUMENT", "verify 取 all / sample / none", {"verify": verify})
        return self.start("copy", str(out), lambda p: self.copy(str(out), skip_over_mb=skip_over_mb,
                                                                 include_index=include_index, verify=verify,
                                                                 progress=p))

    def start_export(self, target: str, *, skip_over_mb: float | None = None) -> dict:
        return self.start("export", target,
                          lambda p: self.ws.portability.export(target, skip_over_mb=skip_over_mb, progress=p))

    def start_import(self, source: str) -> dict:
        return self.start("import", source,
                          lambda p: self.ws.portability.import_(source, progress=p, background_index=True))

    # ---------- 路径映射（D-14、D-15） ----------
    def path_map_preview(self, rules: list[dict]) -> dict:
        """按给出的映射核对外部原件：映射后找得到几份、指纹一致几份。不保存任何东西。"""
        clean = validate_path_map(rules)
        with self.ws.lock:
            arts = self.ws.source_check._targets()
        items, affected, found, same = [], 0, 0, 0
        for art in arts:
            recorded = art["data"].get("path", "")
            mapped = map_path(recorded, clean)
            if str(mapped) == str(Path(recorded)):
                continue
            affected += 1
            exists = mapped.is_file()
            ok = exists and mapped.stat().st_size == art["data"].get("size") and sha256_file(mapped) == art["sha256"]
            found += exists
            same += ok
            if len(items) < 200:
                items.append({"artifact_id": art["id"], "title": art["data"].get("title"), "path": recorded,
                              "mapped_path": str(mapped), "exists": exists, "same": ok})
        return {"rules": clean, "affected": affected, "found": found, "same": same, "items": items}

    def path_map_set(self, rules: list[dict]) -> dict:
        clean = validate_path_map(rules)
        with self.ws.lock:
            self.ws.save_config({"path_map": clean})
        return {"path_map": clean}


def validate_path_map(rules: list[dict]) -> list[dict]:
    """映射规则：每条 {from, to}，都是绝对路径、互不相同；去掉首尾空白。"""
    if not isinstance(rules, list):
        raise BurrowlError("INVALID_ARGUMENT", "path_map 是 [{from, to}] 列表")
    out, seen = [], set()
    for i, rule in enumerate(rules):
        src = str((rule or {}).get("from") or "").strip()
        dst = str((rule or {}).get("to") or "").strip()
        if not src or not dst:
            raise BurrowlError("INVALID_ARGUMENT", f"第 {i + 1} 条映射缺少 from 或 to")
        if not (Path(src).is_absolute() and Path(dst).is_absolute()):
            raise BurrowlError("INVALID_ARGUMENT", f"第 {i + 1} 条映射要写绝对路径", {"from": src, "to": dst})
        key = src.replace("\\", "/").rstrip("/").lower()
        if key in seen:
            raise BurrowlError("INVALID_ARGUMENT", f"第 {i + 1} 条映射的旧前缀重复", {"from": src})
        seen.add(key)
        out.append({"from": src, "to": dst})
    return out


# ---------- 账本引用的 blob ----------
# 账本数据里指向 blobs 的字段：过程日志的长输出、页面快照、上下文文件快照；抽取块里的嵌入图片（type=image）。
# 别的 sha256（段落指纹、外部文件指纹）不在 blobs 里，不能按"出现了 64 位十六进制"一概算作引用。
BLOB_KEYS = ("output_sha256", "pdf_sha256", "snapshot")


def referenced_blobs(ledger_path: Path, conn: sqlite3.Connection | None = None) -> set[str]:
    """账本引用、应当在 blobs/ 里的文件：受管原件的内容，加上 BLOB_KEYS 字段与抽取里的嵌入图片。"""
    own = conn is None
    if own:  # 普通连接、只读查询：关闭时清掉 -wal / -shm（见 verify_copy）
        conn = sqlite3.connect(ledger_path)
    try:
        out = {r[0] for r in conn.execute("SELECT sha256 FROM artifact_versions WHERE storage = 'managed'")}
        for table in ("extractions", "event_versions"):
            for (data,) in conn.execute(f"SELECT data FROM {table}"):
                if data and _SHA.search(data):
                    _collect(json.loads(data), out)
    finally:
        if own:
            conn.close()
    return out


def _collect(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in BLOB_KEYS and isinstance(value, str) and _SHA.fullmatch(value):
                out.add(value)
            else:
                _collect(value, out)
        if node.get("type") == "image" and isinstance(node.get("sha256"), str):
            out.add(node["sha256"])
    elif isinstance(node, list):
        for item in node:
            _collect(item, out)


def _missing_set(root: Path) -> set[str]:
    path = root / MISSING_FILE
    if not path.exists():
        return set()
    return {m["sha256"] for m in json.loads(path.read_text(encoding="utf-8")).get("items", [])}


