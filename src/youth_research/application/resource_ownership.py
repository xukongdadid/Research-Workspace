"""Owner-only resource resolution shared by authenticated entry points."""

import os
from pathlib import Path

from .auth_security_service import AuthorizationError

TABLES = {
    "book_transfer_request": "book_transfer_requests",
    "cross_ledger_voucher": "cross_ledger_vouchers",
    "research_book": "research_books", "research_group": "research_groups",
    "finance_schedule": "finance_schedules", "finance_import_batch": "finance_import_batches",
    "literature_collection": "literature_collections", "reading_note_template": "reading_note_templates",
    "background_job": "background_jobs", "translation_task": "translation_tasks",
    "submission_check_run": "pre_submission_check_runs",
    "provider_config": "ai_provider_configs",
    "advisor_item_type": "advisor_item_types",
    "task_status": "task_statuses", "recurrence_rule": "recurrence_rules",
    "task_template": "task_templates", "review_template": "review_templates",
    "tag_group": "tag_groups", "transaction_category": "transaction_categories",
    "reward_item": "reward_items", "reward_category": "reward_categories", "reminder": "reminders",
    "attachment": "attachments", "tag": "tags", "advisor_item": "advisor_items",
    "research_project": "research_projects", "paper": "papers", "task": "tasks",
    "experiment": "experiment_records", "research_asset": "research_assets",
    "literature_item": "literature_items", "calendar_event": "calendar_events",
    "reading_note": "reading_notes", "pdf_annotation": "pdf_annotations",
    "advisor_communication": "advisor_communications",
    "evidence_question": "evidence_questions", "review_record": "review_records",
    "daily_review": "daily_review_sessions", "account": "accounts",
    "transaction": "transactions", "savings_goal": "savings_goals",
    "growth_goal": "growth_goals", "debt": "debts",
}


OWNED_FIELDS = {
    "request_id": "book_transfer_request",
    "book_id": "research_book", "research_group_id": "research_group",
    "voucher_id": "cross_ledger_voucher",
    "personal_account_id": "account", "research_account_id": "account",
    "literature_id": "literature_item", "project_id": "research_project",
    "paper_id": "paper", "experiment_id": "experiment", "task_id": "task",
    "item_type_id": "advisor_item_type",
    "advisor_item_id": "advisor_item", "asset_id": "research_asset",
    "attachment_id": "attachment", "deadline_id": "paper_deadline",
    "item_id": "advisor_item", "note_id": "reading_note", "annotation_id": "pdf_annotation",
    "question_id": "evidence_question", "review_id": "review_record",
    "account_id": "account", "transaction_id": "transaction",
    "goal_id": "savings_goal",
    "tag_id": "tag", "module_id": "paper_module",
    "relation_id": "guidance_relation", "org_unit_id": "org_unit",
    "draft_id": "reader_draft",
    "parent_task_id": "task", "predecessor_task_id": "task",
    "successor_task_id": "task", "event_id": "calendar_event",
    "template_id": "task_template", "source_asset_id": "research_asset",
    "target_asset_id": "research_asset", "from_account_id": "account",
    "to_account_id": "account", "credit_account_id": "account", "cash_account_id": "account",
    "counterparty_account_id": "account",
    "group_id": "tag_group", "category_id": "transaction_category",
    "reward_item_id": "reward_item", "reminder_id": "reminder",
    "literature_file_id": "literature_file", "status_id": "task_status",
    "recurrence_rule_id": "recurrence_rule", "recurrence_parent_id": "task",
    "linked_task_id": "task", "session_id": "reading_session",
    "provider_config_id": "provider_config", "communication_id": "advisor_communication",
    "schedule_id": "finance_schedule", "batch_id": "finance_import_batch",
    "occurrence_id": "finance_occurrence", "collection_id": "literature_collection",
    "countdown_id": "countdown",
    "version_id": "asset_version", "job_id": "background_job",
    "segment_id": "translation_segment", "run_id": "submission_check_run",
}

OWNED_LIST_FIELDS = {
    "tag_ids": "tag", "task_ids": "task", "literature_ids": "literature_item",
    "asset_ids": "research_asset", "note_ids": "reading_note", "checked_ids": "transaction",
}


