from __future__ import annotations

import sqlite3
from types import TracebackType

from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.repositories.calendar_event_repository import CalendarEventRepository
from youth_research.infrastructure.database.repositories.task_repository import TaskRepository
from youth_research.infrastructure.database.repositories.task_status_repository import TaskStatusRepository
from youth_research.infrastructure.database.repositories.user_repository import UserRepository


class UnitOfWork:
    def __init__(self, connection_manager: ConnectionManager) -> None:
        self.connection_manager = connection_manager
        self.conn: sqlite3.Connection | None = None
        self.users: UserRepository
        self.task_statuses: TaskStatusRepository
        self.tasks: TaskRepository
        self.calendar_events: CalendarEventRepository

    def __enter__(self) -> "UnitOfWork":
        self._transaction = self.connection_manager.transaction()
        self.conn = self._transaction.__enter__()
        self.users = UserRepository(self.conn)
        self.task_statuses = TaskStatusRepository(self.conn)
        self.tasks = TaskRepository(self.conn)
        self.calendar_events = CalendarEventRepository(self.conn)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.conn is None:
            return
        try:
            self._transaction.__exit__(exc_type, exc_value, traceback)
        finally:
            self.conn = None
