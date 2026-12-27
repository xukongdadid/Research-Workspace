"""Add archive-local identity, organization and security audit tables."""

revision = "017"
down_revision = "016"
schema_version = "1.17.0"
name = "m2a_auth_org_rbac_audit"

TABLES = {
    "user_auth_credentials": """
        user_id TEXT PRIMARY KEY REFERENCES users(id),
        account_status TEXT NOT NULL DEFAULT 'active'
            CHECK(account_status IN ('pending_activation','active','disabled','locked')),
        password_hash TEXT NOT NULL DEFAULT '', password_salt TEXT NOT NULL DEFAULT '',
        activation_token_hash TEXT UNIQUE,
        password_version INTEGER NOT NULL DEFAULT 1,
        must_change_password INTEGER NOT NULL DEFAULT 0 CHECK(must_change_password IN (0,1)),
        failed_attempts INTEGER NOT NULL DEFAULT 0, locked_until TEXT,
        mfa_enabled INTEGER NOT NULL DEFAULT 0 CHECK(mfa_enabled IN (0,1)), mfa_required INTEGER NOT NULL DEFAULT 0 CHECK(mfa_required IN (0,1)),
        mfa_secret_cipher TEXT NOT NULL DEFAULT '', recovery_hashes_json TEXT NOT NULL DEFAULT '[]',
        recovery_token_hash TEXT UNIQUE, recovery_token_expires_at TEXT,
        last_totp_step INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    """,
    "auth_device_sessions": """
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
        token_hash TEXT NOT NULL UNIQUE, device_name TEXT NOT NULL, os_name TEXT NOT NULL,
        last_active_at TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT,
        is_current INTEGER NOT NULL DEFAULT 0 CHECK(is_current IN (0,1)), created_at TEXT NOT NULL,
        mfa_verified INTEGER NOT NULL DEFAULT 0 CHECK(mfa_verified IN (0,1))
    """,
    "auth_reauth_tokens": """
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
        session_id TEXT NOT NULL REFERENCES auth_device_sessions(id),
        action_scope TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT
    """,
    "org_units": """
        id TEXT PRIMARY KEY, name TEXT NOT NULL,
        tier_level INTEGER NOT NULL CHECK(tier_level IN (1,2,3)),
        parent_id TEXT REFERENCES org_units(id), lead_user_id TEXT REFERENCES users(id),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived')),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    """,
    "org_settings": "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL",
    "role_grants": """
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
        role_name TEXT NOT NULL CHECK(role_name IN ('student','advisor','subject_lead','admin','auditor','release_manager')),
        scope_type TEXT NOT NULL CHECK(scope_type IN ('global','org','project')), scope_id TEXT NOT NULL DEFAULT '',
        granted_by TEXT NOT NULL REFERENCES users(id), valid_from TEXT NOT NULL, valid_until TEXT,
        revoked_at TEXT, revoked_by TEXT REFERENCES users(id), created_at TEXT NOT NULL,
        CHECK((scope_type='global' AND scope_id='') OR
              (scope_type<>'global' AND length(coalesce(scope_id,''))>0))
    """,
    "guidance_relations": """
        id TEXT PRIMARY KEY, org_unit_id TEXT NOT NULL REFERENCES org_units(id),
        mentor_id TEXT NOT NULL REFERENCES users(id), student_id TEXT NOT NULL REFERENCES users(id),
        relation_role TEXT NOT NULL CHECK(relation_role IN ('primary_advisor','co_advisor','subject_lead')),
        project_id TEXT REFERENCES research_projects(id), status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','ended')),
        valid_from TEXT NOT NULL, valid_until TEXT, ended_at TEXT, created_by TEXT NOT NULL REFERENCES users(id)
    """,
    "guidance_history": """
        id TEXT PRIMARY KEY, relation_id TEXT NOT NULL REFERENCES guidance_relations(id),
        org_unit_id TEXT NOT NULL, mentor_id TEXT NOT NULL, student_id TEXT NOT NULL,
        relation_role TEXT NOT NULL, event_type TEXT NOT NULL, actor_id TEXT NOT NULL,
        reason TEXT NOT NULL, created_at TEXT NOT NULL
    """,
    "security_audit_logs": """
        id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, action TEXT NOT NULL, target_type TEXT NOT NULL,
        target_id TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL, result TEXT NOT NULL CHECK(result IN ('allowed','denied','error')),
        source TEXT NOT NULL, request_id TEXT NOT NULL DEFAULT '', summary_code TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
    """,
}


def upgrade(conn):
    for table, columns in TABLES.items():
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
    for table in ("security_audit_logs", "guidance_history"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} are append-only'); END""")
        # SQLite REPLACE can bypass DELETE triggers with recursive triggers disabled.
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_replace
            BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM {table} WHERE id=NEW.id)
            BEGIN SELECT RAISE(ABORT, '{table} are append-only'); END""")
    conn.execute("CREATE INDEX IF NOT EXISTS auth_sessions_user ON auth_device_sessions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS role_grants_user ON role_grants(user_id)")
    conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (schema_version,))


def downgrade(conn):
    """Remove M2-A tables on disposable copies."""
    for table in reversed(TABLES):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("UPDATE schema_meta SET value='1.16.0' WHERE key='schema_version'")
