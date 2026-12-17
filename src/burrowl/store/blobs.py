"""内容寻址的文件存储：blobs/sha256/<前 2 位>/<其余>（与 git-annex、DVC 的做法一致，DESIGN §3.1）。

瘦副本（设计稿 20 D-07）：复制数据目录时跳过的文件记在数据目录的 missing-blobs.json；读到它们时报
NOT_IN_COPY（"不在本副本中"），与真正丢失（NOT_FOUND）区分。
"""
import json
import os
import tempfile
from pathlib import Path

from ..core.errors import BurrowlError
from ..core.hashing import sha256_bytes

MISSING_FILE = "missing-blobs.json"


class BlobStore:
    def __init__(self, root: Path):
        self.root = root
        self._missing: tuple[tuple[int, int] | None, dict] = (None, {})

    def path(self, sha256: str) -> Path:
        return self.root / "sha256" / sha256[:2] / sha256[2:]

    def put(self, data: bytes) -> str:
        """写入并返回 sha256；同内容幂等。先写临时文件再改名，避免半写入。"""
        digest = sha256_bytes(data)
        target = self.path(digest)
        if target.exists():
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        if digest in self.not_in_copy():  # 瘦副本里补回来了：之后照常读
            self._missing = (None, {})
        return digest

    def get(self, sha256: str) -> bytes:
        try:
            return self.path(sha256).read_bytes()
        except FileNotFoundError:
            info = self.not_in_copy().get(sha256)
            if info is not None:
                raise BurrowlError("NOT_IN_COPY", "这份内容不在本副本中（复制数据目录时跳过了），"
                                   "请在来源目录里查看，或再复制一次补齐", info) from None
            raise

    def has(self, sha256: str) -> bool:
        return self.path(sha256).exists()

    def not_in_copy(self) -> dict[str, dict]:
        """瘦副本清单：sha256 → {size, reason, source}。数据目录里没有清单时为空。按文件修改时间缓存。"""
        path = self.root.parent / MISSING_FILE
        try:
            st = path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        if self._missing[0] != stamp:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            items = {m["sha256"]: {"size": m.get("size"), "reason": m.get("reason"), "source": doc.get("source")}
                     for m in doc.get("items", [])}
            self._missing = (stamp, items)
        return self._missing[1]
