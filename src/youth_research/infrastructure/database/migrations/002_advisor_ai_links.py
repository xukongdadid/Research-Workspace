from __future__ import annotations

import sqlite3

revision = "002"
down_revision = "001"
schema_version = "1.1.0"
name = "advisor_ai_links"


def upgrade(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(conn, "advisor_items", "source_evidence_text", "TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS advisor_project_links (
            id TEXT PRIMARY KEY,
            advisor_item_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(advisor_item_id, project_id),
            FOREIGN KEY (advisor_item_id) REFERENCES advisor_items(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS advisor_paper_links (
            id TEXT PRIMARY KEY,
            advisor_item_id TEXT NOT NULL,
            paper_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(advisor_item_id, paper_id),
            FOREIGN KEY (advisor_item_id) REFERENCES advisor_items(id) ON DELETE CASCADE,
            FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_advisor_project_links_item
            ON advisor_project_links(advisor_item_id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_advisor_paper_links_item
            ON advisor_paper_links(advisor_item_id)
        """
    )
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.1.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    conn.execute("DROP INDEX IF EXISTS idx_advisor_paper_links_item")
    conn.execute("DROP INDEX IF EXISTS idx_advisor_project_links_item")
    conn.execute("DROP TABLE IF EXISTS advisor_paper_links")
    conn.execute("DROP TABLE IF EXISTS advisor_project_links")
    if _column_exists(conn, "advisor_items", "source_evidence_text"):
        conn.execute("ALTER TABLE advisor_items DROP COLUMN source_evidence_text")
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.0.0', updated_at = datetime('now')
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