def bridge_owned_fields(route, action, effective_route):
    targets = dict(OWNED_FIELDS)
    if "growth" in action:
        targets["goal_id"] = "growth_goal"
    if action in {"save_structured_review", "structured_review", "edit_structured_review"}:
        targets["template_id"] = "review_template"
    if route == "reader/templates":
        targets["template_id"] = "reading_note_template"
    if isinstance(effective_route, str) and effective_route.startswith(("reader/translation_", "reader/full_translate")):
        targets["task_id"] = "translation_task"
    if route.startswith("reward_"):
        targets["category_id"] = "reward_category"
    if route in {"jobs/cancel", "jobs/list"}:
        targets["job_id"] = "workbench_job"
    return targets


PARENT_OWNERSHIP_QUERIES = {
    "countdown": """SELECT 1 FROM app_settings settings,
                    json_each(CASE WHEN json_valid(settings.setting_value_json)
                                   THEN settings.setting_value_json ELSE '[]' END) AS item
                    WHERE CASE WHEN item.type='object' THEN json_extract(item.value, '$.id') END=?
                    AND settings.user_id=? AND settings.setting_key='home.custom_countdowns'""",
    "asset_version": """SELECT 1 FROM asset_versions v JOIN research_assets a ON a.id=v.asset_id
                        WHERE v.id=? AND a.user_id=? AND a.is_deleted=0""",
    "finance_occurrence": """SELECT 1 FROM finance_occurrences o JOIN finance_schedules s ON s.id=o.schedule_id
                              WHERE o.id=? AND s.user_id=?""",
    "translation_segment": """SELECT 1 FROM translation_segments s JOIN translation_tasks t ON t.id=s.task_id
                               WHERE s.id=? AND t.user_id=?""",
}


def require_owned(conn, user_id, kind, identity, *, vault=None, deleted=False):
    if not isinstance(kind, str) or not isinstance(identity, str) or not identity:
        raise AuthorizationError()
    if kind == "workbench_job":
        try:
            require_owned(conn, user_id, "translation_task", identity)
        except AuthorizationError:
            require_owned(conn, user_id, "background_job", identity, vault=vault)
        return
    if kind in {"paper_deadline", "paper_module"}:
        table = {"paper_deadline": "paper_deadlines", "paper_module": "paper_modules"}[kind]
        query = f"""SELECT 1 FROM {table} d JOIN papers p ON p.id=d.paper_id
                    WHERE d.id=? AND p.user_id=? AND d.is_deleted=0 AND p.is_deleted=0"""
    elif kind in PARENT_OWNERSHIP_QUERIES:
        query = PARENT_OWNERSHIP_QUERIES[kind]
    elif kind == "literature_file":
        query = """SELECT 1 FROM literature_files f JOIN literature_items l ON l.id=f.literature_id
                   WHERE f.id=? AND l.user_id=? AND f.is_deleted=0 AND l.is_deleted=0"""
    elif kind == "reading_session":
        query = """SELECT 1 FROM reading_sessions r JOIN literature_items l ON l.id=r.literature_id
                   WHERE r.id=? AND l.user_id=? AND l.is_deleted=0"""
    elif kind == "guidance_relation":
        query = "SELECT 1 FROM guidance_relations WHERE id=? AND student_id=?"
    elif kind == "org_unit":
        query = "SELECT 1 FROM org_units WHERE id=? AND lead_user_id=? AND status='active'"
    elif kind == "reader_draft":
        # Reader drafts identify existing notes by note_key and always include an owner.
        query = "SELECT 1 FROM reader_drafts WHERE note_key=? AND user_id=?"
    else:
        table = TABLES.get(kind)
        if table is None:
            raise AuthorizationError()
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        query = f"SELECT 1 FROM {table} WHERE id=? AND user_id=?"
        if "is_deleted" in columns:
            query += " AND is_deleted=1" if deleted else " AND is_deleted=0"
    args = (identity, user_id)
    if conn.execute(query, args).fetchone():
        return
    memory = vault._mem_conn if vault is not None and vault.user_id == user_id else None
    if (memory is not None and kind in {"attachment", "task", "calendar_event", "reading_note",
                                        "research_book", "research_group", "cross_ledger_voucher", "book_transfer_request",
                                        "account", "transaction", "review_record", "daily_review",
                                        "savings_goal", "growth_goal", "debt", "tag", "tag_group",
                                        "transaction_category", "reward_item", "reward_category", "review_template", "reminder",
                                        "finance_schedule", "finance_occurrence", "finance_import_batch", "background_job"}
            and memory.execute(query, args).fetchone()):
        return
    raise AuthorizationError()


