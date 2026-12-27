from __future__ import annotations

import os
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from youth_research.application.life_vault_service import (
    private_entity_ids, private_search_entities, vault_enabled,
)
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager

REMINDER_SERVICE_NAME = "YouthResearchReminder"

ENTITY_TABLES = {
    "task": "tasks",
    "calendar_event": "calendar_events",
    "paper_deadline": "paper_deadlines",
    "advisor_item": "advisor_items",
    "debt": "debts",
    "review_record": "review_records",
}


@dataclass(frozen=True)
class NotificationMessage:
    title: str
    body: str
    notification_key: str


@dataclass(frozen=True)
class ReminderScanResult:
    scanned: int
    sent: int
    skipped: int
    failed: int


class NotificationSender(Protocol):
    def send(self, message: NotificationMessage) -> None:
        ...

    def send_error(self, title: str, body: str) -> None:
        ...


class NoopNotificationSender:
    def send(self, message: NotificationMessage) -> None:
        raise RuntimeError("未配置真实通知发送器")

    def send_error(self, title: str, body: str) -> None:
        return None


class ReminderService:
    def __init__(self, connection_manager: ConnectionManager, sender: NotificationSender | None = None) -> None:
        self.connection_manager = connection_manager
        if sender is None:
            from youth_research.reminder_service.windows_sender import WindowsNotificationSender
            sender = WindowsNotificationSender()
        self.sender = sender

    def create_reminder(
        self,
        *,
        user_id: str,
        entity_type: str,
        entity_id: str,
        remind_at: str,
        title_template: str,
        body_template: str | None = None,
    ) -> str:
        if entity_type not in ENTITY_TABLES:
            raise ValidationError("提醒对象类型无效")
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            reminder_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO reminders(
                    id, user_id, entity_type, entity_id, remind_at,
                    title_template, body_template, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (reminder_id, user_id, entity_type, entity_id, remind_at, title_template, body_template, now, now),
            )
            return reminder_id

    def scan_once(self, *, now: str | None = None, limit: int = 100) -> ReminderScanResult:
        now = now or utc_now_iso()
        self.heartbeat()
        due = self._due_reminders(now, limit)
        sent = 0
        skipped = 0
        failed = 0
        for reminder in due:
            if not self._notifications_enabled(reminder['user_id']):
                skipped += 1
                continue
            notification_key = notification_key_for(reminder["id"], reminder["remind_at"])
            log_id = self._reserve_notification(reminder, notification_key)
            if log_id is None:
                continue
            if not self._entity_is_active(reminder["entity_type"], reminder["entity_id"]):
                self._finish_log(log_id, "skipped", error_message="关联对象已删除或不可用")
                skipped += 1
                continue
            message = NotificationMessage(
                title=reminder["title_template"] or "科研工作站提醒",
                body=reminder["body_template"] or "你有一条待处理提醒。",
                notification_key=notification_key,
            )
            try:
                self.sender.send(message)
            except Exception as exc:
                self._finish_log(log_id, "failed", error_message=str(exc))
                failed += 1
            else:
                self._finish_log(log_id, "sent")
                sent += 1
        return ReminderScanResult(scanned=len(due), sent=sent, skipped=skipped, failed=failed)

    def heartbeat(self, *, process_id: int | None = None) -> None:
        self._upsert_service_status(
            status="running",
            process_id=process_id if process_id is not None else os.getpid(),
            last_heartbeat_at=utc_now_iso(),
            last_error=None,
        )

    def stop(self) -> None:
        self._upsert_service_status(status="stopped", process_id=None, last_heartbeat_at=None, last_error=None)

    def record_restart_attempt(self, error: Exception) -> None:
        with self.connection_manager.transaction() as conn:
            conn.execute(
                """
                UPDATE service_status
                SET status = 'restart_attempted', last_error = ?, restart_count = restart_count + 1,
                    updated_at = ?
                WHERE service_name = ?
                """,
                (str(error), utc_now_iso(), REMINDER_SERVICE_NAME),
            )

    def record_failed(self, error: Exception) -> None:
        self._upsert_service_status(
            status="failed",
            process_id=None,
            last_heartbeat_at=None,
            last_error=str(error),
        )
        try:
            self.sender.send_error("科研工作站提醒服务异常", str(error))
        except Exception:
            # The database error remains visible even when Windows blocks toasts.
            pass

    def restart_from_main_app(self) -> None:
        with self.connection_manager.transaction() as conn:
            conn.execute(
                """
                UPDATE service_status
                SET status = 'running', process_id = ?, last_heartbeat_at = ?, last_error = NULL,
                    restart_count = 0, updated_at = ?
                WHERE service_name = ?
                """,
                (os.getpid(), utc_now_iso(), utc_now_iso(), REMINDER_SERVICE_NAME),
            )

    def run_forever(self, *, poll_interval_seconds: float = 60.0, max_iterations: int | None = None) -> None:
        iterations = 0
        while max_iterations is None or iterations < max_iterations:
            self.scan_once()
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            time.sleep(poll_interval_seconds)

    def _due_reminders(self, now: str, limit: int) -> list[dict]:
        conn = self.connection_manager.connect()
        try:
            private = {
                user_id: private_search_entities(conn, private_entity_ids(conn, user_id))
                for (user_id,) in conn.execute("SELECT DISTINCT user_id FROM reminders")
                if vault_enabled(conn, user_id)
            }
            conn.create_function(
                "is_private_reminder", 3,
                lambda user_id, kind, identity: int((kind, identity) in private.get(user_id, ())),
            )
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE julianday(remind_at) <= julianday(?) AND is_enabled = 1 AND is_deleted = 0
                  AND NOT is_private_reminder(user_id, entity_type, entity_id)
                  AND NOT (
                      EXISTS (SELECT 1 FROM life_vault_configs v
                              WHERE v.user_id = reminders.user_id AND v.enabled = 1)
                      AND (
                          (entity_type = 'task' AND NOT EXISTS (
                              SELECT 1 FROM tasks t WHERE t.id = reminders.entity_id
                              AND t.user_id = reminders.user_id AND t.is_deleted = 0))
                          OR (entity_type = 'calendar_event' AND NOT EXISTS (
                              SELECT 1 FROM calendar_events c WHERE c.id = reminders.entity_id
                              AND c.user_id = reminders.user_id AND c.is_deleted = 0))
                      )
                  )
                  AND NOT EXISTS (SELECT 1 FROM reminder_logs l WHERE l.reminder_id = reminders.id
                      AND l.scheduled_at = reminders.remind_at AND l.status IN ('sent', 'skipped', 'pending'))
                ORDER BY remind_at, created_at
                LIMIT ?
                """,
                (now, limit),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def _reserve_notification(self, reminder: dict, notification_key: str) -> str | None:
        with self.connection_manager.transaction() as conn:
            existing = conn.execute(
                "SELECT id, status FROM reminder_logs WHERE notification_key = ?",
                (notification_key,),
            ).fetchone()
            if existing is not None:
                if existing['status'] == 'failed':
                    conn.execute("UPDATE reminder_logs SET status='pending', error_message=NULL WHERE id=?", (existing['id'],))
                    return existing['id']
                return None
            log_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO reminder_logs(
                    id, reminder_id, scheduled_at, status, notification_key, created_at
                ) VALUES (?, ?, ?, 'pending', ?, ?)
                """,
                (log_id, reminder["id"], reminder["remind_at"], notification_key, utc_now_iso()),
            )
            return log_id

    def _finish_log(self, log_id: str, status: str, error_message: str | None = None) -> None:
        sent_at = utc_now_iso() if status == "sent" else None
        with self.connection_manager.transaction() as conn:
            conn.execute(
                """
                UPDATE reminder_logs
                SET status = ?, sent_at = ?, error_message = ?
                WHERE id = ?
                """,
                (status, sent_at, error_message, log_id),
            )

    def _notifications_enabled(self, user_id: str) -> bool:
        conn = self.connection_manager.connect()
        try:
            row = conn.execute("SELECT setting_value_json FROM app_settings WHERE user_id=? AND setting_key='notifications.enabled'", (user_id,)).fetchone()
            return row is None or json.loads(row[0]) is not False
        finally:
            conn.close()

    def _entity_is_active(self, entity_type: str, entity_id: str) -> bool:
        table_name = ENTITY_TABLES.get(entity_type)
        if table_name is None:
            return False
        conn = self.connection_manager.connect()
        try:
            row = conn.execute(
                f"SELECT is_deleted FROM {table_name} WHERE id = ?",
                (entity_id,),
            ).fetchone()
            return row is not None and row["is_deleted"] == 0
        finally:
            conn.close()

    def _upsert_service_status(
        self,
        *,
        status: str,
        process_id: int | None,
        last_heartbeat_at: str | None,
        last_error: str | None,
    ) -> None:
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO service_status(
                    id, service_name, status, process_id, last_heartbeat_at,
                    last_error, restart_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(service_name) DO UPDATE SET
                    status = excluded.status,
                    process_id = excluded.process_id,
                    last_heartbeat_at = COALESCE(excluded.last_heartbeat_at, service_status.last_heartbeat_at),
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (str(uuid4()), REMINDER_SERVICE_NAME, status, process_id, last_heartbeat_at, last_error, now),
            )


