from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from youth_research.config.app_config import AppConfig
from youth_research.config.logging_config import configure_logging
from youth_research.config.paths import AppPaths
from youth_research.config.storage_profiles import profile_for_explicit_root
from youth_research.infrastructure.database.initializer import DatabaseInitializationResult, initialize_database
from youth_research.shared.exceptions import install_exception_hook


@dataclass(frozen=True)
class AppContext:
    config: AppConfig
    log_file: Path
    database: DatabaseInitializationResult


def bootstrap_app(data_dir: Path | None = None) -> AppContext:
    paths = AppPaths.from_environment(data_dir)
    profile_for_explicit_root(paths.base_dir)
    paths.ensure_base_dirs()

    config = AppConfig(paths=paths)
    log_file = configure_logging(config)
    install_exception_hook(logging.getLogger("youth_research"))
    database = initialize_database(paths.database_path, backup_root=paths.backup_dir,
                                   include_roots={"attachments": paths.attachments_dir,
                                                  "projects": paths.projects_dir,
                                                  "literature": paths.base_dir / "literature",
                                                  "settings": paths.settings_dir})
    logging.getLogger(__name__).info(
        "Application bootstrap completed with schema_version=%s",
        database.schema_version,
    )
    return AppContext(config=config, log_file=log_file, database=database)
