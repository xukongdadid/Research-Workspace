"""Encrypted research snapshots and isolated verification."""

from contextlib import closing
from hashlib import pbkdf2_hmac, sha256
from io import BytesIO
import json
import lzma
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import zlib
from zipfile import BadZipFile, ZipFile

from youth_research import EXPECTED_SCHEMA_VERSION, __version__
from youth_research.application.backup_migration_service import BackupService
from youth_research.application.org_rbac_service import AuthorizationPolicy
from youth_research.application.auth_security_service import AuthorizationError
from youth_research.application.resource_ownership import require_owned
from youth_research.application.task_calendar_service import ValidationError
from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm, encrypt_aes_gcm


TABLES = frozenset("""
    attachments attachment_links tags tag_relations
    schema_meta users org_units role_grants guidance_relations research_projects
    papers project_paper_links literature_items literature_project_links literature_files
    literature_collections reading_notes reading_note_templates reading_note_fields
    research_assets asset_versions project_memberships project_stage_gates
    server_storage_objects submission_packages submission_package_items submission_reviews
    project_shared_notes project_comments archive_records pre_submission_check_runs
    pre_submission_check_items reading_states literature_collection_links
    literature_metadata_fields literature_page_text reading_bookmarks reading_sessions
    pdf_annotations annotation_anchors annotation_references pdf_document_structures
    pdf_structure_blocks translation_tasks translation_segments translation_error_reports
    research_progress_logs project_stage_states paper_deadlines paper_modules
    paper_status_history paper_submission_rounds asset_dependencies asset_paper_uses
    experiment_records experiment_asset_versions reproduction_records
    evidence_questions question_notes research_maps research_nodes research_edges
    knowledge_relations whiteboards guidance_history
""".split())
LOCAL_TABLES = frozenset("""
    attachments attachment_links tags tag_relations
    schema_meta users research_projects papers literature_items literature_files
    research_assets asset_versions reading_states reading_notes reading_note_templates
    project_paper_links literature_project_links
""".split())
LOCAL_PARENT = {
    "attachment_links": ("attachments", "attachment_id"),
    "tag_relations": ("tags", "tag_id"),
    "literature_files": ("literature_items", "literature_id"),
    "asset_versions": ("research_assets", "asset_id"),
    "project_paper_links": ("research_projects", "project_id"),
    "literature_project_links": ("research_projects", "project_id"),
}
FILE_FIELDS = {
    "attachments": ("managed_path", "original_path"),
    "research_assets": ("managed_path", "original_path"),
    "asset_versions": ("snapshot_path", "managed_path", "original_path"),
    "literature_files": ("managed_path", "original_path"),
    "literature_items": ("local_path",),
    "server_storage_objects": ("storage_rel_path",),
}
RESERVED = {"life", "private", "settings", "database", "backup", "backups"}


def private_path(path):
    parts = str(path).replace("\\", "/").casefold().split("/")
    names = (part.split(":", 1)[0].rstrip(" .") for part in parts)
    return any(name in RESERVED or name.endswith(".dpapi") for name in names)


def confined_file(root, value, *, server=False):
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    root = root.resolve()
    resolved = candidate.resolve()
    for path in (candidate.absolute(), resolved):
        if not path.is_relative_to(root) or private_path(path.relative_to(root)):
            raise AuthorizationError()
        parts = path.relative_to(root).parts
        if not server and parts and parts[0].casefold() == "server_storage":
            raise AuthorizationError()
    return resolved


def is_reference_record(conn, table, row):
    if table == "asset_versions":
        return conn.execute("SELECT source_type FROM research_assets WHERE id=?",
                            (row["asset_id"],)).fetchone()[0] == "local_path"
    if table == "literature_items" and row.get("local_path"):
        return conn.execute("""SELECT 1 FROM literature_files WHERE literature_id=?
            AND is_deleted=0 AND storage_mode='reference' AND ? IN (original_path, managed_path)""",
            (row["id"], row["local_path"]),
        ).fetchone() is not None
    return row.get("storage_mode") == "reference" or row.get("source_type") == "local_path"


