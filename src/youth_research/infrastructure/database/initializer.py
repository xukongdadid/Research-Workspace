from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.health import DatabaseHealth, check_database_health
from youth_research.infrastructure.database.migration_runner import MigrationRunner
from youth_research.infrastructure.database.seed import seed_defaults


@dataclass(frozen=True)
class DatabaseInitializationResult:
    schema_version: str | None
    default_user_id: str
    health: DatabaseHealth


def initialize_database(database_path: Path | str, *, backup_root: Path | None = None,
                        include_roots: dict[str, Path] | None = None,
                        migrations_dir: Path | None = None) -> DatabaseInitializationResult:
    manager = ConnectionManager(database_path)
    runner = MigrationRunner(manager, migrations_dir=migrations_dir)
    conn = manager.connect()
    try:
        existing = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        user = conn.execute("SELECT id FROM users ORDER BY created_at LIMIT 1").fetchone() if existing else None
    finally:
        conn.close()
    if user is not None and runner.pending_migrations():
        # Lazy import keeps infrastructure bootstrap free of an import cycle.
        from youth_research.application.backup_migration_service import BackupService, MigrationUpgradeService
        backups = BackupService(manager, backup_root=backup_root or Path(database_path).parent / "upgrade_backups",
                                include_roots=include_roots)
        MigrationUpgradeService(manager, backups).migrate_with_pre_backup(user_id=user["id"], migrations_dir=migrations_dir)
    else:
        runner.migrate()
    with manager.transaction() as conn:
        default_user_id = seed_defaults(conn)
        health = check_database_health(conn)
        if not health.ok:
            raise RuntimeError(f"Database health check failed: {health}")
    return DatabaseInitializationResult(
        schema_version=runner.current_schema_version(),
        default_user_id=default_user_id,
        health=health,
    )
