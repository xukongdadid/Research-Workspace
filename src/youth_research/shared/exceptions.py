from __future__ import annotations

import logging
import sys
from types import TracebackType
from typing import Type


class YouthResearchError(Exception):
    """Base exception for expected application-level failures."""


def install_exception_hook(logger: logging.Logger) -> None:
    def handle_exception(
        exc_type: Type[BaseException],
        exc_value: BaseException,
        exc_traceback: TracebackType | None,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        logger.critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, exc_traceback),
        )

    sys.excepthook = handle_exception
