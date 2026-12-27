from __future__ import annotations

from youth_research.infrastructure.database.repositories.base import BaseRepository


class TaskStatusRepository(BaseRepository):
    table_name = "task_statuses"

    def list_for_user(self, user_id: str) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT * FROM task_statuses
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY sort_order, name
            """,
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_by_code(self, user_id: str, code: str) -> dict | None:
        row = self.conn.execute(
            """
            SELECT * FROM task_statuses
            WHERE user_id = ? AND code = ? AND is_deleted = 0
            """,
            (user_id, code),
        ).fetchone()
        return None if row is None else dict(row)