def reference_file(root, value):
    root = root.resolve()
    candidate = root / value
    resolved = candidate.resolve()
    for path in (candidate, resolved):
        if private_path(path) or "server_storage" in {part.casefold() for part in path.parts}:
            raise AuthorizationError()
    return resolved


def _key(passphrase, salt):
    return pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 600_000, dklen=32)


def _pack(entries, domain, schema, passphrase):
    manifest = {"domain": domain, "schema_version": schema, "app_version": __version__,
                "files": {name: sha256(raw).hexdigest() for name, raw in entries.items()}}
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, raw in entries.items():
            archive.writestr(name, raw)
    salt = os.urandom(16)
    return salt + encrypt_aes_gcm(_key(passphrase, salt), buffer.getvalue(), domain.encode())


def create(db, root, domain, actor, passphrase):
    root = Path(root).resolve()
    with TemporaryDirectory() as temp:
        snapshot = Path(temp) / "sanitized.sqlite3"
        output = Path(temp) / "research.sqlite3"
        excluded = BackupService(db)._snapshot_database(snapshot, archive_root=root)
        entries = {}
        with (closing(sqlite3.connect(snapshot)) as source,
              closing(sqlite3.connect(output)) as target):
            source.row_factory = sqlite3.Row
            for table, ddl in source.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"):
                if table not in TABLES:
                    continue
                target.execute(ddl)
                if domain == "research_local" and table not in LOCAL_TABLES:
                    continue
                columns = [r[1] for r in source.execute(f'PRAGMA table_info("{table}")')]
                fields = ",".join(f't."{column}"' for column in columns)
                sql, params = f'SELECT {fields} FROM "{table}" t', ()
                if domain == "research_local" and table in LOCAL_PARENT:
                    parent, field = LOCAL_PARENT[table]
                    sql += f' JOIN "{parent}" p ON p.id=t."{field}" WHERE p.user_id=? AND p.is_deleted=0'
                    params = (actor,)
                for record in source.execute(sql, params):
                    row = dict(record)
                    if table == "schema_meta" and row["key"] != "schema_version":
                        continue
                    if domain == "research_local":
                        if row.get("user_id", actor) != actor or (table == "users" and row["id"] != actor):
                            continue
                        for key in ("org_unit_id", "template_id"):
                            if key in row:
                                row[key] = None
                    if table == "tags" and row["name"].casefold() == "life_private":
                        continue
                    if row.get("is_deleted") or any(
                        private_path(row[field]) for field in FILE_FIELDS.get(table, ()) if row.get(field)
                    ):
                        continue
                    reference = is_reference_record(source, table, row)
                    if domain == "research_local" and any(
                        (root / row[field]).resolve().is_relative_to(root / "server_storage")
                        for field in FILE_FIELDS.get(table, ()) if row.get(field)
                    ):
                        continue
                    packaged_path = None
                    for field in FILE_FIELDS.get(table, ()):
                        value = row.get(field)
                        if not value:
                            continue
                        if field == "original_path" and packaged_path:
                            row[field] = None
                            continue
                        server = table == "server_storage_objects"
                        base = root / "server_storage" if server else root
                        server_file = domain == "research_server" or server
                        if table == "literature_items" and not (root / value).resolve().is_relative_to(root):
                            reference_file(root, value)  # Also validate the resolved symlink target.
                            row[field] = None
                            continue
                        if reference and (table in {"attachments", "literature_files"} or field in {"original_path", "local_path"}):
                            if any("server_storage" in {part.casefold() for part in path.parts}
                                   for path in (root / value, (root / value).resolve())):
                                row[field] = None
                                continue
                            path = reference_file(root, value)
                            if not path.is_relative_to(root):
                                row[field] = None
                                continue
                        else:
                            path = confined_file(base, value, server=server_file)
                        if path in excluded:
                            raise AuthorizationError()
                        raw = path.read_bytes()
                        digest = sha256(raw).hexdigest()
                        expected = (row.get("sha256") or row.get("checksum_sha256")
                                    or row.get("current_checksum_sha256") or row.get("imported_checksum_sha256"))
                        if expected and expected != digest:
                            raise ValidationError("Research blob checksum mismatch")
                        name = f"blobs/{digest}"
                        entries[name] = raw
                        row[field] = name
                        packaged_path = name
                    marks = ",".join("?" for _ in row)
                    target.execute(f'INSERT INTO "{table}" VALUES ({marks})', tuple(row.values()))
            # Scoped snapshots can omit a parent owned by another user.
            while violations := target.execute("PRAGMA foreign_key_check").fetchall():
                referenced_outside_snapshot = {row[2] for row in violations} - TABLES
                if referenced_outside_snapshot:
                    raise ValidationError("Research snapshot has unsupported dependencies")
                for table, rowid, _, fk_id in violations:
                    if table not in TABLES or rowid is None:
                        raise ValidationError("Invalid research snapshot dependency")
                    nullable = {col[1] for col in target.execute(f'PRAGMA table_info("{table}")')
                                if not col[3] and not col[5]}
                    fields = [fk[3] for fk in target.execute(f'PRAGMA foreign_key_list("{table}")')
                              if fk[0] == fk_id and fk[3] in nullable]
                    if domain == "research_local" and fields:
                        assignments = ", ".join(f'"{field}"=NULL' for field in fields)
                        target.execute(f'UPDATE "{table}" SET {assignments} WHERE rowid=?', (rowid,))
                    else:
                        target.execute(f'DELETE FROM "{table}" WHERE rowid=?', (rowid,))
            referenced_blobs = _blob_references(target)
            entries = {name: raw for name, raw in entries.items() if name in referenced_blobs}
            schema = target.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
            target.commit()
        entries["research.sqlite3"] = output.read_bytes()
    return _pack(entries, domain, schema, passphrase)