POLYMORPHIC_ENTITY_ACTIONS = frozenset({
    "set_entity_tags", "add_entity_attachment", "add_attachment", "reader/set_visibility",
})

IMPORT_PATH_FIELDS = {
    "add_attachment": "source_path", "add_entity_attachment": "source_path",
    "create_research_asset": "source_path", "import_pdf": "path",
    "reader/import_pdfs": "paths", "assets/import": "paths",
    "assets/relocate": "path", "assets/version": "source_path",
    "reader/bibliography": "path", "finance/import_preview": "path",
    "assets/create": "source_path", "reader/relocate": "path",
}


def authenticated_import_mode(conn, vault=None):
    if getattr(vault, "authenticated_archive", False):
        return True
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='org_settings'").fetchone():
        return False
    mode = conn.execute("SELECT value FROM org_settings WHERE key='auth_mode'").fetchone()
    return bool(mode and mode[0] == "authenticated")


def import_archive_root(manager, vault=None):
    if vault is not None:
        return vault.base_dir
    directory = Path(manager.path_string).absolute().parent
    if directory.name == "database" or (directory.parent / "life").is_dir():
        return directory.parent
    return directory


def _comparable_path(path):
    if os.name != "nt":
        return path
    value = str(path)
    if not value.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    value = value[4:]
    if value.lower().startswith("unc\\"):
        return Path("\\\\" + value[4:])
    if len(value) >= 3 and value[1:3] == ":\\" and value[0] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz":
        return Path(value)
    raise AuthorizationError()


def validate_import_source_path(conn, archive_root, user_id, source_path, *,
                                authenticated, allow_owned_managed_attachment=False,
                                allow_owned_asset_snapshot=False, vault=None):
    try:
        lexical_root = _comparable_path(Path(os.path.abspath(archive_root)))
        root = _comparable_path(Path(archive_root).resolve())
        candidate = Path(source_path).expanduser()
        requested = _comparable_path(Path(os.path.abspath(candidate)))
        source = candidate.resolve()
        resolved = _comparable_path(source)
        for name in ("life", "private", "database", "settings", "backup", "server_storage"):
            reserved = root / name
            real_reserved = _comparable_path(reserved.resolve())
            if any(path.is_relative_to(base) for path in (requested, resolved)
                   for base in (lexical_root / name, reserved, real_reserved)):
                raise AuthorizationError()
    except (OSError, RuntimeError, TypeError, ValueError):
        raise AuthorizationError() from None
    requested_inside = requested.is_relative_to(lexical_root) or requested.is_relative_to(root)
    if not authenticated or (not requested_inside and not resolved.is_relative_to(root)):
        return source
    if allow_owned_managed_attachment:
        attachments = root / "attachments"
        owner = attachments / user_id
        if (owner.parent == attachments and resolved != owner
                and resolved.is_relative_to(owner)
                and (not requested_inside or requested.is_relative_to(owner)
                     or requested.is_relative_to(lexical_root / "attachments" / user_id))
                and conn.execute(
                    """SELECT 1 FROM attachments WHERE user_id=? AND managed_path=?
                       AND is_deleted=0 AND storage_mode='managed_copy'""",
                    (user_id, str(resolved)),
                ).fetchone()):
            return resolved
    if (allow_owned_asset_snapshot and resolved.is_relative_to(root)
            and conn.execute(
                """SELECT 1 FROM asset_versions v JOIN research_assets a ON a.id=v.asset_id
                   WHERE a.user_id=? AND a.is_deleted=0
                     AND (v.snapshot_path=? OR v.managed_path=?)""",
                (user_id, str(resolved), str(resolved)),
            ).fetchone()):
        return resolved
    raise AuthorizationError()


def validate_import_paths(conn, manager, user_id, values, field, *, authenticated, vault=None,
                          allow_owned_managed_attachment=False, allow_owned_asset_snapshot=False):
    value = values.get(field)
    if value is None:
        return
    paths = value if field == "paths" else [value]
    if not isinstance(paths, (list, tuple)):
        raise AuthorizationError()
    for path in paths:
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise AuthorizationError()
        validate_import_source_path(
            conn, import_archive_root(manager, vault), user_id, path, authenticated=authenticated,
            allow_owned_managed_attachment=allow_owned_managed_attachment,
            allow_owned_asset_snapshot=allow_owned_asset_snapshot, vault=vault,
        )
