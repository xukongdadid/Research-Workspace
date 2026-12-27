from __future__ import annotations

from dataclasses import dataclass

from youth_research import __version__
from youth_research.config.paths import AppPaths


@dataclass(frozen=True)
class AppConfig:
    paths: AppPaths
    display_name: str = "科研工作站"
    internal_name: str = "YouthResearch"
    application_name: str = "YouthResearch"
    organization_name: str = "YouthResearch"
    version: str = __version__
    minimum_width: int = 1280
    minimum_height: int = 760
    default_width: int = 1440
    default_height: int = 900
