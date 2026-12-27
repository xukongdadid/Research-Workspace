from __future__ import annotations

import sqlite3

revision = "004"
down_revision = "003"
schema_version = "1.3.0"
name = "literature_library"


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_items (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            authors TEXT,
            publication_year INTEGER,
            venue TEXT,
            doi TEXT,
            url TEXT,
            local_path TEXT,
            read_status TEXT NOT NULL DEFAULT 'inbox'
                CHECK (read_status IN ('inbox','queued','reading','read','archived')),
            priority TEXT NOT NULL DEFAULT 'medium'
                CHECK (priority IN ('low','medium','high')),
            keywords TEXT,
            abstract TEXT,
            core_findings TEXT,
            methods TEXT,
            limitations TEXT,
            relevance_notes TEXT,
            rating INTEGER CHECK (rating BETWEEN 1 AND 5),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1,
            UNIQUE(user_id, doi),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_project_links (
            id TEXT PRIMARY KEY,
            literature_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            relationship_note TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(literature_id, project_id),
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_literature_user_status
            ON literature_items(user_id, is_deleted, read_status, priority)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_literature_project
            ON literature_project_links(project_id, literature_id)
        """
    )
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.3.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    conn.execute("DROP INDEX IF EXISTS idx_literature_project")
    conn.execute("DROP INDEX IF EXISTS idx_literature_user_status")
    conn.execute("DROP TABLE IF EXISTS literature_project_links")
    conn.execute("DROP TABLE IF EXISTS literature_items")
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.2.0', updated_at = datetime('now')
        WHERE key = 'schema_version'
        """
    )
