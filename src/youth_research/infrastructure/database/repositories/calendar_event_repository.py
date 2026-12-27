from __future__ import annotations

from typing import Any

from youth_research.infrastructure.database.repositories.base import BaseRepository


class CalendarEventRepository(BaseRepository):
    table_name = "calendar_events"

    def create_event(
        self,
        *,
        user_id: str,
        title: str,
        start_at: str,
        end_at: str | None = None,
        event_type: str = "general",
        all_day: bool = False,
        linked_task_id: str | None = None,
        recurrence_rule_id: str | None = None,
        recurrence_parent_id: str | None = None,
        sync_source: str = "manual",
    ) -> str:
        return self.insert(
            {
                "user_id": user_id,
                "title": title,
                "event_type": event_type,
                "start_at": start_at,
                "end_at": end_at,
                "all_day": int(all_day),
                "recurrence_rule_id": recurrence_rule_id,
                "recurrence_parent_id": recurrence_parent_id,
                "linked_task_id": linked_task_id,
                "sync_source": sync_source,
            }
        )

    def list_between(self, user_id: str, start_at: str, end_at: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT * FROM calendar_events
            WHERE user_id = ? AND is_deleted = 0 AND start_at >= ? AND start_at <= ?
            ORDER BY start_at
            """,
            (user_id, start_at, end_at),
        ).fetchall()
        return [dict(row) for row in rows]
