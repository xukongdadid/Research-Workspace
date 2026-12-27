from __future__ import annotations

from uuid import uuid4

from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.repositories.base import BaseRepository


class UserRepository(BaseRepository):
    table_name = "users"

    def get_by_username(self, username: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM users WHERE username = ? AND is_deleted = 0",
            (username,),
        ).fetchone()
        return None if row is None else dict(row)

    def create_user(self, username: str, display_name: str) -> str:
        now = utc_now_iso()
        user_id = str(uuid4())
        self.conn.execute(
            """
            INSERT INTO users(id, username, display_name, status, created_at, updated_at)
            VALUES (?, ?, ?, 'active', ?, ?)
            """,
            (user_id, username, display_name, now, now),
        )
        return user_id
