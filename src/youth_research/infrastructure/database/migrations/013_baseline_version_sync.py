"""Synchronize the schema metadata for the M0 baseline."""

from youth_research.domain.entities.base import utc_now_iso

revision = "013"
down_revision = "012"
schema_version = "1.13.0"
name = "baseline_version_sync"


def _set_version(conn, version, now):
    conn.execute(
        """INSERT INTO schema_meta(key, value, updated_at) VALUES ('schema_version', ?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (version, now),
    )


def upgrade(conn):
    now = utc_now_iso()
    _set_version(conn, schema_version, now)
    conn.execute(
        """INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('baseline_frozen_at', ?, ?) ON CONFLICT(key) DO NOTHING""",
        (now, now),
    )


def downgrade(conn):
    _set_version(conn, "1.12.0", utc_now_iso())
    conn.execute("DELETE FROM schema_meta WHERE key = 'baseline_frozen_at'")
