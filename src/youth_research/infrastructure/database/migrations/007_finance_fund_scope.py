from __future__ import annotations

import sqlite3

revision = "007"
down_revision = "006"
schema_version = "1.6.0"
name = "finance_fund_scope"


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        "ALTER TABLE accounts ADD COLUMN fund_scope TEXT NOT NULL DEFAULT 'personal' "
        "CHECK (fund_scope IN ('personal','research_group'))"
    )
    conn.execute(
        "CREATE INDEX idx_accounts_user_fund_scope "
        "ON accounts(user_id, fund_scope, status, is_deleted)"
    )
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.6.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    conn.execute("DROP INDEX IF EXISTS idx_accounts_user_fund_scope")
    conn.execute("ALTER TABLE accounts DROP COLUMN fund_scope")
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.5.0', updated_at = datetime('now')
        WHERE key = 'schema_version'
        """
    )
