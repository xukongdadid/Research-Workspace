from __future__ import annotations

import sqlite3


revision = "010"
down_revision = "009"
schema_version = "1.9.0"
name = "research_evidence_workspace"


def upgrade(conn: sqlite3.Connection) -> None:
    _create_reading_state_tables(conn)
    _extend_literature_items(conn)
    _create_literature_tables(conn)
    _create_annotation_and_note_tables(conn)
    _create_research_canvas_tables(conn)
    _create_skill_tables(conn)
    _create_search_tables(conn)
    _create_indexes(conn)
    _seed_reading_states(conn)
    _backfill_reading_states(conn)

    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.9.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE
        SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS research_search_fts")
    for table in [
        "literature_page_text",
        "skill_validation_results",
        "skill_files",
        "project_skill_versions",
        "skill_versions",
        "skill_assets",
        "skill_sources",
        "research_progress_logs",
        "recovery_snapshots",
        "knowledge_relations",
        "whiteboards",
        "research_edges",
        "research_nodes",
        "research_maps",
        "annotation_references",
        "reading_note_fields",
        "reading_notes",
        "reading_note_templates",
        "annotation_anchors",
        "pdf_annotations",
        "reading_sessions",
        "literature_metadata_fields",
        "literature_collection_links",
        "literature_collections",
        "literature_files",
        "reading_states",
    ]:
        conn.execute(f"DROP TABLE IF EXISTS {table}")

    # Columns appended to literature_items are intentionally retained. Removing
    # them would require rebuilding a table that may already contain user data.
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.8.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE
        SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def _create_reading_state_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_states (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            color_hex TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            UNIQUE(user_id, code),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )


def _extend_literature_items(conn: sqlite3.Connection) -> None:
    additions = {
        "subtitle": "TEXT",
        "corresponding_authors": "TEXT",
        "volume": "TEXT",
        "issue": "TEXT",
        "page_range": "TEXT",
        "literature_type": "TEXT",
        "language": "TEXT",
        "import_source": "TEXT",
        "metadata_source": "TEXT",
        "reading_state_id": "TEXT REFERENCES reading_states(id) ON DELETE SET NULL",
        "last_read_page": "INTEGER",
        "last_read_at": "TEXT",
        "last_read_project_id": "TEXT REFERENCES research_projects(id) ON DELETE SET NULL",
        "pdf_status": "TEXT NOT NULL DEFAULT 'unlinked'",
        "note_status": "TEXT NOT NULL DEFAULT 'none'",
    }
    existing = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(literature_items)").fetchall()
    }
    for column_name, definition in additions.items():
        if column_name not in existing:
            conn.execute(
                f"ALTER TABLE literature_items ADD COLUMN {column_name} {definition}"
            )


