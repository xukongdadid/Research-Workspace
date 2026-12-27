"""Editable local identity; deliberately not a login or authentication service."""
from __future__ import annotations

from uuid import uuid4

from youth_research.domain.entities.base import utc_now_iso


class LocalIdentity:
    LIMITS = {"display_name": 60, "institution": 120, "degree_stage": 60,
              "research_direction": 240, "bio": 1000}

    def __init__(self, service):
        self.service = service

    def current(self) -> dict:
        with self.service.connection_manager.transaction() as conn:
            row = conn.execute("""SELECT u.id AS user_id, u.username, u.display_name,
                p.institution, p.degree_stage, p.research_direction, p.bio
                FROM users u LEFT JOIN user_profiles p ON p.user_id=u.id AND p.is_deleted=0
                WHERE u.id=? AND u.is_deleted=0""", (self.service.user_id,)).fetchone()
        if row is None:
            raise ValueError("当前本地用户不存在")
        return {**dict(row), "auth_mode": "local"}

    def save(self, values: dict) -> dict:
        if not isinstance(values, dict) or set(values) != set(self.LIMITS):
            raise ValueError("个人信息参数不完整或包含不允许修改的字段")
        cleaned = {}
        for key, limit in self.LIMITS.items():
            value = values[key]
            if not isinstance(value, str) or len(value.strip()) > limit or any(ord(c) < 32 and (key != 'bio' or c not in '\n\t') for c in value):
                raise ValueError(f"个人信息字段超长或格式无效：{key}")
            cleaned[key] = value.strip()
        if not cleaned["display_name"]:
            raise ValueError("请填写姓名或昵称")
        now = utc_now_iso()
        with self.service.connection_manager.transaction() as conn:
            updated = conn.execute("UPDATE users SET display_name=?, updated_at=?, version=version+1 WHERE id=? AND is_deleted=0",
                                   (cleaned["display_name"], now, self.service.user_id))
            if updated.rowcount != 1:
                raise ValueError("当前本地用户不存在")
            conn.execute("""INSERT INTO user_profiles(id,user_id,institution,degree_stage,research_direction,bio,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                institution=excluded.institution, degree_stage=excluded.degree_stage,
                research_direction=excluded.research_direction,bio=excluded.bio,
                updated_at=excluded.updated_at,is_deleted=0,deleted_at=NULL,version=user_profiles.version+1""",
                (str(uuid4()), self.service.user_id, cleaned["institution"], cleaned["degree_stage"],
                 cleaned["research_direction"], cleaned["bio"], now, now))
        return self.current()
