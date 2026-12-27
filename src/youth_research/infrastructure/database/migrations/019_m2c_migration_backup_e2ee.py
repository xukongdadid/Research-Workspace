"""Selective migration, isolated recovery drills, and life sync consent."""

revision = "019"
down_revision = "018"
schema_version = "1.19.0"
name = "m2c_migration_backup_e2ee"

TABLES = {
    "migration_batches": """
        id TEXT PRIMARY KEY NOT NULL,
        user_id TEXT NOT NULL REFERENCES users(id),
        target_project_id TEXT REFERENCES research_projects(id),
        operation_id TEXT,
        status TEXT NOT NULL CHECK(status IN ('previewed','completed','failed')),
        selected_count INTEGER NOT NULL DEFAULT 0,
        migrated_count INTEGER NOT NULL DEFAULT 0,
        excluded_life_count INTEGER NOT NULL DEFAULT 0,
        conflict_count INTEGER NOT NULL DEFAULT 0,
        checksum_verified_count INTEGER NOT NULL DEFAULT 0,
        report_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        completed_at TEXT,
        UNIQUE(user_id, operation_id)
    """,
    "migration_reconciliation_items": """
        id TEXT PRIMARY KEY NOT NULL,
        batch_id TEXT NOT NULL REFERENCES migration_batches(id) ON DELETE CASCADE,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        classification TEXT NOT NULL,
        action_taken TEXT NOT NULL CHECK(action_taken IN
            ('created','updated','skipped_conflict','kept_copy','excluded_life_private')),
        sha256 TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT ''
    """,
    "backup_drill_reports": """
        id TEXT PRIMARY KEY NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        domain TEXT NOT NULL CHECK(domain IN ('research_server','research_local','life_local')),
        backup_path TEXT NOT NULL,
        backup_sha256 TEXT NOT NULL,
        encrypted INTEGER NOT NULL DEFAULT 1 CHECK(encrypted IN (0,1)),
        db_integrity_ok INTEGER NOT NULL DEFAULT 0,
        foreign_key_ok INTEGER NOT NULL DEFAULT 0,
        files_checked INTEGER NOT NULL DEFAULT 0,
        files_mismatch INTEGER NOT NULL DEFAULT 0,
        rbac_smoke_ok INTEGER NOT NULL DEFAULT 0,
        app_version TEXT NOT NULL,
        schema_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('passed','failed')),
        report_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    """,
    "life_sync_consent_records": """
        id TEXT PRIMARY KEY NOT NULL,
        user_id TEXT NOT NULL REFERENCES users(id),
        consent_enabled INTEGER NOT NULL CHECK(consent_enabled IN (0,1)),
        unrecoverable_ack INTEGER NOT NULL CHECK(unrecoverable_ack IN (0,1)),
        e2ee_key_fingerprint TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    """,
    "e2ee_life_envelopes": """
        id TEXT PRIMARY KEY NOT NULL,
        user_id TEXT NOT NULL REFERENCES users(id),
        envelope_type TEXT NOT NULL,
        e2ee_key_fingerprint TEXT NOT NULL DEFAULT '',
        cipher_nonce_b64 TEXT NOT NULL,
        cipher_blob_b64 TEXT NOT NULL,
        auth_tag_b64 TEXT NOT NULL,
        aad_json TEXT NOT NULL DEFAULT '{}',
        version INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL,
        UNIQUE(user_id, id)
    """,
}


def upgrade(conn):
    for table, columns in TABLES.items():
        conn.execute(f"CREATE TABLE {table} ({columns})")
    reconcile_applied(conn)
    for event in ("UPDATE", "DELETE", "INSERT"):
        # A conflicting insert must also fail when recursive triggers are disabled.
        condition = ("WHEN EXISTS (SELECT 1 FROM life_sync_consent_records WHERE id=NEW.id)"
                     if event == "INSERT" else "")
        conn.execute(f"""
            CREATE TRIGGER life_sync_consent_no_{event.lower()}
            BEFORE {event} ON life_sync_consent_records {condition}
            BEGIN SELECT RAISE(ABORT, 'Life sync consent history is append-only'); END
        """)

    conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (schema_version,))


def reconcile_applied(conn):
    vault_columns = {row[1] for row in conn.execute("PRAGMA table_info(life_vault_configs)")}
    if "vault_schema_version" not in vault_columns:
        conn.execute("ALTER TABLE life_vault_configs ADD COLUMN vault_schema_version TEXT NOT NULL DEFAULT ''")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(e2ee_life_envelopes)")}
    if "e2ee_key_fingerprint" not in columns:
        conn.execute("ALTER TABLE e2ee_life_envelopes ADD COLUMN "
                     "e2ee_key_fingerprint TEXT NOT NULL DEFAULT ''")
        # Preserve earlier duplicate envelopes without claiming they had a known key.
        # The service reserves their nonces under every active key.
        conn.execute("""UPDATE e2ee_life_envelopes SET e2ee_key_fingerprint='legacy:' || rowid
            WHERE rowid NOT IN (
                SELECT min(rowid) FROM e2ee_life_envelopes GROUP BY user_id, cipher_nonce_b64
            )""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS e2ee_life_envelope_nonce
        ON e2ee_life_envelopes(user_id, e2ee_key_fingerprint, cipher_nonce_b64)""")


def downgrade(conn):
    conn.execute("ALTER TABLE life_vault_configs DROP COLUMN vault_schema_version")
    for table in reversed(TABLES):
        conn.execute(f"DROP TABLE {table}")
    conn.execute("UPDATE schema_meta SET value='1.18.0' WHERE key='schema_version'")