class ReminderSupervisor:
    def __init__(self, service: ReminderService) -> None:
        self.service = service

    def scan_with_single_restart(self, *, now: str | None = None) -> ReminderScanResult | None:
        try:
            return self.service.scan_once(now=now)
        except Exception as first_error:
            self.service.record_restart_attempt(first_error)
        try:
            return self.service.scan_once(now=now)
        except Exception as second_error:
            self.service.record_failed(second_error)
            return None


@dataclass(frozen=True)
class StartupRegistration:
    startup_file: Path
    command: str


class StartupRegistrationManager:
    def __init__(self, startup_dir: Path) -> None:
        self.startup_dir = startup_dir

    def build_registration(self, *, executable_path: Path, database_path: Path) -> StartupRegistration:
        startup_file = self.startup_dir / "YouthResearchReminder.cmd"
        command = f'"{executable_path}" --database "{database_path}"'
        return StartupRegistration(startup_file=startup_file, command=command)

    def register(self, *, executable_path: Path, database_path: Path) -> StartupRegistration:
        registration = self.build_registration(executable_path=executable_path, database_path=database_path)
        self.startup_dir.mkdir(parents=True, exist_ok=True)
        registration.startup_file.write_text(
            f"@echo off\r\nstart \"YouthResearchReminder\" {registration.command}\r\n",
            encoding="utf-8",
        )
        return registration


def notification_key_for(reminder_id: str, scheduled_at: str) -> str:
    return f"{reminder_id}:{scheduled_at}"
