from __future__ import annotations

import sqlite3

revision = "009"
down_revision = "008"
schema_version = "1.8.0"
name = "daily_review_workflow"


def upgrade(conn: sqlite3.Connection) -> None:
    _create_daily_review_tables(conn)
    _create_periodic_review_tables(conn)
    _create_review_audit_and_export_tables(conn)
    _create_indexes(conn)
    _backfill_daily_review_sessions(conn)
    _rebuild_reminders(conn)

    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.8.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    for table in [
        "review_export_records",
        "task_completion_revisions",
        "periodic_review_versions",
        "periodic_review_details",
        "review_change_history",
        "daily_review_finance_items",
        "daily_review_task_items",
        "daily_review_sessions",
    ]:
        conn.execute(f"DROP TABLE IF EXISTS {table}")

    # The widened reminder entity constraint is intentionally retained. Rebuilding
    # it again would add rollback risk without making existing rows incompatible.
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.7.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def _create_daily_review_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_review_sessions (
            review_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            review_date TEXT NOT NULL,
            main_status TEXT NOT NULL DEFAULT 'not_started'
                CHECK (main_status IN (
                    'not_started','draft','partial_completed','completed','locked','abandoned'
                )),
            pending_confirmation INTEGER NOT NULL DEFAULT 0
                CHECK (pending_confirmation IN (0,1)),
            created_by TEXT NOT NULL DEFAULT 'manual'
                CHECK (created_by IN ('manual','first_reminder','fallback_2230')),
            task_section_status TEXT NOT NULL DEFAULT 'unfilled'
                CHECK (task_section_status IN ('unfilled','draft','completed')),
            finance_section_status TEXT NOT NULL DEFAULT 'unfilled'
                CHECK (finance_section_status IN ('unfilled','draft','completed')),
            summary_section_status TEXT NOT NULL DEFAULT 'unfilled'
                CHECK (summary_section_status IN ('unfilled','draft','completed')),
            finance_confirmed_at TEXT,
            summary_markdown TEXT,
            summary_plain_text TEXT,
            task_source_fingerprint TEXT,
            finance_source_fingerprint TEXT,
            point_snapshot_json TEXT,
            state_snapshot_json TEXT,
            locked_snapshot_json TEXT,
            pre_lock_status TEXT
                CHECK (pre_lock_status IS NULL OR pre_lock_status IN (
                    'not_started','draft','partial_completed','completed','locked','abandoned'
                )),
            submitted_at TEXT,
            locked_at TEXT,
            abandoned_at TEXT,
            last_saved_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            UNIQUE(user_id, review_date),
            FOREIGN KEY (review_id) REFERENCES review_records(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_review_task_items (
            id TEXT PRIMARY KEY,
            review_id TEXT NOT NULL,
            source_task_id TEXT,
            source_version INTEGER,
            source_snapshot_json TEXT NOT NULL DEFAULT '{}',
            source_title TEXT NOT NULL,
            source_due_at TEXT,
            source_status TEXT,
            group_type TEXT NOT NULL
                CHECK (group_type IN ('due_today','other_in_progress','completed_today')),
            review_result TEXT
                CHECK (review_result IS NULL OR review_result IN ('completed','incomplete')),
            note TEXT,
            followup_action TEXT
                CHECK (followup_action IS NULL OR followup_action IN (
                    'postpone','keep_plan','cancel'
                )),
            followup_due_at TEXT,
            sync_to_source INTEGER NOT NULL DEFAULT 1 CHECK (sync_to_source IN (0,1)),
            sync_applied INTEGER NOT NULL DEFAULT 0 CHECK (sync_applied IN (0,1)),
            source_deleted INTEGER NOT NULL DEFAULT 0 CHECK (source_deleted IN (0,1)),
            source_changed INTEGER NOT NULL DEFAULT 0 CHECK (source_changed IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            UNIQUE(review_id, source_task_id),
            FOREIGN KEY (review_id) REFERENCES daily_review_sessions(review_id)
                ON DELETE CASCADE,
            FOREIGN KEY (source_task_id) REFERENCES tasks(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_review_finance_items (
            id TEXT PRIMARY KEY,
            review_id TEXT NOT NULL,
            source_transaction_id TEXT,
            source_version INTEGER,
            source_snapshot_json TEXT NOT NULL DEFAULT '{}',
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            transaction_type TEXT NOT NULL
                CHECK (transaction_type IN (
                    'income','cash_expense','credit_expense','transfer',
                    'credit_repayment','adjustment'
                )),
            category_id TEXT,
            category_name TEXT,
            occurred_at TEXT NOT NULL,
            account_id TEXT,
            source_deleted INTEGER NOT NULL DEFAULT 0 CHECK (source_deleted IN (0,1)),
            source_changed INTEGER NOT NULL DEFAULT 0 CHECK (source_changed IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            UNIQUE(review_id, source_transaction_id),
            FOREIGN KEY (review_id) REFERENCES daily_review_sessions(review_id)
                ON DELETE CASCADE,
            FOREIGN KEY (source_transaction_id) REFERENCES transactions(id) ON DELETE SET NULL,
            FOREIGN KEY (category_id) REFERENCES transaction_categories(id) ON DELETE SET NULL,
            FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL
        )
        """
    )


def _create_periodic_review_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS periodic_review_details (
            review_id TEXT PRIMARY KEY,
            period_type TEXT NOT NULL CHECK (period_type IN ('weekly','monthly')),
            source_review_ids_json TEXT NOT NULL DEFAULT '[]',
            source_fingerprint TEXT,
            task_completed_count INTEGER NOT NULL DEFAULT 0
                CHECK (task_completed_count >= 0),
            task_incomplete_count INTEGER NOT NULL DEFAULT 0
                CHECK (task_incomplete_count >= 0),
            task_completion_rate REAL,
            total_income_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_income_cents >= 0),
            total_expense_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_expense_cents >= 0),
            net_income_cents INTEGER NOT NULL DEFAULT 0,
            income_category_summary_json TEXT NOT NULL DEFAULT '{}',
            expense_category_summary_json TEXT NOT NULL DEFAULT '{}',
            daily_summaries_json TEXT NOT NULL DEFAULT '[]',
            stage_issues_json TEXT NOT NULL DEFAULT '[]',
            point_summary_json TEXT NOT NULL DEFAULT '{}',
            state_summary_json TEXT NOT NULL DEFAULT '{}',
            aggregate_json TEXT NOT NULL DEFAULT '{}',
            user_summary_markdown TEXT,
            user_summary_plain_text TEXT,
            is_frozen INTEGER NOT NULL DEFAULT 0 CHECK (is_frozen IN (0,1)),
            frozen_at TEXT,
            last_aggregated_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (review_id) REFERENCES review_records(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS periodic_review_versions (
            id TEXT PRIMARY KEY,
            review_id TEXT NOT NULL,
            version_number INTEGER NOT NULL CHECK (version_number >= 1),
            change_type TEXT NOT NULL
                CHECK (change_type IN ('generated','frozen','reaggregated','manual_update')),
            source_review_ids_json TEXT NOT NULL DEFAULT '[]',
            source_fingerprint TEXT,
            snapshot_json TEXT NOT NULL,
            reason TEXT,
            created_by_user_id TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(review_id, version_number),
            FOREIGN KEY (review_id) REFERENCES periodic_review_details(review_id)
                ON DELETE CASCADE,
            FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        )
        """
    )


def _create_review_audit_and_export_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_change_history (
            id TEXT PRIMARY KEY,
            review_id TEXT NOT NULL,
            section_type TEXT
                CHECK (section_type IS NULL OR section_type IN ('task','finance','summary')),
            change_type TEXT NOT NULL,
            actor_user_id TEXT,
            reason TEXT,
            before_json TEXT,
            after_json TEXT,
            metadata_json TEXT,
            version_before INTEGER,
            version_after INTEGER,
            changed_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (review_id) REFERENCES review_records(id) ON DELETE CASCADE,
            FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_completion_revisions (
            id TEXT PRIMARY KEY,
            review_id TEXT NOT NULL,
            review_task_item_id TEXT,
            task_id TEXT,
            action_type TEXT NOT NULL
                CHECK (action_type IN ('completed','reopened','restored')),
            completion_record_status TEXT NOT NULL DEFAULT 'active'
                CHECK (completion_record_status IN ('active','revoked')),
            previous_completed_at TEXT,
            previous_completion_summary TEXT,
            previous_attachments_json TEXT,
            point_award_transaction_id TEXT,
            point_reversal_transaction_id TEXT,
            task_version_before INTEGER,
            task_version_after INTEGER,
            before_json TEXT,
            after_json TEXT,
            reason TEXT,
            applied_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (review_id) REFERENCES daily_review_sessions(review_id)
                ON DELETE CASCADE,
            FOREIGN KEY (review_task_item_id) REFERENCES daily_review_task_items(id)
                ON DELETE SET NULL,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL,
            FOREIGN KEY (point_award_transaction_id) REFERENCES point_transactions(id)
                ON DELETE SET NULL,
            FOREIGN KEY (point_reversal_transaction_id) REFERENCES point_transactions(id)
                ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_export_records (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            periodic_review_id TEXT,
            export_scope TEXT NOT NULL CHECK (export_scope IN ('monthly','yearly')),
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            source_review_ids_json TEXT NOT NULL DEFAULT '[]',
            source_fingerprint TEXT,
            export_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (export_status IN ('pending','processing','completed','failed')),
            image_mode TEXT NOT NULL DEFAULT 'attachment_index'
                CHECK (image_mode IN ('embedded','attachment_index')),
            conflict_strategy TEXT
                CHECK (conflict_strategy IS NULL OR conflict_strategy IN (
                    'overwrite','save_as_new'
                )),
            output_path TEXT,
            file_name TEXT,
            file_checksum_sha256 TEXT,
            file_size_bytes INTEGER CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
            custom_subtitle TEXT,
            export_options_json TEXT,
            error_message TEXT,
            replaces_export_id TEXT,
            started_at TEXT,
            completed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (periodic_review_id) REFERENCES review_records(id) ON DELETE SET NULL,
            FOREIGN KEY (replaces_export_id) REFERENCES review_export_records(id)
                ON DELETE SET NULL
        )
        """
    )


def _create_indexes(conn: sqlite3.Connection) -> None:
    statements = [
        """
        CREATE INDEX IF NOT EXISTS idx_daily_review_sessions_user_status
        ON daily_review_sessions(user_id, main_status, pending_confirmation, review_date)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_daily_review_sessions_pending
        ON daily_review_sessions(pending_confirmation, review_date)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_daily_review_task_items_review_group
        ON daily_review_task_items(review_id, group_type, source_due_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_daily_review_task_items_source
        ON daily_review_task_items(source_task_id, source_changed, source_deleted)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_daily_review_finance_items_review_time
        ON daily_review_finance_items(review_id, occurred_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_daily_review_finance_items_source
        ON daily_review_finance_items(source_transaction_id, source_changed, source_deleted)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_review_change_history_review_time
        ON review_change_history(review_id, changed_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_review_change_history_type
        ON review_change_history(change_type, changed_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_periodic_review_details_period_freeze
        ON periodic_review_details(period_type, is_frozen, last_aggregated_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_periodic_review_versions_review_created
        ON periodic_review_versions(review_id, created_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_task_completion_revisions_task_time
        ON task_completion_revisions(task_id, applied_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_task_completion_revisions_review
        ON task_completion_revisions(review_id, review_task_item_id, applied_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_review_export_records_user_period
        ON review_export_records(user_id, export_scope, period_start, period_end)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_review_export_records_status
        ON review_export_records(export_status, created_at)
        """,
    ]
    for statement in statements:
        conn.execute(statement)


def _backfill_daily_review_sessions(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO daily_review_sessions(
            review_id, user_id, review_date, main_status, pending_confirmation,
            created_by, task_section_status, finance_section_status,
            summary_section_status, submitted_at, last_saved_at,
            created_at, updated_at, version
        )
        SELECT
            id,
            user_id,
            period_start,
            CASE status WHEN 'completed' THEN 'completed' ELSE 'draft' END,
            0,
            'manual',
            CASE status WHEN 'completed' THEN 'completed' ELSE 'draft' END,
            CASE status WHEN 'completed' THEN 'completed' ELSE 'draft' END,
            CASE status WHEN 'completed' THEN 'completed' ELSE 'draft' END,
            CASE status WHEN 'completed' THEN completed_at ELSE NULL END,
            updated_at,
            created_at,
            updated_at,
            version
        FROM review_records
        WHERE period_type = 'daily'
        """
    )


def _rebuild_reminders(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reminders'"
    ).fetchone()
    if row is None or "'review_record'" in str(row["sql"]):
        return

    # reminder_logs has a foreign key to reminders. Rebuilding both tables avoids
    # SQLite retargeting that key to the temporary legacy table during RENAME.
    conn.execute("DROP INDEX IF EXISTS idx_reminders_due")
    conn.execute("DROP INDEX IF EXISTS idx_reminder_logs_status")
    conn.execute("ALTER TABLE reminder_logs RENAME TO reminder_logs_legacy_009")
    conn.execute("ALTER TABLE reminders RENAME TO reminders_legacy_009")

    conn.execute(
        """
        CREATE TABLE reminders (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            entity_type TEXT NOT NULL
                CHECK (entity_type IN (
                    'task','calendar_event','paper_deadline','advisor_item','debt',
                    'review_record'
                )),
            entity_id TEXT NOT NULL,
            remind_at TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT 'windows_notification'
                CHECK (channel IN ('windows_notification')),
            title_template TEXT,
            body_template TEXT,
            is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE reminder_logs (
            id TEXT PRIMARY KEY,
            reminder_id TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            sent_at TEXT,
            status TEXT NOT NULL CHECK (status IN ('pending','sent','failed','skipped')),
            notification_key TEXT NOT NULL UNIQUE,
            error_message TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (reminder_id) REFERENCES reminders(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        INSERT INTO reminders(
            id, user_id, entity_type, entity_id, remind_at, channel,
            title_template, body_template, is_enabled, created_at, updated_at,
            deleted_at, is_deleted, version
        )
        SELECT
            id, user_id, entity_type, entity_id, remind_at, channel,
            title_template, body_template, is_enabled, created_at, updated_at,
            deleted_at, is_deleted, version
        FROM reminders_legacy_009
        """
    )
    conn.execute(
        """
        INSERT INTO reminder_logs(
            id, reminder_id, scheduled_at, sent_at, status,
            notification_key, error_message, created_at
        )
        SELECT
            id, reminder_id, scheduled_at, sent_at, status,
            notification_key, error_message, created_at
        FROM reminder_logs_legacy_009
        """
    )
    conn.execute("DROP TABLE reminder_logs_legacy_009")
    conn.execute("DROP TABLE reminders_legacy_009")
    conn.execute(
        "CREATE INDEX idx_reminders_due ON reminders(is_enabled, is_deleted, remind_at)"
    )
    conn.execute(
        "CREATE INDEX idx_reminder_logs_status ON reminder_logs(status, scheduled_at)"
    )
