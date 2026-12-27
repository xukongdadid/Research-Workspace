from __future__ import annotations

import sqlite3
from typing import Any, ClassVar
from uuid import uuid4

from youth_research.domain.entities.base import utc_now_iso


class RepositoryError(Exception):
    pass


class NotFoundError(RepositoryError):
    pass


class OptimisticLockError(RepositoryError):
    pass


class BaseRepository:
    table_name: ClassVar[str]

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get(self, entity_id: str, include_deleted: bool = False) -> dict[str, Any] | None:
        sql = f"SELECT * FROM {self.table_name} WHERE id = ?"
        params: list[Any] = [entity_id]
        if not include_deleted:
            sql += " AND is_deleted = 0"
        row = self.conn.execute(sql, params).fetchone()
        return None if row is None else dict(row)

    def require(self, entity_id: str, include_deleted: bool = False) -> dict[str, Any]:
        row = self.get(entity_id, include_deleted=include_deleted)
        if row is None:
            raise NotFoundError(f"{self.table_name} not found: {entity_id}")
        return row

    def insert(self, values: dict[str, Any]) -> str:
        now = utc_now_iso()
        values = dict(values)
        values.setdefault("id", str(uuid4()))
        values.setdefault("created_at", now)
        values.setdefault("updated_at", now)
        values.setdefault("version", 1)
        columns = list(values.keys())
        self._validate_columns(columns)
        placeholders = ", ".join("?" for _ in columns)
        column_sql = ", ".join(columns)
        self.conn.execute(
            f"INSERT INTO {self.table_name}({column_sql}) VALUES ({placeholders})",
            [values[column] for column in columns],
        )
        return str(values["id"])

    def update_fields(
        self,
        entity_id: str,
        changes: dict[str, Any],
        expected_version: int,
    ) -> dict[str, Any]:
        if not changes:
            return self.require(entity_id)
        changes = dict(changes)
        changes["updated_at"] = utc_now_iso()
        self._validate_columns(changes.keys())
        set_sql = ", ".join(f"{column} = ?" for column in changes)
        params = list(changes.values()) + [entity_id, expected_version]
        cursor = self.conn.execute(
            f"""
            UPDATE {self.table_name}
            SET {set_sql}, version = version + 1
            WHERE id = ? AND version = ? AND is_deleted = 0
            """,
            params,
        )
        if cursor.rowcount != 1:
            raise OptimisticLockError(
                f"{self.table_name} optimistic lock failed: id={entity_id} version={expected_version}"
            )
        return self.require(entity_id)

    def soft_delete(self, entity_id: str, expected_version: int | None = None) -> None:
        deleted_at = utc_now_iso()
        if expected_version is None:
            cursor = self.conn.execute(
                f"""
                UPDATE {self.table_name}
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (deleted_at, deleted_at, entity_id),
            )
        else:
            cursor = self.conn.execute(
                f"""
                UPDATE {self.table_name}
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND version = ? AND is_deleted = 0
                """,
                (deleted_at, deleted_at, entity_id, expected_version),
            )
        if cursor.rowcount != 1:
            raise OptimisticLockError(f"{self.table_name} soft delete failed: {entity_id}")

    def restore(self, entity_id: str, expected_version: int | None = None) -> None:
        now = utc_now_iso()
        if expected_version is None:
            cursor = self.conn.execute(
                f"""
                UPDATE {self.table_name}
                SET is_deleted = 0, deleted_at = NULL, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 1
                """,
                (now, entity_id),
            )
        else:
            cursor = self.conn.execute(
                f"""
                UPDATE {self.table_name}
                SET is_deleted = 0, deleted_at = NULL, updated_at = ?, version = version + 1
                WHERE id = ? AND version = ? AND is_deleted = 1
                """,
                (now, entity_id, expected_version),
            )
        if cursor.rowcount != 1:
            raise OptimisticLockError(f"{self.table_name} restore failed: {entity_id}")

    def _validate_columns(self, columns) -> None:
        for column in columns:
            if not str(column).replace("_", "").isalnum():
                raise ValueError(f"Unsafe column name: {column}")
