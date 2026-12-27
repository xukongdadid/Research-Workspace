from __future__ import annotations

import sqlite3

revision = "005"
down_revision = "004"
schema_version = "1.4.0"
name = "literature_common_links"


def upgrade(conn: sqlite3.Connection) -> None:
    _rebuild_tag_relations(conn, include_literature=True)
    _rebuild_attachment_links(conn, include_literature=True)
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.4.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    _rebuild_tag_relations(conn, include_literature=False)
    _rebuild_attachment_links(conn, include_literature=False)
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.3.0', updated_at = datetime('now')
        WHERE key = 'schema_version'
        """
    )


def _rebuild_tag_relations(conn: sqlite3.Connection, *, include_literature: bool) -> None:
    conn.execute("DROP INDEX IF EXISTS idx_tag_relations_entity")
    conn.execute("DROP TABLE IF EXISTS tag_relations_new")
    types = (
        "'task','calendar_event','research_project','research_asset','literature_item',"
        "'paper','advisor_item','review_record','attachment'"
        if include_literature else
        "'task','calendar_event','research_project','research_asset',"
        "'paper','advisor_item','review_record','attachment'"
    )
    conn.execute(
        f"""
        CREATE TABLE tag_relations_new (
            id TEXT PRIMARY KEY,
            tag_id TEXT NOT NULL,
            entity_type TEXT NOT NULL CHECK (entity_type IN ({types})),
            entity_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(tag_id, entity_type, entity_id),
            FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
        )
        """
    )
    where = "" if include_literature else "WHERE entity_type <> 'literature_item'"
    conn.execute(
        f"""
        INSERT INTO tag_relations_new(id, tag_id, entity_type, entity_id, created_at)
        SELECT id, tag_id, entity_type, entity_id, created_at
        FROM tag_relations {where}
        """
    )
    conn.execute("DROP TABLE tag_relations")
    conn.execute("ALTER TABLE tag_relations_new RENAME TO tag_relations")
    conn.execute(
        "CREATE INDEX idx_tag_relations_entity ON tag_relations(entity_type, entity_id)"
    )


def _rebuild_attachment_links(conn: sqlite3.Connection, *, include_literature: bool) -> None:
    conn.execute("DROP INDEX IF EXISTS idx_attachment_links_entity")
    conn.execute("DROP TABLE IF EXISTS attachment_links_new")
    types = (
        "'task','calendar_event','research_project','research_asset','experiment',"
        "'literature_item','paper','paper_module','advisor_item','advisor_communication',"
        "'review_record','transaction'"
        if include_literature else
        "'task','calendar_event','research_project','research_asset','experiment',"
        "'paper','paper_module','advisor_item','advisor_communication','review_record','transaction'"
    )
    conn.execute(
        f"""
        CREATE TABLE attachment_links_new (
            id TEXT PRIMARY KEY,
            attachment_id TEXT NOT NULL,
            entity_type TEXT NOT NULL CHECK (entity_type IN ({types})),
            entity_id TEXT NOT NULL,
            link_role TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(attachment_id, entity_type, entity_id),
            FOREIGN KEY (attachment_id) REFERENCES attachments(id) ON DELETE CASCADE
        )
        """
    )
    where = "" if include_literature else "WHERE entity_type <> 'literature_item'"
    conn.execute(
        f"""
        INSERT INTO attachment_links_new(
            id, attachment_id, entity_type, entity_id, link_role, created_at
        )
        SELECT id, attachment_id, entity_type, entity_id, link_role, created_at
        FROM attachment_links {where}
        """
    )
    conn.execute("DROP TABLE attachment_links")
    conn.execute("ALTER TABLE attachment_links_new RENAME TO attachment_links")
    conn.execute(
        "CREATE INDEX idx_attachment_links_entity ON attachment_links(entity_type, entity_id)"
    )
