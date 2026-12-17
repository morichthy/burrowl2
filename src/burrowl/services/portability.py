"""导出与导入（DESIGN §3.4）：大版本升级可以只靠它完成，不依赖内部表结构。

导出目录：
    manifest.json        格式版本、程序版本、每个文件的行数与 sha256、去掉的密钥字段、跳过的文件
    ledger/<表>.jsonl    账本各表，一行一条
    framework/<表>.jsonl 框架各表
    blobs/               受管原件等内容（可以跳过大文件，记进 missing-blobs.json，设计稿 20 D-07）
    config.json          设置，去掉密钥类字段（设计稿 20 D-10）
    undo/                撤销的恢复包（设计稿 20 D-10）
    vault/<slug>.md      框架页的当前版本，Markdown + YAML frontmatter（与 Obsidian 兼容）

导出能续传：目标里留着 .burrowl-export-partial 时可以对非空目录再导出一次，blobs 只补缺的（设计稿 20 D-11）。
"""
import json
import shutil
from pathlib import Path

from .. import FORMAT_VERSION, __version__
from ..core.clock import now
from ..core.errors import BurrowlError
from ..core.hashing import sha256_file
from ..store.blobs import MISSING_FILE
from ..store.db import transaction
from ..store.filecopy import Progress, blobs_in, copy_file, copy_tree

# 账本按基表导出：条目的全部版本、关系、处置（设计稿 10）
LEDGER_TABLES = ("artifact_versions", "event_versions", "record_versions", "read_versions", "judgment_versions",
                 "relations", "entry_objects", "version_states", "extractions", "reviews", "replacements",
                 "artifact_policies", "judgment_titles")
FRAMEWORK_TABLES = ("entities", "aliases", "pages", "page_versions", "edges", "derivation_inputs", "decisions",
                    "agent_runs", "inspections")
# 导出时从 config.json 去掉的密钥类字段（组, 键）：导出目录常被交给别人（设计稿 20 D-10）
SECRET_FIELDS = (("models", "llm_key"), ("viewer", "onlyoffice_secret"))
EXPORT_MARKER = ".burrowl-export-partial"


def strip_secrets(config: dict) -> tuple[dict, list[str]]:
    """去掉密钥类字段，返回（新配置，去掉了哪些"组.键"）。空值不算。"""
    out = json.loads(json.dumps(config))
    removed = []
    for group, key in SECRET_FIELDS:
        if isinstance(out.get(group), dict) and out[group].get(key):
            out[group][key] = ""
            removed.append(f"{group}.{key}")
    return out, removed


