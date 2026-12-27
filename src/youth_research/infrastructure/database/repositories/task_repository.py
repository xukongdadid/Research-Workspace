from __future__ import annotations

from typing import Any

from youth_research.infrastructure.database.repositories.base import BaseRepository


class TaskRepository(BaseRepository):
    table_name = "tasks"

    def create_task(
        self,
        *,
        user_id: str,
        title: str,
        status_id: str,
        description: str | None = None,
        source_type: str = "personal",
        source_ref_id: str | None = None,
        parent_task_id: str | None = None,
        priority: str = "medium",
        risk_level: str = "normal",
        planned_start_at: str | None = None,
        due_at: str | None = None,
        recurrence_rule_id: str | None = None,
        recurrence_parent_id: str | None = None,
        is_recurring_instance: bool = False,
    ) -> str:
        return self.insert(
            {
                "user_id": user_id,
                "title": title,
                "description": description,
                "source_type": source_type,
                "source_ref_id": source_ref_id,
                "parent_task_id": parent_task_id,
                "status_id": status_id,
                "priority": priority,
                "risk_level": risk_level,
                "planned_start_at": planned_start_at,
                "due_at": due_at,
                "next_action_required": 0,
                "recurrence_rule_id": recurrence_rule_id,
                "is_recurring_instance": int(is_recurring_instance),
                "recurrence_parent_id": recurrence_parent_id,
                "manual_sort_order": 0,
            }
        )

    def list_for_user(self, user_id: str, include_deleted: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM tasks WHERE user_id = ?"
        params: list[Any] = [user_id]
        if not include_deleted:
            sql += " AND is_deleted = 0"
        sql += " ORDER BY due_at IS NULL, due_at, manual_sort_order, created_at"
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def update_title(self, task_id: str, title: str, expected_version: int) -> dict[str, Any]:
        return self.update_fields(task_id, {"title": title}, expected_version=expected_version)