def verify(raw, domain, passphrase, auth, actor, *, life_owners=()):
    report = dict(status="failed", files_checked=0, files_mismatch=0, db_integrity_ok=False,
                  foreign_key_ok=False, rbac_smoke_ok=False, schema_version="", app_version="")
    try:
        payload = decrypt_aes_gcm(_key(passphrase, raw[:16]), raw[16:], domain.encode())
        with TemporaryDirectory() as temp, ZipFile(BytesIO(payload)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            files = manifest["files"]
            report.update(schema_version=manifest["schema_version"], app_version=manifest["app_version"])
            names = archive.namelist()
            expected = set(files) | {"manifest.json"}
            report["files_mismatch"] = len(set(names) ^ expected) + len(names) - len(set(names))
            for name in set(files) & set(names):
                if name != "research.sqlite3" and not re.fullmatch(r"blobs/[0-9a-f]{64}", name):
                    report["files_mismatch"] += 1
                    continue
                data = archive.read(name)
                report["files_checked"] += 1
                if sha256(data).hexdigest() != files[name]:
                    report["files_mismatch"] += 1
                    continue
                path = Path(temp) / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(data)
            with closing(sqlite3.connect((Path(temp) / "research.sqlite3").as_uri() + "?mode=ro",
                                         uri=True)) as restored:
                restored.row_factory = sqlite3.Row
                report["db_integrity_ok"] = [r[0] for r in restored.execute("PRAGMA integrity_check")] == ["ok"]
                report["foreign_key_ok"] = not restored.execute("PRAGMA foreign_key_check").fetchall()
                tables = {r[0] for r in restored.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                schema = restored.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
                report["rbac_smoke_ok"] = tables == TABLES and _smoke(restored, auth, actor, domain, life_owners)
                report["files_mismatch"] += len(_blob_references(restored) ^ (set(files) - {"research.sqlite3"}))
            if (not report["files_mismatch"] and report["db_integrity_ok"] and report["foreign_key_ok"]
                    and report["rbac_smoke_ok"] and manifest["domain"] == domain
                    and schema and schema[0] == report["schema_version"] == EXPECTED_SCHEMA_VERSION
                    and report["app_version"] == __version__):
                report["status"] = "passed"
    except (OSError, ValueError, TypeError, AttributeError, KeyError, BadZipFile,
            sqlite3.DatabaseError, ValidationError,
            zlib.error, lzma.LZMAError, RuntimeError, NotImplementedError, EOFError):
        if not report["files_checked"]:
            report["files_mismatch"] = max(1, report["files_mismatch"])
    return report


def _blob_references(conn):
    references = set()
    for table, fields in FILE_FIELDS.items():
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for field in columns.intersection(fields):
            references.update(name for name, in conn.execute(
                f'SELECT DISTINCT "{field}" FROM "{table}" WHERE "{field}" IS NOT NULL AND "{field}"<>\'\''
            ))
    return references


def _denied(check, *args, **kwargs):
    try:
        check(*args, **kwargs)
    except AuthorizationError:
        return True
    return False


def _smoke(conn, auth, requesting_actor, domain, life_owners):
    if conn.execute("SELECT 1 FROM schema_meta WHERE key<>'schema_version'").fetchone():
        return False
    if any(private_path(path) for path in _blob_references(conn)):
        return False
    if conn.execute("SELECT 1 FROM research_assets WHERE data_classification='life_private'").fetchone():
        return False
    if domain == "research_local":
        for table in TABLES:
            if table not in LOCAL_TABLES:
                if conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
                    return False
                continue
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
            field = "id" if table == "users" else "user_id"
            if field in columns and conn.execute(
                f'SELECT 1 FROM "{table}" WHERE "{field}" IS NOT ? LIMIT 1', (requesting_actor,)
            ).fetchone():
                return False
        return True

    policy = AuthorizationPolicy(auth)
    users = {r[0] for r in conn.execute("SELECT id FROM users")}
    for actor in users:
        for grant in policy.grants(conn, actor):
            role, _, project = grant
            if role not in {"advisor", "subject_lead", "admin"}:
                continue
            for owner in (users | set(life_owners)) - {actor}:
                if not _denied(policy.require_content, conn, actor, domain="life", owner_id=owner):
                    return False
                if not _denied(policy.literature_scope, conn, actor, owner, None):
                    return False
                if role == "admin" and not _denied(
                    policy.require_content, conn, actor, domain="research", owner_id=owner,
                    project_id=conn.execute(
                        "SELECT min(id) FROM research_projects WHERE user_id=?", (owner,)
                    ).fetchone()[0],
                ):
                    return False
                for asset, version in conn.execute("""
                    SELECT a.id, v.id FROM research_assets a LEFT JOIN asset_versions v ON v.asset_id=a.id
                    WHERE a.user_id=?
                """, (owner,)):
                    if not _denied(require_owned, conn, actor, "research_asset", asset):
                        return False
                    if version and not _denied(require_owned, conn, actor, "asset_version", version):
                        return False
                if role == "admin" or not project:
                    continue
                try:
                    scope, args = policy.literature_scope(conn, actor, owner, project)
                except AuthorizationError:
                    continue
                # Link both probes to the advised project so visibility alone distinguishes them.
                visible = conn.execute("""
                    WITH literature_items(id,user_id,visibility_level) AS
                        (VALUES ('probe-l1',?,'L1'), ('probe-l2',?,'L2')),
                    literature_project_links(literature_id,project_id) AS
                        (VALUES ('probe-l1',?), ('probe-l2',?))
                    SELECT li.id FROM literature_items li WHERE li.user_id=?
                """ + scope, (owner, owner, project, project, owner, *args)).fetchall()
                if [r[0] for r in visible] != ["probe-l2"]:
                    return False
    return True
