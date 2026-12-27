from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

revision = "008"
down_revision = "007"
schema_version = "1.7.0"
name = "points_marketplace"


def upgrade(conn: sqlite3.Connection) -> None:
    _add_column(conn, "point_accounts", "frozen_points", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "point_accounts", "current_level", "INTEGER NOT NULL DEFAULT 0 CHECK (current_level BETWEEN 0 AND 100)")
    _add_column(conn, "point_accounts", "level_progress_points", "INTEGER NOT NULL DEFAULT 0 CHECK (level_progress_points >= 0)")
    _add_column(conn, "point_accounts", "level_updated_at", "TEXT")

    _add_column(conn, "point_bets", "locked_due_at", "TEXT")
    _add_column(conn, "point_bets", "locked_priority", "TEXT")
    _add_column(conn, "point_bets", "cancel_reason", "TEXT")

    _add_column(conn, "point_rule_templates", "priority", "TEXT")
    _add_column(conn, "point_rule_templates", "reward_scope", "TEXT NOT NULL DEFAULT 'bet'")

    _rebuild_point_transactions(conn)
    _scale_existing_point_rows(conn)
    _create_points_marketplace_tables(conn)
    _create_points_indexes(conn)
    _seed_reward_categories(conn)
    _seed_reward_items(conn)
    _seed_default_task_reward_rules(conn)
    _seed_level_progress(conn)

    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.7.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    for table in [
        "cas_partition_versions",
        "supplement_directory_entries",
        "school_directory_entries",
        "school_directories",
        "achievement_reward_records",
        "research_achievements",
        "urgent_task_level_usage",
        "level_change_records",
        "level_progresses",
        "streak_milestone_awards",
        "streak_milestones",
        "task_reward_rules",
        "reward_redemptions",
        "reward_items",
        "reward_categories",
    ]:
        conn.execute(f"DROP TABLE IF EXISTS {table}")

    conn.execute("DROP INDEX IF EXISTS idx_point_transactions_account_occurred")
    conn.execute("DROP INDEX IF EXISTS idx_point_transactions_type")
    conn.execute("DROP INDEX IF EXISTS idx_point_bets_user_status")

    # SQLite cannot drop CHECK-expanded columns safely without a full rebuild on
    # older runtimes, so downgrade keeps additive columns and only restores the
    # schema version for local development rollback.
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.6.0', updated_at = datetime('now')
        WHERE key = 'schema_version'
        """
    )


def _add_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _scale_existing_point_rows(conn: sqlite3.Connection) -> None:
    marker = conn.execute(
        "SELECT value FROM schema_meta WHERE key = 'points_precision_scaled'"
    ).fetchone()
    if marker is not None:
        return

    for table, columns in {
        "point_accounts": ["balance_points", "lifetime_earned", "lifetime_spent", "frozen_points", "level_progress_points"],
        "point_rule_templates": ["stake_points", "completion_reward", "failure_penalty", "overdue_penalty"],
        "point_bets": ["stake_points", "completion_reward", "failure_penalty", "overdue_penalty"],
        "point_transactions": ["points_delta", "balance_after", "frozen_delta", "frozen_after", "lifetime_delta", "lifetime_after"],
    }.items():
        available = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for column in columns:
            if column in available:
                conn.execute(f"UPDATE {table} SET {column} = {column} * 100")

    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('points_precision_scaled', 'centi_points', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def _rebuild_point_transactions(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(point_transactions)").fetchall()}
    if "frozen_delta" in columns and "counts_toward_lifetime" in columns:
        return
    conn.execute("ALTER TABLE point_transactions RENAME TO point_transactions_legacy")
    conn.execute(
        """
        CREATE TABLE point_transactions (
            id TEXT PRIMARY KEY,
            point_account_id TEXT NOT NULL,
            point_bet_id TEXT,
            task_id TEXT,
            reward_redemption_id TEXT,
            achievement_reward_record_id TEXT,
            related_entity_type TEXT,
            related_entity_id TEXT,
            transaction_type TEXT NOT NULL
                CHECK (transaction_type IN (
                    'initial','stake','stake_return','task_reward','periodic_task_reward',
                    'daily_review_reward','streak_reward','bet_failed','bet_cancel_return',
                    'achievement_point_reward','achievement_level_reward','achievement_revocation',
                    'reward_redemption','redemption_refund','redemption_cancel_fee',
                    'level_up','level_down','lv100_conversion','manual_adjustment',
                    'failure_penalty','overdue_penalty','redemption'
                )),
            points_delta INTEGER NOT NULL,
            balance_after INTEGER NOT NULL,
            frozen_delta INTEGER NOT NULL DEFAULT 0,
            frozen_after INTEGER NOT NULL DEFAULT 0,
            lifetime_delta INTEGER NOT NULL DEFAULT 0,
            lifetime_after INTEGER NOT NULL DEFAULT 0,
            level_before INTEGER,
            level_after INTEGER,
            counts_toward_lifetime INTEGER NOT NULL DEFAULT 0 CHECK (counts_toward_lifetime IN (0,1)),
            triggered_level_change INTEGER NOT NULL DEFAULT 0 CHECK (triggered_level_change IN (0,1)),
            description TEXT,
            metadata_json TEXT,
            occurred_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (point_account_id) REFERENCES point_accounts(id) ON DELETE CASCADE,
            FOREIGN KEY (point_bet_id) REFERENCES point_bets(id) ON DELETE SET NULL,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO point_transactions(
            id, point_account_id, point_bet_id, task_id, transaction_type,
            points_delta, balance_after, frozen_delta, frozen_after,
            lifetime_delta, lifetime_after, counts_toward_lifetime,
            triggered_level_change, description, occurred_at, created_at
        )
        SELECT
            id, point_account_id, point_bet_id, task_id,
            CASE
                WHEN transaction_type = 'stake' THEN 'stake'
                WHEN transaction_type = 'stake_return' THEN 'stake_return'
                WHEN transaction_type = 'reward' THEN 'task_reward'
                WHEN transaction_type = 'failure_penalty' THEN 'bet_failed'
                WHEN transaction_type = 'overdue_penalty' THEN 'overdue_penalty'
                WHEN transaction_type = 'redemption' THEN 'reward_redemption'
                ELSE transaction_type
            END,
            points_delta, balance_after, 0, 0,
            CASE WHEN transaction_type = 'reward' THEN points_delta ELSE 0 END,
            CASE WHEN transaction_type = 'reward' THEN balance_after ELSE 0 END,
            CASE WHEN transaction_type = 'reward' THEN 1 ELSE 0 END,
            0, description, occurred_at, created_at
        FROM point_transactions_legacy
        """
    )
    conn.execute("DROP TABLE point_transactions_legacy")


def _create_points_marketplace_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reward_categories (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            UNIQUE(user_id, name),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reward_items (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            category_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            cost_points INTEGER NOT NULL CHECK (cost_points > 0),
            cooldown_hours INTEGER NOT NULL DEFAULT 168 CHECK (cooldown_hours >= 0),
            is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
            last_redeemed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (category_id) REFERENCES reward_categories(id) ON DELETE RESTRICT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reward_redemptions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            reward_item_id TEXT NOT NULL,
            reward_name TEXT NOT NULL,
            category_name TEXT NOT NULL,
            cost_points INTEGER NOT NULL CHECK (cost_points > 0),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','fulfilled','cancelled')),
            redeemed_at TEXT NOT NULL,
            cooldown_ends_at TEXT NOT NULL,
            fulfilled_at TEXT,
            fulfillment_note TEXT,
            proof_path TEXT,
            cancelled_at TEXT,
            cancel_fee_points INTEGER NOT NULL DEFAULT 0 CHECK (cancel_fee_points >= 0),
            refund_points INTEGER NOT NULL DEFAULT 0 CHECK (refund_points >= 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (reward_item_id) REFERENCES reward_items(id) ON DELETE RESTRICT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_reward_rules (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            task_id TEXT,
            template_id TEXT,
            priority TEXT,
            task_kind TEXT NOT NULL DEFAULT 'ordinary'
                CHECK (task_kind IN ('ordinary','periodic','daily_review','streak')),
            reward_points INTEGER NOT NULL CHECK (reward_points >= 0),
            is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
            FOREIGN KEY (template_id) REFERENCES task_templates(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS streak_milestones (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            milestone_type TEXT NOT NULL CHECK (milestone_type IN ('days','tasks')),
            threshold_value INTEGER NOT NULL CHECK (threshold_value > 0),
            reward_points INTEGER NOT NULL DEFAULT 500 CHECK (reward_points = 500),
            is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            UNIQUE(user_id, milestone_type, threshold_value),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS streak_milestone_awards (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            milestone_id TEXT NOT NULL,
            awarded_at TEXT NOT NULL,
            transaction_id TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, milestone_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (milestone_id) REFERENCES streak_milestones(id) ON DELETE CASCADE,
            FOREIGN KEY (transaction_id) REFERENCES point_transactions(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS level_progresses (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL UNIQUE,
            point_account_id TEXT NOT NULL UNIQUE,
            current_level INTEGER NOT NULL DEFAULT 0 CHECK (current_level BETWEEN 0 AND 100),
            progress_points INTEGER NOT NULL DEFAULT 0 CHECK (progress_points >= 0),
            lifetime_earned_points INTEGER NOT NULL DEFAULT 0 CHECK (lifetime_earned_points >= 0),
            urgent_unlocks_waiting INTEGER NOT NULL DEFAULT 0 CHECK (urgent_unlocks_waiting >= 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (point_account_id) REFERENCES point_accounts(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS level_change_records (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            point_account_id TEXT NOT NULL,
            from_level INTEGER NOT NULL,
            to_level INTEGER NOT NULL,
            progress_before INTEGER NOT NULL,
            progress_after INTEGER NOT NULL,
            change_type TEXT NOT NULL
                CHECK (change_type IN ('points_upgrade','achievement_upgrade','revocation_downgrade','manual_recalc','lv100_conversion')),
            related_entity_type TEXT,
            related_entity_id TEXT,
            description TEXT,
            occurred_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (point_account_id) REFERENCES point_accounts(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS urgent_task_level_usage (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            task_id TEXT NOT NULL UNIQUE,
            level_change_record_id TEXT,
            consumed_for_level INTEGER NOT NULL CHECK (consumed_for_level BETWEEN 51 AND 100),
            consumed_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
            FOREIGN KEY (level_change_record_id) REFERENCES level_change_records(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_achievements (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            achievement_type TEXT NOT NULL
                CHECK (achievement_type IN ('journal_paper','conference_paper','patent','software_copyright')),
            title TEXT NOT NULL,
            unique_identifier TEXT NOT NULL,
            recognition_level TEXT,
            author_role TEXT NOT NULL,
            trigger_status TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','confirmed','revoked')),
            metadata_json TEXT,
            occurred_at TEXT NOT NULL,
            confirmed_at TEXT,
            revoked_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            UNIQUE(user_id, achievement_type, unique_identifier),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS achievement_reward_records (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            achievement_id TEXT NOT NULL,
            reward_kind TEXT NOT NULL CHECK (reward_kind IN ('level','points','none')),
            level_delta INTEGER NOT NULL DEFAULT 0,
            point_delta INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'confirmed'
                CHECK (status IN ('confirmed','revoked')),
            balance_after INTEGER,
            level_before INTEGER NOT NULL,
            level_after INTEGER NOT NULL,
            progress_before INTEGER NOT NULL,
            progress_after INTEGER NOT NULL,
            revoked_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(achievement_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (achievement_id) REFERENCES research_achievements(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS school_directories (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            source_path TEXT,
            directory_version TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','active','archived')),
            imported_at TEXT NOT NULL,
            activated_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS school_directory_entries (
            id TEXT PRIMARY KEY,
            directory_id TEXT NOT NULL,
            entry_type TEXT NOT NULL CHECK (entry_type IN ('journal','conference')),
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            abbreviation TEXT,
            school_level TEXT,
            cas_partition TEXT,
            extracted_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(directory_id, entry_type, normalized_name),
            FOREIGN KEY (directory_id) REFERENCES school_directories(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS supplement_directory_entries (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            entry_type TEXT NOT NULL CHECK (entry_type IN ('journal','conference')),
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            recognition_level TEXT NOT NULL,
            source_note TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, entry_type, normalized_name),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cas_partition_versions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            version_name TEXT NOT NULL,
            source_url TEXT,
            downloaded_at TEXT NOT NULL,
            confirmed_at TEXT,
            status TEXT NOT NULL DEFAULT 'downloaded'
                CHECK (status IN ('downloaded','active','archived')),
            metadata_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, version_name),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )


def _create_points_indexes(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE INDEX IF NOT EXISTS idx_point_bets_user_status ON point_bets(user_id, status, created_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_point_transactions_account_occurred "
        "ON point_transactions(point_account_id, occurred_at)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_point_transactions_type ON point_transactions(transaction_type, occurred_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reward_items_user_category ON reward_items(user_id, category_id, is_deleted)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reward_redemptions_user_status ON reward_redemptions(user_id, status, redeemed_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_research_achievements_user_status ON research_achievements(user_id, status, occurred_at)")


def _seed_reward_categories(conn: sqlite3.Connection) -> None:
    now = _now()
    rows = conn.execute("SELECT id FROM users").fetchall()
    for row in rows:
        user_id = row["id"]
        for order, name in enumerate(["娱乐", "购物", "休息", "社交"], start=1):
            conn.execute(
                """
                INSERT OR IGNORE INTO reward_categories(
                    id, user_id, name, is_system, sort_order, created_at, updated_at
                ) VALUES (lower(hex(randomblob(16))), ?, ?, 1, ?, ?, ?)
                """,
                (user_id, name, order, now, now),
            )


def _seed_reward_items(conn: sqlite3.Connection) -> None:
    now = _now()
    presets = [
        ("娱乐", "看一部电影", "完整看完一部想看的电影，不一边内疚一边快进。", 3500),
        ("购物", "买一本书", "给近期研究或生活补一本真正会翻开的书。", 5000),
        ("休息", "半天无负担休息", "提前安排半天休息，不补偿性加班。", 8000),
        ("社交", "约朋友吃饭", "兑现一次和朋友的线下见面。", 6000),
    ]
    for user in conn.execute("SELECT id FROM users").fetchall():
        user_id = user["id"]
        for category_name, name, description, cost in presets:
            category = conn.execute(
                "SELECT id FROM reward_categories WHERE user_id = ? AND name = ?",
                (user_id, category_name),
            ).fetchone()
            if category is None:
                continue
            exists = conn.execute(
                "SELECT 1 FROM reward_items WHERE user_id = ? AND name = ? AND is_deleted = 0",
                (user_id, name),
            ).fetchone()
            if exists is None:
                conn.execute(
                    """
                    INSERT INTO reward_items(
                        id, user_id, category_id, name, description, cost_points,
                        cooldown_hours, is_system, created_at, updated_at
                    ) VALUES (lower(hex(randomblob(16))), ?, ?, ?, ?, ?, 168, 1, ?, ?)
                    """,
                    (user_id, category["id"], name, description, cost, now, now),
                )


def _seed_default_task_reward_rules(conn: sqlite3.Connection) -> None:
    now = _now()
    priority_rewards = [("low", 1000), ("medium", 2000), ("high", 5000), ("urgent", 10000)]
    for user in conn.execute("SELECT id FROM users").fetchall():
        user_id = user["id"]
        for priority, reward in priority_rewards:
            conn.execute(
                """
                INSERT OR IGNORE INTO task_reward_rules(
                    id, user_id, priority, task_kind, reward_points, is_default, created_at, updated_at
                ) VALUES (lower(hex(randomblob(16))), ?, ?, 'ordinary', ?, 1, ?, ?)
                """,
                (user_id, priority, reward, now, now),
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO task_reward_rules(
                id, user_id, priority, task_kind, reward_points, is_default, created_at, updated_at
            ) VALUES (lower(hex(randomblob(16))), ?, NULL, 'periodic', 500, 1, ?, ?)
            """,
            (user_id, now, now),
        )
        for milestone_type, thresholds in {"days": [3, 7, 14, 30], "tasks": [10, 25, 50, 100]}.items():
            for threshold in thresholds:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO streak_milestones(
                        id, user_id, milestone_type, threshold_value, reward_points,
                        is_system, created_at, updated_at
                    ) VALUES (lower(hex(randomblob(16))), ?, ?, ?, 500, 1, ?, ?)
                    """,
                    (user_id, milestone_type, threshold, now, now),
                )


def _seed_level_progress(conn: sqlite3.Connection) -> None:
    now = _now()
    for account in conn.execute("SELECT * FROM point_accounts").fetchall():
        conn.execute(
            """
            INSERT OR IGNORE INTO level_progresses(
                id, user_id, point_account_id, current_level, progress_points,
                lifetime_earned_points, urgent_unlocks_waiting, created_at, updated_at
            ) VALUES (lower(hex(randomblob(16))), ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                account["user_id"],
                account["id"],
                int(account["current_level"] or 0),
                int(account["level_progress_points"] or 0),
                int(account["lifetime_earned"] or 0),
                now,
                now,
            ),
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")



