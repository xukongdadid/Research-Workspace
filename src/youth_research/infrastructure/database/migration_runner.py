from __future__ import annotations

import importlib.util
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from uuid import uuid4

from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.health import check_database_health


@dataclass(frozen=True)
class Migration:
    revision: str
    down_revision: str | None
    schema_version: str
    name: str
    path: Path
    module: ModuleType


class MigrationRunner:
    def __init__(self, connection_manager: ConnectionManager, migrations_dir: Path | None = None) -> None:
        self.connection_manager = connection_manager
        self.migrations_dir = migrations_dir or Path(__file__).resolve().parent / "migrations"

    def list_migrations(self) -> list[Migration]:
        migrations: list[Migration] = []
        for path in sorted(self.migrations_dir.glob("[0-9][0-9][0-9]_*.py")):
            module = self._load_module(path)
            migrations.append(
                Migration(
                    revision=str(module.revision),
                    down_revision=getattr(module, "down_revision", None),
                    schema_version=getattr(module, "schema_version", str(module.revision)),
                    name=getattr(module, "name", path.stem),
                    path=path,
                    module=module,
                )
            )
        return sorted(migrations, key=lambda item: item.revision)

    def pending_migrations(self) -> list[Migration]:
        conn = self.connection_manager.connect()
        try:
            applied = self._applied_revisions(conn)
            return [migration for migration in self.list_migrations() if migration.revision not in applied]
        finally:
            conn.close()

    def migrate(self) -> list[str]:
        applied_now: list[str] = []
        needs_rebuild = any(
            getattr(migration.module, "rebuilds_tables", False)
            for migration in self.pending_migrations()
        )
        with self.connection_manager.transaction(foreign_keys=not needs_rebuild) as conn:
            applied = self._applied_revisions(conn)
            previous_version = self._current_schema_version(conn)
            for migration in self.list_migrations():
                if migration.revision in applied:
                    # Reconcile schema repairs even when the revision is already recorded.
                    reconcile = getattr(migration.module, "reconcile_applied", None)
                    if reconcile is not None:
                        reconcile(conn)
                    previous_version = migration.schema_version
                    continue
                migration.module.upgrade(conn)
                self._record_success(conn, migration, previous_version)
                previous_version = migration.schema_version
                applied_now.append(migration.revision)
            health = check_database_health(conn)
            if not health.ok:
                raise RuntimeError(f"Database health check failed: {health}")
        return applied_now

    def rollback(self, revision: str) -> None:
        migration = next((item for item in self.list_migrations() if item.revision == revision), None)
        if migration is None:
            raise ValueError(f"Migration not found: {revision}")
        with self.connection_manager.transaction(
            foreign_keys=not getattr(migration.module, "rebuilds_tables", False),
        ) as conn:
            migration.module.downgrade(conn)
            if self._table_exists(conn, "migration_records"):
                conn.execute(
                    "DELETE FROM migration_records WHERE migration_name LIKE ?",
                    (f"{revision}_%",),
                )

    def current_schema_version(self) -> str | None:
        conn = self.connection_manager.connect()
        try:
            return self._current_schema_version(conn)
        finally:
            conn.close()

    def _record_success(
        self,
        conn: sqlite3.Connection,
        migration: Migration,
        from_version: str | None,
    ) -> None:
        now = utc_now_iso()
        if self._table_exists(conn, "schema_meta"):
            conn.execute(
                """INSERT INTO schema_meta(key, value, updated_at) VALUES ('schema_version', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (migration.schema_version, now),
            )

        if not self._table_exists(conn, "migration_records"):
            return
        conn.execute(
            """
            INSERT INTO migration_records(
                id, from_version, to_version, migration_name, backup_record_id,
                started_at, completed_at, status, error_message
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, 'success', NULL)
            """,
            (
                str(uuid4()),
                from_version,
                migration.schema_version,
                f"{migration.revision}_{migration.name}",
                now,
                now,
            ),
        )

    def _applied_revisions(self, conn: sqlite3.Connection) -> set[str]:
        if not self._table_exists(conn, "migration_records"):
            return set()
        rows = conn.execute(
            "SELECT migration_name FROM migration_records WHERE status = 'success'"
        ).fetchall()
        return {str(row["migration_name"]).split("_", 1)[0] for row in rows}

    def _current_schema_version(self, conn: sqlite3.Connection) -> str | None:
        if not self._table_exists(conn, "schema_meta"):
            return None
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        return None if row is None or row["value"] is None else str(row["value"])

    def _table_exists(self, conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None

    def _load_module(self, path: Path) -> ModuleType:
        module_name = "youth_research_migration_" + re.sub(r"\W+", "_", path.stem)
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load migration: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