def _create_literature_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_files (
            id TEXT PRIMARY KEY,
            literature_id TEXT NOT NULL,
            storage_mode TEXT NOT NULL
                CHECK (storage_mode IN ('reference','managed_copy')),
            original_path TEXT,
            managed_path TEXT,
            imported_checksum_sha256 TEXT,
            current_checksum_sha256 TEXT,
            file_size_bytes INTEGER CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
            file_modified_at TEXT,
            page_count INTEGER CHECK (page_count IS NULL OR page_count >= 0),
            has_text_layer INTEGER CHECK (has_text_layer IS NULL OR has_text_layer IN (0,1)),
            verification_status TEXT NOT NULL DEFAULT 'not_checked'
                CHECK (verification_status IN (
                    'normal','missing','changed','inaccessible','not_checked'
                )),
            last_verified_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_collections (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            parent_id TEXT,
            name TEXT NOT NULL,
            collection_type TEXT NOT NULL DEFAULT 'folder'
                CHECK (collection_type IN ('folder','smart')),
            query_json TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            UNIQUE(user_id, parent_id, name),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (parent_id) REFERENCES literature_collections(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_collection_links (
            id TEXT PRIMARY KEY,
            collection_id TEXT NOT NULL,
            literature_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(collection_id, literature_id),
            FOREIGN KEY (collection_id) REFERENCES literature_collections(id) ON DELETE CASCADE,
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_metadata_fields (
            id TEXT PRIMARY KEY,
            literature_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            field_value TEXT,
            value_source TEXT,
            is_locked INTEGER NOT NULL DEFAULT 0 CHECK (is_locked IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(literature_id, field_name),
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_sessions (
            id TEXT PRIMARY KEY,
            literature_id TEXT NOT NULL,
            project_id TEXT,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            start_page INTEGER CHECK (start_page IS NULL OR start_page >= 0),
            end_page INTEGER CHECK (end_page IS NULL OR end_page >= 0),
            zoom_factor REAL,
            reading_mode TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE SET NULL
        )
        """
    )


def _create_annotation_and_note_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pdf_annotations (
            id TEXT PRIMARY KEY,
            literature_id TEXT NOT NULL,
            literature_file_id TEXT,
            project_id TEXT,
            scope TEXT NOT NULL DEFAULT 'global'
                CHECK (scope IN ('global','project')),
            annotation_type TEXT NOT NULL,
            color_hex TEXT,
            selected_text TEXT,
            comment_text TEXT,
            page_index INTEGER NOT NULL CHECK (page_index >= 0),
            page_label TEXT,
            tags_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE,
            FOREIGN KEY (literature_file_id) REFERENCES literature_files(id) ON DELETE SET NULL,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE,
            CHECK (
                (scope = 'global' AND project_id IS NULL)
                OR (scope = 'project' AND project_id IS NOT NULL)
            )
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS annotation_anchors (
            annotation_id TEXT PRIMARY KEY,
            file_checksum_sha256 TEXT,
            selected_text_hash TEXT,
            context_prefix TEXT,
            context_suffix TEXT,
            normalized_rects_json TEXT,
            quad_points_json TEXT,
            anchor_status TEXT NOT NULL DEFAULT 'active'
                CHECK (anchor_status IN ('active','relocated','needs_repair')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (annotation_id) REFERENCES pdf_annotations(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_note_templates (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            project_id TEXT,
            name TEXT NOT NULL,
            fields_json TEXT NOT NULL DEFAULT '[]',
            is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_notes (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            literature_id TEXT NOT NULL,
            project_id TEXT,
            template_id TEXT,
            note_type TEXT NOT NULL DEFAULT 'general'
                CHECK (note_type IN ('general','structured','project','excerpt')),
            title TEXT NOT NULL,
            markdown_text TEXT NOT NULL DEFAULT '',
            plain_text TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (literature_id) REFERENCES literature_items(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE,
            FOREIGN KEY (template_id) REFERENCES reading_note_templates(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_note_fields (
            id TEXT PRIMARY KEY,
            note_id TEXT NOT NULL,
            field_key TEXT NOT NULL,
            field_label TEXT NOT NULL,
            value_markdown TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_required INTEGER NOT NULL DEFAULT 0 CHECK (is_required IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(note_id, field_key),
            FOREIGN KEY (note_id) REFERENCES reading_notes(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS annotation_references (
            id TEXT PRIMARY KEY,
            annotation_id TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            target_field_key TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(annotation_id, target_type, target_id, target_field_key),
            FOREIGN KEY (annotation_id) REFERENCES pdf_annotations(id) ON DELETE CASCADE
        )
        """
    )


def _create_research_canvas_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_maps (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            active_view TEXT NOT NULL DEFAULT 'tree'
                CHECK (active_view IN ('tree','free')),
            official_payload_json TEXT NOT NULL DEFAULT '{}',
            has_unsaved_changes INTEGER NOT NULL DEFAULT 0 CHECK (has_unsaved_changes IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_nodes (
            id TEXT PRIMARY KEY,
            map_id TEXT NOT NULL,
            node_type TEXT NOT NULL,
            title TEXT NOT NULL,
            body_markdown TEXT,
            status TEXT,
            priority TEXT,
            x REAL,
            y REAL,
            style_json TEXT NOT NULL DEFAULT '{}',
            linked_entity_type TEXT,
            linked_entity_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (map_id) REFERENCES research_maps(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_edges (
            id TEXT PRIMARY KEY,
            map_id TEXT NOT NULL,
            source_node_id TEXT NOT NULL,
            target_node_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            label TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(map_id, source_node_id, target_node_id, relation_type),
            FOREIGN KEY (map_id) REFERENCES research_maps(id) ON DELETE CASCADE,
            FOREIGN KEY (source_node_id) REFERENCES research_nodes(id) ON DELETE CASCADE,
            FOREIGN KEY (target_node_id) REFERENCES research_nodes(id) ON DELETE CASCADE,
            CHECK (source_node_id != target_node_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS whiteboards (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            scene_json TEXT NOT NULL DEFAULT '{}',
            has_unsaved_changes INTEGER NOT NULL DEFAULT 0 CHECK (has_unsaved_changes IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_relations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            project_id TEXT,
            source_type TEXT NOT NULL,
            source_id TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            description TEXT,
            provenance TEXT NOT NULL DEFAULT 'manual'
                CHECK (provenance IN ('manual','imported','ai_suggested')),
            confirmed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(source_type, source_id, target_type, target_id, relation_type),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS recovery_snapshots (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            entity_type TEXT NOT NULL
                CHECK (entity_type IN ('research_map','whiteboard','knowledge_graph')),
            entity_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            base_version INTEGER,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            is_consumed INTEGER NOT NULL DEFAULT 0 CHECK (is_consumed IN (0,1)),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS research_progress_logs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            log_date TEXT NOT NULL,
            summary_markdown TEXT NOT NULL,
            source_summary_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
        )
        """
    )


def _create_skill_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_sources (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            source_type TEXT NOT NULL
                CHECK (source_type IN ('github','local_folder','zip')),
            source_uri TEXT NOT NULL,
            repository_owner TEXT,
            repository_name TEXT,
            subdirectory TEXT,
            default_branch TEXT,
            license_spdx TEXT,
            last_checked_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, source_type, source_uri),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_assets (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            source_id TEXT,
            name TEXT NOT NULL,
            description TEXT,
            install_status TEXT NOT NULL DEFAULT 'inspected'
                CHECK (install_status IN ('inspected','installed','blocked','archived')),
            risk_level TEXT NOT NULL DEFAULT 'unknown'
                CHECK (risk_level IN ('low','medium','high','blocked','unknown')),
            active_version_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (source_id) REFERENCES skill_sources(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_versions (
            id TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL,
            version_label TEXT NOT NULL,
            commit_sha TEXT,
            local_root_path TEXT NOT NULL,
            checksum_sha256 TEXT,
            is_base_version INTEGER NOT NULL DEFAULT 1 CHECK (is_base_version IN (0,1)),
            created_at TEXT NOT NULL,
            UNIQUE(skill_id, version_label),
            FOREIGN KEY (skill_id) REFERENCES skill_assets(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS project_skill_versions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            base_skill_version_id TEXT NOT NULL,
            project_version_label TEXT NOT NULL,
            local_root_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(project_id, base_skill_version_id, project_version_label),
            FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE,
            FOREIGN KEY (base_skill_version_id) REFERENCES skill_versions(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_files (
            id TEXT PRIMARY KEY,
            skill_version_id TEXT,
            project_skill_version_id TEXT,
            relative_path TEXT NOT NULL,
            file_kind TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
            checksum_sha256 TEXT,
            created_at TEXT NOT NULL,
            CHECK (
                (skill_version_id IS NOT NULL AND project_skill_version_id IS NULL)
                OR (skill_version_id IS NULL AND project_skill_version_id IS NOT NULL)
            ),
            FOREIGN KEY (skill_version_id) REFERENCES skill_versions(id) ON DELETE CASCADE,
            FOREIGN KEY (project_skill_version_id)
                REFERENCES project_skill_versions(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_validation_results (
            id TEXT PRIMARY KEY,
            source_id TEXT,
            skill_id TEXT,
            status TEXT NOT NULL CHECK (status IN ('passed','warning','blocked')),
            risk_level TEXT NOT NULL CHECK (risk_level IN ('low','medium','high','blocked')),
            findings_json TEXT NOT NULL DEFAULT '[]',
            inspected_at TEXT NOT NULL,
            FOREIGN KEY (source_id) REFERENCES skill_sources(id) ON DELETE CASCADE,
            FOREIGN KEY (skill_id) REFERENCES skill_assets(id) ON DELETE CASCADE
        )
        """
    )


def _create_search_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS literature_page_text (
            id TEXT PRIMARY KEY,
            literature_file_id TEXT NOT NULL,
            page_index INTEGER NOT NULL CHECK (page_index >= 0),
            page_label TEXT,
            plain_text TEXT NOT NULL DEFAULT '',
            text_hash TEXT,
            indexed_at TEXT NOT NULL,
            UNIQUE(literature_file_id, page_index),
            FOREIGN KEY (literature_file_id) REFERENCES literature_files(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS research_search_fts USING fts5(
            entity_type UNINDEXED,
            entity_id UNINDEXED,
            parent_id UNINDEXED,
            page_index UNINDEXED,
            title,
            body,
            tokenize = 'unicode61'
        )
        """
    )


def _create_indexes(conn: sqlite3.Connection) -> None:
    statements = [
        "CREATE INDEX IF NOT EXISTS idx_reading_states_user_order ON reading_states(user_id, is_deleted, sort_order)",
        "CREATE INDEX IF NOT EXISTS idx_literature_files_item_status ON literature_files(literature_id, is_deleted, verification_status)",
        "CREATE INDEX IF NOT EXISTS idx_literature_files_hash ON literature_files(current_checksum_sha256)",
        "CREATE INDEX IF NOT EXISTS idx_literature_collections_parent ON literature_collections(user_id, parent_id, is_deleted)",
        "CREATE INDEX IF NOT EXISTS idx_reading_sessions_item_time ON reading_sessions(literature_id, started_at)",
        "CREATE INDEX IF NOT EXISTS idx_pdf_annotations_item_page ON pdf_annotations(literature_id, page_index, is_deleted)",
        "CREATE INDEX IF NOT EXISTS idx_pdf_annotations_project ON pdf_annotations(project_id, scope, is_deleted)",
        "CREATE INDEX IF NOT EXISTS idx_reading_notes_item_project ON reading_notes(literature_id, project_id, is_deleted, updated_at)",
        "CREATE INDEX IF NOT EXISTS idx_research_maps_project ON research_maps(project_id, is_deleted, updated_at)",
        "CREATE INDEX IF NOT EXISTS idx_research_nodes_map_type ON research_nodes(map_id, node_type, is_deleted)",
        "CREATE INDEX IF NOT EXISTS idx_knowledge_relations_project ON knowledge_relations(project_id, relation_type)",
        "CREATE INDEX IF NOT EXISTS idx_recovery_snapshots_entity ON recovery_snapshots(entity_type, entity_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_research_progress_project_date ON research_progress_logs(project_id, log_date, is_deleted)",
        "CREATE INDEX IF NOT EXISTS idx_skill_assets_user_status ON skill_assets(user_id, install_status, is_deleted)",
    ]
    for statement in statements:
        conn.execute(statement)


def _seed_reading_states(conn: sqlite3.Connection) -> None:
    defaults = [
        ("queued", "待读", "#94a3b8", 10),
        ("reading", "阅读中", "#0f9f94", 20),
        ("intensive", "精读", "#2563eb", 30),
        ("read", "已读", "#16a34a", 40),
        ("revisit", "重点回看", "#d97706", 50),
    ]
    for user in conn.execute("SELECT id FROM users WHERE is_deleted = 0").fetchall():
        user_id = str(user["id"])
        for code, name_value, color, sort_order in defaults:
            conn.execute(
                """
                INSERT OR IGNORE INTO reading_states(
                    id, user_id, code, name, color_hex, sort_order,
                    is_system, created_at, updated_at
                ) VALUES (
                    lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-' ||
                    lower(hex(randomblob(2))) || '-' || lower(hex(randomblob(2))) || '-' ||
                    lower(hex(randomblob(6))),
                    ?, ?, ?, ?, ?, 1, datetime('now'), datetime('now')
                )
                """,
                (user_id, code, name_value, color, sort_order),
            )


def _backfill_reading_states(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE literature_items
        SET reading_state_id = (
            SELECT rs.id
            FROM reading_states rs
            WHERE rs.user_id = literature_items.user_id
              AND rs.code = CASE literature_items.read_status
                    WHEN 'reading' THEN 'reading'
                    WHEN 'read' THEN 'read'
                    WHEN 'archived' THEN 'read'
                    ELSE 'queued'
                END
              AND rs.is_deleted = 0
            LIMIT 1
        )
        WHERE reading_state_id IS NULL
        """
    )

