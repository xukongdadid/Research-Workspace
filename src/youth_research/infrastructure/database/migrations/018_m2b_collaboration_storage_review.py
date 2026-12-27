"""Project collaboration, sealed uploads, submissions, and archives."""

revision = "018"
down_revision = "017"
schema_version = "1.18.0"
name = "m2b_collaboration_storage_review"

PROJECT_COLUMNS = {
    "org_unit_id": "TEXT REFERENCES org_units(id)",
    "require_lead_final": "INTEGER NOT NULL DEFAULT 0 CHECK(require_lead_final IN (0,1))",
    "handover_status": "TEXT NOT NULL DEFAULT 'active' CHECK(handover_status IN ('active','handed_over','closed'))",
}

TABLES = {
    "collab_idempotency_records": """
        user_id TEXT NOT NULL REFERENCES users(id),
        route TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        request_sha256 TEXT NOT NULL,
        response_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(user_id, route, operation_id)
    """,
    "project_memberships": """
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES research_projects(id),
        user_id TEXT NOT NULL REFERENCES users(id),
        project_role TEXT NOT NULL CHECK(project_role IN ('owner','student','advisor','co_advisor','subject_lead','reviewer')),
        can_approve INTEGER NOT NULL DEFAULT 0 CHECK(can_approve IN (0,1)),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','ended')),
        granted_by TEXT NOT NULL REFERENCES users(id), valid_from TEXT NOT NULL,
        valid_until TEXT, revoked_at TEXT, created_at TEXT NOT NULL
    """,
    "project_stage_gates": """
        id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES research_projects(id),
        from_stage TEXT NOT NULL, to_stage TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id),
        summary_notes TEXT NOT NULL, created_at TEXT NOT NULL
    """,
    "server_storage_objects": """
        id TEXT PRIMARY KEY NOT NULL, sha256 TEXT NOT NULL UNIQUE,
        size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0), storage_rel_path TEXT NOT NULL,
        created_by TEXT NOT NULL REFERENCES users(id), ref_count INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    """,
    "upload_sessions": """
        id TEXT PRIMARY KEY NOT NULL, user_id TEXT NOT NULL REFERENCES users(id),
        project_id TEXT NOT NULL REFERENCES research_projects(id),
        asset_id TEXT REFERENCES research_assets(id), asset_version_id TEXT REFERENCES asset_versions(id),
        file_name TEXT NOT NULL, expected_size INTEGER NOT NULL, expected_sha256 TEXT NOT NULL,
        chunk_size INTEGER NOT NULL, total_chunks INTEGER NOT NULL,
        received_chunks_json TEXT NOT NULL DEFAULT '[]', uploaded_bytes INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL CHECK(status IN ('in_progress','completed','aborted','expired')),
        operation_id TEXT, storage_object_id TEXT REFERENCES server_storage_objects(id),
        staging_rel_path TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE(user_id, operation_id)
    """,
    "submission_packages": """
        id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES research_projects(id),
        paper_id TEXT REFERENCES papers(id), submitter_id TEXT NOT NULL REFERENCES users(id),
        round_number INTEGER NOT NULL, parent_submission_id TEXT REFERENCES submission_packages(id),
        precheck_run_id TEXT REFERENCES pre_submission_check_runs(id), title TEXT NOT NULL,
        change_summary TEXT NOT NULL, manifest_json TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('frozen','submitted','under_review','changes_requested',
            'advisor_approved','final_approved','withdrawn','archived')),
        require_lead_final INTEGER NOT NULL DEFAULT 0 CHECK(require_lead_final IN (0,1)),
        operation_id TEXT, submit_operation_id TEXT, submitted_at TEXT, locked_at TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE(submitter_id, operation_id), UNIQUE(submitter_id, submit_operation_id)
    """,
    "submission_package_items": """
        id TEXT PRIMARY KEY NOT NULL, submission_id TEXT NOT NULL REFERENCES submission_packages(id) ON DELETE CASCADE,
        asset_id TEXT REFERENCES research_assets(id), asset_version_id TEXT REFERENCES asset_versions(id),
        storage_object_id TEXT NOT NULL REFERENCES server_storage_objects(id), relative_path TEXT NOT NULL,
        canonical_asset_type TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL,
        license_info TEXT NOT NULL DEFAULT '', access_scope TEXT NOT NULL DEFAULT 'project',
        manifest_meta_json TEXT NOT NULL DEFAULT '{}', UNIQUE(submission_id, relative_path)
    """,
    "submission_reviews": """
        id TEXT PRIMARY KEY NOT NULL, submission_id TEXT NOT NULL REFERENCES submission_packages(id) ON DELETE CASCADE,
        reviewer_id TEXT NOT NULL REFERENCES users(id), reviewer_role TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('comment','request_changes','approve','lead_final_approve')),
        comment_text TEXT NOT NULL, blocking_items_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL
    """,
    "archive_records": """
        id TEXT PRIMARY KEY NOT NULL, archive_no TEXT NOT NULL UNIQUE,
        project_id TEXT NOT NULL REFERENCES research_projects(id),
        submission_id TEXT NOT NULL UNIQUE REFERENCES submission_packages(id),
        revision_number INTEGER NOT NULL DEFAULT 1, previous_archive_id TEXT UNIQUE REFERENCES archive_records(id),
        approved_by TEXT NOT NULL REFERENCES users(id), lead_approved_by TEXT REFERENCES users(id),
        archive_dir_path TEXT NOT NULL, manifest_json TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
        readonly_locked INTEGER NOT NULL DEFAULT 1 CHECK(readonly_locked = 1),
        retention_policy TEXT NOT NULL DEFAULT 'long_term', archived_at TEXT NOT NULL,
        created_by TEXT NOT NULL REFERENCES users(id)
    """,
    "archive_download_tokens": """
        token_hash TEXT PRIMARY KEY NOT NULL, archive_id TEXT NOT NULL REFERENCES archive_records(id),
        user_id TEXT NOT NULL REFERENCES users(id), item_path TEXT NOT NULL DEFAULT '',
        expires_at TEXT NOT NULL, used_at TEXT, revoked_at TEXT, created_at TEXT NOT NULL
    """,
    "project_shared_notes": """
        id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES research_projects(id),
        author_id TEXT NOT NULL REFERENCES users(id), title TEXT NOT NULL, content_markdown TEXT NOT NULL,
        source_type TEXT NOT NULL DEFAULT 'manual', source_ref_id TEXT, created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, deleted_at TEXT, is_deleted INTEGER NOT NULL DEFAULT 0 CHECK(is_deleted IN (0,1))
    """,
    "project_comments": """
        id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES research_projects(id),
        target_type TEXT NOT NULL CHECK(target_type IN ('project','submission','asset','shared_note','task')),
        target_id TEXT NOT NULL, author_id TEXT NOT NULL REFERENCES users(id), body_text TEXT NOT NULL,
        created_at TEXT NOT NULL, is_deleted INTEGER NOT NULL DEFAULT 0 CHECK(is_deleted IN (0,1))
    """,
    "collaboration_notifications": """
        id TEXT PRIMARY KEY NOT NULL, recipient_id TEXT NOT NULL REFERENCES users(id),
        project_id TEXT REFERENCES research_projects(id), target_type TEXT NOT NULL, target_id TEXT NOT NULL,
        title TEXT NOT NULL, deep_link TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0 CHECK(is_read IN (0,1)),
        created_at TEXT NOT NULL
    """,
}

