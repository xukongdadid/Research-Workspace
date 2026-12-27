"""Store life vault metadata and distinguish backup domains."""

revision = "016"
down_revision = "015"
schema_version = "1.16.0"
name = "life_vault_isolation"


def _has_scope(conn):
    return any(row[1] == "domain_scope" for row in conn.execute("PRAGMA table_info(backup_records)"))


def upgrade(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS life_vault_configs (
        user_id TEXT PRIMARY KEY REFERENCES users(id),
        enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
        key_version INTEGER NOT NULL DEFAULT 1,
        auto_lock_minutes INTEGER NOT NULL DEFAULT 15 CHECK(auto_lock_minutes BETWEEN 1 AND 240),
        sync_enabled INTEGER NOT NULL DEFAULT 0 CHECK(sync_enabled IN (0, 1)),
        key_fingerprint TEXT NOT NULL DEFAULT '',
        last_unlocked_at TEXT,
        last_life_backup_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    if not _has_scope(conn):
        conn.execute("""ALTER TABLE backup_records ADD COLUMN domain_scope TEXT
            NOT NULL DEFAULT 'research' CHECK(domain_scope IN ('research', 'life', 'full_legacy'))""")
    conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (schema_version,))


def downgrade(conn):
    """Roll back metadata on disposable copies only."""
    if (conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='life_vault_configs'").fetchone()
            and conn.execute("SELECT 1 FROM life_vault_configs WHERE enabled=1").fetchone()):
        raise ValueError("Cannot downgrade an active life vault")
    if _has_scope(conn):
        conn.execute("ALTER TABLE backup_records DROP COLUMN domain_scope")
    conn.execute("DROP TABLE IF EXISTS life_vault_configs")
    conn.execute("UPDATE schema_meta SET value='1.15.0' WHERE key='schema_version'")
