from __future__ import annotations

import sqlite3

revision = "003"
down_revision = "002"
schema_version = "1.2.0"
name = "common_services_search"


def upgrade(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(conn, "tag_groups", "color_hex", "TEXT")
    _add_column_if_missing(conn, "tag_groups", "description", "TEXT")
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS global_search_fts USING fts5(
            user_id UNINDEXED,
            entity_type UNINDEXED,
            entity_id UNINDEXED,
            title,
            body
        )
        """
    )
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.2.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS global_search_fts")
    if _column_exists(conn, "tag_groups", "description"):
        conn.execute("ALTER TABLE tag_groups DROP COLUMN description")
    if _column_exists(conn, "tag_groups", "color_hex"):
        conn.execute("ALTER TABLE tag_groups DROP COLUMN color_hex")
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.1.0', updated_at = datetime('now')
        WHERE key = 'schema_version'
        """
    )


def _column_exists(conn: sqlite3.Connection, table_name: str, column_name: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return any(row["name"] == column_name for row in rows)


def _add_column_if_missing(
    conn: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_type: str,
) -> None:
    if not _column_exists(conn, table_name, column_name):
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")
