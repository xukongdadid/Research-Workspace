from __future__ import annotations

import csv
from contextlib import closing
import json
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from youth_research.application.common_service import file_info
from youth_research.application.life_vault_service import (
    excluded_attachment_parents, LifeVaultService, PRIVATE_TABLES, private_entities, private_entity_ids,
    private_search_entities, purge_life_rows, scrub_snapshot_dependents,
    table_names, vault_enabled,
)
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.health import check_database_health
from youth_research.infrastructure.database.migration_runner import MigrationRunner


@dataclass(frozen=True)
class BackupValidationResult:
    valid: bool
    errors: list[str]
    manifest: dict[str, Any] | None


@dataclass(frozen=True)
class RestoreResult:
    restored_database_path: Path
    pre_restore_backup_path: Path | None


class MigrationBlockedError(RuntimeError):
    def __init__(self, message: str, backup_path: Path) -> None:
        super().__init__(message)
        self.backup_path = backup_path
        self.block_main_window = True


class BackupService:
    def __init__(
        self,
        connection_manager: ConnectionManager,
        backup_root: Path | None = None,
        include_roots: dict[str, Path] | None = None,
        *,
        life_vault: LifeVaultService | None = None,
    ) -> None:
        self.connection_manager = connection_manager
        self.backup_root = backup_root or Path.cwd() / "data" / "backups"
        self.include_roots = include_roots or {}
        self.life_vault = life_vault

    def _is_vault_path(self, path, database_path=None):
        base = Path(database_path or self.connection_manager.path_string).resolve().parent.parent
        resolved = path.resolve()
        return (resolved.is_relative_to(base / "life") or
                resolved.is_relative_to(base / "private"))

    def create_backup(
        self,
        *,
        user_id: str,
        backup_type: str = "manual",
        backup_path: Path | None = None,
        progress=None,
        scope: str | None = None,
    ) -> Path:
        if backup_type not in {"manual", "pre_upgrade", "pre_restore", "automatic_future"}:
            raise ValidationError("备份类型无效")
        if scope is None:
            with self.connection_manager.read_connection() as conn:
                scope = "research" if vault_enabled(conn, user_id) else "full_legacy"
        if scope not in {"research", "full_legacy"}:
            raise ValidationError("Invalid backup scope")
        self.backup_root.mkdir(parents=True, exist_ok=True)
        backup_path = backup_path or self.backup_root / f"youth_research_{backup_type}_{_stamp()}_{uuid4().hex[:8]}.zip"
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        destination = backup_path
        if destination.exists():
            raise ValidationError('备份目标已存在，请使用新文件名')
        backup_path = destination.with_name(destination.name + '.' + uuid4().hex + '.partial')
        try:
            entries: list[dict[str, Any]] = []
            with tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                db_snapshot = tmp_dir / "youth_research.sqlite3"
                excluded_paths = self._snapshot_database(db_snapshot, scope=scope)
                if scope == "research":
                    vault = self.life_vault or LifeVaultService(self.connection_manager, user_id)
                    excluded_paths.update(vault.pending_plaintext_paths())
                payloads: list[tuple[str, Path | bytes]] = [("database/youth_research.sqlite3", db_snapshot)]
                payloads.append(("metadata/settings.json", self._settings_json(user_id)))
                payloads.append(("metadata/templates.json", self._templates_json(user_id, scope=scope)))
                for label, root in self.include_roots.items():
                    if root.exists():
                        for file_path in sorted(path for path in root.rglob("*") if path.is_file()):
                            if (self._is_vault_path(file_path) or label == "life"
                                    or file_path.resolve() in excluded_paths):
                                continue
                            if scope == "research" and label == "settings" and (
                                "reader-drafts" in file_path.relative_to(root).parts[:-1]
                            ):
                                continue
                            rel = file_path.relative_to(root).as_posix()
                            payloads.append((f"files/{_safe_label(label)}/{rel}", file_path))
                with zipfile.ZipFile(backup_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    import hashlib
                    import io
                    for index, (archive_name, payload) in enumerate(payloads):
                        if progress:
                            progress(index,len(payloads),archive_name)
                        digest = hashlib.sha256()
                        size = 0
                        with (io.BytesIO(payload) if isinstance(payload,bytes) else payload.open('rb')) as source, archive.open(archive_name,'w',force_zip64=True) as target:
                            while chunk := source.read(1024*1024):
                                if progress:
                                    progress(index,len(payloads),archive_name)
                                target.write(chunk)
                                digest.update(chunk)
                                size += len(chunk)
                        entries.append({'path':archive_name,'sha256':digest.hexdigest(),'size':size})
                    manifest = {
                        "format": "youth_research_backup_v1",
                        "domain_scope": scope,
                        "created_at": utc_now_iso(),
                        "schema_version": self._schema_version(),
                        "managed_roots": {label: str(root.resolve()) for label, root in self.include_roots.items()},
                        "entries": entries,
                    }
                    archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2))
                    checksums = "".join(f"{entry['sha256']}  {entry['path']}\n" for entry in entries)
                    archive.writestr("checksums.sha256", checksums)
            backup_path.rename(destination)
            backup_path = destination
            archive_checksum = file_info(backup_path)["checksum"]
            self._record_backup(user_id, backup_type, backup_path, archive_checksum, "created", manifest_json={"entries": entries}, scope=scope)
            return backup_path

        finally:
            if backup_path != destination:
                backup_path.unlink(missing_ok=True)

    def validate_backup(self, backup_path: Path) -> BackupValidationResult:
        errors: list[str] = []
        manifest: dict[str, Any] | None = None
        try:
            with zipfile.ZipFile(backup_path, "r") as archive:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                checksum_lines = archive.read("checksums.sha256").decode("utf-8").splitlines()
                expected = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in checksum_lines if "  " in line}
                entries = manifest.get('entries', [])
                if manifest.get('format') != 'youth_research_backup_v1' or not isinstance(entries, list):
                    raise ValueError('备份格式无效')
                entry_names = [entry['path'] for entry in entries]
                if len(set(entry_names)) != len(entry_names) or 'database/youth_research.sqlite3' not in entry_names:
                    raise ValueError('备份清单重复或缺少数据库')
                for entry in manifest.get("entries", []):
                    path = entry["path"]
                    from pathlib import PurePosixPath
                    safe = PurePosixPath(path)
                    if safe.is_absolute() or '..' in safe.parts or '\\' in path or ':' in path:
                        raise ValueError('备份包含非法路径')
                    data = archive.read(path)
                    actual = _sha256_bytes(data)
                    if actual != entry["sha256"] or expected.get(path) != actual:
                        errors.append(f"checksum mismatch: {path}")
                db_bytes = archive.read("database/youth_research.sqlite3")
                with tempfile.TemporaryDirectory() as tmp:
                    db_path = Path(tmp) / "restore_check.sqlite3"
                    db_path.write_bytes(db_bytes)
                    conn = sqlite3.connect(db_path)
                    conn.row_factory = sqlite3.Row
                    try:
                        health = check_database_health(conn)
                        if not health.ok:
                            errors.append("database health check failed")
                    finally:
                        conn.close()
        except Exception as exc:
            errors.append(str(exc))
        return BackupValidationResult(valid=not errors, errors=errors, manifest=manifest)

    def restore_backup(
        self,
        *,
        user_id: str,
        backup_path: Path,
        target_database_path: Path | None = None,
        create_pre_restore_backup: bool = True,
    ) -> RestoreResult:
        validation = self.validate_backup(backup_path)
        if not validation.valid:
            raise ValidationError("备份校验失败，已阻止恢复")
        target_database_path = target_database_path or Path(self.connection_manager.path_string)
        pre_restore_path = None
        if create_pre_restore_backup and target_database_path.exists():
            pre_restore_path = self.create_backup(user_id=user_id, backup_type="pre_restore")
        # Restore through SQLite's backup API: never unlink an open WAL database.
        # Stage files first and retain originals so a failed restore is reversible.
        with tempfile.TemporaryDirectory() as staging:
            stage = Path(staging)
            previous_db = stage / 'previous.sqlite3'
            if target_database_path.exists():
                with closing(sqlite3.connect(target_database_path)) as old, closing(sqlite3.connect(previous_db)) as snapshot:
                    old.backup(snapshot)
            restored_files: list[tuple[Path, Path | None]] = []
            try:
                with zipfile.ZipFile(backup_path, 'r') as archive:
                    source_db = stage / 'source.sqlite3'
                    source_db.write_bytes(archive.read('database/youth_research.sqlite3'))
                    if previous_db.exists():
                        with closing(sqlite3.connect(previous_db)) as old, closing(sqlite3.connect(source_db)) as source:
                            if "life_vault_configs" in table_names(old):
                                active = old.execute("SELECT * FROM life_vault_configs WHERE enabled=1")
                                configs = active.fetchall()
                                if configs:
                                    if "life_vault_configs" not in table_names(source):
                                        ddl = old.execute("SELECT sql FROM sqlite_master WHERE name='life_vault_configs'").fetchone()[0]
                                        source.execute(ddl)
                                    for config in configs:
                                        if source.execute("SELECT 1 FROM users WHERE id=?", (config[0],)).fetchone() is None:
                                            raise ValidationError("Research backup does not match the existing vault user")
                                    purge_life_rows(source, include_config=True)
                                    placeholders = ",".join("?" for _ in active.description)
                                    source.executemany(f"INSERT INTO life_vault_configs VALUES ({placeholders})", configs)
                                    source.commit()
                                    source.execute("VACUUM")
                    _rebase_managed_paths(source_db, validation.manifest.get('managed_roots', {}), self.include_roots)
                    for entry in validation.manifest['entries']:
                        parts = entry['path'].split('/')
                        if len(parts) < 3 or parts[0] != 'files' or parts[1] not in self.include_roots:
                            continue
                        root = self.include_roots[parts[1]].resolve()
                        destination = root.joinpath(*parts[2:]).resolve()
                        if not destination.is_relative_to(root):
                            raise ValidationError('备份文件超出恢复目录')
                        if parts[1] == 'life' or self._is_vault_path(destination, target_database_path):
                            continue
                        old_file = None
                        if destination.exists():
                            old_file = stage / f'original-{len(restored_files)}'
                            shutil.copy2(destination, old_file)
                        restored_files.append((destination, old_file))
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        destination.write_bytes(archive.read(entry['path']))
                target_database_path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(source_db)) as source, closing(sqlite3.connect(target_database_path)) as destination_db:
                    source.backup(destination_db)
            except Exception:
                for destination, original in reversed(restored_files):
                    if original is None:
                        destination.unlink(missing_ok=True)
                    else:
                        shutil.copy2(original, destination)
                if previous_db.exists():
                    with closing(sqlite3.connect(previous_db)) as source, closing(sqlite3.connect(target_database_path)) as destination_db:
                        source.backup(destination_db)
                raise
        restored_manager = ConnectionManager(target_database_path)
        with restored_manager.transaction() as conn:
            health = check_database_health(conn)
            if not health.ok:
                raise ValidationError("恢复后数据库完整性检查失败")
            if conn.execute('SELECT id FROM users WHERE id=?', (user_id,)).fetchone() is None:
                user_id = conn.execute('SELECT id FROM users ORDER BY created_at LIMIT 1').fetchone()[0]
            conn.execute(
                """
                INSERT INTO backup_records(
                    id, user_id, backup_type, backup_path, manifest_json, checksum_sha256,
                    status, created_at, completed_at
                ) VALUES (?, ?, 'pre_restore', ?, ?, ?, 'restored', ?, ?)
                """,
                (
                    str(uuid4()),
                    user_id,
                    str(backup_path),
                    json.dumps(validation.manifest, ensure_ascii=False, sort_keys=True),
                    file_info(backup_path)["checksum"],
                    utc_now_iso(),
                    utc_now_iso(),
                ),
            )
        return RestoreResult(restored_database_path=target_database_path, pre_restore_backup_path=pre_restore_path)

    def _snapshot_database(self, destination: Path, *, scope="research", archive_root=None) -> set[Path]:
        source_path = Path(self.connection_manager.path_string)
        archive_root = Path(archive_root) if archive_root is not None else source_path.resolve().parent.parent
        with (closing(sqlite3.connect(source_path)) as source,
              closing(sqlite3.connect(":memory:")) as sanitized,
              closing(sqlite3.connect(destination)) as target):
            source.backup(sanitized)
            if scope == "full_legacy":
                if ("life_vault_configs" in table_names(sanitized) and sanitized.execute(
                        "SELECT 1 FROM life_vault_configs WHERE enabled=1 LIMIT 1").fetchone()):
                    raise ValidationError("Full legacy backup is unavailable for an encrypted archive")
                sanitized.backup(target)
                return set()
            roots = private_entities(sanitized)
            roots.update(excluded_attachment_parents(sanitized, include_missing=True))
            private = private_search_entities(sanitized, roots)
            tables = table_names(sanitized)
            private_projects = {identity for kind, identity in private if kind == "research_project"}
            dependents = scrub_snapshot_dependents(sanitized, private)
            purge_life_rows(sanitized, include_config=True, private=private | dependents)
            sanitized.commit()
            sanitized.execute("PRAGMA foreign_keys=ON")
            paths = set()
            for kind, identity in private:
                if kind == "asset_version":
                    records = sanitized.execute("SELECT snapshot_path,managed_path,original_path FROM asset_versions WHERE id=?", (identity,))
                    paths.update((archive_root / path).resolve() for row in records for path in row if path)
                    for dependent in ("experiment_asset_versions", "asset_paper_uses"):
                        if dependent in tables:
                            sanitized.execute(f"DELETE FROM {dependent} WHERE version_id=?", (identity,))
                table = PRIVATE_TABLES.get(kind)
                if table is None:
                    continue
                if kind in {"attachment", "research_asset"}:
                    records = sanitized.execute(
                        f"SELECT original_path,managed_path FROM {table} WHERE id=?", (identity,))
                    paths.update((archive_root / path).resolve() for row in records for path in row if path)
                if kind == "literature_item":
                    records = sanitized.execute("SELECT local_path FROM literature_items WHERE id=?", (identity,))
                    paths.update((archive_root / path).resolve() for (path,) in records if path)
                if kind == "literature_item" and "literature_files" in tables:
                    records = sanitized.execute(
                        "SELECT original_path,managed_path FROM literature_files WHERE literature_id=?", (identity,))
                    paths.update((archive_root / path).resolve() for row in records for path in row if path)
                if kind == "research_asset" and "asset_paper_uses" in tables:
                    sanitized.execute("DELETE FROM asset_paper_uses WHERE asset_id=?", (identity,))
                if kind == "experiment":
                    sanitized.execute("DELETE FROM experiment_asset_versions WHERE experiment_id=?", (identity,))
                if kind == "evidence_question":
                    sanitized.execute("DELETE FROM question_notes WHERE question_id=?", (identity,))
                if kind == "paper":
                    for dependent in (
                        "asset_paper_uses",
                        "paper_status_history", "paper_submission_rounds",
                        "project_paper_links", "task_paper_links", "advisor_paper_links",
                    ):
                        if dependent in tables:
                            sanitized.execute(f"DELETE FROM {dependent} WHERE paper_id=?", (identity,))
                if kind == "literature_item":
                    sanitized.execute("DELETE FROM reading_bookmarks WHERE literature_id=?", (identity,))
                    structure_ids = "(SELECT id FROM pdf_document_structures WHERE literature_id=?)"
                    segment_filter = (f"structure_id IN {structure_ids} OR task_id IN "
                                      "(SELECT id FROM translation_tasks WHERE literature_id=?)")
                    sanitized.execute("DELETE FROM translation_error_reports WHERE literature_id=? OR "
                                      f"segment_id IN (SELECT id FROM translation_segments WHERE {segment_filter})",
                                      (identity, identity, identity))
                    sanitized.execute(f"DELETE FROM translation_segments WHERE {segment_filter}", (identity, identity))
                    sanitized.execute(f"DELETE FROM translation_tasks WHERE literature_id=? OR structure_id IN {structure_ids}",
                                      (identity, identity))
                    sanitized.execute(f"DELETE FROM pdf_structure_blocks WHERE structure_id IN {structure_ids}", (identity,))
                    sanitized.execute("DELETE FROM pdf_document_structures WHERE literature_id=?", (identity,))
                    # Cache keys have no literature association.
                    sanitized.execute("DELETE FROM translation_cache")
                if kind == "reading_note":
                    for dependent in ("reading_note_fields", "question_notes"):
                        if dependent in tables:
                            sanitized.execute(f"DELETE FROM {dependent} WHERE note_id=?", (identity,))
                if "attachment_links" in tables:
                    sanitized.execute("DELETE FROM attachment_links WHERE entity_type=? AND entity_id=?",
                                      (kind, identity))
                    if kind == "attachment":
                        sanitized.execute("DELETE FROM attachment_links WHERE attachment_id=?", (identity,))
            sanitized.execute(
                "DELETE FROM attachment_links WHERE attachment_id NOT IN (SELECT id FROM attachments)"
            )
            if "research_search_fts" in tables:
                sanitized.executemany(
                    "DELETE FROM research_search_fts WHERE parent_id=?",
                    ((identity,) for kind, identity in private if kind == "literature_item"),
                )
                sanitized.executemany(
                    "DELETE FROM research_search_fts WHERE entity_type=? AND entity_id=?",
                    (("note" if kind == "reading_note" else "annotation", identity)
                     for kind, identity in private if kind in {"reading_note", "pdf_annotation"}),
                )
            for identity in private_projects:
                sanitized.execute("DELETE FROM project_stage_states WHERE project_id=?", (identity,))
            parent_kinds = {"research_asset": 1, "literature_item": 2, "research_project": 2, "paper": 2, "advisor_item": 2}
            for kind, identity in sorted(private, key=lambda pair: parent_kinds.get(pair[0], 0)):
                table = "asset_versions" if kind == "asset_version" else PRIVATE_TABLES.get(kind)
                if table is not None:
                    sanitized.execute(f"DELETE FROM {table} WHERE id=?", (identity,))
            if "global_search_fts" in table_names(sanitized):
                sanitized.executemany("DELETE FROM global_search_fts WHERE entity_type=? AND entity_id=?", private)
            if "domain_scope" in {row[1] for row in sanitized.execute("PRAGMA table_info(backup_records)")}:
                sanitized.execute("DELETE FROM backup_records WHERE domain_scope='life'")
            for index in ("research_search_fts", "global_search_fts"):
                if index in tables:
                    sanitized.execute(f"INSERT INTO {index}({index}) VALUES('rebuild')")
            sanitized.commit()
            sanitized.execute("VACUUM")
            sanitized.backup(target)
            return paths

    def _settings_json(self, user_id: str) -> bytes:
        return self._table_json("app_settings", user_id)

    def _templates_json(self, user_id: str, *, scope="research") -> bytes:
        conn = self.connection_manager.connect()
        try:
            data = {}
            tables = ["task_templates", "task_template_items"]
            if scope == "full_legacy":
                tables.extend(["review_templates", "review_template_fields", "point_rule_templates"])
            for table in tables:
                if table not in table_names(conn):
                    continue
                if table in {"task_template_items", "review_template_fields"}:
                    parent = "task_templates" if table == "task_template_items" else "review_templates"
                    rows = conn.execute(f"SELECT * FROM {table} WHERE template_id IN "
                                        f"(SELECT id FROM {parent} WHERE user_id=?)", (user_id,)).fetchall()
                else:
                    rows = conn.execute(f"SELECT * FROM {table} WHERE user_id=?", (user_id,)).fetchall()
                data[table] = [dict(row) for row in rows]
            return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        finally:
            conn.close()

    def _table_json(self, table_name: str, user_id: str) -> bytes:
        conn = self.connection_manager.connect()
        try:
            rows = conn.execute(f"SELECT * FROM {table_name} WHERE user_id = ? AND setting_key NOT IN ('growth.goals','review.reminder_settings')", (user_id,)).fetchall()
            return json.dumps([dict(row) for row in rows], ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        finally:
            conn.close()

    def _schema_version(self) -> str | None:
        conn = self.connection_manager.connect()
        try:
            row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            return None if row is None else row["value"]
        finally:
            conn.close()

    def _record_backup(
        self,
        user_id: str,
        backup_type: str,
        backup_path: Path,
        checksum: str,
        status: str,
        manifest_json: dict[str, Any] | None = None,
        scope: str = "research",
    ) -> None:
        with self.connection_manager.transaction() as conn:
            identity = str(uuid4())
            conn.execute(
                """
                INSERT INTO backup_records(
                    id, user_id, backup_type, backup_path, manifest_json,
                    checksum_sha256, status, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identity,
                    user_id,
                    backup_type,
                    str(backup_path),
                    None if manifest_json is None else json.dumps(manifest_json, ensure_ascii=False, sort_keys=True),
                    checksum,
                    status,
                    utc_now_iso(),
                    utc_now_iso(),
                ),
            )
            if "domain_scope" in {row[1] for row in conn.execute("PRAGMA table_info(backup_records)")}:
                conn.execute("UPDATE backup_records SET domain_scope=? WHERE id=?", (scope, identity))



def _rebase_managed_paths(database: Path, old_roots: dict, new_roots: dict[str, Path]) -> None:
    """Managed copies move with a restored workspace; original references do not."""
    roots = [(Path(old).resolve(), new_roots[label].resolve()) for label, old in old_roots.items()
             if label in new_roots and isinstance(old, str)]
    if not roots:
        return
    with closing(sqlite3.connect(database)) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if not r[0].startswith("sqlite_")]
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            columns = [r[1] for r in conn.execute(f'PRAGMA table_info({quoted})')]
            for column in set(columns) & {'managed_path', 'storage_path', 'local_path', 'file_path', 'snapshot_path'}:
                for rowid, value in conn.execute(f'SELECT rowid, "{column}" FROM {quoted} WHERE "{column}" IS NOT NULL').fetchall():
                    try:
                        current = Path(value).resolve()
                    except (TypeError, ValueError, OSError):
                        continue
                    for old, new in roots:
                        if current.is_relative_to(old):
                            conn.execute(f'UPDATE {quoted} SET "{column}"=? WHERE rowid=?',
                                         (str(new / current.relative_to(old)), rowid))
                            break
        conn.commit()


class MigrationUpgradeService:
    def __init__(self, connection_manager: ConnectionManager, backup_service: BackupService) -> None:
        self.connection_manager = connection_manager
        self.backup_service = backup_service

    def migrate_with_pre_backup(self, *, user_id: str, migrations_dir: Path | None = None) -> list[str]:
        with self.backup_service.connection_manager.read_connection() as conn:
            scope = "research" if vault_enabled(conn, user_id) else "full_legacy"
        backup_path = self.backup_service.create_backup(user_id=user_id, backup_type="pre_upgrade", scope=scope)
        validation = self.backup_service.validate_backup(backup_path)
        if not validation.valid:
            detail = "；".join(validation.errors) or "备份无效"
            raise MigrationBlockedError(f"升级前备份校验失败，已停止迁移：{detail}", backup_path)
        runner = MigrationRunner(self.connection_manager, migrations_dir=migrations_dir)
        try:
            applied = runner.migrate()
        except Exception as exc:
            self.backup_service.restore_backup(
                user_id=user_id,
                backup_path=backup_path,
                target_database_path=Path(self.connection_manager.path_string),
                create_pre_restore_backup=False,
            )
            raise MigrationBlockedError(f"迁移失败，已从备份恢复：{exc}", backup_path) from exc
        return applied


class ExportService:
    MODULE_TABLES = {
        "tasks": "tasks",
        "calendar": "calendar_events",
        "research": "research_projects",
        "literature": "literature_items",
        "papers": "papers",
        "advisor": "advisor_items",
        "finance": "transactions",
        "review": "review_records",
    }

    def __init__(self, connection_manager: ConnectionManager) -> None:
        self.connection_manager = connection_manager

    def export_csv(self, *, user_id: str, module: str, output_path: Path) -> Path:
        rows = self._rows(user_id, module)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = sorted({key for row in rows for key in row}) or ["empty"]
        with output_path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return output_path

    def export_xlsx(self, *, user_id: str, module: str, output_path: Path) -> Path:
        rows = self._rows(user_id, module)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = sorted({key for row in rows for key in row}) or ["empty"]
        sheet_xml = _sheet_xml(fieldnames, rows)
        with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", _content_types_xml())
            archive.writestr("_rels/.rels", _rels_xml())
            archive.writestr("xl/workbook.xml", _workbook_xml())
            archive.writestr("xl/_rels/workbook.xml.rels", _workbook_rels_xml())
            archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        return output_path

    def _rows(self, user_id: str, module: str) -> list[dict[str, Any]]:
        if module == "points":
            sql = """
                SELECT pt.* FROM point_transactions pt
                JOIN point_accounts pa ON pa.id = pt.point_account_id
                WHERE pa.user_id = ?
            """
        else:
            table = self.MODULE_TABLES.get(module)
            if table is None:
                raise ValidationError("导出模块无效")
            sql = f"SELECT * FROM {table} WHERE user_id = ?"
            if table not in {"ai_call_records"}:
                sql += " AND is_deleted = 0" if table not in {"point_transactions"} else ""
        conn = self.connection_manager.connect()
        try:
            rows = conn.execute(sql, (user_id,)).fetchall()
            result = [dict(row) for row in rows]
            if module not in {"finance", "review", "points"}:
                private = private_entity_ids(conn, user_id)
                private.update(excluded_attachment_parents(conn, include_missing=True))
                excluded = {identity for _, identity in private_search_entities(conn, private)}
                result = [row for row in result if row.get("id") not in excluded
                          and row.get("data_classification") != "life_private"]
            if module == 'finance':
                from youth_research.application.finance_analytics import decorate_transactions, archive_timezone
                decorate_transactions(result,archive_timezone(conn))
                for row in result:
                    row['net_expense_cents'] = -row['amount_cents'] if row.get('refund_of') else row['amount_cents'] if row['transaction_type'] in ('cash_expense','credit_expense') else 0
                    row['splits_json'] = json.dumps([dict(s) for s in conn.execute('SELECT category_id,amount_cents FROM transaction_splits WHERE transaction_id=?',(row['id'],))],ensure_ascii=False)
            return result
        finally:
            conn.close()


class PackagingPlanService:
    def write_packaging_files(self, root: Path) -> list[Path]:
        created: list[Path] = []
        pyinstaller_dir = root / "packaging" / "pyinstaller"
        installer_dir = root / "packaging" / "installer"
        portable_dir = root / "packaging" / "portable"
        for directory in (pyinstaller_dir, installer_dir, portable_dir):
            directory.mkdir(parents=True, exist_ok=True)
        spec_path = pyinstaller_dir / "youth_research.spec"
        spec_path.write_text(PYINSTALLER_SPEC, encoding="utf-8")
        created.append(spec_path)
        installer_manifest = {
            "app_name": "YouthResearch",
            "variant": "installer",
            "creates_shortcuts": True,
            "registers_reminder_service": True,
            "uninstall_preserves_data_dir": True,
            "upgrade_preserves_existing_data": True,
        }
        installer_path = installer_dir / "installer_manifest.json"
        installer_path.write_text(json.dumps(installer_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        created.append(installer_path)
        portable_manifest = {
            "app_name": "YouthResearch",
            "variant": "portable",
            "runs_after_unzip": True,
            "configurable_data_dir": True,
            "program_and_data_are_separate": True,
            "replace_program_then_migrate_old_data": True,
        }
        portable_path = portable_dir / "portable_manifest.json"
        portable_path.write_text(json.dumps(portable_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        created.append(portable_path)
        return created


PYINSTALLER_SPEC = """# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

a = Analysis(
    ['src/youth_research/main.py'],
    pathex=[],
    binaries=[],
    datas=[('src/youth_research/resources', 'youth_research/resources')],
    hiddenimports=['youth_research.reminder_service'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='YouthResearch',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)
"""


def _sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _stamp() -> str:
    return utc_now_iso().replace(":", "").replace("-", "").replace(".", "").replace("Z", "Z")


def _safe_label(label: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in label)


def _remove_sqlite_sidecars(database_path: Path) -> None:
    for path in (database_path, Path(str(database_path) + "-wal"), Path(str(database_path) + "-shm")):
        if path.exists():
            path.unlink()


def _xml_escape(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _cell_ref(column_index: int, row_index: int) -> str:
    letters = ""
    index = column_index
    while True:
        letters = chr(ord("A") + index % 26) + letters
        index = index // 26 - 1
        if index < 0:
            break
    return f"{letters}{row_index}"


def _sheet_xml(fieldnames: list[str], rows: list[dict[str, Any]]) -> str:
    xml_rows = []
    all_rows = [dict(zip(fieldnames, fieldnames))] + rows
    for row_number, row in enumerate(all_rows, start=1):
        cells = []
        for column_index, field in enumerate(fieldnames):
            ref = _cell_ref(column_index, row_number)
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{_xml_escape(row.get(field, ""))}</t></is></c>')
        xml_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + "".join(xml_rows) + '</sheetData></worksheet>'


def _content_types_xml() -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'


def _rels_xml() -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'


def _workbook_xml() -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Export" sheetId="1" r:id="rId1"/></sheets></workbook>'


def _workbook_rels_xml() -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
