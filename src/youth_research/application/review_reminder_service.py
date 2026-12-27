from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4

from youth_research.application.review_service import ReviewService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager


SETTING_KEY = "review.reminder_settings"
LOCAL_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Shanghai")
TERMINAL_STATUSES = {"partial_completed", "completed", "locked", "abandoned"}
TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
DEFAULT_SETTINGS: dict[str, Any] = {
    "weekday_first_time": "21:30",
    "weekend_first_time": "21:00",
    "second_reminder_enabled": True,
    "second_delay_minutes": 30,
    "fallback_time": "22:30",
    "timezone": "Asia/Shanghai",
}


class ReviewReminderService:
    """Coordinate review creation and reminder rows without sending notifications."""

    def __init__(
        self,
        connection_manager: ConnectionManager,
        review_service: ReviewService | None = None,
    ) -> None:
        self.connection_manager = connection_manager
        self.review_service = review_service or ReviewService(connection_manager)

    def settings(self, user_id: str) -> dict[str, Any]:
        conn = self.connection_manager.connect()
        try:
            self._require_user(conn, user_id)
            row = conn.execute(
                """
                SELECT setting_value_json
                FROM app_settings
                WHERE user_id = ? AND setting_key = ?
                """,
                (user_id, SETTING_KEY),
            ).fetchone()
        finally:
            conn.close()

        values = dict(DEFAULT_SETTINGS)
        if row is not None and row["setting_value_json"]:
            try:
                saved = json.loads(str(row["setting_value_json"]))
            except (TypeError, ValueError, json.JSONDecodeError):
                saved = {}
            if isinstance(saved, dict):
                for key in DEFAULT_SETTINGS:
                    if key in saved and key != "timezone":
                        values[key] = saved[key]
        values["timezone"] = "Asia/Shanghai"
        self._validate_settings(values)
        return values

    def save_settings(
        self,
        user_id: str,
        *,
        weekday_first_time: str | None = None,
        weekend_first_time: str | None = None,
        second_reminder_enabled: bool | None = None,
        second_delay_minutes: int | None = None,
        fallback_time: str | None = None,
    ) -> dict[str, Any]:
        values = self.settings(user_id)
        if weekday_first_time is not None:
            values["weekday_first_time"] = weekday_first_time
        if weekend_first_time is not None:
            values["weekend_first_time"] = weekend_first_time
        if second_reminder_enabled is not None:
            values["second_reminder_enabled"] = bool(second_reminder_enabled)
        if second_delay_minutes is not None:
            values["second_delay_minutes"] = second_delay_minutes
        if fallback_time is not None:
            values["fallback_time"] = fallback_time
        self._validate_settings(values)

        now = utc_now_iso()
        payload = json.dumps(values, ensure_ascii=False, sort_keys=True)
        with self.connection_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings(
                    id, user_id, setting_key, setting_value_json, scope, updated_at
                ) VALUES (?, ?, ?, ?, 'user', ?)
                ON CONFLICT(user_id, setting_key) DO UPDATE SET
                    setting_value_json = excluded.setting_value_json,
                    scope = 'user',
                    updated_at = excluded.updated_at
                """,
                (str(uuid4()), user_id, SETTING_KEY, payload, now),
            )
        return values

    def sync(
        self,
        user_id: str,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        values = self.settings(user_id)
        local_now = _as_local_datetime(now)
        review_date = local_now.date().isoformat()
        first_time = (
            values["weekend_first_time"]
            if local_now.weekday() >= 5
            else values["weekday_first_time"]
        )
        first_at = _local_schedule(local_now.date(), first_time)
        second_at = first_at + timedelta(minutes=int(values["second_delay_minutes"]))
        fallback_at = _local_schedule(local_now.date(), values["fallback_time"])

        session = self._session_for_date(user_id, review_date)
        requested_creation: str | None = None
        if session is None and local_now >= fallback_at:
            requested_creation = "fallback_2230"
        elif session is None and local_now >= first_at:
            requested_creation = "first_reminder"

        if requested_creation is not None:
            review_id = self.review_service.ensure_daily_review(
                user_id,
                review_date,
                created_by=requested_creation,
            )
            self.review_service.refresh_live_sources(review_id)
            session = self._session_for_date(user_id, review_date)

        if session is None:
            return self._status(
                user_id=user_id,
                local_now=local_now,
                values=values,
                session=None,
                first_at=first_at,
                second_at=second_at,
                fallback_at=fallback_at,
                action="waiting_for_first_time",
            )

        review_id = str(session["review_id"])
        if session["main_status"] in TERMINAL_STATUSES:
            self._disable_untriggered(review_id)
            return self._status(
                user_id=user_id,
                local_now=local_now,
                values=values,
                session=session,
                first_at=first_at,
                second_at=second_at,
                fallback_at=fallback_at,
                action="terminal_reminders_cancelled",
            )

        desired: list[tuple[str, datetime]] = []
        if local_now >= first_at:
            if session["created_by"] == "fallback_2230":
                desired.append(("fallback", fallback_at))
            else:
                desired.append(("first", first_at))
                if values["second_reminder_enabled"]:
                    desired.append(("second", second_at))
        if desired:
            self._sync_reminders(user_id, review_id, review_date, desired)

        if requested_creation == "fallback_2230":
            action = "fallback_created"
        elif requested_creation == "first_reminder":
            action = "first_reminder_created"
        elif desired:
            action = "reminders_synchronized"
        else:
            action = "waiting_for_first_time"
        return self._status(
            user_id=user_id,
            local_now=local_now,
            values=values,
            session=self._session_for_date(user_id, review_date),
            first_at=first_at,
            second_at=second_at,
            fallback_at=fallback_at,
            action=action,
        )

    def _sync_reminders(
        self,
        user_id: str,
        review_id: str,
        review_date: str,
        desired: list[tuple[str, datetime]],
    ) -> None:
        desired_rows = [(slot, _utc_iso(value)) for slot, value in desired[:2]]
        desired_times = {value for _, value in desired_rows}
        now = utc_now_iso()
        with self.connection_manager.transaction() as conn:
            rows = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT r.*,
                           EXISTS(
                               SELECT 1 FROM reminder_logs rl WHERE rl.reminder_id = r.id
                           ) AS triggered
                    FROM reminders r
                    WHERE r.user_id = ? AND r.entity_type = 'review_record'
                      AND r.entity_id = ? AND r.is_deleted = 0
                    ORDER BY r.remind_at, r.created_at
                    """,
                    (user_id, review_id),
                ).fetchall()
            ]
            for row in rows:
                if not row["triggered"] and row["remind_at"] not in desired_times:
                    conn.execute(
                        """
                        UPDATE reminders
                        SET is_enabled = 0, updated_at = ?, version = version + 1
                        WHERE id = ? AND is_enabled = 1
                        """,
                        (now, row["id"]),
                    )

            triggered_count = sum(1 for row in rows if row["triggered"])
            remaining_slots = max(0, 2 - triggered_count)
            for slot, remind_at in desired_rows:
                matches = [row for row in rows if row["remind_at"] == remind_at]
                triggered_match = next((row for row in matches if row["triggered"]), None)
                if triggered_match is not None:
                    continue
                reminder = matches[0] if matches else None
                if remaining_slots <= 0:
                    if reminder is not None and reminder["is_enabled"]:
                        conn.execute(
                            """
                            UPDATE reminders
                            SET is_enabled = 0, updated_at = ?, version = version + 1
                            WHERE id = ?
                            """,
                            (now, reminder["id"]),
                        )
                    continue

                title, body = _templates(slot, review_date)
                if reminder is None:
                    conn.execute(
                        """
                        INSERT INTO reminders(
                            id, user_id, entity_type, entity_id, remind_at,
                            title_template, body_template, is_enabled,
                            created_at, updated_at
                        ) VALUES (?, ?, 'review_record', ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            str(uuid4()),
                            user_id,
                            review_id,
                            remind_at,
                            title,
                            body,
                            now,
                            now,
                        ),
                    )
                elif (
                    not reminder["is_enabled"]
                    or reminder["title_template"] != title
                    or reminder["body_template"] != body
                ):
                    conn.execute(
                        """
                        UPDATE reminders
                        SET title_template = ?, body_template = ?, is_enabled = 1,
                            updated_at = ?, version = version + 1
                        WHERE id = ?
                        """,
                        (title, body, now, reminder["id"]),
                    )
                remaining_slots -= 1

    def _disable_untriggered(self, review_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            conn.execute(
                """
                UPDATE reminders
                SET is_enabled = 0, updated_at = ?, version = version + 1
                WHERE entity_type = 'review_record' AND entity_id = ?
                  AND is_deleted = 0 AND is_enabled = 1
                  AND NOT EXISTS (
                      SELECT 1 FROM reminder_logs rl
                      WHERE rl.reminder_id = reminders.id
                  )
                """,
                (utc_now_iso(), review_id),
            )

    def _status(
        self,
        *,
        user_id: str,
        local_now: datetime,
        values: dict[str, Any],
        session: dict[str, Any] | None,
        first_at: datetime,
        second_at: datetime,
        fallback_at: datetime,
        action: str,
    ) -> dict[str, Any]:
        review_id = None if session is None else str(session["review_id"])
        reminder_rows: list[dict[str, Any]] = []
        if review_id is not None:
            conn = self.connection_manager.connect()
            try:
                reminder_rows = [
                    dict(row)
                    for row in conn.execute(
                        """
                        SELECT r.*,
                               EXISTS(
                                   SELECT 1 FROM reminder_logs rl
                                   WHERE rl.reminder_id = r.id
                               ) AS triggered
                        FROM reminders r
                        WHERE r.user_id = ? AND r.entity_type = 'review_record'
                          AND r.entity_id = ? AND r.is_deleted = 0
                        ORDER BY r.remind_at, r.created_at
                        """,
                        (user_id, review_id),
                    ).fetchall()
                ]
            finally:
                conn.close()

        reminders = []
        for row in reminder_rows:
            reminders.append(
                {
                    "id": row["id"],
                    "remind_at": row["remind_at"],
                    "local_remind_at": _as_local_datetime(row["remind_at"]).isoformat(
                        timespec="minutes"
                    ),
                    "is_enabled": bool(row["is_enabled"]),
                    "triggered": bool(row["triggered"]),
                }
            )
        pending = [row for row in reminders if row["is_enabled"] and not row["triggered"]]
        return {
            "action": action,
            "review_date": local_now.date().isoformat(),
            "local_now": local_now.isoformat(timespec="minutes"),
            "is_weekend": local_now.weekday() >= 5,
            "settings": dict(values),
            "review_id": review_id,
            "review_status": None if session is None else session["main_status"],
            "created_by": None if session is None else session["created_by"],
            "planned_first_at": first_at.isoformat(timespec="minutes"),
            "planned_second_at": (
                second_at.isoformat(timespec="minutes")
                if values["second_reminder_enabled"]
                else None
            ),
            "planned_fallback_at": fallback_at.isoformat(timespec="minutes"),
            "reminders": reminders,
            "active_reminder_count": sum(1 for row in reminders if row["is_enabled"]),
            "pending_reminder_count": len(pending),
            "next_reminder_at": None if not pending else pending[0]["local_remind_at"],
        }

    def _session_for_date(self, user_id: str, review_date: str) -> dict[str, Any] | None:
        conn = self.connection_manager.connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM daily_review_sessions
                WHERE user_id = ? AND review_date = ?
                """,
                (user_id, review_date),
            ).fetchone()
            return None if row is None else dict(row)
        finally:
            conn.close()

    @staticmethod
    def _require_user(conn, user_id: str) -> None:
        row = conn.execute(
            "SELECT 1 FROM users WHERE id = ? AND is_deleted = 0",
            (user_id,),
        ).fetchone()
        if row is None:
            raise ValidationError("用户不存在")

    @staticmethod
    def _validate_settings(values: dict[str, Any]) -> None:
        for key in ("weekday_first_time", "weekend_first_time", "fallback_time"):
            value = values.get(key)
            if not isinstance(value, str) or TIME_PATTERN.fullmatch(value) is None:
                raise ValidationError("提醒时间格式应为 HH:MM")
        delay = values.get("second_delay_minutes")
        if isinstance(delay, bool) or not isinstance(delay, int) or not 1 <= delay <= 120:
            raise ValidationError("二次提醒间隔应为 1 到 120 分钟")
        if not isinstance(values.get("second_reminder_enabled"), bool):
            raise ValidationError("二次提醒开关无效")

        fallback_minutes = _minutes(values["fallback_time"])
        if fallback_minutes > _minutes("22:30"):
            raise ValidationError("每日复盘最晚提醒时间不能晚于 22:30")
        for key in ("weekday_first_time", "weekend_first_time"):
            first_minutes = _minutes(values[key])
            if first_minutes > fallback_minutes:
                raise ValidationError("首次提醒时间不能晚于最晚提醒时间")
            if (
                values["second_reminder_enabled"]
                and first_minutes + delay > fallback_minutes
            ):
                raise ValidationError("二次提醒时间不能晚于最晚提醒时间")


def _as_local_datetime(value: datetime | str | None) -> datetime:
    if value is None:
        parsed = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError("当前时间必须是 ISO 8601 格式") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=LOCAL_TIMEZONE)
    return parsed.astimezone(LOCAL_TIMEZONE)


def _local_schedule(day: date, value: str) -> datetime:
    hour, minute = (int(part) for part in value.split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=LOCAL_TIMEZONE)


def _utc_iso(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _minutes(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _templates(slot: str, review_date: str) -> tuple[str, str]:
    if slot == "second":
        return "今日复盘再次提醒", f"{review_date} 的每日复盘尚未结束，请及时完成。"
    if slot == "fallback":
        return "今日复盘待确认", f"已自动创建 {review_date} 的每日复盘，请完成核对与总结。"
    return "今日复盘提醒", f"请核对 {review_date} 的任务、财务并填写总体总结。"