class Portability:
    def __init__(self, ws):
        self.ws = ws

    def export(self, target: str, *, skip_over_mb: float | None = None, progress: Progress | None = None) -> dict:
        out = Path(target).expanduser().resolve()
        if out.exists() and any(out.iterdir()) and not (out / EXPORT_MARKER).exists():
            raise BurrowlError("CONFLICT", "导出目录必须为空（或是上次没导出完的目录）", {"path": str(out)})
        p = progress or Progress("export", str(out))
        out.mkdir(parents=True, exist_ok=True)
        (out / EXPORT_MARKER).write_text(now(), encoding="utf-8")
        files: dict[str, dict] = {}
        p.update(force=True, phase="账本与框架")
        for folder, conn, tables in (("ledger", self.ws.ledger_db, LEDGER_TABLES),
                                     ("framework", self.ws.framework_db, FRAMEWORK_TABLES)):
            (out / folder).mkdir(parents=True, exist_ok=True)
            for table in tables:
                path = out / folder / f"{table}.jsonl"
                count = 0
                with self.ws.lock, path.open("w", encoding="utf-8", newline="\n") as f:
                    for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                        f.write(json.dumps(dict(r), ensure_ascii=False) + "\n")
                        count += 1
                files[f"{folder}/{table}.jsonl"] = {"rows": count, "sha256": sha256_file(path)}
        # blobs：逐个复制、有进度、已有的跳过；超过上限的记进清单（设计稿 20 D-07、D-11）
        limit = None if skip_over_mb is None else int(skip_over_mb * 1024 * 1024)
        have = {sha for sha, _, _ in blobs_in(out / "blobs")}
        todo, skipped = [], []
        for sha, path, size in blobs_in(self.ws.blobs.root):
            if limit is not None and size > limit:
                skipped.append({"sha256": sha, "size": size, "reason": "skip_over_mb"})
            elif sha not in have:
                todo.append((sha, path, size))
        p.update(force=True, phase="blobs", bytes_total=sum(s for _, _, s in todo), files_total=len(todo))
        for sha, path, _ in todo:
            copy_file(path, out / "blobs" / "sha256" / sha[:2] / sha[2:], p)
            p.add(files=1)
        known_missing = list(self.ws.blobs.not_in_copy())  # 本目录自己就是瘦副本时，缺的照样列出
        skipped += [{"sha256": s, "size": m.get("size"), "reason": m.get("reason") or "not_in_source"}
                    for s, m in self.ws.blobs.not_in_copy().items() if s not in {x["sha256"] for x in skipped}]
        if skipped:
            (out / MISSING_FILE).write_text(json.dumps({"source": str(self.ws.root), "written_at": now(),
                                                        "items": skipped}, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
        else:
            (out / MISSING_FILE).unlink(missing_ok=True)
        p.update(force=True, phase="设置与恢复包")
        config, removed = strip_secrets(self.ws.config)
        (out / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        copy_tree(self.ws.root / "undo", out / "undo", p)
        vault = out / "vault"
        if vault.exists():
            shutil.rmtree(vault)
        vault.mkdir()
        with self.ws.lock:
            for page in self.ws.framework.pages():
                view = self.ws.frameworks.page_get(page["id"])
                front = {"id": page["id"], "type": page["type"], "title": page["title"], "version": view["version"],
                         "review": page["review"], "freshness": page["freshness"], "subject": page["subject_id"],
                         "inputs": view["inputs"]}
                yaml = "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in front.items())
                (vault / f"{page['slug']}.md").write_text(f"---\n{yaml}\n---\n\n{view['body']}\n", encoding="utf-8")
        manifest = {"format": "burrowl-export", "format_version": FORMAT_VERSION, "program_version": __version__,
                    "exported_at": now(), "files": files, "secrets_removed": removed,
                    "blobs_skipped": len(skipped), "blobs_skipped_known": len(known_missing),
                    "skip_over_mb": skip_over_mb}
        (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / EXPORT_MARKER).unlink(missing_ok=True)
        return manifest

    def import_(self, source: str, *, progress: Progress | None = None, background_index: bool = False) -> dict:
        """导入到空的工作区。旧格式版本的导出必须仍可导入（只增不改）。
        background_index：索引在后台重建（工作台用，进度在状态栏），否则同步重建。"""
        src = Path(source).expanduser().resolve()
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format") != "burrowl-export":
            raise BurrowlError("INVALID_ARGUMENT", "不是 burrowl 导出目录", {"path": str(src)})
        if manifest["format_version"] > FORMAT_VERSION:
            raise BurrowlError("CONFLICT", "导出来自更新的版本，请先升级程序",
                               {"format_version": manifest["format_version"]})
        if self.ws.ledger.query("SELECT id FROM artifacts LIMIT 1") or self.ws.ledger.query(
                "SELECT id FROM judgments LIMIT 1"):
            raise BurrowlError("CONFLICT", "只能导入到空的工作区")
        p = progress or Progress("import", str(src))
        p.update(force=True, phase="账本与框架")
        counts = {}
        for folder, conn, tables in (("ledger", self.ws.ledger_db, LEDGER_TABLES),
                                     ("framework", self.ws.framework_db, FRAMEWORK_TABLES)):
            with self.ws.lock, transaction(conn):
                for table in tables:
                    path = src / folder / f"{table}.jsonl"
                    if not path.exists():
                        continue
                    columns = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                    n = 0
                    for line in path.read_text(encoding="utf-8").splitlines():
                        item = {k: v for k, v in json.loads(line).items() if k in columns}
                        conn.execute(f"INSERT INTO {table} ({','.join(item)}) VALUES ({','.join('?' * len(item))})",
                                     list(item.values()))
                        n += 1
                    counts[f"{folder}/{table}"] = n
        todo = [(sha, path, size) for sha, path, size in blobs_in(src / "blobs") if not self.ws.blobs.has(sha)]
        p.update(force=True, phase="blobs", bytes_total=sum(s for _, _, s in todo), files_total=len(todo))
        for sha, path, _ in todo:
            copy_file(path, self.ws.blobs.path(sha), p)
            p.add(files=1)
        if (src / MISSING_FILE).exists():
            shutil.copy2(src / MISSING_FILE, self.ws.root / MISSING_FILE)
        p.update(force=True, phase="设置与恢复包")
        copy_tree(src / "undo", self.ws.root / "undo", p)
        secrets = list(manifest.get("secrets_removed") or [])
        if (src / "config.json").exists():  # 设置（设计稿 20 D-10）：导出里没有密钥，本目录原有的密钥保留
            incoming = json.loads((src / "config.json").read_text(encoding="utf-8"))
            for group, key in SECRET_FIELDS:
                if isinstance(incoming.get(group), dict) and not incoming[group].get(key):
                    incoming[group].pop(key, None)
            with self.ws.lock:
                self.ws.save_config(incoming)
        counts["secrets_to_refill"] = secrets
        p.update(force=True, phase="索引")
        if background_index:
            counts["index"] = self.ws.start_rebuild("导入")
        else:
            with self.ws.lock:
                counts["index"] = self.ws.rebuild_index()
        return counts
