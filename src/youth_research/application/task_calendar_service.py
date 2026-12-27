from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from .auth_security_service import AuthorizationError
from .resource_ownership import require_owned

from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.repositories import OptimisticLockError
from youth_research.infrastructure.database.unit_of_work import UnitOfWork
from youth_research.domain.task_errors import TaskCalendarError, ValidationError


class DependencyCycleError(TaskCalendarError):
    pass


@dataclass(frozen=True)
class CreatedTask:
    task_id: str
    calendar_event_id: str | None = None


class TaskCalendarService:
    def __init__(self, connection_manager: ConnectionManager, *, attached_research=False) -> None:
        self.connection_manager = connection_manager
        self.reminder_table = "research.reminders" if attached_research else "reminders"

    def create_task(
        self,
        *,
        user_id: str,
        title: str,
        status_code: str = "not_started",
        description: str | None = None,
        source_type: str = "personal",
        source_ref_id: str | None = None,
        priority: str = "medium",
        risk_level: str = "normal",
        planned_start_at: str | None = None,
        due_at: str | None = None,
        parent_task_id: str | None = None,
        recurrence_rule_id: str | None = None,
        recurrence_parent_id: str | None = None,
        is_recurring_instance: bool = False,
        reminder_times: list[str] | None = None,
        create_calendar_event: bool = False,
        domain_scope: str | None = None,
    ) -> CreatedTask:
        self._require_text(title, "任务标题不能为空")
        with UnitOfWork(self.connection_manager) as uow:
            for kind, target in (("task", parent_task_id), ("task", recurrence_parent_id),
                                 ("recurrence_rule", recurrence_rule_id)):
                if target is not None:
                    require_owned(uow.conn, user_id, kind, target)
            status = self._require_status(uow, user_id, status_code)
            task_id = uow.tasks.create_task(
                user_id=user_id,
                title=title,
                status_id=status["id"],
                description=description,
                source_type=source_type,
                source_ref_id=source_ref_id,
                priority=priority,
                risk_level=risk_level,
                planned_start_at=planned_start_at,
                due_at=due_at,
                parent_task_id=parent_task_id,
                recurrence_rule_id=recurrence_rule_id,
                recurrence_parent_id=recurrence_parent_id,
                is_recurring_instance=is_recurring_instance,
            )
            for remind_at in reminder_times or []:
                self._create_reminder(uow.conn, user_id, "task", task_id, remind_at, title)
            event_id = None
            if create_calendar_event and due_at:
                event_id = uow.calendar_events.create_event(
                    user_id=user_id,
                    title=title,
                    start_at=due_at,
                    event_type="task_deadline",
                    linked_task_id=task_id,
                    sync_source="task",
                )
            self._log(uow.conn, user_id, "task", "create", "task", task_id, after={"title": title})
            if domain_scope == "life_private":
                from youth_research.application.common_service import CommonService
                common = CommonService(self.connection_manager)
                common.mark_life_private(user_id=user_id, entity_type="task", entity_id=task_id, conn=uow.conn)
                if event_id:
                    common.mark_life_private(user_id=user_id, entity_type="calendar_event",
                                             entity_id=event_id, conn=uow.conn)
            return CreatedTask(task_id=task_id, calendar_event_id=event_id)

    def create_custom_status(self, *, user_id: str, code: str, name: str, sort_order: int = 100) -> str:
        self._require_text(code, "状态 code 不能为空")
        self._require_text(name, "状态名称不能为空")
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            status_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO task_statuses(
                    id, user_id, name, code, sort_order, is_system, is_terminal, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)
                """,
                (status_id, user_id, name, code, sort_order, now, now),
            )
            return status_id

    def update_task(
        self,
        *,
        user_id: str,
        task_id: str,
        changes: dict[str, Any],
        expected_version: int,
        sync_calendar: bool = True,
    ) -> dict[str, Any]:
        if changes.get("user_id", user_id) != user_id:
            raise AuthorizationError()
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task", task_id)
            before = uow.tasks.require(task_id)
            for field, kind in (("parent_task_id", "task"), ("recurrence_parent_id", "task"),
                                ("recurrence_rule_id", "recurrence_rule"), ("status_id", "task_status")):
                if changes.get(field) is not None:
                    require_owned(uow.conn, user_id, kind, changes[field])
            updated = uow.tasks.update_fields(task_id, changes, expected_version=expected_version)
            if sync_calendar:
                self._sync_task_to_event(uow.conn, user_id, updated, changes)
            self._log(uow.conn, user_id, "task", "update", "task", task_id, before=before, after=updated)
            return updated

    def postpone_task(
        self,
        *,
        user_id: str,
        task_id: str,
        new_due_at: str,
        reason: str,
        reminder_times: list[str],
    ) -> dict[str, Any]:
        self._require_text(new_due_at, "延期后的截止时间不能为空")
        self._require_text(reason, "延期任务必须填写原因")
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task", task_id)
            before = uow.tasks.require(task_id)
            if before.get("is_deleted"):
                raise ValidationError("已删除任务不能延期")
            status = uow.conn.execute(
                "SELECT code FROM task_statuses WHERE id = ?",
                (before["status_id"],),
            ).fetchone()
            if before.get("completed_at") or (
                status is not None and status["code"] in {"completed", "cancelled"}
            ):
                raise ValidationError("已结束任务不能延期")

            changes = {"due_at": new_due_at}
            updated = uow.tasks.update_fields(
                task_id,
                changes,
                expected_version=int(before["version"]),
            )
            self._sync_task_to_event(uow.conn, user_id, updated, changes)

            now = utc_now_iso()
            uow.conn.execute(
                f"""
                UPDATE {self.reminder_table}
                SET is_deleted = 1, updated_at = ?
                WHERE user_id = ? AND entity_type = 'task' AND entity_id = ?
                  AND is_deleted = 0
                """,
                (now, user_id, task_id),
            )
            for remind_at in sorted(set(reminder_times)):
                self._create_reminder(
                    uow.conn,
                    user_id,
                    "task",
                    task_id,
                    remind_at,
                    str(updated["title"]),
                )
            self._log(
                uow.conn,
                user_id,
                "task",
                "update",
                "task",
                task_id,
                before=before,
                after=updated,
                reason=reason.strip(),
            )
            return updated
    def complete_task(
        self,
        *,
        user_id: str,
        task_id: str,
        completed_at: str,
        summary: str,
        expected_version: int,
    ) -> dict[str, Any]:
        self._require_text(summary, "完成任务必须填写总结")
        with UnitOfWork(self.connection_manager) as uow:
            status = self._require_status(uow, user_id, "completed")
            require_owned(uow.conn, user_id, "task", task_id)
            before = uow.tasks.require(task_id)
            updated = uow.tasks.update_fields(
                task_id,
                {
                    "status_id": status["id"],
                    "completed_at": completed_at,
                    "completion_summary": summary,
                },
                expected_version=expected_version,
            )
            self._log(uow.conn, user_id, "task", "update", "task", task_id, before=before, after=updated)
            return updated

    def soft_delete_task(self, *, user_id: str, task_id: str, expected_version: int, delete_linked_event: bool = False) -> None:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task", task_id)
            before = uow.tasks.require(task_id)
            uow.tasks.soft_delete(task_id, expected_version=expected_version)
            event = self._linked_event(uow.conn, user_id, task_id)
            if event and delete_linked_event:
                uow.calendar_events.soft_delete(event["id"])
            self._log(uow.conn, user_id, "task", "delete", "task", task_id, before=before)

    def restore_task(self, *, user_id: str, task_id: str, expected_version: int) -> None:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task", task_id, deleted=True)
            uow.tasks.restore(task_id, expected_version=expected_version)
            restored = uow.tasks.require(task_id)
            self._log(uow.conn, user_id, "task", "restore", "task", task_id, after=restored)

    def add_dependency(self, *, user_id: str, predecessor_task_id: str, successor_task_id: str) -> str:
        with self.connection_manager.transaction() as conn:
            require_owned(conn, user_id, "task", predecessor_task_id)
            require_owned(conn, user_id, "task", successor_task_id)
            if predecessor_task_id == successor_task_id:
                raise DependencyCycleError("任务不能依赖自身")
            if self._would_create_cycle(conn, user_id, predecessor_task_id, successor_task_id):
                raise DependencyCycleError("检测到循环依赖")
            dependency_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO task_dependencies(
                    id, user_id, predecessor_task_id, successor_task_id, dependency_type,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'finish_to_start', ?, ?)
                """,
                (dependency_id, user_id, predecessor_task_id, successor_task_id, now, now),
            )
            waiting = self._status_by_code(conn, user_id, "waiting_dependency")
            conn.execute(
                "UPDATE tasks SET status_id = ?, updated_at = ?, version = version + 1 WHERE id = ? AND user_id = ?",
                (waiting["id"], now, successor_task_id, user_id),
            )
            self._log(conn, user_id, "task", "update", "task_dependency", dependency_id)
            return dependency_id

    def force_start_task(self, *, user_id: str, task_id: str, reason: str) -> None:
        self._require_text(reason, "强制开始必须填写原因")
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            require_owned(conn, user_id, "task", task_id)
            in_progress = self._status_by_code(conn, user_id, "in_progress")
            conn.execute(
                """
                UPDATE task_dependencies
                SET is_bypassed = 1, bypass_reason = ?, bypassed_at = ?, updated_at = ?, version = version + 1
                WHERE successor_task_id = ? AND user_id = ? AND is_deleted = 0
                """,
                (reason, now, now, task_id, user_id),
            )
            conn.execute(
                "UPDATE tasks SET status_id = ?, updated_at = ?, version = version + 1 WHERE id = ? AND user_id = ?",
                (in_progress["id"], now, task_id, user_id),
            )
            self._log(conn, user_id, "task", "force_start", "task", task_id, reason=reason)

    def create_event(
        self,
        *,
        user_id: str,
        title: str,
        start_at: str,
        end_at: str | None = None,
        event_type: str = "general",
        reminder_times: list[str] | None = None,
    ) -> str:
        self._require_text(title, "日程标题不能为空")
        with UnitOfWork(self.connection_manager) as uow:
            event_id = uow.calendar_events.create_event(
                user_id=user_id,
                title=title,
                start_at=start_at,
                end_at=end_at,
                event_type=event_type,
            )
            for remind_at in reminder_times or []:
                self._create_reminder(uow.conn, user_id, "calendar_event", event_id, remind_at, title)
            self._log(uow.conn, user_id, "calendar", "create", "calendar_event", event_id)
            return event_id

    def create_task_from_event(self, *, user_id: str, event_id: str, priority: str = "medium") -> str:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "calendar_event", event_id)
            event = uow.calendar_events.require(event_id)
            status = self._require_status(uow, user_id, "not_started")
            task_id = uow.tasks.create_task(
                user_id=user_id,
                title=event["title"],
                status_id=status["id"],
                source_type="calendar",
                priority=priority,
                due_at=event["start_at"],
            )
            uow.calendar_events.update_fields(
                event_id,
                {"linked_task_id": task_id, "sync_source": "manual"},
                expected_version=event["version"],
            )
            self._log(uow.conn, user_id, "calendar", "sync", "calendar_event", event_id)
            return task_id

    def update_event(
        self,
        *,
        user_id: str,
        event_id: str,
        changes: dict[str, Any],
        expected_version: int,
        sync_task: bool = True,
    ) -> dict[str, Any]:
        if changes.get("user_id", user_id) != user_id:
            raise AuthorizationError()
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "calendar_event", event_id)
            before = uow.calendar_events.require(event_id)
            for field, kind in (("linked_task_id", "task"), ("recurrence_rule_id", "recurrence_rule")):
                if changes.get(field) is not None:
                    require_owned(uow.conn, user_id, kind, changes[field])
            updated = uow.calendar_events.update_fields(event_id, changes, expected_version=expected_version)
            if sync_task and updated.get("linked_task_id"):
                self._sync_event_to_task(uow, user_id, updated, changes)
            self._log(uow.conn, user_id, "calendar", "update", "calendar_event", event_id, before=before, after=updated)
            return updated

    def soft_delete_event(
        self,
        *,
        user_id: str,
        event_id: str,
        expected_version: int,
        delete_linked_task: bool = False,
    ) -> None:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "calendar_event", event_id)
            before = uow.calendar_events.require(event_id)
            uow.calendar_events.soft_delete(event_id, expected_version=expected_version)
            linked_task_id = before.get("linked_task_id")
            if linked_task_id and delete_linked_task:
                require_owned(uow.conn, user_id, "task", linked_task_id)
                task = uow.tasks.require(str(linked_task_id))
                uow.tasks.soft_delete(str(linked_task_id), expected_version=int(task["version"]))
            self._log(uow.conn, user_id, "calendar", "delete", "calendar_event", event_id, before=before)

    def restore_event(self, *, user_id: str, event_id: str, expected_version: int) -> None:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "calendar_event", event_id, deleted=True)
            uow.calendar_events.restore(event_id, expected_version=expected_version)
            restored = uow.calendar_events.require(event_id)
            self._log(uow.conn, user_id, "calendar", "restore", "calendar_event", event_id, after=restored)

    def create_recurrence_rule(
        self,
        *,
        user_id: str,
        frequency: str,
        start_date: str,
        interval_value: int = 1,
        end_date: str | None = None,
        occurrence_count: int | None = None,
    ) -> str:
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            rule_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO recurrence_rules(
                    id, user_id, frequency, interval_value, start_date, end_date,
                    occurrence_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rule_id, user_id, frequency, interval_value, start_date, end_date, occurrence_count, now, now),
            )
            return rule_id

    def create_event_exception(
        self,
        *,
        series_event_id: str,
        occurrence_start_at: str,
        action: str,
        replacement_event_id: str | None = None,
    ) -> str:
        with self.connection_manager.transaction() as conn:
            exception_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO calendar_event_exceptions(
                    id, series_event_id, occurrence_start_at, action, replacement_event_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (exception_id, series_event_id, occurrence_start_at, action, replacement_event_id, utc_now_iso()),
            )
            return exception_id

    def handle_missed_recurring_task(self, *, user_id: str, task_id: str, action: str, reason: str) -> str | None:
        self._require_text(reason, "处理漏做周期任务必须填写原因")
        if action not in {"make_up", "skip", "postpone"}:
            raise ValidationError("漏做处理动作必须是 make_up、skip 或 postpone")
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task", task_id)
            task = uow.tasks.require(task_id)
            if action == "make_up":
                status = self._require_status(uow, user_id, "not_started")
                new_task_id = uow.tasks.create_task(
                    user_id=user_id,
                    title=f"[补做] {task['title']}",
                    status_id=status["id"],
                    source_type="template",
                    priority=task["priority"],
                    due_at=task["due_at"],
                    parent_task_id=task_id,
                )
                self._log(uow.conn, user_id, "task", "create", "task", new_task_id, reason=reason)
                return new_task_id
            if action == "skip":
                cancelled = self._require_status(uow, user_id, "cancelled")
                uow.tasks.update_fields(task_id, {"status_id": cancelled["id"]}, expected_version=task["version"])
                self._log(uow.conn, user_id, "task", "update", "task", task_id, reason=reason)
                return None
            due_at = task["due_at"] or utc_now_iso()
            postponed = _add_days(due_at, 1)
            uow.tasks.update_fields(task_id, {"due_at": postponed}, expected_version=task["version"])
            self._log(uow.conn, user_id, "task", "update", "task", task_id, reason=reason)
            return task_id

    def create_template(self, *, user_id: str, name: str, items: list[dict[str, Any]]) -> str:
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            template_id = str(uuid4())
            conn.execute(
                "INSERT INTO task_templates(id, user_id, name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (template_id, user_id, name, now, now),
            )
            for index, item in enumerate(items):
                predecessors = item.get("predecessor_local_keys_json")
                # Normalize the comma-separated keys accepted by existing template callers.
                if isinstance(predecessors, str) and re.fullmatch(
                    r"\s*[\w-]+(?:\s*,\s*[\w-]+)+\s*", predecessors,
                ):
                    predecessors = json.dumps([key.strip() for key in predecessors.split(",")])
                conn.execute(
                    """
                    INSERT INTO task_template_items(
                        id, template_id, local_key, parent_local_key, title, description,
                        priority, due_offset_days, predecessor_local_keys_json, sort_order, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        template_id,
                        item["local_key"],
                        item.get("parent_local_key"),
                        item["title"],
                        item.get("description"),
                        item.get("priority", "medium"),
                        item.get("due_offset_days"),
                        predecessors,
                        index,
                        now,
                        now,
                    ),
                )
            return template_id

    def generate_from_template(self, *, user_id: str, template_id: str) -> list[str]:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task_template", template_id)
            rows = uow.conn.execute(
                "SELECT * FROM task_template_items WHERE template_id = ? AND is_deleted = 0 ORDER BY sort_order",
                (template_id,),
            ).fetchall()
            keys = {row["local_key"] for row in rows}
            if len(keys) != len(rows):
                raise ValidationError("Duplicate template local key")
            predecessors_by_key = {}
            preceding_keys = set()
            for row in rows:
                parent = row["parent_local_key"]
                if parent is not None and parent not in preceding_keys:
                    raise ValidationError(f"Unknown or forward-referenced template parent: {parent}")
                preceding_keys.add(row["local_key"])
                predecessors = _parse_local_keys(row["predecessor_local_keys_json"])
                for predecessor in predecessors:
                    if predecessor not in keys:
                        raise ValidationError(f"Unknown template predecessor: {predecessor}")
                predecessors_by_key[row["local_key"]] = predecessors
            status = self._require_status(uow, user_id, "not_started")
            local_to_task: dict[str, str] = {}
            for row in rows:
                parent_id = local_to_task.get(row["parent_local_key"])
                task_id = uow.tasks.create_task(
                    user_id=user_id,
                    title=row["title"],
                    status_id=status["id"],
                    description=row["description"],
                    source_type="template",
                    priority=row["priority"],
                    parent_task_id=parent_id,
                )
                local_to_task[row["local_key"]] = task_id
            for row in rows:
                for predecessor_key in predecessors_by_key[row["local_key"]]:
                    self._insert_dependency_no_cycle(
                        uow.conn,
                        user_id,
                        local_to_task[predecessor_key],
                        local_to_task[row["local_key"]],
                    )
            self._log(uow.conn, user_id, "task", "create", "task_template", template_id)
            return list(local_to_task.values())

    def ensure_task_calendar_event(self, *, user_id: str, task_id: str) -> str:
        with UnitOfWork(self.connection_manager) as uow:
            require_owned(uow.conn, user_id, "task", task_id)
            task = uow.tasks.require(task_id)
            if task['user_id'] != user_id or task['is_deleted'] or not task.get('due_at'):
                raise ValidationError('计划不存在或未设置截止时间')
            existing = self._linked_event(uow.conn, user_id, task_id)
            if existing:
                return existing['id']
            event_id = uow.calendar_events.create_event(user_id=user_id, title=task['title'],
                start_at=task['due_at'], event_type='task_deadline', linked_task_id=task_id, sync_source='task')
            self._log(uow.conn, user_id, 'calendar', 'create', 'calendar_event', event_id)
            return event_id

    def _sync_task_to_event(self, conn, user_id: str, task: dict[str, Any], changes: dict[str, Any]) -> None:
        event = self._linked_event(conn, user_id, task["id"])
        if event is None:
            return
        event_changes: dict[str, Any] = {}
        if "title" in changes:
            event_changes["title"] = task["title"]
        if "due_at" in changes and task.get("due_at"):
            event_changes["start_at"] = task["due_at"]
        if not event_changes:
            return
        event_changes["updated_at"] = utc_now_iso()
        set_sql = ", ".join(f"{key} = ?" for key in event_changes)
        conn.execute(
            f"UPDATE calendar_events SET {set_sql}, version = version + 1 WHERE id = ?",
            [*event_changes.values(), event["id"]],
        )
        self._log(conn, user_id, "calendar", "sync", "calendar_event", event["id"])

    def _sync_event_to_task(self, uow: UnitOfWork, user_id: str, event: dict[str, Any], changes: dict[str, Any]) -> None:
        require_owned(uow.conn, user_id, "task", event["linked_task_id"])
        task = uow.tasks.require(event["linked_task_id"])
        task_changes: dict[str, Any] = {}
        if "title" in changes:
            task_changes["title"] = event["title"]
        if "start_at" in changes:
            task_changes["due_at"] = event["start_at"]
        if task_changes:
            uow.tasks.update_fields(event["linked_task_id"], task_changes, expected_version=task["version"])
            self._log(uow.conn, user_id, "task", "sync", "task", event["linked_task_id"])

    def _insert_dependency_no_cycle(self, conn, user_id: str, predecessor: str, successor: str) -> str:
        if self._would_create_cycle(conn, user_id, predecessor, successor):
            raise DependencyCycleError("检测到循环依赖")
        dependency_id = str(uuid4())
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO task_dependencies(
                id, user_id, predecessor_task_id, successor_task_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (dependency_id, user_id, predecessor, successor, now, now),
        )
        return dependency_id

    def _would_create_cycle(self, conn, user_id: str, predecessor: str, successor: str) -> bool:
        stack = [predecessor]
        seen: set[str] = set()
        while stack:
            current = stack.pop()
            if current == successor:
                return True
            if current in seen:
                continue
            seen.add(current)
            rows = conn.execute(
                """
                SELECT predecessor_task_id FROM task_dependencies
                WHERE successor_task_id = ? AND user_id = ? AND is_deleted = 0 AND is_bypassed = 0
                """,
                (current, user_id),
            ).fetchall()
            stack.extend(row["predecessor_task_id"] for row in rows)
        return False

    def _linked_event(self, conn, user_id: str, task_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM calendar_events WHERE linked_task_id = ? AND user_id = ? AND is_deleted = 0",
            (task_id, user_id),
        ).fetchone()
        return None if row is None else dict(row)

    def _require_status(self, uow: UnitOfWork, user_id: str, code: str) -> dict[str, Any]:
        status = uow.task_statuses.get_by_code(user_id, code)
        if status is None:
            raise ValidationError(f"任务状态不存在：{code}")
        return status

    def _status_by_code(self, conn, user_id: str, code: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM task_statuses WHERE user_id = ? AND code = ? AND is_deleted = 0",
            (user_id, code),
        ).fetchone()
        if row is None:
            raise ValidationError(f"任务状态不存在：{code}")
        return dict(row)

    def _create_reminder(self, conn, user_id: str, entity_type: str, entity_id: str, remind_at: str, title: str) -> str:
        reminder_id = str(uuid4())
        now = utc_now_iso()
        conn.execute(
            f"""
            INSERT INTO {self.reminder_table}(
                id, user_id, entity_type, entity_id, remind_at, title_template, body_template,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (reminder_id, user_id, entity_type, entity_id, remind_at, title, "科研工作站提醒", now, now),
        )
        return reminder_id

    def _log(
        self,
        conn,
        user_id: str,
        module: str,
        action: str,
        entity_type: str,
        entity_id: str,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
    ) -> None:
        import json

        conn.execute(
            """
            INSERT INTO operation_logs(
                id, user_id, module_name, action_type, entity_type, entity_id,
                before_json, after_json, reason, is_undoable, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                str(uuid4()),
                user_id,
                module,
                action,
                entity_type,
                entity_id,
                None if before is None else json.dumps(before, ensure_ascii=False, default=str),
                None if after is None else json.dumps(after, ensure_ascii=False, default=str),
                reason,
                utc_now_iso(),
            ),
        )

    def _require_text(self, value: str, message: str) -> None:
        if not value or not value.strip():
            raise ValidationError(message)


def _parse_local_keys(raw: str | None) -> list[str]:
    if raw is None:
        return []
    try:
        keys = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise ValidationError("Invalid template predecessor list") from None
    if not isinstance(keys, list) or not all(isinstance(key, str) and key for key in keys):
        raise ValidationError("Invalid template predecessor list")
    return keys


def _add_days(value: str, days: int) -> str:
    normalized = value.replace("Z", "+00:00")
    moment = datetime.fromisoformat(normalized)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (moment + timedelta(days=days)).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


