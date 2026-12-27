"""Keep existing rewards enabled and allow custom rewards to be paused."""

revision = "012"
down_revision = "011"
schema_version = "1.12.0"
name = "reward_availability"


def upgrade(conn):
    conn.execute(
        "ALTER TABLE reward_items ADD COLUMN is_enabled INTEGER NOT NULL DEFAULT 1 "
        "CHECK (is_enabled IN (0, 1))"
    )
