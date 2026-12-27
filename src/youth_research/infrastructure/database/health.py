from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class DatabaseHealth:
    integrity_check: str
    foreign_key_issues: list[dict[str, object]]

    @property
    def ok(self) -> bool:
        return self.integrity_check == "ok" and not self.foreign_key_issues


def check_database_health(conn: sqlite3.Connection) -> DatabaseHealth:
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    issues = [dict(row) for row in fk_rows]
    return DatabaseHealth(integrity_check=integrity, foreign_key_issues=issues)
