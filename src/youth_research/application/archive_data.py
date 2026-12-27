"""Read-only archive inspection and allowlisted portable exports."""
import csv
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from .research_paper_service import STAGES
from .task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.health import check_database_health


def _scan(rows, *, asset=False):
    summary = dict(total=0, ok=0, changed=0, missing=0, unreadable=0, issues=[])
    for entry in map(dict, rows):
        path = entry.get("managed_path") or entry.get("original_path")
        if asset and not path and entry.get("external_url"):
            continue
        expected = next((entry.get(key) for key in (
            "file_checksum_sha256", "checksum_sha256", "latest_checksum",
            "imported_checksum_sha256", "current_checksum_sha256",
        ) if entry.get(key)), None)
        try:
            if not path:
                raise FileNotFoundError
            with Path(path).open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            status = "changed" if expected and digest.lower() != expected.lower() else "ok"
        except FileNotFoundError:
            status = "missing"
        except (OSError, ValueError):
            status = "unreadable"
        summary["total"] += 1
        summary[status] += 1
        if status != "ok":
            summary["issues"].append(dict(id=entry["id"], path=path, status=status))
    return summary


class ArchiveData:
    def health_check(self):
        errors, foreign_keys, orphans = [], [], []
        assets, files = _scan([]), _scan([])
        try:
            with closing(self.manager.connect()) as conn:
                conn.execute("BEGIN")
                authenticated = self.authenticated
                scope = " AND c.user_id=?" if authenticated else ""
                args = (self.user,) if authenticated else ()
                if not authenticated:
                    health = check_database_health(conn)
                    if health.integrity_check != "ok":
                        errors = [row[0] for row in conn.execute("PRAGMA integrity_check")]
                    foreign_keys = health.foreign_key_issues
                for table in ("reading_notes", "pdf_annotations"):
                    orphans.extend(dict(row, table=table) for row in conn.execute(
                        f"SELECT c.id,c.literature_id FROM {table} c LEFT JOIN literature_items l "
                        "ON l.id=c.literature_id WHERE c.is_deleted=0 AND (l.id IS NULL OR l.is_deleted=1)"
                        + scope, args,
                    ))
                private, projects, literature = self.service.locked_private_scope(conn)
                orphans = [row for row in orphans if row["literature_id"] not in literature]
                asset_rows = conn.execute(
                    "SELECT a.*, (SELECT checksum_sha256 FROM asset_versions v WHERE v.asset_id=a.id "
                    "ORDER BY created_at DESC,rowid DESC LIMIT 1) latest_checksum "
                    "FROM research_assets a WHERE a.is_deleted=0"
                    + (" AND a.user_id=?" if authenticated else ""), args,
                )
                assets = _scan((row for row in asset_rows if row["project_id"] not in projects
                                and ("research_asset", row["id"]) not in private), asset=True)
                file_sql = "SELECT * FROM literature_files WHERE is_deleted=0"
                if authenticated:
                    file_sql += " AND literature_id IN (SELECT id FROM literature_items WHERE user_id=?)"
                files = _scan(row for row in conn.execute(file_sql, args)
                              if row["literature_id"] not in literature)
        except sqlite3.DatabaseError as error:
            errors.append("无法检查存档" if self.authenticated else str(error))
        return dict(ok=not any((errors, foreign_keys, orphans, assets["issues"], files["issues"])),
                    database_ok=not (errors or foreign_keys), database_errors=errors,
                    foreign_key_issues=foreign_keys, orphan_records=orphans,
                    assets=assets, literature_files=files, checked_at=utc_now_iso())

    def export_portable_bundle(self, *, output_path=None, progress=None):
        timestamp = utc_now_iso()
        stem = "dws-portable-" + re.sub(r"[^0-9]", "", timestamp)
        partial = None
        try:
            output = self.reader._output_path(output_path, stem, "zip")
            if output.suffix.lower() != ".zip":
                raise ValidationError("请选择 .zip 导出文件")
            partial = output.with_name(f"{output.name}.{uuid4().hex}.partial")
            with partial.open("xb") as stream, ZipFile(stream, "w", ZIP_DEFLATED) as bundle:
                with self.manager.transaction() as conn:
                    self._write_portable_bundle(conn, bundle, timestamp)
                if progress:
                    progress(1, 1, "便携同步包已生成")
            partial.replace(output)
        except OSError:
            raise ValidationError("无法写入便携同步包，请检查导出路径") from None
        finally:
            if partial is not None:
                partial.unlink(missing_ok=True)
        return dict(path=str(output))

    def _write_portable_bundle(self, conn, bundle, timestamp):
        from .life_vault_service import (
            excluded_attachment_parents, private_entity_ids, private_literature_ids,
            private_search_entities,
        )

        private = private_search_entities(conn, private_entity_ids(conn, self.user))

        def rows(sql):
            return [dict(row) for row in conn.execute(sql, (self.user,))]

        secrets = {key for key in self.service.advisor.key_store.load().values() if key}
        secrets.update(row["api_key"] for row in rows(
            "SELECT api_key FROM ai_provider_configs WHERE user_id=? AND COALESCE(api_key,'') != ''"))

        def write(name, content):
            for secret in sorted(secrets, key=len, reverse=True):
                for variant in {secret, json.dumps(secret, ensure_ascii=False)[1:-1], secret.replace('"', '""')}:
                    content = content.replace(variant, "[REDACTED]")
            bundle.writestr(name, content)

        hidden_literature = private_literature_ids(conn, private)
        ids = [row["id"] for row in rows(
            "SELECT id FROM literature_items WHERE user_id=? AND is_deleted=0 ORDER BY id")
               if row["id"] not in hidden_literature]
        for format, ext in (("bibtex", "bib"), ("ris", "ris")):
            content = self.reader.bibliography(format=format, literature_ids=ids, as_text=True) if ids else ""
            write(f"bibliography/library.{ext}", content)
        notes = self.reader.export_notes(literature_ids=ids, as_text=True)
        write("notes/library.md", notes["content"])
        questions = [row for row in rows("SELECT id,project_id FROM evidence_questions WHERE user_id=? ORDER BY id")
                     if ("research_project", row["project_id"]) not in private
                     and ("evidence_question", row["id"]) not in private]
        for index, question in enumerate(questions, 1):
            note = self.reader.export_notes(question_id=question["id"], as_text=True)
            write(f"notes/question-{index}.md", note["content"])
        projects = rows("SELECT id,name,created_at,updated_at FROM research_projects WHERE user_id=? AND is_deleted=0")
        projects = [row for row in projects if ("research_project", row["id"]) not in private]
        stages = rows("SELECT s.project_id,s.stage,s.status FROM project_stage_states s "
                      "JOIN research_projects p ON p.id=s.project_id WHERE p.user_id=? AND p.is_deleted=0")
        states = {(row["project_id"], row["stage"]): row["status"] for row in stages}
        stages = [dict(project_id=project["id"], stage=stage,
                       status=states.get((project["id"], stage), "not_started"))
                  for project in projects for stage in STAGES]
        experiments = rows("SELECT id,project_id,name,status,created_at,updated_at FROM experiment_records "
                           "WHERE user_id=? AND is_deleted=0")
        experiments = [row for row in experiments if ("experiment", row["id"]) not in private
                 and ("research_project", row["project_id"]) not in private]
        write("research/projects_and_experiments.json", json.dumps(
            dict(projects=projects, stages=stages, experiments=experiments), ensure_ascii=False, indent=2))
        assets = rows("SELECT id,project_id,name,asset_type,checksum_sha256,tags_json "
                      "FROM research_assets WHERE user_id=? AND is_deleted=0 "
                      "AND data_classification != 'life_private'")
        assets = [row for row in assets if ("research_asset", row["id"]) not in private
                 and ("research_project", row["project_id"]) not in private]
        manifest = io.StringIO(newline="")
        writer = csv.DictWriter(manifest, fieldnames=[
            "id", "project_id", "name", "asset_type", "checksum_sha256", "tags_json"])
        writer.writeheader()
        writer.writerows(assets)
        write("research/assets_manifest.csv", manifest.getvalue())
        attachment_private = private_search_entities(
            conn, private | excluded_attachment_parents(conn, include_missing=True),
        )
        attachment_root = self.service.paths.attachments_dir.resolve()
        attachments = []
        for row in rows(
            "SELECT id, display_name, managed_path FROM attachments "
            "WHERE user_id=? AND is_deleted=0 AND storage_mode='managed_copy' ORDER BY id"
        ):
            if ("attachment", row["id"]) in attachment_private or not row["managed_path"]:
                continue
            path = Path(row["managed_path"]).resolve()
            if not path.is_relative_to(attachment_root) or not path.is_file():
                continue
            entry = f"attachments/files/{row['id']}/{path.name}"
            bundle.write(path, entry)
            links = [dict(link) for link in conn.execute(
                "SELECT entity_type, entity_id, link_role FROM attachment_links "
                "WHERE attachment_id=? ORDER BY entity_type, entity_id, link_role", (row["id"],),
            )]
            attachments.append(dict(id=row["id"], display_name=row["display_name"], path=entry, links=links))
        if attachments:
            write("attachments/manifest.json", json.dumps(attachments, ensure_ascii=False, indent=2))
        schema = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0]
        write("README.md", f"# DWS 便携同步包\n\n导出时间：{timestamp}\n\n"
                        f"数据库架构版本：{schema}\n\n文献：{len(ids)} · 笔记：{notes['count']} · "
                        f"问题：{len(questions)} · 项目：{len(projects)} · 实验：{len(experiments)} · "
                        f"资产：{len(assets)}\n\n排除：原始 PDF、大型及其他二进制资产、DPAPI 密钥和 API 凭据。\n")
