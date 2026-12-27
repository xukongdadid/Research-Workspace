"""Add reader privacy, PDF structure and translation checkpoints."""

from youth_research.domain.entities.base import utc_now_iso

revision = "014"
down_revision = "013"
schema_version = "1.14.0"
name = "reader_full_translation"

TEXT_STATUS = "'unknown','text','no_text','encrypted','corrupted','font_issue'"
VISIBILITY = "TEXT NOT NULL DEFAULT 'L1' CHECK(visibility_level IN ('L1','L2'))"
COLUMNS = {
    "literature_items": {
        "visibility_level": VISIBILITY,
        "confidentiality_level": "TEXT NOT NULL DEFAULT 'internal' CHECK(confidentiality_level IN ('internal','restricted','confidential'))",
        "text_layer_status": f"TEXT NOT NULL DEFAULT 'unknown' CHECK(text_layer_status IN ({TEXT_STATUS}))",
    },
    "reading_notes": {
        "visibility_level": VISIBILITY,
        "source_type": "TEXT NOT NULL DEFAULT 'original' CHECK(source_type IN ('original','translation'))",
    },
    "pdf_annotations": {"visibility_level": VISIBILITY, "user_id": "TEXT REFERENCES users(id)"},
}
TABLES = {
    "pdf_document_structures": f"""
        id TEXT PRIMARY KEY, literature_id TEXT NOT NULL REFERENCES literature_items(id),
        file_checksum_sha256 TEXT NOT NULL, parser_version TEXT NOT NULL,
        page_count INTEGER NOT NULL CHECK(page_count >= 0),
        text_layer_status TEXT NOT NULL CHECK(text_layer_status IN ({TEXT_STATUS})),
        status_detail TEXT, created_at TEXT NOT NULL,
        UNIQUE(literature_id, file_checksum_sha256, parser_version)
    """,
    "pdf_structure_blocks": """
        id TEXT PRIMARY KEY, structure_id TEXT NOT NULL REFERENCES pdf_document_structures(id),
        page_index INTEGER NOT NULL, block_order INTEGER NOT NULL,
        block_type TEXT NOT NULL CHECK(block_type IN
            ('heading','paragraph','list_item','formula','caption','table','reference','header_footer')),
        section_path TEXT NOT NULL, source_text TEXT NOT NULL, source_hash TEXT NOT NULL,
        normalized_rects_json TEXT NOT NULL DEFAULT '[]',
        uncertain INTEGER NOT NULL DEFAULT 0 CHECK(uncertain IN (0,1)), uncertain_reason TEXT,
        UNIQUE(structure_id, page_index, block_order)
    """,
    "translation_tasks": """
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
        literature_id TEXT NOT NULL REFERENCES literature_items(id),
        structure_id TEXT NOT NULL REFERENCES pdf_document_structures(id),
        scope_type TEXT NOT NULL CHECK(scope_type IN ('selection','page','page_range','full')),
        page_from INTEGER, page_to INTEGER, include_options_json TEXT NOT NULL,
        source_lang TEXT NOT NULL, target_lang TEXT NOT NULL, provider TEXT NOT NULL,
        engine_version TEXT NOT NULL, glossary_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending_confirmation','queued','parsing','translating',
            'paused','partial','completed','failed','cancelled','expired')),
        total_segments INTEGER NOT NULL, completed_segments INTEGER NOT NULL DEFAULT 0,
        failed_segments INTEGER NOT NULL DEFAULT 0, total_chars INTEGER NOT NULL,
        estimated_fee_note TEXT, confirmed_outbound INTEGER NOT NULL DEFAULT 0 CHECK(confirmed_outbound IN (0,1)),
        confirmed_at TEXT, operation_id TEXT, error_code TEXT, error_message TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(user_id, operation_id)
    """,
    "translation_segments": """
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES translation_tasks(id),
        structure_id TEXT NOT NULL REFERENCES pdf_document_structures(id),
        block_id TEXT REFERENCES pdf_structure_blocks(id), page_index INTEGER NOT NULL,
        block_ids_json TEXT NOT NULL DEFAULT '[]',
        split_index INTEGER NOT NULL DEFAULT 0,
        segment_order INTEGER NOT NULL, source_hash TEXT NOT NULL, source_text TEXT NOT NULL,
        translated_text TEXT, alignment_type TEXT NOT NULL CHECK(alignment_type IN ('1:1','1:N','N:1','unmatched')),
        alignment_status TEXT NOT NULL CHECK(alignment_status IN ('aligned','unmatched','uncertain')),
        segment_status TEXT NOT NULL CHECK(segment_status IN ('pending','in_flight','completed','failed')),
        uncertain_reason TEXT, provider TEXT NOT NULL, source_lang TEXT NOT NULL,
        target_lang TEXT NOT NULL, engine_version TEXT NOT NULL, glossary_version TEXT NOT NULL,
        is_manual_edited INTEGER NOT NULL DEFAULT 0 CHECK(is_manual_edited IN (0,1)),
        error_code TEXT, updated_at TEXT NOT NULL,
        UNIQUE(task_id, segment_order), UNIQUE(task_id, block_id, split_index)
    """,
    "translation_cache": """
        cache_key TEXT PRIMARY KEY, translated_text TEXT NOT NULL, provider TEXT NOT NULL,
        source_lang TEXT NOT NULL, target_lang TEXT NOT NULL, engine_version TEXT NOT NULL,
        glossary_version TEXT NOT NULL, created_at TEXT NOT NULL
    """,
    "translation_quota_usage": """
        user_id TEXT NOT NULL REFERENCES users(id), month_key TEXT NOT NULL,
        used_chars INTEGER NOT NULL DEFAULT 0, monthly_limit_chars INTEGER NOT NULL DEFAULT 500000,
        PRIMARY KEY(user_id, month_key)
    """,
    "translation_error_reports": """
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
        literature_id TEXT NOT NULL REFERENCES literature_items(id),
        segment_id TEXT NOT NULL REFERENCES translation_segments(id), reason_type TEXT NOT NULL,
        comment_text TEXT NOT NULL, created_at TEXT NOT NULL
    """,
}


def upgrade(conn):
    for table, columns in COLUMNS.items():
        for column, definition in columns.items():
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.execute("""UPDATE pdf_annotations SET user_id=(
                    SELECT user_id FROM literature_items WHERE id=pdf_annotations.literature_id)""")
    for table, definition in TABLES.items():
        conn.execute(f"CREATE TABLE {table} ({definition})")
    conn.execute("CREATE INDEX translation_tasks_document ON translation_tasks(literature_id, created_at)")
    conn.execute("CREATE INDEX idx_translation_segments_task_block ON translation_segments(task_id, block_id)")
    conn.execute("CREATE INDEX translation_segments_order ON translation_segments(task_id, segment_order)")


def downgrade(conn):
    for table in reversed(TABLES):
        conn.execute(f"DROP TABLE {table}")
    for table, columns in COLUMNS.items():
        for column in reversed(columns):
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    conn.execute(
        "UPDATE schema_meta SET value='1.13.0', updated_at=? WHERE key='schema_version'",
        (utc_now_iso(),),
    )
