from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator
from threading import local
from uuid import uuid4


class ConnectionManager:
    def __init__(self, database_path: Path | str, busy_timeout_ms: int = 5000) -> None:
        self.database_path = database_path
        self.busy_timeout_ms = busy_timeout_ms
        self._local = local()

    @property
    def path_string(self) -> str:
        return str(self.database_path)

    def connect(self) -> sqlite3.Connection:
        if self.path_string != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(self.path_string, isolation_level=None, timeout=5.0)
        conn.row_factory = sqlite3.Row
        self._apply_pragmas(conn)
        return conn

    def _apply_pragmas(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._local, "transaction", None)
        if active is not None:
            yield active
        else:
            with closing(self.connect()) as conn:
                yield conn

    def on_rollback(self, conn, callback):
        if conn is not getattr(self._local, "transaction", None):
            raise RuntimeError("Rollback cleanup requires an active managed transaction")
        self._local.rollback_callbacks.append(callback)

    def _cleanup_rollback(self, start):
        callbacks = self._local.rollback_callbacks
        try:
            for callback in reversed(callbacks[start:]):
                callback()
        finally:
            del callbacks[start:]

    @contextmanager
    def transaction(self, *, foreign_keys=True) -> Iterator[sqlite3.Connection]:
        active = getattr(self._local, 'transaction', None)
        if active is not None:
            if not foreign_keys:
                raise RuntimeError('Schema rebuild requires a top-level transaction')
            savepoint = 'nested_' + uuid4().hex
            active.execute(f'SAVEPOINT {savepoint}')
            cleanup_start = len(self._local.rollback_callbacks)
            try:
                yield active
                active.execute(f'RELEASE SAVEPOINT {savepoint}')
            except BaseException:
                try:
                    self._cleanup_rollback(cleanup_start)
                finally:
                    active.execute(f'ROLLBACK TO SAVEPOINT {savepoint}')
                    active.execute(f'RELEASE SAVEPOINT {savepoint}')
                raise
            return
        conn = self.connect()
        self._local.rollback_callbacks = []
        try:
            if not foreign_keys:
                conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("BEGIN IMMEDIATE")
            self._local.transaction = conn
            yield conn
            if not foreign_keys and conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Foreign key violation after schema migration")
            conn.commit()
        except BaseException:
            try:
                self._cleanup_rollback(0)
            finally:
                conn.rollback()
            raise
        finally:
            self._local.rollback_callbacks = []
            self._local.transaction = None
            conn.close()
