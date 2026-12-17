"""路径映射（设计稿 20 D-14）：账本里记的外部绝对路径 → 现在磁盘上的位置。纯函数，不访问磁盘。"""
import os
from pathlib import Path


def _norm(p: str) -> str:
    s = str(p).replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


def map_path(path: str | Path, rules: list[dict]) -> Path:
    """按最长前缀匹配替换路径前缀；只在路径分隔处匹配（D:/a 不会命中 D:/ab）。Windows 上不分大小写与斜杠方向。"""
    raw = str(path)
    key = _norm(raw)
    best = None
    for rule in rules:
        src, dst = str(rule.get("from") or ""), str(rule.get("to") or "")
        if not src or not dst:
            continue
        k = _norm(src)
        if (key == k or key.startswith(k + "/")) and (best is None or len(k) > len(_norm(best[0]))):
            best = (src, dst)
    if best is None:
        return Path(raw)
    rest = raw.replace("\\", "/")[len(_norm(best[0])):].lstrip("/")
    return Path(best[1]) / rest if rest else Path(best[1])