IMMUTABLE_KEYS = {
    "submission_package_items": ("id",),
    "submission_reviews": ("id",),
    "archive_records": ("id", "archive_no", "submission_id", "previous_archive_id"),
}


TOKEN_REVOCATION_TRIGGERS = {
    "membership_revokes_archive_download": """
        AFTER UPDATE OF status, revoked_at, valid_until ON project_memberships
        WHEN NEW.status='ended' OR NEW.revoked_at IS NOT NULL OR NEW.valid_until IS NOT OLD.valid_until
        BEGIN
            UPDATE archive_download_tokens SET revoked_at=CURRENT_TIMESTAMP
            WHERE user_id=OLD.user_id AND revoked_at IS NULL
            AND archive_id IN (SELECT id FROM archive_records WHERE project_id=OLD.project_id);
        END
    """,
    "guidance_revokes_archive_download": """
        AFTER UPDATE OF status, ended_at, valid_until ON guidance_relations
        WHEN NEW.status='ended' OR NEW.ended_at IS NOT NULL OR NEW.valid_until IS NOT OLD.valid_until
        BEGIN
            UPDATE archive_download_tokens SET revoked_at=CURRENT_TIMESTAMP
            WHERE user_id=OLD.mentor_id AND revoked_at IS NULL
            AND archive_id IN (
                SELECT a.id FROM archive_records a
                JOIN submission_packages p ON p.id=a.submission_id
                JOIN research_projects r ON r.id=a.project_id
                WHERE a.project_id=OLD.project_id OR (OLD.project_id IS NULL
                    AND (p.submitter_id=OLD.student_id OR r.user_id=OLD.student_id))
            );
        END
    """,
    "account_revokes_archive_download": """
        AFTER UPDATE OF account_status ON user_auth_credentials WHEN NEW.account_status<>'active'
        BEGIN
            UPDATE archive_download_tokens SET revoked_at=CURRENT_TIMESTAMP
            WHERE user_id=OLD.user_id AND revoked_at IS NULL;
        END
    """,
}


