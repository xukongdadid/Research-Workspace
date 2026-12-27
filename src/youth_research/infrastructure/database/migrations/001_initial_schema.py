from __future__ import annotations

import sqlite3
from pathlib import Path

from youth_research.infrastructure.database.sql import execute_sql_script, normalize_schema_sql

revision = "001"
down_revision = None
schema_version = "1.0.0"
name = "initial_schema"


def upgrade(conn: sqlite3.Connection) -> None:
    sql_path = Path(__file__).with_suffix(".sql")
    script = normalize_schema_sql(sql_path.read_text(encoding="utf-8"))
    execute_sql_script(conn, script)


def downgrade(conn: sqlite3.Connection) -> None:
    virtual_tables = [
        row["name"]
        for row in conn.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND sql LIKE 'CREATE VIRTUAL TABLE%'
            """
        ).fetchall()
    ]
    conn.execute("PRAGMA foreign_keys = OFF")
    for table in virtual_tables:
        safe_name = table.replace('"', '""')
        conn.execute(f'DROP TABLE IF EXISTS "{safe_name}"')

    shadow_prefixes = tuple(f"{name}_" for name in virtual_tables)
    tables = [
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        if not row["name"].startswith(shadow_prefixes)
    ]
    for table in reversed(tables):
        safe_name = table.replace('"', '""')
        conn.execute(f'DROP TABLE IF EXISTS "{safe_name}"')
    conn.execute("PRAGMA foreign_keys = ON")

