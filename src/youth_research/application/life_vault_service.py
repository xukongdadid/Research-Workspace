"""Encrypted life-domain storage and its session-scoped SQLite adapter."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import lzma
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4
import zlib
from zipfile import BadZipFile, ZipFile

from .task_calendar_service import ValidationError
from youth_research import EXPECTED_SCHEMA_VERSION, __version__
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.crypto.life_vault_crypto import (
    LifeVaultCryptoError, decrypt_aes_gcm, encrypt_aes_gcm, generate_recovery_code,
    key_store_slots, encode_key_store_slots, unwrap_key_store, wrap_key_store,
)

LIFE_SYNC_TABLES = ("life_sync_consent_records", "e2ee_life_envelopes")
LIFE_TABLES = (
    "book_transfer_requests", "cross_ledger_vouchers", "account_platform_allocations",
    "finance_migration_snapshots", "research_books", "research_groups",
    "accounts", "transaction_categories", "transactions", "budgets",
    "category_budgets", "savings_goals", "debts", "finance_import_batches",
    "transaction_splits", "finance_schedules", "finance_occurrences",
    "reconciliations", "point_accounts", "point_rule_templates", "point_bets",
    "point_transactions", "reward_categories", "reward_items", "reward_redemptions",
    "review_templates", "review_template_fields", "review_records",
    "daily_state_checkins", "daily_review_sessions", "daily_review_task_items",
    "daily_review_finance_items", "periodic_review_details", "periodic_review_versions",
    "review_change_history", "task_completion_revisions", "review_export_records",
    "growth_goals", "task_reward_rules", "streak_milestones", "streak_milestone_awards",
    "level_progresses", "level_change_records", "urgent_task_level_usage",
    "achievement_reward_records", *LIFE_SYNC_TABLES,
)
SHARED_LOGS = {
    "operation_logs": "module_name IN ('finance','review','points','rewards','growth')",
    "reminders": "entity_type IN ('debt','finance','review','review_record','daily_review')",
}
VAULT_BASE_TABLES = (
    # Growth goals are stored in app_settings. Retain their legacy table name in the scrub list.
    *(table for table in LIFE_TABLES if table != "growth_goals" and table not in LIFE_SYNC_TABLES),
    "users", *SHARED_LOGS, "reminder_logs", "app_settings",
    "archive_preferences", "operation_receipts", "background_jobs",
)
BACKUP_FILES = ("files/life_vault.enc", "files/life-vault.key.json")


class LifeVaultLockedError(ValidationError):
    pass


def table_names(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def vault_enabled(conn, user_id):
    return "life_vault_configs" in table_names(conn) and conn.execute(
        "SELECT 1 FROM life_vault_configs WHERE user_id=? AND enabled=1", (user_id,)
    ).fetchone() is not None


def guard_private_write(conn, vault, user_id, entity_type, entity_id, *other_entities):
    locked = vault.status()["locked"] if vault is not None else vault_enabled(conn, user_id)
    if locked:
        private = private_entity_ids(conn, user_id)
        private.update(excluded_attachment_parents(conn, include_missing=True))
        private = private_search_entities(conn, private)
        for kind, identity in ((entity_type, entity_id), *other_entities):
            if identity is None:
                continue
            table = PRIVATE_CONTENT.get(kind)
            missing = table is not None and conn.execute(
                f"SELECT 1 FROM {table} WHERE id=? AND user_id=?", (identity, user_id)
            ).fetchone() is None
            if (kind, identity) in private or missing:
                raise LifeVaultLockedError("Life vault is locked; private records cannot be changed")


def private_entity_ids(conn, user_id):
    return {(row[0], row[1]) for row in conn.execute(
        "SELECT r.entity_type,r.entity_id FROM tag_relations r JOIN tags t ON t.id=r.tag_id "
        "WHERE t.user_id=? AND t.is_deleted=0 AND lower(t.name)='life_private'", (user_id,)
    )}


# (parent kind, child kind, table, parent column, child column)
PRIVACY_EDGES = (
    ("research_project", "research_asset", "research_assets", "project_id", "id"),
    ("research_asset", "asset_version", "asset_versions", "asset_id", "id"),
    ("research_project", "experiment", "experiment_records", "project_id", "id"),
    ("research_project", "paper", "project_paper_links", "project_id", "paper_id"),
    ("research_project", "literature_item", "literature_project_links", "project_id", "literature_id"),
    ("research_project", "reading_note", "reading_notes", "project_id", "id"),
    ("research_project", "pdf_annotation", "pdf_annotations", "project_id", "id"),
    ("research_project", "advisor_item", "advisor_project_links", "project_id", "advisor_item_id"),
    ("research_project", "evidence_question", "evidence_questions", "project_id", "id"),
    ("paper", "paper_module", "paper_modules", "paper_id", "id"),
    ("paper", "paper_deadline", "paper_deadlines", "paper_id", "id"),
    ("advisor_item", "advisor_communication", "advisor_communications", "advisor_item_id", "id"),
    ("literature_item", "reading_note", "reading_notes", "literature_id", "id"),
    ("literature_item", "pdf_annotation", "pdf_annotations", "literature_id", "id"),
    ("evidence_question", "reading_note", "question_notes", "question_id", "note_id"),
    ("research_project", "whiteboard", "whiteboards", "project_id", "id"),
    ("research_project", "knowledge_relation", "knowledge_relations", "project_id", "id"),
    ("research_project", "research_map", "research_maps", "project_id", "id"),
    ("research_project", "project_shared_note", "project_shared_notes", "project_id", "id"),
    ("research_project", "project_comment", "project_comments", "project_id", "id"),
    ("research_map", "research_node", "research_nodes", "map_id", "id"),
    ("research_node", "research_edge", "research_edges", "source_node_id", "id"),
    ("research_node", "research_edge", "research_edges", "target_node_id", "id"),
    ("task", "calendar_event", "calendar_events", "linked_task_id", "id"),
)


def private_search_entities(conn, private, *, include_classified=True):
    from collections import defaultdict

    children = defaultdict(set)
    tables = table_names(conn)
    for parent, child, table, parent_column, child_column in PRIVACY_EDGES:
        if table not in tables:
            continue
        for parent_id, child_id in conn.execute(
            f"SELECT {parent_column}, {child_column} FROM {table} WHERE {parent_column} IS NOT NULL"
        ):
            children[parent, parent_id].add((child, child_id))
    for attachment_id, kind, identity in conn.execute(
        "SELECT attachment_id, entity_type, entity_id FROM attachment_links"
    ):
        children[kind, identity].add(("attachment", attachment_id))
    entities = set(private)
    if include_classified:
        entities.update(("research_asset", row[0]) for row in conn.execute(
            "SELECT id FROM research_assets WHERE data_classification='life_private'"
        ))
    pending = list(entities)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in entities:
                entities.add(child)
                pending.append(child)
    return entities


def private_literature_ids(conn, private):
    return {identity for kind, identity in private_search_entities(conn, private)
            if kind == "literature_item"}


def excluded_attachment_parents(conn, *, include_missing=False):
    """Find life-domain links and links whose parent is absent from the base database."""
    from .common_service import ATTACHMENT_ENTITY_TYPES

    tables = table_names(conn)
    include_missing = include_missing and "life_vault_configs" in tables and conn.execute(
        "SELECT 1 FROM life_vault_configs WHERE enabled=1"
    ).fetchone() is not None
    parents = set()
    for kind in ATTACHMENT_ENTITY_TYPES:
        table = PRIVATE_TABLES[kind]
        if table not in tables:
            continue
        if table in LIFE_TABLES:
            condition = "1"
        elif include_missing and kind in PRIVATE_CONTENT:
            condition = f"NOT EXISTS (SELECT 1 FROM {table} p WHERE p.id=l.entity_id)"
        else:
            continue
        parents.update((kind, row[0]) for row in conn.execute(
            f"SELECT DISTINCT l.entity_id FROM attachment_links l WHERE l.entity_type=? AND {condition}",
            (kind,),
        ))
    return parents


PRIVATE_TABLES = {
    "research_asset": "research_assets", "task": "tasks", "calendar_event": "calendar_events",
    "attachment": "attachments", "reading_note": "reading_notes",
    "literature_item": "literature_items", "research_project": "research_projects",
    "paper": "papers", "advisor_item": "advisor_items",
    "experiment": "experiment_records", "paper_module": "paper_modules",
    "paper_deadline": "paper_deadlines", "advisor_communication": "advisor_communications",
    "pdf_annotation": "pdf_annotations", "evidence_question": "evidence_questions",
    "transaction": "transactions", "review_record": "review_records",
}


PRIVATE_CONTENT = {
    kind: PRIVATE_TABLES[kind] for kind in ("task", "calendar_event", "attachment", "reading_note")
}
PRIVATE_CHILDREN = {
    "task": (("task_dependencies", "predecessor_task_id=? OR successor_task_id=?"),),
    "calendar_event": (("calendar_event_exceptions", "series_event_id=? OR replacement_event_id=?"),),
    "attachment": (("attachment_links", "attachment_id=?"),),
    "reading_note": (("reading_note_fields", "note_id=?"),),
}
PRIVATE_SCHEMA = (
    *PRIVATE_CONTENT.values(), "tags", "tag_relations",
    *(table for children in PRIVATE_CHILDREN.values() for table, _ in children),
)
PRIVATE_FILE_PREFIX = "files/private_files/"


def ensure_private_schema(source, mem):
    from importlib import import_module

    finance = import_module("youth_research.infrastructure.database.migrations.020_finance_account_architecture")
    existing = table_names(mem)
    for table in PRIVATE_SCHEMA:
        if table in existing:
            continue
        for (ddl,) in source.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('table','index') "
            "AND sql IS NOT NULL ORDER BY type DESC", (table,),
        ):
            mem.execute(ddl)
    if "schema_meta" not in existing:
        ddl, = source.execute("SELECT sql FROM sqlite_master WHERE name='schema_meta'").fetchone()
        mem.execute(ddl)
    version = source.execute("SELECT value,updated_at FROM schema_meta WHERE key='schema_version'").fetchone()
    if version and version[0] == finance.schema_version:
        if finance.finance_schema_needs_sync(mem):
            finance.sync_life_finance_schema(mem)
    if version:
        mem.execute("""INSERT INTO schema_meta(key,value,updated_at) VALUES ('schema_version',?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            WHERE value IS NOT excluded.value""", tuple(version))
    from .common_service import ensure_reading_note_attachment_links, ensure_reading_note_tags
    ensure_reading_note_tags(mem)
    ensure_reading_note_attachment_links(mem)


def _copy_rows(source, mem, table, predicate, params):
    rows = source.execute(f"SELECT * FROM {table} WHERE {predicate}", params)
    columns = ",".join(column[0] for column in rows.description)
    slots = ",".join("?" for _ in rows.description)
    mem.executemany(f"INSERT OR IGNORE INTO main.{table}({columns}) VALUES ({slots})", rows)


def _purge_database_pages(conn):
    conn.execute("VACUUM")
    if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
        raise ValidationError("Archive checkpoint is busy")

def private_entities(conn, user_id=None):
    tables = table_names(conn)
    private = set()
    if {"tag_relations", "tags"} <= tables:
        owners = (user_id,) if user_id is not None else (
            row[0] for row in conn.execute("SELECT DISTINCT user_id FROM tags"))
        for owner in owners:
            private.update(private_entity_ids(conn, owner))
    if "research_assets" in tables:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(research_assets)")}
        if "data_classification" in columns:
            sql = "SELECT id FROM research_assets WHERE data_classification='life_private'"
            args = ()
            if user_id is not None:
                sql += " AND user_id=?"
                args = (user_id,)
            private.update(("research_asset", row[0]) for row in conn.execute(sql, args))
    return private


def operation_touches_private(conn, operation, attachment_scope=None):
    kind = operation["entity_type"]
    identity = operation["entity_id"]
    snapshots = (operation["before_json"], operation["after_json"])
    if kind == "tag":
        return (
            any(_has_private_reference(snapshot, {"life_private"}, ignore_case=True)
                for snapshot in snapshots)
            or conn.execute("SELECT 1 FROM tags WHERE id=? AND lower(name)='life_private'",
                            (identity,)).fetchone() is not None
        )
    if kind != "attachment":
        return False
    if attachment_scope is None:
        parents = private_entities(conn) | excluded_attachment_parents(conn, include_missing=True)
        attachment_scope = private_search_entities(conn, parents)
    references = {value for _, value in attachment_scope}
    return (("attachment", identity) in attachment_scope
            or any(_has_private_reference(snapshot, references) for snapshot in snapshots))


def references_private_ids(fields, private_ids):
    return any(identity in value for value in fields if isinstance(value, str)
               for identity in private_ids)


def private_check_run_ids(conn, private_ids, *, run_id=None):
    if not private_ids or "pre_submission_check_runs" not in table_names(conn):
        return set()
    where, params = (" WHERE id=?", (run_id,)) if run_id is not None else ("", ())
    runs = {
        row[0] for row in conn.execute("SELECT id, * FROM pre_submission_check_runs" + where, params)
        if references_private_ids(tuple(row)[1:], private_ids)
    }
    if "pre_submission_check_items" in table_names(conn):
        where = " WHERE run_id=?" if run_id is not None else ""
        runs.update(
            row[0] for row in conn.execute("SELECT run_id, * FROM pre_submission_check_items" + where, params)
            if references_private_ids(tuple(row)[1:], private_ids)
        )
    return runs


PRIVATE_PATH_FIELDS = {
    "research_asset": ("research_assets", ("original_path", "managed_path")),
    "asset_version": ("asset_versions", ("snapshot_path", "managed_path", "original_path")),
    "literature_item": ("literature_items", ("local_path",)),
    "attachment": ("attachments", ("original_path", "managed_path")),
}


def private_reference_matcher(conn, private):
    """Match private IDs and stored paths in operational data."""
    identities = {identity for _, identity in private if identity}
    markers = {identity for identity in identities if len(identity) >= 16}
    short_ids = identities - markers
    tables = table_names(conn)
    for kind, (table, fields) in PRIVATE_PATH_FIELDS.items():
        if table not in tables:
            continue
        if any(row[1] == "storage_path" for row in conn.execute(f"PRAGMA table_info({table})")):
            fields = (*fields, "storage_path")
        for entity_kind, identity in private:
            if entity_kind != kind:
                continue
            for row in conn.execute(f"SELECT {','.join(fields)} FROM {table} WHERE id=?", (identity,)):
                for path in filter(None, row):
                    normalized = path.replace(chr(92), "/").replace("//", "/")
                    filename = normalized.rsplit("/", 1)[-1]
                    if "/" in normalized and filename not in {"", ".", ".."}:
                        markers.add(normalized)
                        parts = normalized.split("/")
                        roots = {"attachments", "files", "projects", "managed_files", "exports", "backups"}
                        markers.update("/".join(parts[index:]) for index, part in enumerate(parts[:-1])
                                       if part in roots)
    alternatives = [re.escape(marker) for marker in sorted(markers)]
    if short_ids:
        # Short legacy IDs can also occur inside unrelated words.
        alternatives.append(
            r"(?<![^\W_])(?:" + "|".join(map(re.escape, sorted(short_ids))) + r")(?![^\W_])"
        )
    if not alternatives:
        return lambda value: False
    pattern = re.compile("|".join(alternatives))

    def matches(value):
        if isinstance(value, str):
            if pattern.search(value.replace(chr(92), "/").replace("//", "/")):
                return True
            try:
                decoded = json.loads(value)
            except ValueError:
                return False
            return isinstance(decoded, (dict, list)) and matches(decoded)
        if isinstance(value, dict):
            return any(matches(key) or matches(item) for key, item in value.items())
        if isinstance(value, (tuple, list)):
            return any(map(matches, value))
        return False

    return matches


def locked_private_reference_matcher(conn, user_id):
    roots = private_entity_ids(conn, user_id) | excluded_attachment_parents(conn, include_missing=True)
    return private_reference_matcher(conn, private_search_entities(conn, roots))


def sanitized_backup_record(row, matches):
    if matches(row["backup_path"]):
        return None
    raw = row.get("manifest_json")
    if not raw or not matches(raw):
        return row
    try:
        manifest = json.loads(raw)
    except ValueError:
        manifest = None
    if isinstance(manifest, dict) and isinstance(manifest.get("entries"), list):
        manifest["entries"] = [entry for entry in manifest["entries"] if not matches(entry)]
    return {**row, "manifest_json": (
        json.dumps(manifest, ensure_ascii=False) if isinstance(manifest, dict) and not matches(manifest) else None
    )}


SNAPSHOT_DEPENDENT_TABLES = (
    "archive_download_tokens", "archive_records", "submission_reviews", "submission_package_items",
    "submission_packages", "upload_sessions", "project_memberships", "project_stage_gates",
    "collaboration_notifications", "guidance_history", "guidance_relations",
    "migration_reconciliation_items", "migration_batches",
)


def scrub_snapshot_dependents(conn, private):
    # The disposable snapshot has foreign keys disabled during this cleanup.
    # Follow foreign keys and frozen-manifest references before removing history.
    tables = [table for table in SNAPSHOT_DEPENDENT_TABLES if table in table_names(conn)]
    excluded = {(PRIVATE_TABLES.get(kind, kind), identity) for kind, identity in private}
    excluded.update(("asset_versions", identity) for kind, identity in private if kind == "asset_version")
    excluded.update(("pre_submission_check_runs", identity) for identity in
                    private_check_run_ids(conn, {identity for _, identity in private}))
    rows = {}
    for table in tables:
        cursor = conn.execute(f"SELECT * FROM {table}")
        columns = [column[0] for column in cursor.description]
        rows[table] = [dict(zip(columns, row)) for row in cursor]
    foreign_keys = {table: [(fk[2], fk[3]) for fk in conn.execute(f"PRAGMA foreign_key_list({table})")]
                    for table in tables}

    while True:
        matches = private_reference_matcher(conn, private | excluded)
        found = set()
        for table, records in rows.items():
            key = "token_hash" if table == "archive_download_tokens" else "id"
            for row in records:
                if (any((parent, row[field]) in excluded for parent, field in foreign_keys[table])
                        or matches((row.get("manifest_json"), row.get("relative_path"),
                                    row.get("manifest_meta_json"), row.get("target_id"),
                                    row.get("deep_link"), row.get("report_json"),
                                    row.get("entity_id")))):
                    found.add((table, row[key]))
                    if table == "submission_package_items":
                        found.add(("submission_packages", row["submission_id"]))
        if found <= excluded:
            break
        excluded.update(found)

    triggers = [(name, sql) for name, table, sql in conn.execute(
        "SELECT name,tbl_name,sql FROM sqlite_master WHERE type='trigger'"
    ) if table in tables]
    for name, _ in triggers:
        conn.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')
    storage = set()
    for table in tables:
        key = "token_hash" if table == "archive_download_tokens" else "id"
        for row in rows[table]:
            if (table, row[key]) in excluded:
                conn.execute(f"DELETE FROM {table} WHERE {key}=?", (row[key],))
                if row.get("storage_object_id"):
                    storage.add(row["storage_object_id"])
    if storage:
        conn.executemany(
            "DELETE FROM server_storage_objects WHERE id=? "
            "AND NOT EXISTS (SELECT 1 FROM submission_package_items WHERE storage_object_id=?) "
            "AND NOT EXISTS (SELECT 1 FROM upload_sessions WHERE storage_object_id=?)",
            ((identity, identity, identity) for identity in storage),
        )
    for _, sql in triggers:
        conn.execute(sql)
    return {(table, identity) for table, identity in excluded if table in tables}


def scrub_private_references(conn, private, *, research_backup=False, private_only=False, matches=None):
    tables = table_names(conn)
    private = private_search_entities(conn, private, include_classified=not private_only)
    if matches is None:
        matches = private_reference_matcher(conn, private)
    for table, field, replacement in (
        ("research_maps", "official_payload_json", "{}"),
        ("experiment_records", "input_assets_json", "[]"),
        ("experiment_records", "output_assets_json", "[]"),
    ):
        if table in tables and field in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.executemany(f"UPDATE {table} SET {field}=? WHERE id=?",
                             [(replacement, identity) for identity, value in
                              conn.execute(f"SELECT id,{field} FROM {table}") if matches(value)])
    private_ids = {identity for _, identity in private}
    for table in (() if private_only else LIFE_TABLES):
        if table in tables:
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if "id" in columns:
                private_ids.update(row[0] for row in conn.execute(f"SELECT id FROM {table}"))
    if not private_only and "background_jobs" in tables:
        private_ids.update(row[0] for row in conn.execute(
            "SELECT id FROM background_jobs WHERE kind='finance/import_preview'"))
    sensitive_names = set(LIFE_TABLES) | {
        "finance", "review", "growth", "points", "rewards", "transaction",
        "review_record", "daily_review", "debt", "life_private",
    }
    if private_only:
        sensitive_names.clear()
    auxiliary = ("research_nodes", "research_edges", "whiteboards", "knowledge_relations",
                 "project_shared_notes", "project_comments")
    # Deleting a row can make references to its own ID private as well.
    removed_ids = set(private_ids)
    while removed_ids:
        private_ids.update(removed_ids)
        removed_ids = set()
        for table in auxiliary:
            if table not in tables:
                continue
            for row in conn.execute(f"SELECT * FROM {table}").fetchall():
                fields = tuple(row)
                if not (matches(fields) or _has_private_reference(fields, private_ids)):
                    continue
                if table == "research_nodes" and "research_edges" in tables:
                    edges = conn.execute(
                        "DELETE FROM research_edges WHERE source_node_id=? OR target_node_id=? RETURNING id",
                        (row[0], row[0]),
                    )
                    removed_ids.update(identity for identity, in edges)
                conn.execute(f"DELETE FROM {table} WHERE id=?", (row[0],))
                removed_ids.add(row[0])
    for table in ("operation_receipts", "operation_logs", "recycle_bin_items", "reminders", "background_jobs", "backup_records"):
        if table not in tables:
            continue
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        for row in conn.execute(f"SELECT rowid, * FROM {table}").fetchall():
            fields = dict(zip(columns, tuple(row)[1:]))
            if table == "backup_records":
                cleaned = sanitized_backup_record(fields, matches)
                if cleaned is None:
                    conn.execute("DELETE FROM backup_records WHERE rowid=?", (row[0],))
                elif cleaned != fields:
                    conn.execute("UPDATE backup_records SET manifest_json=? WHERE rowid=?",
                                 (cleaned["manifest_json"], row[0]))
                continue
            touches_private = matches(tuple(fields.values()))
            if (table == "operation_logs" and not touches_private
                    and fields.get("entity_type") == "tag"
                    and not research_backup and not private_only
                    and operation_touches_private(conn, fields)):
                conn.execute(
                    "UPDATE operation_logs SET is_undoable=0, before_json=NULL, "
                    "after_json=?, reason=NULL WHERE rowid=?",
                    (json.dumps({"name": "life_private"}), row[0]),
                )
                continue
            if (touches_private
                    or fields.get("entity_id") in private_ids
                    or fields.get("entity_type") in sensitive_names
                    or fields.get("module_name") in sensitive_names
                    or any(value in sensitive_names for value in fields.values() if isinstance(value, str))
                    or any(_has_private_reference(fields.get(key), private_ids | sensitive_names)
                           for key in columns if key.endswith("_json"))):
                if table == "reminders" and "reminder_logs" in tables:
                    conn.execute("DELETE FROM reminder_logs WHERE reminder_id=?", (fields["id"],))
                conn.execute(f"DELETE FROM {table} WHERE rowid=?", (row[0],))
    if "pre_submission_check_runs" in tables:
        run_ids = private_check_run_ids(conn, private_ids)
        for table, key in (("pre_submission_check_runs", "id"), ("pre_submission_check_items", "run_id")):
            if table in tables:
                run_ids.update(row[0] for row in conn.execute(f"SELECT {key}, * FROM {table}")
                               if matches(tuple(row)[1:]))
        runs = [(identity,) for identity in run_ids]
        # Research snapshots and vault migrations can run with foreign keys disabled.
        if "pre_submission_check_items" in tables:
            conn.executemany("DELETE FROM pre_submission_check_items WHERE run_id=?", runs)
        conn.executemany("DELETE FROM pre_submission_check_runs WHERE id=?", runs)
    for index in ("global_search_fts", "research_search_fts"):
        if index in tables:
            rows = conn.execute(f"SELECT rowid, * FROM {index}").fetchall()
            conn.executemany(f"DELETE FROM {index} WHERE rowid=?",
                             ((row[0],) for row in rows if matches(tuple(row)[1:])))
    if research_backup and "tag_relations" in tables:
        conn.executemany("DELETE FROM tag_relations WHERE entity_type=? AND entity_id=?", private)


def _has_private_reference(value, references, *, ignore_case=False):
    if isinstance(value, str):
        if (value.lower() if ignore_case else value) in references:
            return True
        try:
            decoded = json.loads(value)
        except ValueError:
            return False
        return isinstance(decoded, (dict, list)) and _has_private_reference(decoded, references, ignore_case=ignore_case)
    if isinstance(value, dict):
        return any(_has_private_reference(item, references, ignore_case=ignore_case) for item in value.values())
    if isinstance(value, list):
        return any(_has_private_reference(item, references, ignore_case=ignore_case) for item in value)
    return False


def _remove_private_attachment_undo_logs(conn, private):
    if "operation_logs" not in table_names(conn):
        return
    logs = conn.execute(
        "SELECT id, entity_type, entity_id, before_json, after_json FROM operation_logs "
        "WHERE entity_type='attachment' AND is_undoable=1"
    ).fetchall()
    if not logs:
        return
    parents = private | excluded_attachment_parents(conn, include_missing=True)
    scope = private_search_entities(conn, parents)
    columns = ("id", "entity_type", "entity_id", "before_json", "after_json")
    for row in logs:
        operation = dict(zip(columns, row))
        if operation_touches_private(conn, operation, scope):
            conn.execute("DELETE FROM operation_logs WHERE id=?", (operation["id"],))


def purge_reader_drafts(conn, private, *, user_id=None, discard_orphans=False):
    if "reader_drafts" not in table_names(conn):
        return
    owner_clause = " AND user_id=?" if user_id is not None else ""
    owner_args = (user_id,) if user_id is not None else ()
    for kind, column in (("reading_note", "note_key"), ("literature_item", "literature_id"),
                         ("research_project", "project_key")):
        conn.executemany(f"DELETE FROM reader_drafts WHERE {column}=?" + owner_clause,
                         ((identity, *owner_args) for entity, identity in private if entity == kind))
    if discard_orphans and "reading_notes" in table_names(conn):
        conn.execute("DELETE FROM reader_drafts WHERE note_key <> '' AND NOT EXISTS "
                     "(SELECT 1 FROM reading_notes WHERE id=reader_drafts.note_key "
                     "AND user_id=reader_drafts.user_id)" + owner_clause, owner_args)


def reader_draft_journals(base_dir, private=None, *, settings_dir=None):
    directory = (settings_dir or base_dir / "settings") / "reader-drafts"
    if directory.is_symlink() or not directory.is_dir():
        return
    for path in (*directory.glob("*.json"), *directory.glob("*.json.next")):
        if path.is_symlink() or not path.is_file():
            continue
        if private is None:
            yield path
            continue
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, FileNotFoundError):
            continue
        if not isinstance(row, dict):
            continue
        payload = row.get("payload")
        note_keys = [row.get(key) for key in ("note_id", "note_key", "key")]
        if isinstance(payload, dict):
            note_keys.extend(payload.get(key) for key in ("note_id", "note_key", "key"))
        references = [("reading_note", key) for key in note_keys]
        references.extend((("literature_item", row.get("literature_id")),
                           ("research_project", row.get("project_id"))))
        if any(isinstance(identity, str) and (kind, identity) in private
               for kind, identity in references):
            yield path


def purge_life_rows(conn, *, include_config=False, private=None):
    tables = table_names(conn)
    if private is None:
        private = private_entities(conn)
    purge_reader_drafts(conn, private_search_entities(conn, private), discard_orphans=include_config)
    _remove_private_attachment_undo_logs(conn, private)
    scrub_private_references(conn, private, research_backup=include_config)
    if "reminder_logs" in tables and "reminders" in tables:
        conn.execute("DELETE FROM reminder_logs WHERE reminder_id IN "
                     f"(SELECT id FROM reminders WHERE {SHARED_LOGS['reminders']})")
    if {"tasks", "daily_review_task_items"} <= tables:
        conn.execute(
            "UPDATE tasks SET completion_summary=NULL WHERE EXISTS (SELECT 1 FROM daily_review_task_items d"
            " WHERE d.source_task_id=tasks.id AND d.sync_applied=1 AND d.note IS NOT NULL"
            " AND trim(d.note) <> '' AND trim(d.note)=tasks.completion_summary)"
        )
    for table, predicate in SHARED_LOGS.items():
        if table in tables:
            conn.execute(f"DELETE FROM {table} WHERE {predicate}")
    if include_config:
        for table in LIFE_SYNC_TABLES:
            if table in tables:
                # Export only. Keep the schema and append-only guarantees in the restored database.
                triggers = list(conn.execute(
                    "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)
                ))
                for name, _ in triggers:
                    escaped = name.replace('"', '""')
                    conn.execute(f'DROP TRIGGER "{escaped}"')
                conn.execute(f"DELETE FROM {table}")
                for _, ddl in triggers:
                    conn.execute(ddl)
    for table in (*LIFE_TABLES, *(("life_vault_configs",) if include_config else ())):
        if table in tables and table not in LIFE_SYNC_TABLES:
            conn.execute(f"DELETE FROM {table}")
    if "global_search_fts" in tables:
        sql = ("SELECT user_id,entity_type,entity_id,title,body FROM global_search_fts "
               "WHERE entity_type NOT IN ('transaction','review_record')")
        if {"tags", "tag_relations"} <= tables:
            sql += (" AND NOT EXISTS (SELECT 1 FROM tag_relations r JOIN tags t ON t.id=r.tag_id "
                    "WHERE t.user_id=global_search_fts.user_id AND t.is_deleted=0 "
                    "AND lower(t.name)='life_private' AND r.entity_type=global_search_fts.entity_type "
                    "AND r.entity_id=global_search_fts.entity_id)")
        retained = conn.execute(sql).fetchall()
        conn.execute("DELETE FROM global_search_fts")
        conn.executemany("INSERT INTO global_search_fts(user_id,entity_type,entity_id,title,body) "
                         "VALUES(?,?,?,?,?)", retained)
    if "background_jobs" in tables:
        conn.execute("DELETE FROM background_jobs WHERE kind='finance/import_preview'")
    if "archive_preferences" in tables:
        conn.execute("DELETE FROM archive_preferences WHERE key LIKE '%:quick_entry'")
    if "app_settings" in tables:
        conn.execute("DELETE FROM app_settings WHERE setting_key IN ('growth.goals','review.reminder_settings')")


def _atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{uuid4().hex}.partial")
    try:
        with partial.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


class LifeVaultService:
    def __init__(self, connection_manager, user_id, paths=None, *, clock=time.monotonic, archive_primary_user_id=None):
        self.base_connection_manager = connection_manager
        self.user_id = user_id
        self.authenticated_archive = archive_primary_user_id is not None
        database = Path(connection_manager.path_string).resolve()
        self.base_dir = database.parent.parent
        if paths is not None:
            configured_base = Path(paths.base_dir).resolve()
            if configured_base not in {self.base_dir, database.parent}:
                raise ValidationError("Vault archive path mismatch")
            self.base_dir = configured_base
        self.life_dir = self.base_dir / "life"
        private_dir = self.base_dir / "private"
        self.settings_dir = self.base_dir / "settings"
        if archive_primary_user_id is not None and user_id != archive_primary_user_id:
            self.life_dir = self.life_dir / "users" / user_id
            private_dir = private_dir / "users" / user_id
        if self.authenticated_archive:
            self.settings_dir = self.settings_dir / "users" / user_id
        self.vault_path = self.life_dir / "life_vault.enc"
        self.key_path = private_dir / "life-vault.key.json"
        self.cleanup_path = self.key_path.with_name("life-vault-cleanup.json")
        self._cleanup_state = None
        self.clock = clock
        self._mem_conn = None
        self._dek = None
        self._last_activity = None
        self.connection_manager = LifeConnectionManager(self)

    def _config(self):
        with self.base_connection_manager.read_connection() as conn:
            if "life_vault_configs" not in table_names(conn):
                return {}
            row = conn.execute("SELECT * FROM life_vault_configs WHERE user_id=?", (self.user_id,)).fetchone()
        return dict(row) if row else {}

    def _record_vault_schema(self, conn, schema):
        if "vault_schema_version" in {row[1] for row in conn.execute("PRAGMA table_info(life_vault_configs)")}:
            conn.execute("UPDATE life_vault_configs SET vault_schema_version=? WHERE user_id=?",
                         (schema, self.user_id))

    def _update(self, **values):
        now = utc_now_iso()
        with self.base_connection_manager.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO life_vault_configs(user_id,created_at,updated_at) VALUES(?,?,?)",
                         (self.user_id, now, now))
            values["updated_at"] = now
            assignments = ", ".join(f"{key}=?" for key in values)
            conn.execute(f"UPDATE life_vault_configs SET {assignments} WHERE user_id=?",
                         (*values.values(), self.user_id))

    def _expire(self, config):
        if (self._mem_conn is not None and not self._mem_conn.in_transaction
                and self.clock() - self._last_activity >= config["auto_lock_minutes"] * 60):
            self.lock()
            return True
        return False

    def _read_cleanup(self):
        if self._cleanup_state is not None:
            return self._cleanup_state
        try:
            return json.loads(self.cleanup_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(pending_unlink=[], db_purge_pending=False)

    def pending_plaintext_paths(self):
        return {Path(path).resolve() for path in self._read_cleanup()["pending_unlink"]}

    def _cleanup_status(self):
        try:
            state = self._read_cleanup()
        except (OSError, ValueError):
            return dict(cleanup_pending=True, cleanup_warnings=["cleanup_state_unavailable"])
        warnings = []
        if state["pending_unlink"]:
            warnings.append("plaintext_unlink_failed")
        if state["db_purge_pending"]:
            warnings.append("database_purge_failed")
        if self._cleanup_state is not None:
            warnings.append("cleanup_state_write_failed")
        return dict(cleanup_pending=bool(warnings), cleanup_warnings=warnings)

    def _finish_cleanup(self, conn, paths, purge):
        pending = []
        for path in paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pending.append(str(path))
        if purge:
            for _ in range(3):
                try:
                    _purge_database_pages(conn)
                except (OSError, sqlite3.Error, ValidationError):
                    continue
                purge = False
                break
        state = dict(pending_unlink=sorted(pending), db_purge_pending=purge)
        try:
            if pending or purge:
                _atomic_write(self.cleanup_path, json.dumps(state).encode("utf-8"))
            else:
                self.cleanup_path.unlink(missing_ok=True)
        except OSError:
            self._cleanup_state = state
        else:
            self._cleanup_state = None

    def retry_cleanup(self, *, purge=False):
        try:
            state = self._read_cleanup()
            purge = purge or state["db_purge_pending"]
            if state["pending_unlink"] or purge or self._cleanup_state is not None:
                with closing(self.base_connection_manager.connect()) as conn:
                    self._finish_cleanup(conn, state["pending_unlink"], purge)
        except (OSError, sqlite3.Error, ValueError):
            return {**self.status(), "cleanup_pending": True,
                    "cleanup_warnings": ["cleanup_retry_failed"]}
        return self.status()

    def status(self):
        config = self._config()
        self._expire(config)
        enabled = bool(config.get("enabled"))
        if enabled:
            failed = []
            for path in reader_draft_journals(self.base_dir, settings_dir=self.settings_dir):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    failed.append(str(path))
            if failed:
                try:
                    state = self._read_cleanup()
                except (OSError, ValueError):
                    state = dict(pending_unlink=[], db_purge_pending=False)
                pending = sorted({*state.get("pending_unlink", []), *failed})
                new_state = dict(pending_unlink=pending, db_purge_pending=bool(state.get("db_purge_pending")))
                try:
                    _atomic_write(self.cleanup_path, json.dumps(new_state).encode("utf-8"))
                except OSError:
                    self._cleanup_state = new_state
        return dict(enabled=enabled, locked=enabled and self._mem_conn is None,
                    unlocked=enabled and self._mem_conn is not None,
                    key_version=config.get("key_version", 1),
                    auto_lock_minutes=config.get("auto_lock_minutes", 15),
                    sync_enabled=bool(config.get("sync_enabled")),
                    has_recovery_code=enabled and self.key_path.is_file(),
                    last_unlocked_at=config.get("last_unlocked_at"),
                    last_life_backup_at=config.get("last_life_backup_at"),
                    key_fingerprint=config.get("key_fingerprint", ""),
                    **self._cleanup_status())

    @staticmethod
    def _minutes(value):
        if type(value) is not int or not 1 <= value <= 240:
            raise ValidationError("自动锁定时间必须为 1 至 240 分钟")
        return value

    @staticmethod
    def _password(value):
        if not isinstance(value, str) or len(value) < 8:
            raise ValidationError("生活域口令至少需要 8 个字符")

    def update_settings(self, auto_lock_minutes=None, sync_enabled=None, sync_confirmed=False):
        settings = {}
        if auto_lock_minutes is not None:
            settings["auto_lock_minutes"] = self._minutes(auto_lock_minutes)
        if sync_enabled is not None:
            if type(sync_enabled) is not bool or (sync_enabled and sync_confirmed is not True):
                raise ValidationError("Sync requires a boolean value and explicit confirmation when enabled")
            settings["sync_enabled"] = int(sync_enabled)
        if settings:
            self._update(**settings)
        return self.status()

    def _aad(self, fingerprint):
        return f"{self.user_id}:{fingerprint}".encode("utf-8")

    def _memory(self):
        conn = sqlite3.connect(":memory:", isolation_level=None, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    def _attach_research(self, conn):
        database = Path(self.base_connection_manager.path_string).resolve()
        conn.execute("ATTACH DATABASE ? AS research", (database.as_uri() + "?mode=rw",))
        conn.set_authorizer(_authorize_research_access)

    def _load(self, dek, blob, aad):
        conn = self._memory()
        try:
            conn.deserialize(decrypt_aes_gcm(dek, blob, aad))
            if conn.execute("PRAGMA main.integrity_check").fetchone()[0] != "ok":
                raise ValidationError("生活域数据库完整性校验失败")
            with self.base_connection_manager.read_connection() as source:
                ensure_private_schema(source, conn)
            self._attach_research(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    def _encrypted(self, conn, dek, aad):
        raw = conn.serialize()
        blob = encrypt_aes_gcm(dek, raw, aad)
        if decrypt_aes_gcm(dek, blob, aad) != raw:
            raise ValidationError("生活域加密校验失败")
        return blob

    def _install(self, blob, envelope):
        previous = self.vault_path.read_bytes() if self.vault_path.exists() else None
        _atomic_write(self.vault_path, blob)
        try:
            _atomic_write(self.key_path, envelope)
        except BaseException:
            if previous is None:
                self.vault_path.unlink(missing_ok=True)
            else:
                _atomic_write(self.vault_path, previous)
            raise

    @contextmanager
    def _install_transaction(self, blob, envelope, files=None):
        files = files or {}
        paths = (self.vault_path, self.key_path, *files)
        previous = [path.read_bytes() if path.exists() else None for path in paths]
        try:
            for path, content in files.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write(path, content)
            self._install(blob, envelope)
            yield
        except BaseException:
            for path, content in zip(paths, previous):
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write(path, content)
            raise

    def _attachment_path(self, attachment_id):
        if not attachment_id or any(char in attachment_id for char in '/\\:') or attachment_id in {".", ".."}:
            raise ValidationError("Invalid attachment ID")
        return self.life_dir / "private_files" / f"{attachment_id}.enc"

    @staticmethod
    def _attachment_aad(user_id, attachment_id):
        return f"{user_id}:att:{attachment_id}".encode("utf-8")

    def write_private_attachment(self, attachment_id, raw):
        if self.require_unlocked() is None:
            raise ValidationError("Life vault is disabled")
        destination = self._attachment_path(attachment_id)
        _atomic_write(destination, encrypt_aes_gcm(
            self._dek, raw, self._attachment_aad(self.user_id, attachment_id)))
        return destination

    def read_private_attachment_bytes(self, attachment_id):
        if self.require_unlocked() is None:
            raise ValidationError("Life vault is disabled")
        return decrypt_aes_gcm(self._dek, self._attachment_path(attachment_id).read_bytes(),
                               self._attachment_aad(self.user_id, attachment_id))

    def _move_private_rows(self, source, mem, targets, dek, plaintext_files, encrypted_files, *, include_life=False):
        ensure_private_schema(source, mem)
        roots = {(kind, identity) for kind, identity in targets if kind in PRIVATE_CONTENT}
        roots.update((kind, identity) for kind, identity in targets if kind in {"transaction", "review_record"})
        if include_life:
            roots.update(excluded_attachment_parents(source))
        draft_scope = private_search_entities(source, roots | targets, include_classified=False)
        purge_reader_drafts(source, draft_scope, user_id=self.user_id)
        plaintext_files.update(reader_draft_journals(self.base_dir, draft_scope, settings_dir=self.settings_dir))
        targets = {(kind, identity) for kind, identity in private_search_entities(source, roots, include_classified=False)
                   if kind in PRIVATE_CONTENT}
        matches = private_reference_matcher(source, targets)
        for kind, identity in sorted(targets):
            table = PRIVATE_CONTENT[kind]
            params = (identity, self.user_id)
            row = source.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?", params).fetchone()
            if row is None:
                continue
            _copy_rows(source, mem, table, "id=? AND user_id=?", params)
            if kind == "attachment":
                self._encrypt_attachment(mem, row, dek, plaintext_files, encrypted_files)
            relation = (kind, identity)
            where_relation = "entity_type=? AND entity_id=?"
            _copy_rows(source, mem, "tags",
                       f"id IN (SELECT tag_id FROM tag_relations WHERE {where_relation})", relation)
            children = [
                (child, predicate, (identity,) * predicate.count("?"))
                for child, predicate in PRIVATE_CHILDREN[kind]
            ]
            children.extend((
                ("reminder_logs", f"reminder_id IN (SELECT id FROM reminders WHERE {where_relation})", relation),
                ("reminders", where_relation, relation),
                ("tag_relations", where_relation, relation),
            ))
            for child, predicate, child_params in children:
                _copy_rows(source, mem, child, predicate, child_params)
                source.execute(f"DELETE FROM {child} WHERE {predicate}", child_params)
            source.execute("DELETE FROM global_search_fts WHERE entity_type=? AND entity_id=?", relation)
            if kind == "reading_note" and "research_search_fts" in table_names(source):
                source.execute("DELETE FROM research_search_fts WHERE entity_id=?", (identity,))
        scrub_private_references(source, targets, private_only=True, matches=matches)
        for kind, identity in sorted(targets):
            source.execute(f"DELETE FROM {PRIVATE_CONTENT[kind]} WHERE id=? AND user_id=?",
                           (identity, self.user_id))
        if targets:
            # Rebuild FTS5 segments to discard tokens retained by logical deletes.
            for index in ("global_search_fts", "research_search_fts"):
                if index in table_names(source):
                    source.execute(f"INSERT INTO {index}({index}) VALUES ('rebuild')")

    def _encrypt_attachment(self, mem, row, dek, plaintext_files, encrypted_files):
        roots = tuple((self.base_dir / name).resolve() for name in ("attachments", "projects"))
        managed = {}
        for field in ("managed_path", "original_path"):
            if not row[field]:
                continue
            path = Path(row[field]).resolve()
            if path.is_relative_to(roots[0]) or (
                path.is_relative_to(roots[1]) and
                (field == "managed_path" or "attachments" in path.relative_to(roots[1]).parts)
            ):
                managed[field] = path
        if not managed:
            return
        canonical = managed.get("managed_path") or managed["original_path"]
        destination = self._attachment_path(row["id"])
        encrypted_files[destination] = encrypt_aes_gcm(
            dek, canonical.read_bytes(), self._attachment_aad(self.user_id, row["id"]))
        original = str(destination) if "original_path" in managed else row["original_path"]
        mem.execute("UPDATE main.attachments SET original_path=?, managed_path=? WHERE id=?",
                    (original, str(destination), row["id"]))
        plaintext_files.update(managed.values())

    def stores_private_content(self, kind, identity, *, writing=False):
        table = PRIVATE_TABLES.get(kind)
        if kind not in PRIVATE_CONTENT and table not in LIFE_TABLES:
            return False
        status = self.status() if table else {}
        if not status.get("enabled"):
            return False
        query = f"SELECT 1 FROM main.{table} WHERE id=? AND user_id=?"
        params = (identity, self.user_id)
        if status["unlocked"]:
            return self.require_unlocked().execute(query, params).fetchone() is not None
        if writing:
            with self.base_connection_manager.read_connection() as source:
                if source.execute(query, params).fetchone() is None:
                    self.require_unlocked()
        return False

    def migrate_private_entity(self, entity_type, entity_id, *, tag_ids=None, replace_tags=False):
        if entity_type not in PRIVATE_CONTENT:
            raise ValidationError("Unsupported private content type")
        self._migrate_private_entities({(entity_type, entity_id)}, tag_ids=tag_ids, replace_tags=replace_tags)

    def _migrate_private_entities(self, targets, *, tag_ids=None, replace_tags=False, prepare=None):
        mem = self.require_unlocked()
        if mem is None:
            raise ValidationError("Private content migration requires an enabled vault")
        plaintext_files, encrypted_files = set(), {}
        with closing(self.base_connection_manager.connect()) as source:
            source.execute("PRAGMA foreign_keys=OFF")
            source.execute("PRAGMA secure_delete=ON")
            source.execute("BEGIN IMMEDIATE")
            mem.execute("BEGIN")
            try:
                result = prepare(source) if prepare is not None else None
                if tag_ids is not None:
                    entity_type, entity_id = next(iter(targets))
                    self._prepare_private_tags(source, mem, entity_type, entity_id, tag_ids, replace_tags)
                self._move_private_rows(source, mem, targets, self._dek, plaintext_files, encrypted_files)
                fingerprint = source.execute(
                    "SELECT key_fingerprint FROM life_vault_configs WHERE user_id=?", (self.user_id,),
                ).fetchone()[0]
                blob = self._encrypted(mem, self._dek, self._aad(fingerprint))
                with self._install_transaction(blob, self.key_path.read_bytes(), encrypted_files):
                    source.commit()
            except BaseException:
                mem.rollback()
                raise
            mem.commit()
            cleanup = self._read_cleanup()
            self._finish_cleanup(source, plaintext_files | set(cleanup["pending_unlink"]), True)
            return result

    def _prepare_private_tags(self, source, mem, kind, identity, tag_ids, replace_tags):
        from .common_service import ensure_reading_note_tags

        table = PRIVATE_CONTENT[kind]
        owned = f"SELECT 1 FROM main.{table} WHERE id=? AND user_id=?"
        params = (identity, self.user_id)
        already_private = mem.execute(owned, params).fetchone() is not None
        if not already_private and source.execute(owned, params).fetchone() is None:
            raise ValidationError("Private entity does not exist")
        target = mem if already_private else source
        ensure_reading_note_tags(target)
        if replace_tags:
            target.execute("DELETE FROM main.tag_relations WHERE entity_type=? AND entity_id=?", (kind, identity))
        for tag_id in tag_ids:
            if source.execute("SELECT 1 FROM tags WHERE id=? AND user_id=? AND is_deleted=0",
                              (tag_id, self.user_id)).fetchone() is None:
                raise ValidationError("Tag does not exist")
            if already_private:
                _copy_rows(source, mem, "tags", "id=?", (tag_id,))
            target.execute(
                "INSERT OR IGNORE INTO main.tag_relations(id,tag_id,entity_type,entity_id,created_at) "
                "VALUES(?,?,?,?,?)", (str(uuid4()), tag_id, kind, identity, utc_now_iso()),
            )

    def _archive_life_selection(self, conn, reminder_filter):
        """Select life rows before deleting parents that determine child ownership."""
        child_owners = {
            "transaction_splits": ("transaction_id", "transactions", "id"),
            "finance_occurrences": ("schedule_id", "finance_schedules", "id"),
            "point_transactions": ("point_account_id", "point_accounts", "id"),
            "review_template_fields": ("template_id", "review_templates", "id"),
            "daily_review_task_items": ("review_id", "daily_review_sessions", "review_id"),
            "daily_review_finance_items": ("review_id", "daily_review_sessions", "review_id"),
            "task_completion_revisions": ("review_id", "daily_review_sessions", "review_id"),
            "periodic_review_details": ("review_id", "review_records", "id"),
            "periodic_review_versions": ("review_id", "review_records", "id"),
            "review_change_history": ("review_id", "review_records", "id"),
        }
        user = (self.user_id,)
        selection = {
            "users": ("id=?", user),
            "reminders": (f"({reminder_filter}) AND user_id=?", user),
            "reminder_logs": (
                f"reminder_id IN (SELECT id FROM reminders WHERE ({reminder_filter}) AND user_id=?)", user),
            "operation_logs": (f"({SHARED_LOGS['operation_logs']}) AND user_id=?", user),
            "operation_receipts": ("0", ()),
            "app_settings": ("setting_key IN ('growth.goals','review.reminder_settings') AND user_id=?", user),
            "archive_preferences": ("key=?", (f"{self.user_id}:quick_entry",)),
            "background_jobs": ("kind='finance/import_preview' AND user_id=?", user),
        }
        for table in LIFE_TABLES:
            if table in LIFE_SYNC_TABLES:
                continue
            if table in child_owners:
                key, parent, parent_key = child_owners[table]
                selection[table] = (f"{key} IN (SELECT {parent_key} FROM {parent} WHERE user_id=?)", user)
            else:
                selection[table] = ("user_id=?", user)
        return selection

    def enable(self, passphrase, auto_lock_minutes=15, sync_enabled=False, lock_after_enable=False,
               *, sync_confirmed=False):
        if type(sync_enabled) is not bool or (sync_enabled and sync_confirmed is not True):
            raise ValidationError("生活域同步需要明确确认")
        self._password(passphrase)
        minutes = self._minutes(auto_lock_minutes)
        if self.status()["enabled"]:
            raise ValidationError("生活域已启用")
        dek = os.urandom(32)
        key_salt = os.urandom(16)
        fingerprint = sha256(key_salt + self.user_id.encode()).hexdigest()[:24]
        aad = self._aad(fingerprint)
        recovery = generate_recovery_code()
        result = {"recovery_code": recovery}
        mem = self._memory()
        try:
            with closing(self.base_connection_manager.connect()) as source:
                source.execute("PRAGMA foreign_keys=OFF")
                source.execute("PRAGMA secure_delete=ON")
                source.execute("BEGIN IMMEDIATE")
                user = source.execute("SELECT is_deleted FROM users WHERE id=?", (self.user_id,)).fetchone()
                if user is None or user[0]:
                    raise ValidationError("Vault owner is unavailable")
                multi_user = source.execute("SELECT 1 FROM users WHERE id<>?", (self.user_id,)).fetchone() is not None
                if multi_user and not self.authenticated_archive:
                    raise ValidationError("Vault encryption requires a single-user local archive")
                if vault_enabled(source, self.user_id):
                    raise ValidationError("Life vault already enabled")
                source.execute("CREATE TEMP TABLE private_reminder_targets(kind TEXT, identity TEXT)")
                private = private_entity_ids(source, self.user_id) if multi_user else private_entities(source)
                if multi_user:
                    private.update(("research_asset", row[0]) for row in source.execute(
                        "SELECT id FROM research_assets WHERE user_id=? AND data_classification='life_private'",
                        (self.user_id,)))
                search_private = private_search_entities(source, private, include_classified=not multi_user)
                source.executemany("INSERT INTO private_reminder_targets VALUES(?,?)", search_private)
                reminder_filter = SHARED_LOGS["reminders"] + (
                    " OR EXISTS (SELECT 1 FROM private_reminder_targets p "
                    "WHERE p.kind=reminders.entity_type AND p.identity=reminders.entity_id)"
                )
                selection = self._archive_life_selection(source, reminder_filter) if multi_user else {}
                owned_rows = {}
                for table in VAULT_BASE_TABLES:
                    ddl = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                                         (table,)).fetchone()
                    if ddl is None:
                        continue
                    mem.execute(ddl[0])
                    query = f"SELECT * FROM {table}"
                    args = ()
                    if multi_user:
                        predicate, args = selection[table]
                        query += f" WHERE {predicate}"
                        if table != "users":
                            owned_rows[table] = list(source.execute(f"SELECT rowid FROM {table} WHERE {predicate}", args))
                    elif table == "reminders":
                        query += f" WHERE {reminder_filter}"
                    elif table in SHARED_LOGS:
                        query += f" WHERE {SHARED_LOGS[table]}"
                    elif table == "app_settings":
                        query += " WHERE setting_key IN ('growth.goals','review.reminder_settings')"
                    elif table == "archive_preferences":
                        query += " WHERE key LIKE '%:quick_entry'"
                    elif table == "reminder_logs":
                        query += f" WHERE reminder_id IN (SELECT id FROM reminders WHERE {reminder_filter})"
                    elif table == "background_jobs":
                        query += " WHERE kind='finance/import_preview'"
                    elif table == "operation_receipts":
                        query += " WHERE 0"
                    rows = source.execute(query, args)
                    placeholders = ",".join("?" for _ in rows.description)
                    mem.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
                    for (index,) in source.execute(
                        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                        (table,),
                    ):
                        mem.execute(index)
                plaintext_files, encrypted_files = set(), {}
                if multi_user:
                    life_parents = set()
                    for kind in ("transaction", "review_record"):
                        table = PRIVATE_TABLES[kind]
                        life_parents.update((kind, row[0]) for row in source.execute(
                            f"SELECT id FROM {table} WHERE user_id=?", (self.user_id,)))
                    self._move_private_rows(source, mem, private | life_parents, dek, plaintext_files, encrypted_files)
                    source.execute("""UPDATE tasks SET completion_summary=NULL WHERE user_id=? AND EXISTS (
                        SELECT 1 FROM daily_review_task_items d JOIN daily_review_sessions r ON r.review_id=d.review_id
                        WHERE r.user_id=tasks.user_id AND d.source_task_id=tasks.id AND d.sync_applied=1
                        AND trim(d.note)<>'' AND trim(d.note)=tasks.completion_summary)""", (self.user_id,))
                    for table, rows in owned_rows.items():
                        source.executemany(f"DELETE FROM {table} WHERE rowid=?", rows)
                    source.execute("""DELETE FROM global_search_fts
                        WHERE user_id=? AND entity_type IN ('transaction','review_record')""", (self.user_id,))
                else:
                    source.execute("DELETE FROM reminder_logs WHERE reminder_id IN "
                                   f"(SELECT id FROM reminders WHERE {reminder_filter})")
                    source.execute(f"DELETE FROM reminders WHERE {reminder_filter}")
                    _remove_private_attachment_undo_logs(source, private)
                    self._move_private_rows(source, mem, private, dek, plaintext_files, encrypted_files,
                                            include_life=True)
                    purge_life_rows(source)
                source.executemany(
                    "DELETE FROM global_search_fts WHERE entity_type=? AND entity_id=?", search_private,
                )
                source.execute("INSERT INTO global_search_fts(global_search_fts) VALUES ('rebuild')")
                stamp = utc_now_iso()
                source.execute(
                    "INSERT OR REPLACE INTO life_vault_configs"
                    "(user_id,enabled,key_version,auto_lock_minutes,sync_enabled,key_fingerprint,"
                    "last_unlocked_at,created_at,updated_at) VALUES(?,1,1,?,?,?,?,?,?)",
                    (self.user_id, minutes, int(bool(sync_enabled)), fingerprint,
                     None if lock_after_enable else stamp, stamp, stamp),
                )
                schema = mem.execute("SELECT value FROM main.schema_meta WHERE key='schema_version'").fetchone()[0]
                self._record_vault_schema(source, schema)
                blob = self._encrypted(mem, dek, aad)
                envelope = wrap_key_store(dek, passphrase, recovery, aad=aad, passphrase_salt=key_salt)
                with self._install_transaction(blob, envelope, encrypted_files):
                    source.commit()
                self._finish_cleanup(source, plaintext_files, True)
            if not lock_after_enable:
                for _ in range(2):
                    try:
                        self._attach_research(mem)
                    except sqlite3.OperationalError:
                        continue
                    self._mem_conn, self._dek, self._last_activity = mem, dek, self.clock()
                    break
                else:
                    result["attach_warning"] = "生活域已启用并安全锁定，请手动解锁"
        finally:
            if self._mem_conn is not mem:
                mem.close()
        return {**self.status(), **result}

    def unlock(self, passphrase=None, recovery_code=None, new_passphrase=None):
        if (passphrase is None) == (recovery_code is None):
            raise ValidationError("请输入一种生活域凭据")
        if new_passphrase is not None:
            self._password(new_passphrase)
            if recovery_code is None:
                raise ValidationError("仅恢复模式支持重设口令")
        config = self._config()
        if not config.get("enabled"):
            raise ValidationError("生活域尚未启用")
        aad = self._aad(config["key_fingerprint"])
        envelope = self.key_path.read_bytes()
        recovery = recovery_code is not None
        dek = unwrap_key_store(envelope, recovery_code if recovery else passphrase, recovery=recovery, aad=aad)
        blob = self.vault_path.read_bytes()
        mem = self._load(dek, blob, aad)
        result = {}
        try:
            updates = {"last_unlocked_at": utc_now_iso()}
            schema = mem.execute("SELECT value FROM main.schema_meta WHERE key='schema_version'").fetchone()[0]
            if "vault_schema_version" in config:
                updates["vault_schema_version"] = schema
            sync = mem.total_changes or config.get("vault_schema_version", schema) != schema
            if sync:
                blob = self._encrypted(mem, dek, aad)
            if recovery:
                code = generate_recovery_code()
                slots = key_store_slots(wrap_key_store(dek, new_passphrase or code, code, aad=aad,
                                                       local_binding=False))
                if new_passphrase is None:
                    slots["passphrase"] = key_store_slots(envelope)["passphrase"]
                else:
                    updates["key_version"] = config["key_version"] + 1
                with self._install_transaction(blob, encode_key_store_slots(slots)):
                    self._update(**updates)
                result["recovery_code"] = code
            elif sync:
                with self._install_transaction(blob, envelope):
                    self._update(**updates)
            else:
                self._update(**updates)
        except BaseException:
            mem.close()
            raise
        self.lock()
        self._mem_conn, self._dek, self._last_activity = mem, dek, self.clock()
        try:
            with self.base_connection_manager.read_connection() as source:
                pending = {(kind, identity) for kind, identity in private_entity_ids(source, self.user_id)
                           if kind in PRIVATE_CONTENT}
            if pending:
                self._migrate_private_entities(pending)
        except BaseException:
            self.lock()
            raise
        return {**self.retry_cleanup(), **result}

    def clean_private_drafts(self, conn, private):
        scope = private_search_entities(conn, private, include_classified=not self.authenticated_archive)
        conn.execute("PRAGMA secure_delete=ON")
        purge_reader_drafts(conn, scope, user_id=self.user_id)
        return set(reader_draft_journals(self.base_dir, scope, settings_dir=self.settings_dir))

    def finish_private_draft_cleanup(self, paths):
        with closing(self.base_connection_manager.connect()) as conn:
            state = self._read_cleanup()
            self._finish_cleanup(conn, paths | set(state["pending_unlink"]), True)

    def lock(self):
        if self._mem_conn is not None:
            self._mem_conn.close()
        self._mem_conn = self._dek = self._last_activity = None
        if self._config().get("enabled"):
            journals = set(reader_draft_journals(self.base_dir, settings_dir=self.settings_dir))
            with self.base_connection_manager.read_connection() as conn:
                scope = private_search_entities(conn, private_entities(conn, self.user_id), include_classified=False)
                conn.execute("PRAGMA secure_delete=ON")
                before = conn.total_changes
                purge_reader_drafts(conn, scope, user_id=self.user_id, discard_orphans=True)
                if conn.in_transaction:
                    for path in journals:
                        path.unlink(missing_ok=True)
                    return
                state = self._read_cleanup()
                self._finish_cleanup(conn, journals | set(state["pending_unlink"]),
                                     conn.total_changes != before or state["db_purge_pending"])

    def require_unlocked(self):
        config = self._config()
        if not config.get("enabled"):
            return None
        if self._expire(config):
            raise LifeVaultLockedError("生活域长时间未操作已自动锁定，请重新解锁")
        if self._mem_conn is None or self._dek is None:
            raise LifeVaultLockedError("生活域已锁定，请先解锁")
        self._last_activity = self.clock()
        return self._mem_conn

    def flush_to_disk(self):
        aad = self._aad(self._config()["key_fingerprint"])
        _atomic_write(self.vault_path, self._encrypted(self._mem_conn, self._dek, aad))

    def change_passphrase(self, credential, new_passphrase, *, recovery=False):
        self._password(new_passphrase)
        config = self._config()
        if not config.get("enabled"):
            raise ValidationError("生活域尚未启用")
        aad = self._aad(config["key_fingerprint"])
        dek = unwrap_key_store(self.key_path.read_bytes(), credential, recovery=recovery, aad=aad)
        with closing(self._load(dek, self.vault_path.read_bytes(), aad)) as conn:
            code = generate_recovery_code()
            blob = self._encrypted(conn, dek, aad)
            envelope = wrap_key_store(dek, new_passphrase, code, aad=aad)
            with self._install_transaction(blob, envelope):
                self._update(key_version=config["key_version"] + 1)
        return {**self.status(), "recovery_code": code}

    def create_life_backup(self, output_path=None, *, confirmed=True, passphrase=None):
        if confirmed is not True or not self.status()["enabled"]:
            raise ValidationError("请确认备份已启用的生活域")
        config = self._config()
        envelope = self.key_path.read_bytes()
        aad = self._aad(config["key_fingerprint"])
        dek = self._dek
        if passphrase is not None:
            try:
                dek = unwrap_key_store(envelope, passphrase, aad=aad)
            except LifeVaultCryptoError:
                raise ValidationError("生活域备份口令无效") from None
        path = Path(output_path) if output_path else self.base_dir / "backups" / f"life-{uuid4().hex}.zip"
        if path.exists() or path.suffix.lower() != ".zip":
            raise ValidationError("请选择新的生活域 ZIP 备份路径")
        blob = self.vault_path.read_bytes()
        schema_query = "SELECT value FROM main.schema_meta WHERE key='schema_version'"
        if dek is not None:
            with closing(self._load(dek, blob, aad)) as conn:
                schema = conn.execute(schema_query).fetchone()[0]
                if conn.total_changes or config.get("vault_schema_version", schema) != schema:
                    blob = self._encrypted(conn, dek, aad)
                    with self._install_transaction(blob, envelope):
                        with self.base_connection_manager.transaction() as base:
                            self._record_vault_schema(base, schema)
        else:
            schema = config.get("vault_schema_version")
            with self.base_connection_manager.read_connection() as conn:
                base_schema = conn.execute(schema_query).fetchone()[0]
            if schema != EXPECTED_SCHEMA_VERSION or schema != base_schema:
                raise ValidationError("生活域架构已升级，请先解锁或输入口令后再创建备份")
        payload = dict(zip(BACKUP_FILES, (
            blob, encode_key_store_slots(key_store_slots(envelope), local_binding=False),
        )))
        payload.update((PRIVATE_FILE_PREFIX + path.name, path.read_bytes())
                       for path in sorted((self.life_dir / "private_files").glob("*.enc")))
        entries = [{"path": name, "sha256": sha256(data).hexdigest()} for name, data in payload.items()]
        manifest = dict(domain_scope="life", user_id=self.user_id, entries=entries,
                        app_version=__version__, schema_version=schema,
                        key_fingerprint=config["key_fingerprint"], key_version=config["key_version"],
                        checksum_sha256=sha256(_checksum_lines(entries).encode()).hexdigest())
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.{uuid4().hex}.partial")
        try:
            with ZipFile(partial, "x") as archive:
                for name, data in payload.items():
                    archive.writestr(name, data)
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("checksums.sha256", _checksum_lines(entries))
            partial.rename(path)
        finally:
            partial.unlink(missing_ok=True)
        now = utc_now_iso()
        with self.base_connection_manager.transaction() as conn:
            conn.execute("UPDATE life_vault_configs SET last_life_backup_at=?,updated_at=? WHERE user_id=?",
                         (now, now, self.user_id))
            conn.execute(
                "INSERT INTO backup_records(id,user_id,backup_type,backup_path,manifest_json,"
                "checksum_sha256,status,created_at,completed_at,domain_scope) "
                "VALUES(?,?,'manual',?,?,?,'created',?,?,'life')",
                (str(uuid4()), self.user_id, str(path), json.dumps(manifest),
                 sha256(path.read_bytes()).hexdigest(), now, now),
            )
        return {"path": str(path)}

    def verify_life_backup(self, backup_path, passphrase):
        """Check an archive without opening or attaching the live vault."""
        report = dict(db_integrity_ok=False, foreign_key_ok=False, files_checked=0,
                      files_mismatch=0, rbac_smoke_ok=False, app_version="",
                      schema_version="", status="failed")
        try:
            with ZipFile(backup_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                if manifest["domain_scope"] != "life" or manifest["user_id"] != self.user_id:
                    return report
                report["app_version"] = manifest["app_version"]
                report["schema_version"] = manifest["schema_version"]
                entries = manifest["entries"]
                expected = {item["path"]: item["sha256"] for item in entries}
                names = archive.namelist()
                metadata = {"manifest.json", "checksums.sha256"}
                report["files_mismatch"] += len(names) - len(set(names))
                report["files_mismatch"] += len(set(names) - metadata - expected.keys())
                report["files_mismatch"] += len(set(BACKUP_FILES) - expected.keys())
                report["files_mismatch"] += len(entries) - len(expected)
                payload = {}
                for name, digest in expected.items():
                    report["files_checked"] += 1
                    try:
                        raw = archive.read(name)
                    except (KeyError, BadZipFile):
                        report["files_mismatch"] += 1
                        continue
                    if sha256(raw).hexdigest() != digest:
                        report["files_mismatch"] += 1
                    payload[name] = raw
                checksums = _checksum_lines(entries).encode()
                if (archive.read("checksums.sha256") != checksums
                        or manifest["checksum_sha256"] != sha256(checksums).hexdigest()):
                    report["files_mismatch"] += 1
                if report["files_mismatch"]:
                    return report
            blob, envelope = (payload.pop(name) for name in BACKUP_FILES)
            aad = self._aad(manifest["key_fingerprint"])
            dek = unwrap_key_store(envelope, passphrase, aad=aad)
            with closing(self._memory()) as restored:
                restored.deserialize(decrypt_aes_gcm(dek, blob, aad))
                report["db_integrity_ok"] = [
                    row[0] for row in restored.execute("PRAGMA integrity_check")
                ] == ["ok"]
                report["foreign_key_ok"] = not restored.execute("PRAGMA foreign_key_check").fetchall()
                schema = restored.execute(
                    "SELECT value FROM schema_meta WHERE key='schema_version'"
                ).fetchone()
                db_schema_version = schema[0] if schema else ""
                owners = {row[0] for row in restored.execute("SELECT id FROM users")}
                required = {*VAULT_BASE_TABLES, *PRIVATE_SCHEMA, "schema_meta"}
                allowed_tables = required
                restored_tables = table_names(restored)
                report["rbac_smoke_ok"] = (owners == {self.user_id}
                                           and required <= restored_tables <= allowed_tables)
            for name, raw in payload.items():
                if not name.startswith(PRIVATE_FILE_PREFIX) or not name.endswith(".enc"):
                    raise ValueError
                identity = name[len(PRIVATE_FILE_PREFIX):-4]
                if self._attachment_path(identity).name != name[len(PRIVATE_FILE_PREFIX):]:
                    raise ValueError
                try:
                    decrypt_aes_gcm(dek, raw, self._attachment_aad(self.user_id, identity))
                except LifeVaultCryptoError:
                    report["files_mismatch"] += 1
            if (not report["files_mismatch"] and report["db_integrity_ok"] and report["foreign_key_ok"] and report["rbac_smoke_ok"]
                    and report["app_version"] == __version__
                    and db_schema_version == report["schema_version"] == EXPECTED_SCHEMA_VERSION):
                report["status"] = "passed"
        except (BadZipFile, KeyError, ValueError, TypeError, OSError, sqlite3.Error,
                ValidationError,
                zlib.error, lzma.LZMAError, RuntimeError, NotImplementedError, EOFError):
            pass
        return report

    def restore_life_backup(self, backup_path, credential, *, recovery=False, new_passphrase=None,
                            allow_rebind_fresh=False, confirmed=True):
        if confirmed is not True:
            raise ValidationError("请确认恢复生活域备份")
        if allow_rebind_fresh is True and recovery and new_passphrase is None:
            raise ValidationError("向全新存档恢复且使用恢复码时，请设置新口令（至少 8 位）")
        if new_passphrase is not None:
            self._password(new_passphrase)
            if not recovery:
                raise ValidationError("A new passphrase requires recovery mode")
        config = self._config()
        try:
            with ZipFile(backup_path) as archive:
                expected = {*BACKUP_FILES, "manifest.json", "checksums.sha256"}
                names = archive.namelist()
                private_names = set(names) - expected
                if (not expected.issubset(names) or len(set(names)) != len(names)
                        or any(not name.startswith(PRIVATE_FILE_PREFIX)
                               or not name.endswith(".enc")
                               or self._attachment_path(name[len(PRIVATE_FILE_PREFIX):-4]).name
                               != name[len(PRIVATE_FILE_PREFIX):] for name in private_names)):
                    raise ValueError
                manifest = json.loads(archive.read("manifest.json"))
                source_user = manifest["user_id"]
                rebind = source_user != self.user_id
                if (manifest["domain_scope"] != "life" or not isinstance(source_user, str)
                        or (rebind and (allow_rebind_fresh is not True or config.get("enabled")))):
                    raise ValueError
                payload = {name: archive.read(name) for name in names if name not in {"manifest.json", "checksums.sha256"}}
                entries = [{"path": name, "sha256": sha256(data).hexdigest()} for name, data in payload.items()]
                if entries != manifest["entries"] or _checksum_lines(entries).encode() != archive.read("checksums.sha256"):
                    raise ValueError
                checksum = sha256(_checksum_lines(entries).encode()).hexdigest()
                if manifest.get("checksum_sha256", checksum) != checksum:
                    raise ValueError
                fingerprint = manifest["key_fingerprint"]
                version = manifest["key_version"]
                if not isinstance(fingerprint, str) or len(fingerprint) != 24 or len(bytes.fromhex(fingerprint)) != 12:
                    raise ValueError
                if type(version) is not int or version < 1:
                    raise ValueError
        except (BadZipFile, KeyError, ValueError, TypeError, OSError):
            raise ValidationError("生活域备份校验失败") from None
        blob, envelope = (payload[name] for name in BACKUP_FILES)
        aad = f"{source_user}:{fingerprint}".encode()
        dek = unwrap_key_store(envelope, credential, recovery=recovery, aad=aad)
        slots = key_store_slots(envelope)
        result = {}
        with closing(self._load(dek, blob, aad)) as conn:
            key_salt = None
            if rebind:
                key_salt = os.urandom(16)
                fingerprint = sha256(key_salt + self.user_id.encode()).hexdigest()[:24]
                conn.execute("DETACH DATABASE research")
                conn.set_authorizer(None)
                for table in table_names(conn):
                    columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                    if "user_id" in columns:
                        conn.execute(f'UPDATE "{table}" SET user_id=? WHERE user_id=?',
                                     (self.user_id, source_user))
                conn.execute("UPDATE users SET id=? WHERE id=?", (self.user_id, source_user))
                aad = self._aad(fingerprint)
            files = dict.fromkeys((self.life_dir / "private_files").glob("*.enc"))
            for name in private_names:
                identity = name[len(PRIVATE_FILE_PREFIX):-4]
                destination = self._attachment_path(identity)
                raw = decrypt_aes_gcm(dek, payload[name], self._attachment_aad(source_user, identity))
                files[destination] = (encrypt_aes_gcm(dek, raw, self._attachment_aad(self.user_id, identity))
                                      if rebind else payload[name])
                conn.execute("UPDATE main.attachments SET managed_path=?, "
                             "original_path=CASE WHEN replace(original_path,char(92),'/') LIKE '%/life/%private_files/%' "
                             "THEN ? ELSE original_path END WHERE id=?",
                             (str(destination), str(destination), identity))
            if conn.total_changes or rebind:
                blob = self._encrypted(conn, dek, aad)
            if recovery or rebind:
                code = generate_recovery_code()
                # Cross-user recovery cannot reuse the old passphrase wrapping.
                passphrase = new_passphrase or (generate_recovery_code() if recovery else credential)
                replacement = key_store_slots(wrap_key_store(dek, passphrase, code, aad=aad,
                                                             local_binding=False, passphrase_salt=key_salt))
                if recovery and new_passphrase is None and not rebind:
                    replacement["passphrase"] = slots["passphrase"]
                slots = replacement
                result["recovery_code"] = code
                version += int(new_passphrase is not None or rebind)
            with self._install_transaction(blob, encode_key_store_slots(slots), files):
                with closing(self.base_connection_manager.connect()) as target, target:
                    target.execute("PRAGMA foreign_keys=OFF")
                    target.execute("PRAGMA secure_delete=ON")
                    target.execute("BEGIN IMMEDIATE")
                    if not config.get("enabled"):
                        if vault_enabled(target, self.user_id):
                            raise ValidationError("Restore target is no longer fresh")
                        if target.execute("SELECT 1 FROM users WHERE id<>?", (self.user_id,)).fetchone():
                            raise ValidationError("请先为当前账号启用生活域保险库")
                        purge_life_rows(target)
                    now = utc_now_iso()
                    target.execute("INSERT OR IGNORE INTO life_vault_configs(user_id,created_at,updated_at) "
                                   "VALUES(?,?,?)", (self.user_id, now, now))
                    target.execute("UPDATE life_vault_configs SET enabled=1, key_fingerprint=?, "
                                   "key_version=?, updated_at=? WHERE user_id=?",
                                   (fingerprint, version, now, self.user_id))
                    schema = conn.execute("SELECT value FROM main.schema_meta WHERE key='schema_version'").fetchone()[0]
                    self._record_vault_schema(target, schema)
        self.lock()
        return {**self.status(), **result}


def _checksum_lines(entries):
    return "".join(f"{entry['sha256']}  {entry['path']}\n" for entry in entries)


def _authorize_research_access(action, table, column, database, _trigger):
    if database != "research" or action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_UPDATE and table == "tasks" and column in {
        "status_id", "completed_at", "completion_summary", "updated_at", "version",
    }:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def daily_review_research_writes(conn):
    def authorize(action, table, column, database, trigger):
        if (database == "research" and action in {
                sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
        } and table in {"tasks", "calendar_events", "reminders", "recurrence_rules", "task_dependencies", "tag_relations", "tags"}):
            return sqlite3.SQLITE_OK
        return _authorize_research_access(action, table, column, database, trigger)

    conn.set_authorizer(authorize)
    try:
        yield
    finally:
        conn.set_authorizer(_authorize_research_access)


class _SessionHandle:
    def __init__(self, connection, vault):
        self._connection = connection
        self._vault = vault
        self._initial_changes = connection.total_changes

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self):
        pass

    def commit(self):
        if self._connection.in_transaction:
            self._connection.commit()
            if self._connection.total_changes != self._initial_changes:
                self._vault.flush_to_disk()
            self._initial_changes = self._connection.total_changes


class LifeConnectionManager:
    def __init__(self, vault):
        self.vault = vault
        self.base = vault.base_connection_manager

    @property
    def path_string(self):
        return self.base.path_string

    def connect(self):
        conn = self.vault.require_unlocked()
        return self.base.connect() if conn is None else _SessionHandle(conn, self.vault)

    @contextmanager
    def read_connection(self):
        conn = self.vault.require_unlocked()
        if conn is None:
            with self.base.read_connection() as base:
                yield base
        else:
            yield conn

    @contextmanager
    def transaction(self):
        conn = self.vault.require_unlocked()
        if conn is None:
            with self.base.transaction() as base:
                yield base
            return
        outer = not conn.in_transaction
        initial_changes = conn.total_changes
        savepoint = "life_" + uuid4().hex
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            yield conn
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except BaseException:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        if outer and conn.total_changes != initial_changes:
            self.vault.flush_to_disk()