def upgrade(conn):
    for column, definition in PROJECT_COLUMNS.items():
        conn.execute(f"ALTER TABLE research_projects ADD COLUMN {column} {definition}")
    for table, definition in TABLES.items():
        conn.execute(f"CREATE TABLE {table} ({definition})")
    conn.execute("""CREATE TRIGGER submission_packages_frozen_fields
        BEFORE UPDATE ON submission_packages
        WHEN NEW.manifest_json IS NOT OLD.manifest_json
          OR NEW.manifest_sha256 IS NOT OLD.manifest_sha256
          OR NEW.project_id IS NOT OLD.project_id OR NEW.submitter_id IS NOT OLD.submitter_id
          OR NEW.round_number IS NOT OLD.round_number
          OR NEW.parent_submission_id IS NOT OLD.parent_submission_id
        BEGIN SELECT RAISE(ABORT, 'Frozen submission fields are immutable'); END""")
    for table, keys in IMMUTABLE_KEYS.items():
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""CREATE TRIGGER {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END""")
        # REPLACE can skip DELETE triggers when recursive triggers are disabled.
        conflicts = " OR ".join(f"{key}=NEW.{key}" for key in keys)
        if table == "submission_package_items":
            conflicts += " OR (submission_id=NEW.submission_id AND relative_path=NEW.relative_path)"
        conn.execute(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table} WHERE {conflicts})
            BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END""")
    for trigger, definition in TOKEN_REVOCATION_TRIGGERS.items():
        conn.execute(f"CREATE TRIGGER {trigger} {definition}")
    conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (schema_version,))


def reconcile_applied(conn):
    # Earlier M2-B review builds recorded revision 018 before adding replay records.
    definition = TABLES["collab_idempotency_records"]
    conn.execute(f"CREATE TABLE IF NOT EXISTS collab_idempotency_records ({definition})")


def downgrade(conn):
    for trigger in TOKEN_REVOCATION_TRIGGERS:
        conn.execute(f"DROP TRIGGER {trigger}")
    for table in reversed(TABLES):
        conn.execute(f"DROP TABLE {table}")
    for column in reversed(PROJECT_COLUMNS):
        conn.execute(f"ALTER TABLE research_projects DROP COLUMN {column}")
    conn.execute("UPDATE schema_meta SET value='1.17.0' WHERE key='schema_version'")
