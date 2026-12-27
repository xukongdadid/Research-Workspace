from __future__ import annotations

import sqlite3
from collections.abc import Iterable


TRANSACTION_CONTROL = {"BEGIN TRANSACTION", "BEGIN", "COMMIT", "ROLLBACK"}


def normalize_schema_sql(script: str) -> str:
    lines: list[str] = []
    for line in script.splitlines():
        stripped = line.strip().rstrip(";").upper()
        if not stripped:
            lines.append(line)
            continue
        if stripped.startswith("PRAGMA "):
            continue
        if stripped in TRANSACTION_CONTROL:
            continue
        lines.append(line)
    return "\n".join(lines)


def split_sql_statements(script: str) -> Iterable[str]:
    buffer: list[str] = []
    for raw_line in script.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("--"):
            continue
        buffer.append(raw_line)
        if line.endswith(";"):
            statement = "\n".join(buffer).strip().rstrip(";").strip()
            if statement:
                yield statement
            buffer = []
    tail = "\n".join(buffer).strip()
    if tail:
        yield tail


def execute_sql_script(conn: sqlite3.Connection, script: str) -> None:
    for statement in split_sql_statements(script):
        conn.execute(statement)
