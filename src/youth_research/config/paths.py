from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DATA_DIR_ENV = "YOUTH_RESEARCH_DATA_DIR"


@dataclass(frozen=True)
class AppPaths:
    base_dir: Path

    @classmethod
    def from_environment(cls, data_dir: Path | str | None = None) -> "AppPaths":
        if data_dir is not None:
            return cls(Path(data_dir).expanduser().resolve())

        env_value = os.getenv(DATA_DIR_ENV)
        if env_value:
            return cls(Path(env_value).expanduser().resolve())

        app_data = os.getenv("APPDATA")
        if app_data:
            return cls(Path(app_data).resolve() / "YouthResearch")

        return cls(Path.home().resolve() / "YouthResearch")

    @property
    def database_dir(self) -> Path:
        return self.base_dir / "database"

    @property
    def database_path(self) -> Path:
        return self.database_dir / "youth_research.db"

    @property
    def logs_dir(self) -> Path:
        return self.base_dir / "logs"

    @property
    def settings_dir(self) -> Path:
        return self.base_dir / "settings"

    @property
    def config_dir(self) -> Path:
        return self.settings_dir

    @property
    def attachments_dir(self) -> Path:
        return self.base_dir / "attachments"

    @property
    def projects_dir(self) -> Path:
        return self.base_dir / "projects"

    @property
    def backup_dir(self) -> Path:
        return self.base_dir / "backup"

    @property
    def backups_dir(self) -> Path:
        return self.backup_dir

    def ensure_base_dirs(self) -> None:
        for path in (
            self.base_dir,
            self.database_dir,
            self.logs_dir,
            self.settings_dir,
            self.attachments_dir,
            self.projects_dir,
            self.backup_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
