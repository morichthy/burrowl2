"""数据目录的文件复制工具（设计稿 20）：带进度与取消的逐个复制、增量目录复制、SQLite 在线备份、blobs 遍历。

复制、导出、导入共用；进度只在本进程内存里，由调用方（services/transfer.py）挂在后台任务上。
"""
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

_CHUNK = 1024 * 1024


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Cancelled(Exception):
    """人在工作台点了取消。已复制的保留，下次续传。"""


class Progress:
    """一次任务的进度快照：阶段、字节、文件数、速度。只在本进程内存里，供状态栏轮询。"""

    def __init__(self, kind: str, target: str, on_change: Callable[[dict], None] | None = None,
                 min_interval: float = 0.5):
        self.state = {"kind": kind, "target": target, "state": "running", "phase": "准备", "bytes_done": 0,
                      "bytes_total": 0, "files_done": 0, "files_total": 0, "started_at": _now(),
                      "finished_at": None, "error": None, "result": None}
        self._t0 = time.monotonic()
        self.cancel = threading.Event()
        self._on_change = on_change
        self._last_emit = 0.0
        self._min_interval = min_interval

    def update(self, force: bool = False, **kw) -> None:
        self.state.update(kw)
        elapsed = max(time.monotonic() - self._t0, 0.001)
        self.state["speed"] = int(self.state["bytes_done"] / elapsed)
        if self.cancel.is_set():
            raise Cancelled()
        if self._on_change and (force or time.monotonic() - self._last_emit >= self._min_interval):
            self._last_emit = time.monotonic()
            self._on_change(dict(self.state))

    def add(self, nbytes: int = 0, files: int = 0) -> None:
        self.update(bytes_done=self.state["bytes_done"] + nbytes, files_done=self.state["files_done"] + files)



def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def fmt_mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def tree_size(root: Path) -> int:
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) if root.exists() else 0


def blobs_in(root: Path):
    """(sha256, 路径, 大小)：blobs/sha256/ab/cdef… 下的每个文件。临时文件（名字不是 62 位十六进制）不算。"""
    base = root / "sha256"
    if not base.exists():
        return
    for d in sorted(base.iterdir()):
        if not d.is_dir() or len(d.name) != 2:
            continue
        for f in sorted(d.iterdir()):
            if f.is_file() and len(f.name) == 62 and all(c in "0123456789abcdef" for c in f.name):
                yield d.name + f.name, f, f.stat().st_size


def copy_file(src: Path, dst: Path, p: Progress) -> None:
    """先写临时文件再改名：中断后目标里不会留下半个文件（D-03）。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    try:
        with src.open("rb") as fi, tmp.open("wb") as fo:
            while chunk := fi.read(_CHUNK):
                fo.write(chunk)
                p.add(len(chunk))
        shutil.copystat(src, tmp)
        tmp.replace(dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def copy_tree(src: Path, dst: Path, p: Progress, skip: Callable[[Path], bool] | None = None) -> None:
    """增量复制一个目录：目标里已有、大小相同的跳过。"""
    if not src.exists():
        return
    for f in sorted(src.rglob("*")):
        if not f.is_file() or (skip and skip(f)):
            continue
        target = dst / f.relative_to(src)
        if target.exists() and target.stat().st_size == f.stat().st_size:
            continue
        copy_file(f, target, p)


def backup_db(src: Path, dst: Path) -> dict:
    """SQLite 在线备份：读的是一个一致的快照，WAL 里已提交的内容都在。目标先写临时文件再改名。"""
    tmp = dst.with_name(dst.name + ".part")
    tmp.unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(tmp)
        try:
            source.backup(target)
            pages = target.execute("PRAGMA page_count").fetchone()[0]
        finally:
            target.close()
    finally:
        source.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{dst}{suffix}").unlink(missing_ok=True)
    tmp.replace(dst)
    return {"bytes": dst.stat().st_size, "pages": pages}
