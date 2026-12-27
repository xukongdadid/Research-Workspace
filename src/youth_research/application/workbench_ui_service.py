from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from youth_research.application.advisor_ai_service import AdvisorAiService, EncryptedAiKeyStore
from youth_research.application.backup_migration_service import BackupService, ExportService
from youth_research.application.common_service import CommonService, SearchResult
from youth_research.application.finance_service import FinanceService, FinanceSummary
from youth_research.application.finance_analytics import archive_timezone, local_moment
from youth_research.application.life_vault_service import (
    LifeVaultLockedError, LifeVaultService, private_entity_ids, private_literature_ids,
    excluded_attachment_parents, private_search_entities,
)
from youth_research.application.personal_research import DENIED
from youth_research.application.lunar_calendar import lunar_hint
from youth_research.application.points_review_service import PointAccountSummary, PointsReviewService, units_to_decimal
from youth_research.application.research_paper_service import ResearchPaperService
from youth_research.application.research_workspace_service import ResearchWorkspaceService
from youth_research.application.review_service import ReviewService
from youth_research.application.review_export_service import ReviewExportService
from youth_research.application.review_reminder_service import ReviewReminderService
from youth_research.application.task_completion_reversal_service import TaskCompletionReversalService
from youth_research.application.task_calendar_service import TaskCalendarService, ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager


@dataclass(frozen=True)
class DashboardSnapshot:
    today: str
    daily_completion_7d: list[dict[str, Any]]
    weekday: str
    lunar_hint: str
    point_balance: Decimal
    level_name: str
    today_task_total: int
    today_task_completed: int
    open_task_count: int
    streak_days: int
    finance: FinanceSummary
    countdown_items: list[dict[str, Any]]
    today_tasks: list[dict[str, Any]]
    papers: list[dict[str, Any]]
    advisor_summary: dict[str, int]
    daily_state: dict[str, Any] | None
    today_review: dict[str, Any] | None
    service_status: dict[str, Any] | None
    life_vault: dict[str, Any]
    life_vault_locked: bool


class WorkbenchUiService:
    def __init__(self, connection_manager: ConnectionManager, user_id: str, paths: Any, *, archive_primary_user_id=None) -> None:
        self.connection_manager = connection_manager
        self.user_id = user_id
        self.paths = paths
        self.life_vault = LifeVaultService(
            connection_manager, user_id, paths, archive_primary_user_id=archive_primary_user_id)
        self.life_connection_manager = self.life_vault.connection_manager
        self.tasks = TaskCalendarService(connection_manager)
        self.research = ResearchPaperService(
            connection_manager, managed_root=paths.projects_dir, vault_base_dir=self.life_vault.base_dir,
            life_connection_manager=self.life_connection_manager, user_id=user_id,
        )
        self.research_workspace = ResearchWorkspaceService(
            connection_manager, managed_root=paths.base_dir / "literature", life_vault=self.life_vault
        )
        self.advisor = AdvisorAiService(
            connection_manager, key_store=EncryptedAiKeyStore(paths.base_dir / "private" / "ai-providers.dpapi"),
            life_vault=self.life_vault,
        )
        self.research_workspace.ensure_default_reading_states(user_id=user_id)
        self.finance = FinanceService(self.life_connection_manager)
        self.reviews = ReviewService(self.life_connection_manager)
        self.review_reminders = ReviewReminderService(self.life_connection_manager, self.reviews)
        self.review_exports = ReviewExportService(self.life_connection_manager)
        self.points = PointsReviewService(self.life_connection_manager)
        if not self.life_vault.status()["locked"]:
            self.points.settle_overdue_bets(user_id=user_id)
        self.common = CommonService(connection_manager, managed_attachment_root=paths.attachments_dir,
                                    life_connection_manager=self.life_connection_manager)
        self.backups = BackupService(
            connection_manager,
            backup_root=paths.backup_dir,
            life_vault=self.life_vault,
            include_roots={
                "attachments": paths.attachments_dir,
                "projects": paths.projects_dir,
                "literature": paths.base_dir / "literature",
                "settings": paths.settings_dir,
            },
        )
        self.exports = ExportService(connection_manager)

    @classmethod
    def from_context(cls, context: Any) -> "WorkbenchUiService":
        manager = ConnectionManager(context.config.paths.database_path)
        return cls(manager, context.database.default_user_id, context.config.paths)

    def review_search_date(self, review_id: str) -> str:
        value = self._life_scalar(
            "SELECT period_start FROM review_records WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (review_id, self.user_id),
        )
        if value is None:
            raise ValidationError("复盘记录不存在")
        return str(value)[:10]

    def dashboard(self) -> DashboardSnapshot:
        locked = self.life_vault.status()["locked"]
        private = self._life_private_entities() if locked else set()
        with self.connection_manager.transaction() as conn:
            zone = archive_timezone(conn)
            today = datetime.now(zone).date()
            month_key = today.strftime("%Y-%m")
            days = {}
            for offset in range(6, -1, -1):
                key = (today - timedelta(days=offset)).isoformat()
                days[key] = {"date": key, "completed": 0, "due": 0}
            start = datetime.combine(today - timedelta(days=6), time.min, zone)
            for column, count in (("due_at", "due"), ("completed_at", "completed")):
                rows = conn.execute(
                    f"SELECT id, {column} FROM tasks WHERE user_id = ? AND is_deleted = 0 "
                    f"AND julianday({column}) >= julianday(?)",
                    (self.user_id, start.isoformat()),
                )
                for task_id, stamp in rows:
                    if ("task", task_id) in private:
                        continue
                    key = local_moment(stamp, zone).date().isoformat()
                    if key in days:
                        days[key][count] += 1
        today_start = datetime.combine(today, time.min, zone).isoformat()
        tomorrow_start = datetime.combine(today + timedelta(days=1), time.min, zone).isoformat()
        try:
            point_summary = self.point_account_summary()
            point_balance = units_to_decimal(point_summary.available_points)
            level_name = f"Lv.{point_summary.current_level} · {point_summary.progress_display}"
            finance = self.finance.summary(user_id=self.user_id, month_key=month_key)
            daily_state = self.daily_state(today.isoformat())
            today_review = self.review_for_period("daily", today.isoformat(), today.isoformat())
            if self.life_vault.status()["locked"]:
                raise LifeVaultLockedError("Life vault locked during dashboard read")
        except LifeVaultLockedError:
            point_balance = Decimal(0)
            level_name = ""
            finance = FinanceSummary(**{field.name: 0 for field in fields(FinanceSummary)
                                        if field.name not in {"month_key", "locked"}},
                                     month_key=month_key, locked=True)
            daily_state = today_review = None
        vault_status = self.life_vault.status()
        locked = vault_status["locked"]
        today_tasks = self.list_tasks(limit=8, due_from=today_start, due_to=tomorrow_start)
        completed_today = self._scalar(
            """
            SELECT COUNT(*) FROM tasks
            WHERE user_id = ? AND is_deleted = 0 AND julianday(completed_at) >= julianday(?) AND julianday(completed_at) < julianday(?)
            """,
            (self.user_id, today_start, tomorrow_start),
        )
        total_today = self._scalar(
            """
            SELECT COUNT(*) FROM tasks
            WHERE user_id = ? AND is_deleted = 0
              AND ((julianday(due_at) >= julianday(?) AND julianday(due_at) < julianday(?)) OR (julianday(completed_at) >= julianday(?) AND julianday(completed_at) < julianday(?)))
            """,
            (self.user_id, today_start, tomorrow_start, today_start, tomorrow_start),
        )
        open_tasks = self._scalar(
            """
            SELECT COUNT(*)
            FROM tasks t JOIN task_statuses s ON t.status_id = s.id
            WHERE t.user_id = ? AND t.is_deleted = 0 AND s.code != 'completed'
            """,
            (self.user_id,),
        )
        streak = self.completed_task_streak() if not locked else 0
        if locked:
            visible_tasks = self.list_tasks()
            relevant = []
            for task in visible_tasks:
                due_day = local_moment(task["due_at"], zone).date() if task["due_at"] else None
                done_day = local_moment(task["completed_at"], zone).date() if task["completed_at"] else None
                relevant.append((due_day, done_day))
            completed_today = sum(done_day == today for _, done_day in relevant)
            total_today = sum(today in dates for dates in relevant)
            open_tasks = sum(task["status_code"] != "completed" for task in visible_tasks)
            done_days = {done_day for _, done_day in relevant}
            while (today - timedelta(days=streak)) in done_days:
                streak += 1
            for key, item in days.items():
                day = date.fromisoformat(key)
                item.update(due=sum(due_day == day for due_day, _ in relevant),
                            completed=sum(done_day == day for _, done_day in relevant))
        return DashboardSnapshot(
            today=today.isoformat(),
            daily_completion_7d=list(days.values()),
            weekday=_weekday_name(today),
            lunar_hint=lunar_hint(today),
            point_balance=point_balance,
            level_name=level_name,
            today_task_total=total_today,
            today_task_completed=completed_today,
            open_task_count=open_tasks,
            streak_days=streak,
            finance=finance,
            countdown_items=self.countdown_items(limit=4),
            today_tasks=today_tasks,
            papers=self.list_papers(limit=4),
            advisor_summary=self.advisor_summary(),
            daily_state=None if locked else daily_state,
            today_review=None if locked else today_review,
            service_status=self.service_status(),
            life_vault=vault_status,
            life_vault_locked=locked,
        )

    @staticmethod
    def _batch_ids(values: Any) -> list[str]:
        if not isinstance(values, list) or not values or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise ValidationError("请选择至少一条有效记录")
        return list(dict.fromkeys(values))

    def batch_tasks(self, action: Any, task_ids: Any, new_due_at: Any = None, *, shift_day: bool = False) -> int:
        ids = self._batch_ids(task_ids)
        if action not in ("complete", "postpone", "delete"):
            raise ValidationError("不支持此计划批量操作")
        if action == "postpone" and not shift_day:
            try:
                if not isinstance(new_due_at, str):
                    raise ValueError
                datetime.fromisoformat(new_due_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValidationError("请输入有效的截止时间") from exc
        with self.connection_manager.transaction() as conn:
            for task_id in ids:
                task = conn.execute(
                    "SELECT due_at, planned_start_at FROM tasks WHERE id = ? AND user_id = ? AND is_deleted = 0",
                    (task_id, self.user_id),
                ).fetchone()
                if task is None:
                    raise ValidationError("计划不存在或不属于当前用户")
                try:
                    if action == "complete":
                        self.complete_task(task_id)
                    elif action == "delete":
                        self.soft_delete_task(task_id)
                    else:
                        due = new_due_at
                        if shift_day:
                            zone = archive_timezone(conn)
                            current = task["due_at"] or task["planned_start_at"]
                            local = local_moment(current, zone) if current else datetime.now(zone).replace(
                                hour=18, minute=0, second=0, microsecond=0
                            )
                            due = (local + timedelta(days=1)).isoformat()
                        self.postpone_task(task_id, new_due_at=due, reason="批量顺延计划")
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc
        return len(ids)

    def batch_update_literature(self, literature_ids: Any, read_status: Any = None,
                                add_tags: Any = None) -> int:
        ids = self._batch_ids(literature_ids)
        if read_status is not None and read_status not in (
            "inbox", "queued", "reading", "read", "archived"
        ):
            raise ValidationError("阅读状态无效")
        if add_tags is not None and not isinstance(add_tags, list):
            raise ValidationError("标签必须以列表传入")
        tags = self._batch_ids(add_tags) if add_tags else []
        if read_status is None and not tags:
            raise ValidationError("请选择阅读状态或填写新增标签")
        for item_id in ids:
            self._guard_literature_access(item_id)
        with self.connection_manager.transaction() as conn:
            state_id = None
            if read_status is not None:
                state_code = {"archived": "revisit"}.get(read_status, read_status)
                state = conn.execute(
                    "SELECT id FROM reading_states "
                    "WHERE user_id = ? AND code = ? AND is_deleted = 0",
                    (self.user_id, state_code),
                ).fetchone()
                state_id = state["id"] if state else None
            for item_id in ids:
                row = conn.execute(
                    "SELECT keywords, read_status, reading_state_id FROM literature_items "
                    "WHERE id = ? AND user_id = ? AND is_deleted = 0",
                    (item_id, self.user_id),
                ).fetchone()
                if row is None:
                    raise ValidationError("文献不存在或不属于当前用户")
                keywords = row["keywords"]
                if tags:
                    existing = re.split(r"[,;，；]", keywords or "")
                    merged = dict.fromkeys(tag.strip() for tag in [*existing, *tags] if tag.strip())
                    keywords = ", ".join(merged)
                conn.execute(
                    "UPDATE literature_items SET keywords = ?, read_status = ?, "
                    "reading_state_id = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (keywords, read_status if read_status is not None else row["read_status"],
                     state_id if read_status is not None else row["reading_state_id"], utc_now_iso(), item_id),
                )
        return len(ids)

    def list_tasks(
        self,
        *,
        include_deleted: bool = False,
        limit: int | None = None,
        due_from: str | None = None,
        due_to: str | None = None,
    ) -> list[dict[str, Any]]:
        where = ["t.user_id = ?"]
        params: list[Any] = [self.user_id]
        locked = self.life_vault.status()["locked"]
        if locked:
            where.append("NOT EXISTS (SELECT 1 FROM tag_relations tr JOIN tags tg ON tg.id=tr.tag_id "
                         "WHERE tr.entity_type='task' AND tr.entity_id=t.id "
                         "AND tg.user_id=t.user_id AND tg.is_deleted=0 AND lower(tg.name)='life_private')")
        if not include_deleted:
            where.append("t.is_deleted = 0")
        if due_from is not None:
            where.append("julianday(t.due_at) >= julianday(?)")
            params.append(due_from)
        if due_to is not None:
            where.append("julianday(t.due_at) < julianday(?)")
            params.append(due_to)
        predecessor_filter = (
            "AND NOT EXISTS (SELECT 1 FROM tag_relations tr JOIN tags tg ON tg.id=tr.tag_id "
            "WHERE tr.entity_type='task' AND tr.entity_id=pt.id AND tg.user_id=pt.user_id "
            "AND tg.is_deleted=0 AND lower(tg.name)='life_private')" if locked else ""
        )
        sql = f"""
            SELECT t.*, s.name AS status_name, s.code AS status_code,
                   rr.frequency AS recurrence_frequency,
                   (SELECT COUNT(*) FROM task_dependencies td
                    WHERE td.successor_task_id = t.id AND td.is_deleted = 0 AND td.is_bypassed = 0) AS predecessor_count,
                   (SELECT GROUP_CONCAT(pt.title, '；') FROM task_dependencies td
                    JOIN tasks pt ON pt.id = td.predecessor_task_id
                    WHERE td.successor_task_id = t.id AND td.is_deleted = 0
                    {predecessor_filter}) AS predecessor_titles,
                   (SELECT COUNT(*) FROM reminders r
                    WHERE r.entity_type = 'task' AND r.entity_id = t.id
                      AND r.is_deleted = 0 AND r.is_enabled = 1) AS reminder_count,
                   pb.id AS active_bet_id,
                   pb.stake_points, pb.completion_reward,
                   pb.failure_penalty, pb.overdue_penalty
            FROM tasks t
            JOIN task_statuses s ON t.status_id = s.id
            LEFT JOIN recurrence_rules rr ON rr.id = t.recurrence_rule_id
            LEFT JOIN point_bets pb ON pb.task_id = t.id AND pb.status = 'active'
            WHERE {' AND '.join(where)}
            ORDER BY t.is_deleted, COALESCE(t.due_at, '9999-12-31T23:59:59.000Z'),
                     t.manual_sort_order, t.created_at DESC
        """
        rows = self._content_rows(sql, params, ("tasks", "task_dependencies", "reminders", "point_bets"))
        rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
        rows.sort(key=lambda row: (row["is_deleted"], row["due_at"] or "9999-12-31T23:59:59.000Z",
                                   row["manual_sort_order"]))
        if limit is not None and limit >= 0:
            rows = rows[:limit]
        for row in rows:
            for key in ("stake_points", "completion_reward", "failure_penalty", "overdue_penalty"):
                if row.get(key) is not None:
                    row[key] = units_to_decimal(int(row[key]))
        return rows

    def list_task_statuses(self) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT * FROM task_statuses
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY is_terminal, sort_order, name
            """,
            (self.user_id,),
        )

    def create_custom_task_status(self, name: str) -> str:
        if not name.strip():
            raise ValueError("任务状态名称不能为空")
        return self.tasks.create_custom_status(
            user_id=self.user_id,
            code=f"custom_{uuid4().hex[:10]}",
            name=name.strip(),
        )

    def create_task(
        self,
        *,
        title: str,
        status_code: str = "not_started",
        due_at: str | None = None,
        priority: str = "medium",
        risk_level: str = "normal",
        description: str | None = None,
        planned_start_at: str | None = None,
        source_type: str = "personal",
        parent_task_id: str | None = None,
        reminder_offsets: list[int] | None = None,
        domain_scope: str | None = None,
        recurrence_frequency: str | None = None,
    ) -> str:
        self._guard_private_write("task", parent_task_id)
        if domain_scope == "life_private" and self.life_vault.status()["enabled"]:
            self.life_vault.require_unlocked()
        recurrence_rule_id = None
        if recurrence_frequency:
            recurrence_rule_id = self.tasks.create_recurrence_rule(
                user_id=self.user_id,
                frequency=recurrence_frequency,
                start_date=(_date_from_iso(due_at or planned_start_at) or date.today()).isoformat(),
            )
        task_service = self.tasks
        if domain_scope == "life_private" and self.life_vault.status()["enabled"]:
            task_service = TaskCalendarService(self.life_connection_manager)
        created = task_service.create_task(
            user_id=self.user_id,
            title=title,
            status_code=status_code,
            description=description,
            source_type=source_type,
            due_at=due_at,
            planned_start_at=planned_start_at,
            priority=priority,
            risk_level=risk_level,
            parent_task_id=parent_task_id,
            recurrence_rule_id=recurrence_rule_id,
            reminder_times=_reminder_times(due_at, reminder_offsets or []),
            create_calendar_event=bool(due_at),
            domain_scope=domain_scope,
        )
        return created.task_id

    def update_task(
        self,
        task_id: str,
        *,
        title: str,
        description: str | None,
        planned_start_at: str | None,
        due_at: str | None,
        priority: str,
        risk_level: str,
        status_code: str,
        parent_task_id: str | None = None,
        reminder_offsets: list[int] | None = None,
        recurrence_frequency: str | None = None,
    ) -> None:
        task = self.require_task(task_id)
        status_id = self._scalar(
            "SELECT id FROM task_statuses WHERE user_id = ? AND code = ? AND is_deleted = 0",
            (self.user_id, status_code),
        )
        if status_id is None:
            raise ValidationError("任务状态不存在")
        recurrence_rule_id = task.get("recurrence_rule_id")
        current_frequency = self._scalar(
            "SELECT frequency FROM recurrence_rules WHERE id = ? AND is_deleted = 0",
            (recurrence_rule_id,),
        ) if recurrence_rule_id else None
        if recurrence_frequency != current_frequency:
            recurrence_rule_id = None
            if recurrence_frequency:
                recurrence_rule_id = self.tasks.create_recurrence_rule(
                    user_id=self.user_id,
                    frequency=recurrence_frequency,
                    start_date=(_date_from_iso(due_at or planned_start_at) or date.today()).isoformat(),
                )
        self.tasks.update_task(
            user_id=self.user_id,
            task_id=task_id,
            changes={
                "title": title.strip(),
                "description": description,
                "planned_start_at": planned_start_at,
                "due_at": due_at,
                "priority": priority,
                "risk_level": risk_level,
                "status_id": str(status_id),
                "parent_task_id": parent_task_id,
                "recurrence_rule_id": recurrence_rule_id,
            },
            expected_version=int(task["version"]),
        )
        if reminder_offsets is not None:
            self.replace_reminders(
                entity_type="task",
                entity_id=task_id,
                title=title,
                remind_times=_reminder_times(due_at, reminder_offsets),
            )

    def complete_task(
        self,
        task_id: str,
        summary: str = "GUI 完成",
        completed_at: str | None = None,
    ) -> None:
        task = self.require_task(task_id)
        self.points.complete_task_with_points(
            user_id=self.user_id,
            task_id=task_id,
            completed_at=completed_at or utc_now_iso(),
            summary=summary,
            expected_version=int(task["version"]),
        )
        self._spawn_next_recurring_task(task)

    def reopen_task(self, task_id: str, reason: str = "撤销任务完成") -> dict[str, Any]:
        task = self._row(
            """
            SELECT t.completed_at, s.code AS status_code FROM tasks t
            JOIN task_statuses s ON s.id = t.status_id AND s.user_id = t.user_id
            WHERE t.id = ? AND t.user_id = ? AND t.is_deleted = 0 AND s.is_deleted = 0
            """,
            (task_id, self.user_id),
        )
        if task is None:
            raise ValidationError("任务不存在")
        completed_date = _date_from_iso(task["completed_at"])
        if task["status_code"] != "completed" or completed_date is None:
            raise ValidationError("仅已完成任务可以撤销完成")
        if not reason.strip():
            raise ValidationError("重新打开已完成任务必须填写原因")
        review_id = self.reviews.ensure_daily_review(
            self.user_id, completed_date.isoformat()
        )
        TaskCompletionReversalService(self.life_connection_manager).reopen_completed_task_with_points(
            user_id=self.user_id, task_id=task_id, review_id=review_id, reason=reason,
            from_task_list=True,
        )
        return {"task_id": task_id, "reopened": True}

    def postpone_task(
        self,
        task_id: str,
        *,
        new_due_at: str,
        reason: str,
    ) -> dict[str, Any]:
        task = self.require_task(task_id)
        offsets = self.reminder_offsets("task", task_id, task.get("due_at"))
        return self.tasks.postpone_task(
            user_id=self.user_id,
            task_id=task_id,
            new_due_at=new_due_at,
            reason=reason,
            reminder_times=_reminder_times(new_due_at, offsets),
        )
    def place_task_bet(
        self,
        task_id: str,
        *,
        stake_points: int,
        completion_reward: int,
        failure_penalty: int,
        overdue_penalty: int = 0,
    ) -> str:
        return self.points.place_bet(
            user_id=self.user_id,
            task_id=task_id,
            stake_points=stake_points,
            completion_reward=completion_reward,
            failure_penalty=failure_penalty,
            overdue_penalty=overdue_penalty,
        )

    def mark_task_failed(self, task_id: str, reason: str) -> None:
        self.points.mark_task_failed_with_points(
            user_id=self.user_id,
            task_id=task_id,
            reason=reason,
        )

    def point_account_summary(self) -> PointAccountSummary:
        return self.points.account_summary(user_id=self.user_id)

    def list_point_transactions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.points.list_point_transactions(user_id=self.user_id, limit=limit)

    def list_point_bets(self, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        return self.points.list_point_bets(user_id=self.user_id, status=status, limit=limit)

    def list_reward_categories(self) -> list[dict[str, Any]]:
        return self.points.list_reward_categories(user_id=self.user_id)

    def create_reward_category(self, name: str) -> str:
        return self.points.create_reward_category(user_id=self.user_id, name=name)

    def list_reward_items(
        self,
        *,
        keyword: str | None = None,
        category_id: str | None = None,
        redeemable: bool | None = None,
    ) -> list[dict[str, Any]]:
        return self.points.list_reward_items(
            user_id=self.user_id,
            keyword=keyword,
            category_id=category_id,
            redeemable=redeemable,
        )

    def create_reward_item(self, *, category_id: str, name: str, cost_points: float, description: str | None = None) -> str:
        return self.points.create_reward_item(
            user_id=self.user_id,
            category_id=category_id,
            name=name,
            cost_points=cost_points,
            description=description,
        )

    def redeem_reward(self, reward_item_id: str) -> str:
        return self.points.redeem_reward(user_id=self.user_id, reward_item_id=reward_item_id)

    def list_reward_redemptions(self, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        return self.points.list_reward_redemptions(user_id=self.user_id, status=status, limit=limit)

    def fulfill_redemption(self, redemption_id: str, *, fulfilled_at: str, note: str, proof_path: str | None = None) -> None:
        self.points.fulfill_redemption(
            user_id=self.user_id,
            redemption_id=redemption_id,
            fulfilled_at=fulfilled_at,
            note=note,
            proof_path=proof_path,
        )

    def cancel_redemption(self, redemption_id: str, reason: str = "用户取消兑换") -> None:
        self.points.cancel_redemption(user_id=self.user_id, redemption_id=redemption_id, reason=reason)

    def _spawn_next_recurring_task(self, task: dict[str, Any]) -> str | None:
        rule_id = task.get("recurrence_rule_id")
        if not rule_id:
            return None
        rule = self._row(
            "SELECT * FROM recurrence_rules WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (rule_id, self.user_id),
        )
        if rule is None:
            return None
        existing_count = int(self._scalar(
            "SELECT COUNT(*) FROM tasks WHERE recurrence_rule_id = ? AND is_deleted = 0",
            (rule_id,),
        ) or 0)
        if rule.get("occurrence_count") and existing_count >= int(rule["occurrence_count"]):
            return None
        next_due = _next_recurrence_iso(task.get("due_at"), str(rule["frequency"]), int(rule.get("interval_value") or 1))
        if rule.get("end_date") and next_due and next_due[:10] > str(rule["end_date"])[:10]:
            return None
        duplicate = self._scalar(
            """
            SELECT COUNT(*) FROM tasks
            WHERE recurrence_rule_id = ? AND due_at IS ? AND is_deleted = 0
            """,
            (rule_id, next_due),
        )
        if duplicate:
            return None
        root_id = str(task.get("recurrence_parent_id") or task["id"])
        created = self.tasks.create_task(
            user_id=self.user_id,
            title=str(task["title"]),
            description=task.get("description"),
            source_type="template",
            priority=str(task.get("priority") or "medium"),
            risk_level=str(task.get("risk_level") or "normal"),
            planned_start_at=_next_recurrence_iso(task.get("planned_start_at"), str(rule["frequency"]), int(rule.get("interval_value") or 1)),
            due_at=next_due,
            parent_task_id=task.get("parent_task_id"),
            recurrence_rule_id=str(rule_id),
            recurrence_parent_id=root_id,
            is_recurring_instance=True,
            reminder_times=_reminder_times(next_due, [7, 3, 1, 0] if next_due else []),
            create_calendar_event=bool(next_due),
            domain_scope=("life_private" if ("task", task["id"]) in self._life_private_entities() else None),
        )
        return created.task_id

    def require_task(self, task_id: str) -> dict[str, Any]:
        row = self._row("SELECT * FROM tasks WHERE id = ? AND user_id = ?", (task_id, self.user_id))
        if row is None:
            raise ValueError("任务不存在")
        return row

    def task_dependencies(self, task_id: str) -> dict[str, list[dict[str, Any]]]:
        predecessors = self._rows(
            """
            SELECT td.*, t.title, s.code AS status_code, s.name AS status_name
            FROM task_dependencies td
            JOIN tasks t ON t.id = td.predecessor_task_id
            JOIN task_statuses s ON s.id = t.status_id
            WHERE td.successor_task_id = ? AND td.is_deleted = 0
            ORDER BY td.created_at
            """,
            (task_id,),
        )
        successors = self._rows(
            """
            SELECT td.*, t.title, s.code AS status_code, s.name AS status_name
            FROM task_dependencies td
            JOIN tasks t ON t.id = td.successor_task_id
            JOIN task_statuses s ON s.id = t.status_id
            WHERE td.predecessor_task_id = ? AND td.is_deleted = 0
            ORDER BY td.created_at
            """,
            (task_id,),
        )
        return {"predecessors": predecessors, "successors": successors}

    def add_task_dependency(self, *, predecessor_task_id: str, successor_task_id: str) -> str:
        self._guard_private_write("task", predecessor_task_id)
        self._guard_private_write("task", successor_task_id)
        return self.tasks.add_dependency(
            user_id=self.user_id,
            predecessor_task_id=predecessor_task_id,
            successor_task_id=successor_task_id,
        )

    def force_start_task(self, task_id: str, reason: str) -> None:
        self.tasks.force_start_task(user_id=self.user_id, task_id=task_id, reason=reason)

    def soft_delete_task(self, task_id: str, *, delete_linked_event: bool = False) -> None:
        task = self.require_task(task_id)
        self.tasks.soft_delete_task(
            user_id=self.user_id,
            task_id=task_id,
            expected_version=int(task["version"]),
            delete_linked_event=delete_linked_event,
        )

    def restore_task(self, task_id: str) -> None:
        task = self.require_task(task_id)
        self.tasks.restore_task(
            user_id=self.user_id,
            task_id=task_id,
            expected_version=int(task["version"]),
        )

    def handle_missed_recurring_task(self, task_id: str, action: str, reason: str) -> str | None:
        return self.tasks.handle_missed_recurring_task(
            user_id=self.user_id,
            task_id=task_id,
            action=action,
            reason=reason,
        )

    def list_task_templates(self) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT tt.*, COUNT(tti.id) AS item_count
            FROM task_templates tt
            LEFT JOIN task_template_items tti ON tti.template_id = tt.id AND tti.is_deleted = 0
            WHERE tt.user_id = ? AND tt.is_deleted = 0
            GROUP BY tt.id
            ORDER BY tt.is_system DESC, tt.name
            """,
            (self.user_id,),
        )

    def save_task_as_template(self, task_id: str, name: str) -> str:
        self._guard_private_write("task", task_id)
        task = self.require_task(task_id)
        return self.tasks.create_template(
            user_id=self.user_id,
            name=name.strip(),
            items=[{
                "local_key": "main",
                "title": task["title"],
                "description": task.get("description"),
                "priority": task.get("priority") or "medium",
            }],
        )

    def generate_task_template(self, template_id: str) -> list[str]:
        return self.tasks.generate_from_template(user_id=self.user_id, template_id=template_id)

    def list_calendar_events(self, limit: int | None = None, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        where = ["ce.user_id = ?"]
        if self.life_vault.status()["locked"]:
            where.append("NOT EXISTS (SELECT 1 FROM tag_relations tr JOIN tags tg ON tg.id=tr.tag_id "
                         "WHERE tr.entity_type='calendar_event' AND tr.entity_id=ce.id "
                         "AND tg.user_id=ce.user_id AND tg.is_deleted=0 AND lower(tg.name)='life_private')")
        if not include_deleted:
            where.append("ce.is_deleted = 0")
        sql = f"""
            SELECT ce.*, rr.frequency AS recurrence_frequency,
                   (SELECT COUNT(*) FROM reminders r
                    WHERE r.entity_type = 'calendar_event' AND r.entity_id = ce.id
                      AND r.is_deleted = 0 AND r.is_enabled = 1) AS reminder_count
            FROM calendar_events ce
            LEFT JOIN recurrence_rules rr ON rr.id = ce.recurrence_rule_id
            WHERE {' AND '.join(where)}
            ORDER BY ce.is_deleted, ce.start_at DESC
        """
        params: list[Any] = [self.user_id]
        rows = self._content_rows(sql, params, ("calendar_events", "reminders"))
        rows.sort(key=lambda row: (row["start_at"], row["id"]), reverse=True)
        rows.sort(key=lambda row: row["is_deleted"])
        return self._visible_rows("calendar_event", rows if limit is None or limit < 0 else rows[:limit])

    def create_event(self, *, title: str, start_at: str, event_type: str = "general") -> str:
        return self.tasks.create_event(user_id=self.user_id, title=title, start_at=start_at, event_type=event_type)

    def create_calendar_event(
        self,
        *,
        title: str,
        start_at: str,
        end_at: str | None = None,
        event_type: str = "general",
        location: str | None = None,
        description: str | None = None,
        all_day: bool = False,
        reminder_offsets: list[int] | None = None,
        recurrence_frequency: str | None = None,
    ) -> str:
        event_id = self.tasks.create_event(
            user_id=self.user_id,
            title=title,
            start_at=start_at,
            end_at=end_at,
            event_type=event_type,
            reminder_times=_reminder_times(start_at, reminder_offsets or []),
        )
        changes = {
            "location": location,
            "description": description,
            "all_day": int(all_day),
        }
        if recurrence_frequency:
            changes["recurrence_rule_id"] = self.tasks.create_recurrence_rule(
                user_id=self.user_id,
                frequency=recurrence_frequency,
                start_date=_date_from_iso(start_at).isoformat(),
            )
        self.tasks.update_event(
            user_id=self.user_id,
            event_id=event_id,
            changes=changes,
            expected_version=1,
        )
        if recurrence_frequency:
            self._rebuild_calendar_series(event_id)
        return event_id

    def update_calendar_event(
        self,
        event_id: str,
        *,
        title: str,
        start_at: str,
        end_at: str | None,
        event_type: str,
        location: str | None,
        description: str | None,
        all_day: bool,
        reminder_offsets: list[int] | None = None,
        recurrence_frequency: str | None = None,
    ) -> None:
        event = self._row("SELECT * FROM calendar_events WHERE id = ? AND user_id = ?", (event_id, self.user_id))
        if event is None:
            raise ValueError("日程不存在")
        current_frequency = self._scalar(
            "SELECT frequency FROM recurrence_rules WHERE id = ? AND is_deleted = 0",
            (event.get("recurrence_rule_id"),),
        ) if event.get("recurrence_rule_id") else None
        recurrence_rule_id = event.get("recurrence_rule_id")
        if recurrence_frequency != current_frequency:
            recurrence_rule_id = None
            if recurrence_frequency:
                recurrence_rule_id = self.tasks.create_recurrence_rule(
                    user_id=self.user_id,
                    frequency=recurrence_frequency,
                    start_date=_date_from_iso(start_at).isoformat(),
                )
        self.tasks.update_event(
            user_id=self.user_id,
            event_id=event_id,
            changes={
                "title": title.strip(),
                "start_at": start_at,
                "end_at": end_at,
                "event_type": event_type,
                "location": location,
                "description": description,
                "all_day": int(all_day),
                "recurrence_rule_id": recurrence_rule_id,
            },
            expected_version=int(event["version"]),
        )
        if reminder_offsets is not None:
            self.replace_reminders(
                entity_type="calendar_event",
                entity_id=event_id,
                title=title,
                remind_times=_reminder_times(start_at, reminder_offsets),
            )
        if not event.get("recurrence_parent_id"):
            self._rebuild_calendar_series(event_id)

    def _rebuild_calendar_series(self, series_event_id: str) -> int:
        root = self._row(
            "SELECT * FROM calendar_events WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (series_event_id, self.user_id),
        )
        if root is None or root.get("recurrence_parent_id"):
            return 0
        rule = self._row(
            "SELECT * FROM recurrence_rules WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (root.get("recurrence_rule_id"), self.user_id),
        ) if root.get("recurrence_rule_id") else None
        reminder_offsets = self.reminder_offsets("calendar_event", series_event_id, root.get("start_at"))
        now = utc_now_iso()
        with self.connection_manager.transaction() as conn:
            child_rows = conn.execute(
                """
                SELECT id FROM calendar_events
                WHERE recurrence_parent_id = ? AND is_deleted = 0
                ORDER BY start_at
                """,
                (series_event_id,),
            ).fetchall()
            child_ids = [str(row["id"]) for row in child_rows]
            desired: list[tuple[str, str | None]] = []
            if rule is not None:
                frequency = str(rule["frequency"])
                interval_value = int(rule.get("interval_value") or 1)
                default_counts = {
                    "daily": 180, "workdays": 180, "weekly": 104,
                    "monthly": 36, "yearly": 8, "custom": 30,
                }
                total_count = int(rule.get("occurrence_count") or default_counts.get(frequency, 30))
                total_count = max(1, min(total_count, 400))
                root_start = str(root["start_at"])
                root_end = root.get("end_at")
                duration = (
                    _parse_iso_datetime(str(root_end)) - _parse_iso_datetime(root_start)
                    if root_end else None
                )
                for index in range(1, total_count):
                    next_start = _next_recurrence_iso(root_start, frequency, interval_value * index)
                    if next_start is None:
                        break
                    if rule.get("end_date") and next_start[:10] > str(rule["end_date"])[:10]:
                        break
                    next_end = None
                    if duration is not None:
                        next_end = (
                            _parse_iso_datetime(next_start) + duration
                        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                    desired.append((next_start, next_end))

            for index, (next_start, next_end) in enumerate(desired):
                if index < len(child_ids):
                    child_id = child_ids[index]
                    conn.execute(
                        """
                        UPDATE calendar_events
                        SET title = ?, description = ?, event_type = ?, start_at = ?, end_at = ?,
                            all_day = ?, location = ?, recurrence_rule_id = ?, sync_source = ?,
                            updated_at = ?, version = version + 1
                        WHERE id = ? AND user_id = ? AND is_deleted = 0
                        """,
                        (
                            root["title"], root.get("description"), root["event_type"],
                            next_start, next_end, int(root.get("all_day") or 0),
                            root.get("location"), rule["id"],
                            root.get("sync_source") or "manual", now, child_id, self.user_id,
                        ),
                    )
                    conn.execute(
                        """
                        UPDATE reminders
                        SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                        WHERE entity_type = 'calendar_event' AND entity_id = ? AND is_deleted = 0
                        """,
                        (now, now, child_id),
                    )
                else:
                    child_id = str(uuid4())
                    conn.execute(
                        """
                        INSERT INTO calendar_events(
                            id, user_id, title, description, event_type, start_at, end_at,
                            all_day, location, recurrence_rule_id, recurrence_parent_id,
                            sync_source, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            child_id, self.user_id, root["title"], root.get("description"),
                            root["event_type"], next_start, next_end,
                            int(root.get("all_day") or 0), root.get("location"), rule["id"],
                            series_event_id, root.get("sync_source") or "manual", now, now,
                        ),
                    )
                for remind_at in _reminder_times(next_start, reminder_offsets):
                    conn.execute(
                        """
                        INSERT INTO reminders(
                            id, user_id, entity_type, entity_id, remind_at, title_template,
                            created_at, updated_at
                        ) VALUES (?, ?, 'calendar_event', ?, ?, ?, ?, ?)
                        """,
                        (str(uuid4()), self.user_id, child_id, remind_at, root["title"], now, now),
                    )

            excess_ids = child_ids[len(desired):]
            if excess_ids:
                placeholders = ", ".join("?" for _ in excess_ids)
                conn.execute(
                    f"""
                    UPDATE calendar_events
                    SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                    WHERE id IN ({placeholders}) AND is_deleted = 0
                    """,
                    (now, now, *excess_ids),
                )
                conn.execute(
                    f"""
                    UPDATE reminders
                    SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                    WHERE entity_type = 'calendar_event' AND entity_id IN ({placeholders})
                      AND is_deleted = 0
                    """,
                    (now, now, *excess_ids),
                )
            return len(desired)

    def soft_delete_calendar_event(
        self,
        event_id: str,
        *,
        delete_linked_task: bool = False,
        delete_series: bool = False,
    ) -> None:
        event = self._row("SELECT * FROM calendar_events WHERE id = ? AND user_id = ?", (event_id, self.user_id))
        if event is None:
            raise ValueError("日程不存在")
        self.tasks.soft_delete_event(
            user_id=self.user_id,
            event_id=event_id,
            expected_version=int(event["version"]),
            delete_linked_task=delete_linked_task,
        )
        if delete_series and event.get("recurrence_rule_id"):
            root_id = str(event.get("recurrence_parent_id") or event["id"])
            now = utc_now_iso()
            with self.connection_manager.transaction() as conn:
                rows = conn.execute(
                    """
                    SELECT id FROM calendar_events
                    WHERE user_id = ? AND (id = ? OR recurrence_parent_id = ?)
                      AND id <> ? AND is_deleted = 0
                    """,
                    (self.user_id, root_id, root_id, event_id),
                ).fetchall()
                ids = [str(row["id"]) for row in rows]
                if ids:
                    placeholders = ", ".join("?" for _ in ids)
                    conn.execute(
                        f"""
                        UPDATE calendar_events
                        SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                        WHERE id IN ({placeholders})
                        """,
                        (now, now, *ids),
                    )
                    conn.execute(
                        f"""
                        UPDATE reminders
                        SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                        WHERE entity_type = 'calendar_event' AND entity_id IN ({placeholders})
                          AND is_deleted = 0
                        """,
                        (now, now, *ids),
                    )

    def restore_calendar_event(self, event_id: str, *, restore_series: bool = False) -> None:
        event = self._row("SELECT * FROM calendar_events WHERE id = ? AND user_id = ?", (event_id, self.user_id))
        if event is None:
            raise ValueError("日程不存在")
        self.tasks.restore_event(
            user_id=self.user_id,
            event_id=event_id,
            expected_version=int(event["version"]),
        )
        if restore_series and event.get("recurrence_rule_id"):
            root_id = str(event.get("recurrence_parent_id") or event["id"])
            now = utc_now_iso()
            with self.connection_manager.transaction() as conn:
                conn.execute(
                    """
                    UPDATE calendar_events
                    SET is_deleted = 0, deleted_at = NULL, updated_at = ?, version = version + 1
                    WHERE user_id = ? AND (id = ? OR recurrence_parent_id = ?) AND is_deleted = 1
                    """,
                    (now, self.user_id, root_id, root_id),
                )

    def create_task_from_event(self, event_id: str, priority: str = "medium") -> str:
        self._guard_private_write("calendar_event", event_id)
        return self.tasks.create_task_from_event(user_id=self.user_id, event_id=event_id, priority=priority)

    def replace_reminders(
        self,
        *,
        entity_type: str,
        entity_id: str,
        title: str,
        remind_times: list[str],
    ) -> None:
        manager = self.connection_manager
        if self.life_vault.status()["enabled"]:
            with self.connection_manager.read_connection() as conn:
                private = private_search_entities(conn, private_entity_ids(conn, self.user_id))
            if (entity_type, entity_id) in private or self.life_vault.stores_private_content(
                entity_type, entity_id, writing=True
            ):
                self.life_vault.require_unlocked()
                manager = self.life_connection_manager
        with manager.transaction() as conn:
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE reminders
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE user_id = ? AND entity_type = ? AND entity_id = ? AND is_deleted = 0
                """,
                (now, now, self.user_id, entity_type, entity_id),
            )
            for remind_at in sorted(set(remind_times)):
                conn.execute(
                    """
                    INSERT INTO reminders(
                        id, user_id, entity_type, entity_id, remind_at, title_template,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(uuid4()), self.user_id, entity_type, entity_id, remind_at, title, now, now),
                )

        if manager is self.life_connection_manager:
            with self.connection_manager.transaction() as conn:
                conn.execute("PRAGMA secure_delete=ON")
                predicate = "user_id=? AND entity_type=? AND entity_id=?"
                params = (self.user_id, entity_type, entity_id)
                removed = conn.execute(
                    f"DELETE FROM reminder_logs WHERE reminder_id IN (SELECT id FROM reminders WHERE {predicate})",
                    params,
                ).rowcount
                removed += conn.execute(f"DELETE FROM reminders WHERE {predicate}", params).rowcount
            if removed:
                self.life_vault.retry_cleanup(purge=True)

    def reminder_offsets(self, entity_type: str, entity_id: str, reference_at: str | None) -> list[int]:
        if not reference_at:
            return []
        reference = _parse_iso_datetime(reference_at)
        rows = self._rows(
            f"""
            SELECT remind_at FROM {self.tasks.reminder_table}
            WHERE user_id = ? AND entity_type = ? AND entity_id = ?
              AND is_deleted = 0 AND is_enabled = 1
            ORDER BY remind_at
            """,
            (self.user_id, entity_type, entity_id),
        )
        return sorted({
            max(0, int(round((reference - _parse_iso_datetime(str(row["remind_at"]))).total_seconds() / 86400)))
            for row in rows
        }, reverse=True)

    def list_literature(
        self,
        *,
        status: str | None = None,
        project_id: str | None = None,
        limit: int = 1000,
        include_private: bool = True,
    ) -> list[dict[str, Any]]:
        if getattr(self, "research_workspace", None) is not None:
            return self._visible_rows("literature_item", self.research_workspace.list_literature(
                user_id=self.user_id,
                status=status,
                project_id=project_id,
                limit=limit,
                include_private=include_private,
            ))

        where = ["li.user_id = ?", "li.is_deleted = 0"]
        params: list[Any] = [self.user_id]
        if not include_private:
            where.append("li.visibility_level = 'L2'")
        if status:
            where.append("li.read_status = ?")
            params.append(status)
        if project_id:
            where.append(
                "EXISTS (SELECT 1 FROM literature_project_links x "
                "WHERE x.literature_id = li.id AND x.project_id = ?)"
            )
            params.append(project_id)
        params.append(limit)
        return self._rows(
            f"""
            SELECT li.*,
                   GROUP_CONCAT(DISTINCT rp.name) AS project_names,
                   GROUP_CONCAT(DISTINCT rp.id) AS project_ids
            FROM literature_items li
            LEFT JOIN literature_project_links lpl ON lpl.literature_id = li.id
            LEFT JOIN research_projects rp ON rp.id = lpl.project_id AND rp.is_deleted = 0
            WHERE {' AND '.join(where)}
            GROUP BY li.id
            ORDER BY
                CASE li.read_status
                    WHEN 'reading' THEN 0 WHEN 'queued' THEN 1 WHEN 'inbox' THEN 2
                    WHEN 'read' THEN 3 ELSE 4
                END,
                CASE li.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                li.updated_at DESC
            LIMIT ?
            """,
            tuple(params),
        )

    def _guard_literature_access(self, literature_id: str | None) -> None:
        if self.life_vault.status()["locked"]:
            with self.connection_manager.read_connection() as conn:
                private = private_entity_ids(conn, self.user_id)
                if literature_id in private_literature_ids(conn, private):
                    raise LifeVaultLockedError(DENIED)

    def create_literature_annotation(self, **values: Any) -> str:
        self._guard_literature_access(values.get("literature_id"))
        return self.research_workspace.create_annotation(user_id=self.user_id, **values)

    def open_literature_document(self, **values: Any) -> dict[str, Any]:
        return self.research_workspace.open_document(user_id=self.user_id, **values)

    def save_literature_reader_state(self, **values: Any) -> str:
        self._guard_literature_access(values.get("literature_id"))
        return self.research_workspace.save_reader_state(user_id=self.user_id, **values)

    def list_literature_annotations(self, **values: Any) -> list[dict[str, Any]]:
        return self.research_workspace.list_annotations(user_id=self.user_id, **values)

    def delete_literature_annotation(self, annotation_id: str) -> None:
        self.research_workspace.delete_annotation(
            user_id=self.user_id,
            annotation_id=annotation_id,
        )

    def save_literature_note(self, **values: Any) -> str:
        self._guard_literature_access(values.get("literature_id"))
        return self.research_workspace.save_reading_note(user_id=self.user_id, **values)

    def list_literature_notes(self, **values: Any) -> list[dict[str, Any]]:
        rows = self.research_workspace.list_reading_notes(user_id=self.user_id, **values)
        return self._visible_rows("reading_note", rows)

    def create_literature(self, values: dict[str, Any]) -> str:
        title = str(values.get("title") or "").strip()
        if not title:
            raise ValueError("文献标题不能为空")
        allowed = (
            "authors", "publication_year", "venue", "doi", "url", "local_path",
            "read_status", "priority", "keywords", "abstract", "core_findings",
            "methods", "limitations", "relevance_notes", "rating",
        )
        payload = {key: values.get(key) for key in allowed}
        now = utc_now_iso()
        literature_id = str(uuid4())
        columns = ["id", "user_id", "title", *payload.keys(), "created_at", "updated_at"]
        placeholders = ", ".join("?" for _ in columns)
        with self.connection_manager.transaction() as conn:
            conn.execute(
                f"INSERT INTO literature_items({', '.join(columns)}) VALUES ({placeholders})",
                (literature_id, self.user_id, title, *payload.values(), now, now),
            )
        return literature_id

    def update_literature(self, literature_id: str, values: dict[str, Any]) -> None:
        self._guard_literature_access(literature_id)
        allowed = {
            "title", "authors", "publication_year", "venue", "doi", "url", "local_path",
            "read_status", "priority", "keywords", "abstract", "core_findings",
            "methods", "limitations", "relevance_notes", "rating",
        }
        payload = {key: value for key, value in values.items() if key in allowed}
        if not payload:
            raise ValueError("没有可更新的文献字段")
        if "title" in payload and not str(payload.get("title") or "").strip():
            raise ValueError("文献标题不能为空")
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{key} = ?" for key in payload)
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE literature_items SET {assignments}, version = version + 1 "
                "WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (*payload.values(), literature_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("文献不存在")

    def link_literature_project(self, literature_id: str, project_id: str) -> str:
        self._guard_private_write("literature_item", literature_id)
        self._guard_private_write("research_project", project_id)
        with self.connection_manager.transaction() as conn:
            self.research_workspace._require_owned_entity(conn, self.user_id, "literature_item", literature_id)
            self.research_workspace._require_project(conn, self.user_id, project_id)
            return self.research_workspace._link_literature_project(conn, literature_id, project_id)

    def create_literature_task(self, literature_id: str) -> str:
        self._guard_literature_access(literature_id)
        item = self._row(
            "SELECT * FROM literature_items WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (literature_id, self.user_id),
        )
        if item is None:
            raise ValueError("文献不存在")
        return self.create_task(
            title=f"深读：{item['title']}",
            source_type="research",
            description="；".join(filter(None, [
                f"作者：{item.get('authors')}" if item.get("authors") else None,
                f"期刊：{item.get('venue')}" if item.get("venue") else None,
                f"DOI：{item.get('doi')}" if item.get("doi") else None,
                "完成标准：记录核心发现、方法、局限与本课题相关性",
            ])),
        )

    def soft_delete_literature(self, literature_id: str) -> None:
        self._guard_literature_access(literature_id)
        now = utc_now_iso()
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE literature_items
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND user_id = ? AND is_deleted = 0
                """,
                (now, now, literature_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("文献不存在")

    def list_projects(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT p.*,
                   COUNT(DISTINCT a.id) AS asset_count,
                   COUNT(DISTINCT e.id) AS experiment_count,
                   COUNT(DISTINCT ppl.paper_id) AS paper_count,
                   COUNT(DISTINCT lpl.literature_id) AS literature_count
            FROM research_projects p
            LEFT JOIN research_assets a ON a.project_id = p.id AND a.is_deleted = 0
            LEFT JOIN experiment_records e ON e.project_id = p.id AND e.is_deleted = 0
            LEFT JOIN project_paper_links ppl ON ppl.project_id = p.id
            LEFT JOIN literature_project_links lpl ON lpl.project_id = p.id
            WHERE p.user_id = ? AND p.is_deleted = 0
            GROUP BY p.id
            ORDER BY p.updated_at DESC
        """
        params: list[Any] = [self.user_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._visible_rows("research_project", self._rows(sql, tuple(params)))
        states = self._rows('SELECT s.* FROM project_stage_states s JOIN research_projects p ON p.id=s.project_id WHERE p.user_id=?',(self.user_id,))
        private = self._locked_private_entities()
        for row in rows:
            links = self.project_links(row["id"])
            row["pending_task_count"] = sum(
                task["status_code"] not in {"completed", "cancelled"} for task in links["tasks"]
            )
            if private:
                row["asset_count"] = len(self.list_project_assets(row["id"]))
                row["paper_count"] = len(links["papers"])
                row["literature_count"] = len(links["literature"])
                row["experiment_count"] = len(self.list_project_experiments(row["id"]))
            row['stage_states'] = {state['stage']:state['status'] for state in states if state['project_id']==row['id']}
        return rows

    def research_progress_snapshot(self, limit: int | None = None) -> dict[str, Any]:
        projects = self.list_projects(limit=limit)
        activity_limit = limit if limit is not None else 12
        activities = self._rows(
            """
            SELECT *
            FROM (
                SELECT '新增实验：' || name AS title,
                       '实验' AS category,
                       updated_at AS occurred_at, id, project_id, 'experiment' AS kind
                FROM experiment_records
                WHERE user_id = ? AND is_deleted = 0
                UNION ALL
                SELECT '更新科研资产：' || name AS title,
                       '资产' AS category,
                       updated_at, id, project_id, 'research_asset'
                FROM research_assets
                WHERE user_id = ? AND is_deleted = 0
                UNION ALL
                SELECT '更新成果：' || title AS title,
                       '成果' AS category,
                       updated_at, id, NULL, 'paper'
                FROM papers
                WHERE user_id = ? AND is_deleted = 0
            )
            ORDER BY occurred_at DESC
            """,
            (self.user_id, self.user_id, self.user_id),
        )
        private = self._locked_private_entities()
        activities = [
            {key: row[key] for key in ("title", "category", "occurred_at")}
            for row in activities
            if (row["kind"], row["id"]) not in private
            and ("research_project", row["project_id"]) not in private
        ][:activity_limit]
        if not projects:
            return {"projects": [], "activities": activities, "relation_counts": {}}

        project_ids = [str(project["id"]) for project in projects]
        placeholders = ", ".join("?" for _ in project_ids)
        relation_rows = self._rows(
            f"""
            SELECT project_id, COUNT(*) AS relation_count
            FROM knowledge_relations
            WHERE user_id = ?
              AND project_id IN ({placeholders})
            GROUP BY project_id
            """,
            (self.user_id, *project_ids),
        )
        relation_counts = {
            str(row["project_id"]): int(row["relation_count"] or 0)
            for row in relation_rows
            if row.get("project_id")
        }
        return {
            "projects": projects,
            "activities": activities,
            "relation_counts": relation_counts,
        }

    def create_project(
        self,
        *,
        name: str,
        idea: str | None = None,
        scientific_questions: str | None = None,
        objectives: str | None = None,
        technical_route: str | None = None,
        status: str = "planning",
    ) -> str:
        return self.research.create_project(
            user_id=self.user_id,
            name=name,
            research_idea=idea,
            scientific_questions=scientific_questions,
            objectives=objectives,
            technical_route=technical_route,
            status=status,
        )

    def update_project(self, project_id: str, changes: dict[str, Any]) -> None:
        self._guard_private_write("research_project", project_id)
        if "status" in changes and changes["status"] not in ("planning", "active", "completed", "paused"):
            raise ValidationError("项目状态无效")
        allowed = {
            "name", "background", "research_idea", "scientific_questions", "objectives",
            "technical_route", "current_stage", "status", "planned_start_date",
            "planned_end_date", "risks", "stage_achievements",
        }
        payload = {key: value for key, value in changes.items() if key in allowed}
        if not payload:
            return
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{key} = ?" for key in payload)
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE research_projects SET {assignments}, version = version + 1 WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (*payload.values(), project_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("Project does not exist")

    def create_research_asset(
        self,
        *,
        project_id: str,
        name: str,
        asset_type: str,
        external_url: str | None = None,
        source_path: str | None = None,
        managed_copy: bool = False,
        description: str | None = None,
        **controls: Any,
    ) -> str:
        if source_path:
            storage_mode = "managed_copy" if managed_copy else "reference"
        elif external_url:
            storage_mode = "external_link"
        else:
            raise ValueError("科研资产必须提供本地文件或外部链接")
        return self.research.add_asset(
            user_id=self.user_id,
            project_id=project_id,
            name=name,
            asset_type=asset_type,
            source_path=Path(source_path) if source_path else None,
            external_url=external_url,
            storage_mode=storage_mode,
            description=description,
            enforce_schema=True,
            legacy_compat=False,
            **controls,
        )

    def add_asset_dependency(self, source_asset_id: str, target_asset_id: str) -> str:
        self._guard_private_write("research_asset", source_asset_id)
        self._guard_private_write("research_asset", target_asset_id)
        self._require_owned("research_asset", source_asset_id)
        self._require_owned("research_asset", target_asset_id)
        source = self._row(
            "SELECT project_id FROM research_assets WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (source_asset_id, self.user_id),
        )
        target = self._row(
            "SELECT project_id FROM research_assets WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (target_asset_id, self.user_id),
        )
        if source is None or target is None:
            raise ValueError("科研资产不存在")
        if source["project_id"] != target["project_id"]:
            raise ValueError("当前仅支持同一项目内的资产依赖")
        return self.research.add_asset_dependency(
            source_asset_id=source_asset_id,
            target_asset_id=target_asset_id,
        )

    def soft_delete_research_asset(self, asset_id: str, confirm_text: str) -> None:
        if confirm_text != "确认删除":
            raise ValueError("请输入“确认删除”")
        now = utc_now_iso()
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE research_assets
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND user_id = ? AND is_deleted = 0
                """,
                (now, now, asset_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("科研资产不存在")

    def create_experiment(
        self,
        *,
        project_id: str,
        name: str,
        status: str = "planned",
        result_summary: str | None = None,
        paper_id: str | None = None,
        task_id: str | None = None,
    ) -> str:
        return self.research.record_experiment(
            user_id=self.user_id,
            project_id=project_id,
            paper_id=paper_id,
            task_id=task_id,
            name=name,
            status=status,
            result_summary=result_summary,
        )

    def update_experiment(self, experiment_id: str, changes: dict[str, Any]) -> None:
        self._guard_private_write("experiment", experiment_id)
        allowed = {
            "name", "objective", "hypothesis", "environment_info", "configuration_json",
            "parameters_json", "result_summary", "started_at", "finished_at", "status", "reproducible",
        }
        payload = {key: value for key, value in changes.items() if key in allowed}
        if not payload:
            return
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{key} = ?" for key in payload)
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE experiment_records SET {assignments}, version = version + 1 "
                "WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (*payload.values(), experiment_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("实验记录不存在")

    def record_experiment_reproduction(
        self,
        *,
        experiment_id: str,
        success: bool,
        result_summary: str,
        differences: str | None = None,
    ) -> str:
        self._guard_private_write("experiment", experiment_id)
        self._require_owned("experiment", experiment_id)
        reproduction_id = self.research.record_reproduction(
            experiment_id=experiment_id,
            success=success,
            result_summary=result_summary,
            differences=differences,
        )
        with self.connection_manager.transaction() as conn:
            conn.execute(
                "UPDATE experiment_records SET reproducible = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (int(success), utc_now_iso(), experiment_id),
            )
        return reproduction_id

    def list_experiment_reproductions(self, experiment_id: str) -> list[dict[str, Any]]:
        if ("experiment", experiment_id) in self._locked_private_entities():
            return []
        return self._rows(
            """
            SELECT r.* FROM reproduction_records r
            JOIN experiment_records e ON e.id = r.experiment_id
            WHERE r.experiment_id = ? AND e.user_id = ?
            ORDER BY r.reproduced_at DESC, r.created_at DESC
            """,
            (experiment_id, self.user_id),
        )

    def create_asset_version(self, asset_id: str, version_label: str, change_notes: str | None = None) -> str:
        return self.research.create_asset_version(
            user_id=self.user_id,
            asset_id=asset_id,
            version_label=version_label,
            change_notes=change_notes,
        )

    def list_asset_versions(self, asset_id: str) -> list[dict[str, Any]]:
        if ("research_asset", asset_id) in self._locked_private_entities():
            return []
        asset = self._row(
            "SELECT id, project_id FROM research_assets WHERE id=? AND user_id=?",
            (asset_id, self.user_id),
        )
        if not asset or ("research_project", asset["project_id"]) in self._locked_private_entities():
            return []
        return self._rows(
            """
            SELECT * FROM asset_versions
            WHERE asset_id = ?
            ORDER BY created_at DESC
            """,
            (asset_id,),
        )

    def link_project_task(self, project_id: str, task_id: str) -> str:
        self._guard_private_write("research_project", project_id)
        self._guard_private_write("task", task_id)
        self._require_owned("research_project", project_id)
        self._require_owned("task", task_id)
        return self.research.link_project_task(project_id=project_id, task_id=task_id)

    def link_project_paper(self, project_id: str, paper_id: str, note: str | None = None) -> str:
        self._guard_private_write("research_project", project_id)
        self._guard_private_write("paper", paper_id)
        self._require_owned("research_project", project_id)
        self._require_owned("paper", paper_id)
        return self.research.link_project_paper(project_id=project_id, paper_id=paper_id, relation_note=note)

    def list_research_assets(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT ra.*, p.name AS project_name
            FROM research_assets ra
            JOIN research_projects p ON ra.project_id = p.id
            WHERE ra.user_id = ? AND ra.is_deleted = 0 AND p.is_deleted = 0
            ORDER BY ra.updated_at DESC
        """
        params: list[Any] = [self.user_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._rows(sql, tuple(params))
        return self._visible_rows("research_asset", rows)

    def list_project_assets(self, project_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        if self.life_vault.status()["locked"] and ("research_project", project_id) in self._life_private_entities():
            return []
        sql = """
            SELECT
                asset.*,
                COALESCE((
                    SELECT GROUP_CONCAT(target.name, '、')
                    FROM asset_dependencies dependency
                    JOIN research_assets target
                      ON target.id = dependency.target_asset_id
                     AND target.is_deleted = 0
                    WHERE dependency.source_asset_id = asset.id
                ), '') AS dependency_names
            FROM research_assets asset
            WHERE asset.user_id = ? AND asset.project_id = ? AND asset.is_deleted = 0
            ORDER BY asset.updated_at DESC
        """
        params: list[Any] = [self.user_id, project_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._visible_rows("research_asset", self._rows(sql, tuple(params)))
        private = self._locked_private_entities()
        if private:
            for row in rows:
                targets = self._rows(
                    """SELECT a.id, a.name, a.project_id FROM asset_dependencies d
                       JOIN research_assets a ON a.id=d.target_asset_id
                       WHERE d.source_asset_id=? AND a.is_deleted=0""", (row["id"],),
                )
                row["dependency_names"] = "\u3001".join(
                    target["name"] for target in targets
                    if ("research_asset", target["id"]) not in private
                    and ("research_project", target["project_id"]) not in private
                )
        return rows

    def list_project_experiments(self, project_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        if self.life_vault.status()["locked"] and ("research_project", project_id) in self._life_private_entities():
            return []
        sql = """
            SELECT * FROM experiment_records
            WHERE user_id = ? AND project_id = ? AND is_deleted = 0
            ORDER BY COALESCE(started_at, updated_at) DESC
        """
        params: list[Any] = [self.user_id, project_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return self._visible_rows("experiment", self._rows(sql, tuple(params)))
    def project_links(self, project_id: str) -> dict[str, list[dict[str, Any]]]:
        actor = self._actor_user_id()
        if actor is not None:
            self._require_owned("research_project", project_id)
        if self.life_vault.status()["locked"] and ("research_project", project_id) in self._life_private_entities():
            return {"tasks": [], "papers": [], "literature": []}
        links = {
            "tasks": self._rows(
                """
                SELECT t.id, t.title, t.due_at, s.name AS status_name, s.code AS status_code
                FROM task_project_links l
                JOIN tasks t ON t.id = l.task_id AND t.is_deleted = 0
                JOIN task_statuses s ON s.id = t.status_id
                WHERE l.project_id = ? AND (? IS NULL OR t.user_id = ?)
                ORDER BY t.updated_at DESC
                """,
                (project_id, actor, actor),
            ),
            "papers": self._rows(
                """
                SELECT p.id, p.title, p.lifecycle_status
                FROM project_paper_links l
                JOIN papers p ON p.id = l.paper_id AND p.is_deleted = 0
                WHERE l.project_id = ? AND (? IS NULL OR p.user_id = ?)
                ORDER BY p.updated_at DESC
                """,
                (project_id, actor, actor),
            ),
            "literature": self._rows(
                """
                SELECT li.id, li.title, li.read_status, li.priority, li.authors
                FROM literature_project_links l
                JOIN literature_items li ON li.id = l.literature_id AND li.is_deleted = 0
                WHERE l.project_id = ? AND (? IS NULL OR li.user_id = ?)
                ORDER BY li.updated_at DESC
                """,
                (project_id, actor, actor),
            ),
        }
        kinds = {"tasks": "task", "papers": "paper", "literature": "literature_item"}
        return {key: self._visible_rows(kinds[key], rows) for key, rows in links.items()}

    def list_papers(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT p.*,
                   COUNT(pm.id) AS module_count,
                   SUM(CASE WHEN pm.status = 'completed' THEN 1 ELSE 0 END) AS completed_modules,
                   MIN(CASE WHEN pd.completed_at IS NULL THEN pd.due_at ELSE NULL END) AS next_deadline
            FROM papers p
            LEFT JOIN paper_modules pm ON pm.paper_id = p.id AND pm.is_deleted = 0
            LEFT JOIN paper_deadlines pd ON pd.paper_id = p.id AND pd.is_deleted = 0
            WHERE p.user_id = ? AND p.is_deleted = 0
            GROUP BY p.id
            ORDER BY p.updated_at DESC
        """
        params: list[Any] = [self.user_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._visible_rows("paper", self._rows(sql, tuple(params)))
        for row in rows:
            total = int(row.get("module_count") or 0)
            completed = int(row.get("completed_modules") or 0)
            row["progress_percent"] = 0 if total == 0 else round(completed * 100 / total)
        return rows

    def create_paper(
        self,
        *,
        title: str,
        working_title: str | None = None,
        target_journal: str | None = None,
    ) -> str:
        return self.research.create_paper(
            user_id=self.user_id,
            title=title,
            working_title=working_title,
            target_journal=target_journal,
        )

    def update_paper(self, paper_id: str, changes: dict[str, Any]) -> None:
        self._guard_private_write("paper", paper_id)
        allowed = {"title", "working_title", "target_journal", "alternative_journals", "notes"}
        payload = {key: value for key, value in changes.items() if key in allowed}
        if not payload:
            return
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{key} = ?" for key in payload)
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE papers SET {assignments}, version = version + 1 "
                "WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (*payload.values(), paper_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("论文不存在")

    def list_paper_status_history(self, paper_id: str) -> list[dict[str, Any]]:
        if self._actor_user_id() is not None:
            self._require_owned("paper", paper_id)
        if ("paper", paper_id) in self._locked_private_entities():
            raise ValidationError("Paper not found")
        return self._rows(
            """
            SELECT * FROM paper_status_history
            WHERE paper_id = ?
            ORDER BY changed_at DESC
            """,
            (paper_id,),
        )

    def _actor_user_id(self) -> str | None:
        return self.user_id if self.life_vault.authenticated_archive else None

    def _require_owned(self, entity_type, entity_id, *, user_id=None):
        from .resource_ownership import require_owned

        with self.connection_manager.read_connection() as conn:
            require_owned(conn, self.user_id if user_id is None else user_id,
                          entity_type, entity_id, vault=self.life_vault)

    def complete_deadline(self, deadline_id: str) -> None:
        self.complete_paper_deadline(deadline_id)

    def complete_paper_deadline(self, deadline_id: str) -> None:
        self._require_owned("paper_deadline", deadline_id)
        self._guard_private_write("paper_deadline", deadline_id)
        with self.connection_manager.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE paper_deadlines
                SET completed_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND completed_at IS NULL AND is_deleted = 0
                """,
                (utc_now_iso(), utc_now_iso(), deadline_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("节点不存在或已完成")

    def link_paper_project(self, paper_id: str, project_id: str, note: str | None = None) -> str:
        self._guard_private_write("paper", paper_id)
        self._guard_private_write("research_project", project_id)
        return self.research.link_project_paper(project_id=project_id, paper_id=paper_id, relation_note=note)

    def link_paper_task(self, paper_id: str, task_id: str) -> str:
        with self.connection_manager.transaction() as conn:
            if self._actor_user_id() is not None:
                self._require_owned("paper", paper_id)
                self._require_owned("task", task_id)
            self._guard_private_write("paper", paper_id)
            self._guard_private_write("task", task_id)
            link_id = str(uuid4())
            conn.execute(
                """
                INSERT OR IGNORE INTO task_paper_links(id, task_id, paper_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (link_id, task_id, paper_id, utc_now_iso()),
            )
            row = conn.execute(
                "SELECT id FROM task_paper_links WHERE task_id = ? AND paper_id = ?",
                (task_id, paper_id),
            ).fetchone()
            return str(row["id"])

    def link_paper_advisor(self, paper_id: str, advisor_item_id: str) -> str:
        if self._actor_user_id() is not None:
            self._require_owned("paper", paper_id)
            self._require_owned("advisor_item", advisor_item_id)
        self._guard_private_write("paper", paper_id)
        self._guard_private_write("advisor_item", advisor_item_id)
        return self.advisor.link_paper(
            advisor_item_id=advisor_item_id, paper_id=paper_id, user_id=self._actor_user_id(),
        )

    def list_paper_modules(self, paper_id: str) -> list[dict[str, Any]]:
        if self._actor_user_id() is not None:
            self._require_owned("paper", paper_id)
        if ("paper", paper_id) in self._locked_private_entities():
            raise ValidationError("Paper not found")
        return self._rows(
            """
            SELECT * FROM paper_modules
            WHERE paper_id = ? AND is_deleted = 0
            ORDER BY sort_order, created_at
            """,
            (paper_id,),
        )

    def list_paper_deadlines(self, paper_id: str) -> list[dict[str, Any]]:
        if self._actor_user_id() is not None:
            self._require_owned("paper", paper_id)
        if ("paper", paper_id) in self._locked_private_entities():
            raise ValidationError("Paper not found")
        return self._rows(
            """
            SELECT * FROM paper_deadlines
            WHERE paper_id = ? AND is_deleted = 0
            ORDER BY completed_at IS NOT NULL, due_at
            """,
            (paper_id,),
        )

    def list_paper_submission_rounds(self, paper_id: str) -> list[dict[str, Any]]:
        if self._actor_user_id() is not None:
            self._require_owned("paper", paper_id)
        if ("paper", paper_id) in self._locked_private_entities():
            raise ValidationError("Paper not found")
        return self._rows(
            """
            SELECT * FROM paper_submission_rounds
            WHERE paper_id = ?
            ORDER BY round_number DESC
            """,
            (paper_id,),
        )

    def paper_links(self, paper_id: str) -> dict[str, list[dict[str, Any]]]:
        actor = self._actor_user_id()
        if actor is not None:
            self._require_owned("paper", paper_id)
        paper = ("paper", paper_id)
        if paper in self._locked_private_entities():
            with self.connection_manager.read_connection() as conn:
                if paper in private_entity_ids(conn, self.user_id):
                    raise ValidationError("Paper not found")
            return {"projects": [], "tasks": [], "advisor": []}
        links = {
            "projects": self._rows(
                """
                SELECT p.id, p.name, p.status
                FROM project_paper_links l
                JOIN research_projects p ON p.id = l.project_id AND p.is_deleted = 0
                WHERE l.paper_id = ? AND (? IS NULL OR p.user_id = ?)
                ORDER BY p.updated_at DESC
                """,
                (paper_id, actor, actor),
            ),
            "tasks": self._rows(
                """
                SELECT t.id, t.title, t.due_at, s.name AS status_name
                FROM task_paper_links l
                JOIN tasks t ON t.id = l.task_id AND t.is_deleted = 0
                JOIN task_statuses s ON s.id = t.status_id
                WHERE l.paper_id = ? AND (? IS NULL OR t.user_id = ?)
                ORDER BY t.updated_at DESC
                """,
                (paper_id, actor, actor),
            ),
            "advisor": self._rows(
                """
                SELECT ai.id, ai.title, ai.status, ai.advisor_name
                FROM advisor_paper_links l
                JOIN advisor_items ai ON ai.id = l.advisor_item_id AND ai.is_deleted = 0
                WHERE l.paper_id = ? AND (? IS NULL OR ai.user_id = ?)
                ORDER BY ai.updated_at DESC
                """,
                (paper_id, actor, actor),
            ),
        }
        return {
            key: self._visible_rows(kind, links[key])
            for key, kind in (("projects", "research_project"), ("tasks", "task"),
                              ("advisor", "advisor_item"))
        }


    def change_paper_status(self, paper_id: str, new_status: str, note: str | None = None) -> None:
        self._guard_private_write("paper", paper_id)
        self.research.change_paper_status(
            user_id=self.user_id,
            paper_id=paper_id,
            new_status=new_status,
            note=note,
        )

    def update_paper_module(self, paper_id: str, module_type: str, status: str, notes: str | None = None) -> None:
        private = self._locked_private_entities()
        if private:
            modules = self._rows(
                "SELECT id FROM paper_modules WHERE paper_id=? AND module_type=? AND is_deleted=0",
                (paper_id, module_type),
            )
            if ("paper", paper_id) in private or any(
                ("paper_module", row["id"]) in private for row in modules
            ):
                raise LifeVaultLockedError("Life vault is locked; private records cannot be changed")
        self.research.update_module_status(
            paper_id=paper_id,
            module_type=module_type,
            status=status,
            notes=notes,
        )

    def add_paper_deadline(
        self,
        *,
        paper_id: str,
        deadline_type: str,
        title: str,
        due_at: str,
        create_task_and_event: bool = True,
    ) -> dict[str, str | None]:
        return self.research.add_deadline(
            paper_id=paper_id,
            deadline_type=deadline_type,
            title=title,
            due_at=due_at,
            create_task_and_event=create_task_and_event,
            user_id=self.user_id,
        )

    def list_advisor_items(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT ai.*, ait.name AS type_name, ait.code AS type_code
            FROM advisor_items ai
            JOIN advisor_item_types ait ON ai.item_type_id = ait.id
            WHERE ai.user_id = ? AND ai.is_deleted = 0
            ORDER BY COALESCE(ai.report_at, ai.proposed_at, ai.updated_at) DESC
        """
        params: list[Any] = [self.user_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return self._visible_rows("advisor_item", self._rows(sql, tuple(params)))

    def list_advisor_item_types(self) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT * FROM advisor_item_types
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY sort_order, name
            """,
            (self.user_id,),
        )

    def create_custom_advisor_item_type(self, name: str) -> str:
        if not name.strip():
            raise ValueError("导师事项类型名称不能为空")
        return self.advisor.create_advisor_item_type(
            user_id=self.user_id,
            code=f"custom_{uuid4().hex[:10]}",
            name=name.strip(),
        )

    def create_advisor_item(
        self,
        *,
        title: str,
        item_type_code: str = "task_assignment",
        advisor_name: str | None = None,
        source_channel: str | None = None,
        original_content: str | None = None,
        context_text: str | None = None,
        report_at: str | None = None,
        status: str = "open",
        reply_status: str | None = None,
    ) -> str:
        item_id = self.advisor.create_advisor_item(
            user_id=self.user_id,
            title=title,
            item_type_code=item_type_code,
            advisor_name=advisor_name,
            source_channel=source_channel,
            original_content=original_content,
            context_text=context_text,
            proposed_at=utc_now_iso(),
            status=status,
        )
        changes: dict[str, Any] = {}
        if report_at:
            changes["report_at"] = report_at
        if reply_status is not None:
            changes["reply_status"] = reply_status
        elif status == "waiting_reply":
            changes["reply_status"] = "pending"
        if changes:
            self.update_advisor_item(item_id, changes)
        return item_id

    def update_advisor_item(self, item_id: str, changes: dict[str, Any]) -> None:
        self._guard_private_write("advisor_item", item_id)
        self._require_owned("advisor_item", item_id)
        changes = dict(changes)
        item_type_code = changes.pop("item_type_code", None)
        if item_type_code:
            item_type_id = self._scalar(
                "SELECT id FROM advisor_item_types WHERE user_id = ? AND code = ? AND is_deleted = 0",
                (self.user_id, item_type_code),
            )
            if item_type_id is None:
                raise ValueError("导师事项类型不存在")
            changes["item_type_id"] = str(item_type_id)
        allowed = {
            "title", "advisor_name", "source_channel", "original_content", "context_text",
            "status", "reply_status", "report_at", "item_type_id",
        }
        payload = {key: value for key, value in changes.items() if key in allowed}
        if not payload:
            return
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{key} = ?" for key in payload)
        with self.connection_manager.transaction() as conn:
            from .resource_ownership import require_owned

            if "item_type_id" in payload:
                require_owned(conn, self.user_id, "advisor_item_type", payload["item_type_id"])
            cursor = conn.execute(
                f"UPDATE advisor_items SET {assignments}, version = version + 1 WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (*payload.values(), item_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("Advisor item does not exist")

    def link_advisor_project(self, item_id: str, project_id: str) -> str:
        self._require_owned("advisor_item", item_id)
        self._require_owned("research_project", project_id)
        self._guard_private_write("advisor_item", item_id)
        self._guard_private_write("research_project", project_id)
        return self.advisor.link_project(advisor_item_id=item_id, project_id=project_id, user_id=self.user_id)

    def link_advisor_paper(self, item_id: str, paper_id: str) -> str:
        self._require_owned("advisor_item", item_id)
        self._require_owned("paper", paper_id)
        self._guard_private_write("advisor_item", item_id)
        self._guard_private_write("paper", paper_id)
        return self.advisor.link_paper(advisor_item_id=item_id, paper_id=paper_id, user_id=self.user_id)

    def add_advisor_communication(
        self,
        *,
        advisor_item_id: str,
        direction: str,
        content: str,
        channel: str | None = None,
    ) -> str:
        self._guard_private_write("advisor_item", advisor_item_id)
        return self.advisor.add_communication(
            user_id=self.user_id,
            advisor_item_id=advisor_item_id,
            direction=direction,
            content=content,
            channel=channel,
            occurred_at=utc_now_iso(),
        )

    def locked_private_scope(self, conn):
        if not self.life_vault.status()["locked"]:
            return set(), set(), set()
        private = private_search_entities(conn, private_entity_ids(conn, self.user_id))
        projects = {identity for kind, identity in private if kind == "research_project"}
        return private, projects, private_literature_ids(conn, private)

    def list_advisor_communications(self, advisor_item_id: str) -> list[dict[str, Any]]:
        with self.connection_manager.read_connection() as conn:
            private, _, _ = self.locked_private_scope(conn)
        if ("advisor_item", advisor_item_id) in private:
            return []
        rows = self._rows(
            """
            SELECT * FROM advisor_communications
            WHERE user_id = ? AND advisor_item_id = ? AND is_deleted = 0
            ORDER BY occurred_at DESC
            """,
            (self.user_id, advisor_item_id),
        )

        return [row for row in rows if ("advisor_communication", row["id"]) not in private]

    def advisor_links(self, advisor_item_id: str) -> dict[str, list[dict[str, Any]]]:
        actor = self._actor_user_id()
        if actor is not None:
            self._require_owned("advisor_item", advisor_item_id)
        with self.connection_manager.read_connection() as conn:
            private, _, _ = self.locked_private_scope(conn)
        kinds = {"tasks": "task", "papers": "paper", "projects": "research_project"}
        if ("advisor_item", advisor_item_id) in private:
            return {key: [] for key in kinds}
        links = {
            "tasks": self._rows(
                """
                SELECT t.id, t.title, t.due_at, s.name AS status_name
                FROM task_advisor_links l
                JOIN tasks t ON t.id = l.task_id AND t.is_deleted = 0
                JOIN task_statuses s ON s.id = t.status_id
                WHERE l.advisor_item_id = ? AND (? IS NULL OR t.user_id = ?)
                ORDER BY t.updated_at DESC
                """,
                (advisor_item_id, actor, actor),
            ),
            "papers": self._rows(
                """
                SELECT p.id, p.title, p.lifecycle_status
                FROM advisor_paper_links l
                JOIN papers p ON p.id = l.paper_id AND p.is_deleted = 0
                WHERE l.advisor_item_id = ? AND (? IS NULL OR p.user_id = ?)
                ORDER BY p.updated_at DESC
                """,
                (advisor_item_id, actor, actor),
            ),
            "projects": self._rows(
                """
                SELECT p.id, p.name, p.status
                FROM advisor_project_links l
                JOIN research_projects p ON p.id = l.project_id AND p.is_deleted = 0
                WHERE l.advisor_item_id = ? AND (? IS NULL OR p.user_id = ?)
                ORDER BY p.updated_at DESC
                """,
                (advisor_item_id, actor, actor),
            ),
        }
        return {key: [row for row in rows if (kinds[key], row["id"]) not in private]
                for key, rows in links.items()}

    def advisor_summary(self) -> dict[str, int]:
        rows = self._rows(
            """
            SELECT id, status
            FROM advisor_items
            WHERE user_id = ? AND is_deleted = 0
            """,
            (self.user_id,),
        )
        summary: dict[str, int] = {}
        for row in self._visible_rows("advisor_item", rows):
            status = row["status"]
            summary[status] = summary.get(status, 0) + 1
        return {
            "waiting_reply": summary.get("waiting_reply", 0),
            "in_progress": summary.get("in_progress", 0),
            "waiting_feedback": summary.get("waiting_feedback", 0),
            "open": summary.get("open", 0),
        }

    def list_accounts(self, *, include_disabled: bool = True) -> list[dict[str, Any]]:
        status_clause = "" if include_disabled else "AND a.status = 'active'"
        return self._life_rows(
            f"""
            SELECT a.*, d.id AS debt_id, d.current_debt_cents, d.due_date,
                   d.status AS debt_status,
                   (
                       SELECT COUNT(*) FROM transactions t
                       WHERE t.user_id = a.user_id
                         AND (t.account_id = a.id OR t.counterparty_account_id = a.id)
                         AND t.is_deleted = 0
                   ) AS transaction_count
            FROM accounts a
            LEFT JOIN debts d ON d.account_id = a.id AND d.is_deleted = 0
            WHERE a.user_id = ? AND a.is_deleted = 0 {status_clause}
            ORDER BY a.status = 'disabled', a.fund_scope, a.is_credit_account, a.name
            """,
            (self.user_id,),
        )

    def create_account(
        self,
        *,
        name: str,
        account_type: str,
        fund_scope: str = "personal",
        opening_cents: int = 0,
        credit_limit_cents: int | None = None,
        due_date: str | None = None,
        notes: str | None = None,
        include_in_available: bool = True,
        platform: str | None = None,
        institution: str | None = None,
        masked_account_no: str | None = None,
        book_id: str | None = None,
    ) -> str:
        return self.finance.create_account(
            user_id=self.user_id,
            name=name,
            account_type=account_type,
            fund_scope=fund_scope,
            opening_balance_cents=opening_cents,
            credit_limit_cents=credit_limit_cents,
            due_date=due_date,
            notes=notes,
            include_in_available=include_in_available,
            platform=platform,
            institution=institution,
            masked_account_no=masked_account_no,
            book_id=book_id,
        )

    def update_account(
        self,
        *,
        account_id: str,
        name: str,
        fund_scope: str | None = None,
        credit_limit_cents: int | None = None,
        due_date: str | None = None,
        notes: str | None = None,
        include_in_available: bool = True,
        platform: str | None = None,
        institution: str | None = None,
        masked_account_no: str | None = None,
        book_id: str | None = None,
    ) -> None:
        self.finance.update_account(
            user_id=self.user_id,
            account_id=account_id,
            name=name,
            fund_scope=fund_scope,
            credit_limit_cents=credit_limit_cents,
            due_date=due_date,
            notes=notes,
            include_in_available=include_in_available,
            platform=platform,
            institution=institution,
            masked_account_no=masked_account_no,
            book_id=book_id,
        )

    def set_account_status(self, *, account_id: str, status: str) -> None:
        self.finance.set_account_status(user_id=self.user_id, account_id=account_id, status=status)

    def delete_account(self, *, account_id: str, reason: str) -> None:
        self.finance.delete_account(user_id=self.user_id, account_id=account_id, reason=reason)

    def adjust_account_balance(
        self,
        *,
        account_id: str,
        target_balance_cents: int,
        reason: str,
        occurred_at: str | None = None,
    ) -> str:
        return self.finance.adjust_account_balance(
            user_id=self.user_id,
            account_id=account_id,
            target_balance_cents=target_balance_cents,
            occurred_at=occurred_at or utc_now_iso(),
            reason=reason,
        )

    def adjust_debt_balance(
        self,
        *,
        credit_account_id: str,
        target_debt_cents: int,
        reason: str,
        occurred_at: str | None = None,
    ) -> str:
        return self.finance.adjust_debt_balance(
            user_id=self.user_id,
            credit_account_id=credit_account_id,
            target_debt_cents=target_debt_cents,
            occurred_at=occurred_at or utc_now_iso(),
            reason=reason,
        )

    def list_transactions(self, limit: int = 1000) -> list[dict[str, Any]]:
        return self._life_rows(
            """
            SELECT t.*, a.name AS account_name, a.fund_scope AS account_fund_scope,
                   ca.name AS counterparty_name, ca.fund_scope AS counterparty_fund_scope,
                   tc.name AS category_name
            FROM transactions t
            JOIN accounts a ON t.account_id = a.id
            LEFT JOIN accounts ca ON t.counterparty_account_id = ca.id
            LEFT JOIN transaction_categories tc ON t.category_id = tc.id
            WHERE t.user_id = ? AND t.is_deleted = 0
            ORDER BY t.occurred_at DESC, t.created_at DESC
            LIMIT ?
            """,
            (self.user_id, limit),
        )

    def list_account_transactions(self, account_id: str, limit: int = 500) -> list[dict[str, Any]]:
        return [
            row for row in self.list_transactions(limit=limit)
            if row.get("account_id") == account_id or row.get("counterparty_account_id") == account_id
        ]

    def list_transaction_categories(self) -> list[dict[str, Any]]:
        return self._life_rows(
            """
            SELECT * FROM transaction_categories
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY transaction_type, sort_order, name
            """,
            (self.user_id,),
        )

    def list_budgets(self, limit: int = 24) -> list[dict[str, Any]]:
        from youth_research.application.finance_analytics import aggregate
        conn = self.life_connection_manager.connect()
        try:
            rows = [dict(r) for r in conn.execute('SELECT * FROM budgets WHERE user_id=? AND is_deleted=0 ORDER BY month_key DESC LIMIT ?',(self.user_id,limit))]
            for row in rows:
                row['spent_cents'] = aggregate(conn,self.user_id,month_key=row['month_key'],fund_scope=row['fund_scope'])[0]['spent_cents']
            return rows
        finally:
            conn.close()

    def list_savings_goals(self) -> list[dict[str, Any]]:
        return self._life_rows(
            """
            SELECT * FROM savings_goals
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY status = 'active' DESC, status = 'paused' DESC, target_date, created_at DESC
            """,
            (self.user_id,),
        )

    def create_savings_goal(
        self,
        *,
        name: str,
        target_cents: int,
        current_cents: int = 0,
        target_date: str | None = None,
        notes: str | None = None,
    ) -> str:
        return self.finance.create_savings_goal(
            user_id=self.user_id,
            name=name,
            target_cents=target_cents,
            current_cents=current_cents,
            target_date=target_date,
            notes=notes,
        )

    def update_savings_goal(
        self,
        *,
        goal_id: str,
        name: str,
        target_cents: int,
        current_cents: int,
        target_date: str | None = None,
        notes: str | None = None,
        status: str | None = None,
    ) -> None:
        self.finance.update_savings_goal(
            user_id=self.user_id,
            goal_id=goal_id,
            name=name,
            target_cents=target_cents,
            current_cents=current_cents,
            target_date=target_date,
            notes=notes,
            status=status,
        )

    def adjust_savings_goal(self, *, goal_id: str, delta_cents: int) -> None:
        self.finance.adjust_savings_goal(user_id=self.user_id, goal_id=goal_id, delta_cents=delta_cents)

    def set_savings_goal_status(self, *, goal_id: str, status: str) -> None:
        self.finance.set_savings_goal_status(user_id=self.user_id, goal_id=goal_id, status=status)

    def delete_savings_goal(self, *, goal_id: str, reason: str) -> None:
        self.finance.delete_savings_goal(user_id=self.user_id, goal_id=goal_id, reason=reason)

    def record_transfer(
        self,
        *,
        from_account_id: str,
        to_account_id: str,
        amount_cents: int,
        description: str | None = None,
        category_id: str | None = None,
        occurred_at: str | None = None,
    ) -> str:
        return self.finance.transfer(
            user_id=self.user_id,
            from_account_id=from_account_id,
            to_account_id=to_account_id,
            amount_cents=amount_cents,
            occurred_at=occurred_at or utc_now_iso(),
            description=description,
            category_id=category_id,
        )

    def record_repayment(
        self,
        *,
        cash_account_id: str,
        credit_account_id: str,
        amount_cents: int,
        description: str | None = None,
        category_id: str | None = None,
        occurred_at: str | None = None,
    ) -> str:
        return self.finance.record_credit_repayment(
            user_id=self.user_id,
            cash_account_id=cash_account_id,
            credit_account_id=credit_account_id,
            amount_cents=amount_cents,
            occurred_at=occurred_at or utc_now_iso(),
            description=description,
            category_id=category_id,
        )

    def record_credit_expense(
        self,
        *,
        credit_account_id: str,
        amount_cents: int,
        description: str | None = None,
        category_id: str | None = None,
        occurred_at: str | None = None,
        affects_budget: bool = True,
        platform: str | None = None,
    ) -> str:
        return self.finance.record_credit_expense(
            user_id=self.user_id,
            credit_account_id=credit_account_id,
            amount_cents=amount_cents,
            occurred_at=occurred_at or utc_now_iso(),
            description=description,
            platform=platform,
            category_id=category_id,
            affects_budget=affects_budget,
        )

    def set_debt_due_date(self, credit_account_id: str, due_date: str) -> str:
        return self.finance.set_debt_due_date(
            user_id=self.user_id,
            credit_account_id=credit_account_id,
            due_date=due_date,
            create_reminders=True,
        )

    def export_finance(self, output_path: Path) -> Path:
        return ExportService(self.life_connection_manager).export_csv(user_id=self.user_id, module="finance", output_path=output_path)

    def record_income(
        self,
        *,
        account_id: str,
        amount_cents: int,
        description: str | None = None,
        category_id: str | None = None,
        occurred_at: str | None = None,
        platform: str | None = None,
    ) -> str:
        return self.finance.record_income(
            user_id=self.user_id,
            account_id=account_id,
            amount_cents=amount_cents,
            occurred_at=occurred_at or utc_now_iso(),
            description=description,
            platform=platform,
            category_id=category_id,
        )

    def record_cash_expense(
        self,
        *,
        account_id: str,
        amount_cents: int,
        description: str | None = None,
        category_id: str | None = None,
        occurred_at: str | None = None,
        affects_budget: bool = True,
        platform: str | None = None,
    ) -> str:
        return self.finance.record_cash_expense(
            user_id=self.user_id,
            account_id=account_id,
            amount_cents=amount_cents,
            occurred_at=occurred_at or utc_now_iso(),
            description=description,
            platform=platform,
            category_id=category_id,
            affects_budget=affects_budget,
        )

    def update_finance_transaction(
        self,
        *,
        transaction_id: str,
        account_id: str,
        amount_cents: int,
        occurred_at: str,
        counterparty_account_id: str | None = None,
        category_id: str | None = None,
        description: str | None = None,
        affects_budget: bool = True,
        platform: str | None = None,
    ) -> None:
        self.finance.update_transaction(
            user_id=self.user_id,
            transaction_id=transaction_id,
            account_id=account_id,
            amount_cents=amount_cents,
            occurred_at=occurred_at,
            counterparty_account_id=counterparty_account_id,
            category_id=category_id,
            description=description,
            platform=platform,
            affects_budget=affects_budget,
        )

    def delete_finance_transaction(self, *, transaction_id: str, reason: str) -> None:
        self.finance.delete_transaction_with_reverse(
            user_id=self.user_id,
            transaction_id=transaction_id,
            confirm_reverse=True,
            reason=reason,
        )

    def create_or_update_budget(
        self,
        *,
        month_key: str,
        amount_cents: int,
        notes: str | None = None,
    ) -> str:
        return self.finance.create_or_update_budget(
            user_id=self.user_id,
            month_key=month_key,
            total_budget_cents=amount_cents,
            notes=notes,
        )

    def growth_goals(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        raw = self.get_setting("growth.goals", [])
        goals = [dict(item) for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
        if not include_archived:
            goals = [item for item in goals if item.get("status") != "archived"]
        return sorted(
            goals,
            key=lambda item: (
                item.get("status") == "completed",
                str(item.get("target_date") or "9999-12-31"),
                str(item.get("created_at") or ""),
            ),
        )

    def add_growth_goal(
        self,
        *,
        title: str,
        dimension: str,
        horizon: str,
        target_date: str | None = None,
        success_metric: str | None = None,
        next_action: str | None = None,
    ) -> str:
        if not title.strip():
            raise ValueError("成长目标不能为空")
        goals = self.growth_goals(include_archived=True)
        goal_id = str(uuid4())
        now = utc_now_iso()
        goals.append({
            "id": goal_id,
            "title": title.strip(),
            "dimension": dimension,
            "horizon": horizon,
            "target_date": target_date,
            "success_metric": success_metric,
            "next_action": next_action,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        })
        self.set_setting("growth.goals", goals)
        return goal_id

    def update_growth_goal(self, goal_id: str, changes: dict[str, Any]) -> None:
        goals = self.growth_goals(include_archived=True)
        found = False
        for goal in goals:
            if str(goal.get("id")) == str(goal_id):
                allowed = {
                    "title", "dimension", "horizon", "target_date",
                    "success_metric", "next_action", "status",
                }
                goal.update({key: value for key, value in changes.items() if key in allowed})
                goal["updated_at"] = utc_now_iso()
                found = True
                break
        if not found:
            raise ValueError("成长目标不存在")
        self.set_setting("growth.goals", goals)

    def create_task_from_growth_goal(self, goal_id: str) -> str:
        self.life_vault.require_unlocked()
        goal = next(
            (item for item in self.growth_goals(include_archived=True) if str(item.get("id")) == str(goal_id)),
            None,
        )
        if goal is None:
            raise ValueError("成长目标不存在")
        due_at = None
        if goal.get("target_date"):
            due_at = f"{str(goal['target_date'])[:10]}T20:00:00.000Z"
        return self.create_task(
            title=str(goal.get("next_action") or goal.get("title")),
            due_at=due_at,
            source_type="other",
            domain_scope="life_private",
            description="；".join([
                f"成长维度：{goal.get('dimension')}",
                f"长期目标：{goal.get('title')}",
                f"成功标准：{goal.get('success_metric') or '未设置'}",
            ]),
            reminder_offsets=[7, 3, 1, 0] if due_at else [],
        )

    def period_metrics(self, period_start: str, period_end: str) -> dict[str, Any]:
        start_at = f"{period_start}T00:00:00.000Z"
        end_at = f"{period_end}T23:59:59.999Z"
        state = self._life_row(
            """
            SELECT ROUND(AVG(mental_score), 1) AS mental,
                   ROUND(AVG(physical_score), 1) AS physical,
                   ROUND(AVG(sleep_score), 1) AS sleep,
                   SUM(CASE WHEN exercised = 1 THEN 1 ELSE 0 END) AS exercise_days,
                   COUNT(*) AS checkin_days
            FROM daily_state_checkins
            WHERE user_id = ? AND checkin_date BETWEEN ? AND ?
            """,
            (self.user_id, period_start, period_end),
        ) or {}
        return {
            "tasks_completed": int(self._scalar(
                "SELECT COUNT(*) FROM tasks WHERE user_id = ? AND is_deleted = 0 AND completed_at BETWEEN ? AND ?",
                (self.user_id, start_at, end_at),
            ) or 0),
            "tasks_overdue": int(self._scalar(
                """
                SELECT COUNT(*) FROM tasks
                WHERE user_id = ? AND is_deleted = 0 AND completed_at IS NULL
                  AND due_at IS NOT NULL AND due_at < ?
                """,
                (self.user_id, end_at),
            ) or 0),
            "paper_changes": int(self._scalar(
                """
                SELECT COUNT(*) FROM paper_status_history psh
                JOIN papers p ON p.id = psh.paper_id
                WHERE p.user_id = ? AND psh.changed_at BETWEEN ? AND ?
                """,
                (self.user_id, start_at, end_at),
            ) or 0),
            "experiments": int(self._scalar(
                "SELECT COUNT(*) FROM experiment_records WHERE user_id = ? AND is_deleted = 0 AND updated_at BETWEEN ? AND ?",
                (self.user_id, start_at, end_at),
            ) or 0),
            "advisor_communications": int(self._scalar(
                "SELECT COUNT(*) FROM advisor_communications WHERE user_id = ? AND is_deleted = 0 AND occurred_at BETWEEN ? AND ?",
                (self.user_id, start_at, end_at),
            ) or 0),
            "expense_cents": int(self._life_scalar(
                """
                SELECT COALESCE(SUM(amount_cents), 0) FROM transactions
                WHERE user_id = ? AND is_deleted = 0
                  AND transaction_type IN ('cash_expense', 'credit_expense')
                  AND occurred_at BETWEEN ? AND ?
                """,
                (self.user_id, start_at, end_at),
            ) or 0),
            "mental_average": state.get("mental"),
            "physical_average": state.get("physical"),
            "sleep_average": state.get("sleep"),
            "exercise_days": int(state.get("exercise_days") or 0),
            "checkin_days": int(state.get("checkin_days") or 0),
        }

    def save_structured_review(
        self,
        *,
        period_type: str,
        period_start: str,
        period_end: str,
        answers: dict[str, Any],
        selected_metric_keys: list[str],
        complete: bool,
        template_id: str | None = None,
    ) -> str:
        metrics = self.period_metrics(period_start, period_end)
        selected_metrics = {
            key: value for key, value in metrics.items() if key in selected_metric_keys
        }
        existing = self.review_for_period(period_type, period_start, period_end)
        if existing is None:
            review_id = self.points.create_review(
                user_id=self.user_id,
                period_type=period_type,
                period_start=period_start,
                period_end=period_end,
                selected_metrics=selected_metrics,
            )
        else:
            review_id = str(existing["id"])
            with self.life_connection_manager.transaction() as conn:
                conn.execute(
                    """
                    UPDATE review_records
                    SET selected_metrics_json = ?, updated_at = ?, version = version + 1
                    WHERE id = ? AND is_deleted = 0
                    """,
                    (json.dumps(selected_metrics, ensure_ascii=False), utc_now_iso(), review_id),
                )
        if template_id is not None:
            template = self._life_row(
                """
                SELECT id FROM review_templates
                WHERE id = ? AND user_id = ? AND period_type = ? AND is_deleted = 0
                """,
                (template_id, self.user_id, period_type),
            )
            if template is None:
                raise ValueError("所选复盘模板不存在或周期不匹配")
            with self.life_connection_manager.transaction() as conn:
                conn.execute(
                    """
                    UPDATE review_records
                    SET template_id = ?, updated_at = ?, version = version + 1
                    WHERE id = ? AND user_id = ? AND is_deleted = 0
                    """,
                    (template_id, utc_now_iso(), review_id, self.user_id),
                )
        self.points.save_review_answers(review_id=review_id, answers=answers, complete=complete)
        return review_id

    def list_daily_states(self, limit: int = 60) -> list[dict[str, Any]]:
        return self._life_rows(
            """
            SELECT * FROM daily_state_checkins
            WHERE user_id = ?
            ORDER BY checkin_date DESC
            LIMIT ?
            """,
            (self.user_id, limit),
        )

    def list_reviews(self, limit: int = 30) -> list[dict[str, Any]]:
        return self._life_rows(
            """
            SELECT * FROM review_records
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY period_start DESC, created_at DESC
            LIMIT ?
            """,
            (self.user_id, limit),
        )

    def list_review_templates(self) -> list[dict[str, Any]]:
        return self._life_rows(
            """
            SELECT rt.*, COUNT(rtf.id) AS field_count
            FROM review_templates rt
            LEFT JOIN review_template_fields rtf ON rtf.template_id = rt.id
            WHERE rt.user_id = ? AND rt.is_deleted = 0
            GROUP BY rt.id
            ORDER BY rt.period_type, rt.is_default DESC, rt.name
            """,
            (self.user_id,),
        )

    def review_template(self, template_id: str) -> dict[str, Any]:
        template = self._life_row(
            "SELECT * FROM review_templates WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (template_id, self.user_id),
        )
        if template is None:
            raise ValueError("复盘模板不存在")
        template["fields"] = self._life_rows(
            """
            SELECT * FROM review_template_fields
            WHERE template_id = ?
            ORDER BY sort_order, created_at
            """,
            (template_id,),
        )
        return template

    def save_review_template(
        self,
        *,
        name: str,
        period_type: str,
        fields: list[dict[str, Any]],
        template_id: str | None = None,
    ) -> str:
        if not name.strip():
            raise ValueError("模板名称不能为空")
        if period_type not in {"daily", "weekly", "monthly"}:
            raise ValueError("复盘周期无效")
        cleaned = [
            field for field in fields
            if str(field.get("prompt") or "").strip()
        ]
        if not cleaned:
            raise ValueError("复盘模板至少需要一个问题")
        now = utc_now_iso()
        target_id = template_id or str(uuid4())
        with self.life_connection_manager.transaction() as conn:
            if template_id:
                cursor = conn.execute(
                    """
                    UPDATE review_templates
                    SET name = ?, period_type = ?, updated_at = ?, version = version + 1
                    WHERE id = ? AND user_id = ? AND is_deleted = 0
                    """,
                    (name.strip(), period_type, now, template_id, self.user_id),
                )
                if cursor.rowcount == 0:
                    raise ValueError("复盘模板不存在")
                conn.execute("DELETE FROM review_template_fields WHERE template_id = ?", (template_id,))
            else:
                conn.execute(
                    """
                    INSERT INTO review_templates(
                        id, user_id, name, period_type, is_default, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 0, ?, ?)
                    """,
                    (target_id, self.user_id, name.strip(), period_type, now, now),
                )
            for index, field in enumerate(cleaned):
                field_type = str(field.get("field_type") or "long_text")
                if field_type not in {"text", "long_text", "number", "rating", "boolean", "choice"}:
                    field_type = "long_text"
                conn.execute(
                    """
                    INSERT INTO review_template_fields(
                        id, template_id, field_key, prompt, field_type, options_json,
                        is_required, sort_order, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()), target_id, f"custom_{index + 1}",
                        str(field.get("prompt") or "").strip(), field_type,
                        field.get("options_json"), int(bool(field.get("is_required"))),
                        index, now, now,
                    ),
                )
        return target_id

    def create_or_complete_today_review(self, *, completed: bool = False, note: str | None = None) -> str:
        today = date.today().isoformat()
        existing = self.review_for_period("daily", today, today)
        if existing is None:
            review_id = self.points.create_review(user_id=self.user_id, period_type="daily", period_start=today, period_end=today)
        else:
            review_id = existing["id"]
        if completed:
            self.points.save_review_answers(review_id=review_id, answers={"summary": note or "今日复盘完成"}, complete=True)
        return review_id

    def review_for_period(self, period_type: str, period_start: str, period_end: str) -> dict[str, Any] | None:
        return self._life_row(
            """
            SELECT * FROM review_records
            WHERE user_id = ? AND period_type = ? AND period_start = ? AND period_end = ? AND is_deleted = 0
            """,
            (self.user_id, period_type, period_start, period_end),
        )

    def daily_state(self, checkin_date: str) -> dict[str, Any] | None:
        return self._life_row(
            "SELECT * FROM daily_state_checkins WHERE user_id = ? AND checkin_date = ?",
            (self.user_id, checkin_date),
        )

    def upsert_daily_state(self, *, mental: int, physical: int, sleep: int, exercised: bool, notes: str | None = None) -> str:
        return self.points.upsert_daily_state(
            user_id=self.user_id,
            checkin_date=date.today().isoformat(),
            mental_score=mental,
            physical_score=physical,
            sleep_score=sleep,
            exercised=exercised,
            notes=notes,
        )

    def point_balance(self) -> Decimal:
        return units_to_decimal(self.point_account_summary().available_points)

    def completed_task_streak(self) -> int:
        rows = self._rows(
            """
            SELECT DISTINCT date(completed_at, 'localtime') AS done_date
            FROM tasks
            WHERE user_id = ? AND is_deleted = 0 AND completed_at IS NOT NULL
            ORDER BY done_date DESC
            LIMIT 120
            """,
            (self.user_id,),
        )
        dates = {date.fromisoformat(str(row["done_date"])) for row in rows if row.get("done_date")}
        cursor = date.today()
        streak = 0
        while cursor in dates:
            streak += 1
            cursor -= timedelta(days=1)
        return streak

    def countdown_items(self, limit: int = 8) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            SELECT id, '导师事项' AS category, title, report_at AS due_at, 'advisor' AS color, 'advisor' AS source
            FROM advisor_items
            WHERE user_id = ? AND is_deleted = 0 AND report_at IS NOT NULL AND status != 'completed'
            UNION ALL
            SELECT pd.id, '论文节点', pd.title, pd.due_at, 'paper', 'paper'
            FROM paper_deadlines pd JOIN papers p ON pd.paper_id = p.id
            WHERE p.user_id = ? AND pd.is_deleted = 0 AND pd.completed_at IS NULL
            UNION ALL
            SELECT id, '科研任务', title, due_at, 'research', 'task'
            FROM tasks
            WHERE user_id = ? AND is_deleted = 0 AND due_at IS NOT NULL AND completed_at IS NULL
              AND source_type IN ('research','paper')
            UNION ALL
            SELECT ce.id, CASE WHEN ce.event_type = 'meeting' THEN '会议日程' ELSE '日历事项' END,
                   ce.title, ce.start_at, 'calendar', 'calendar'
            FROM calendar_events ce
            WHERE ce.user_id = ? AND ce.is_deleted = 0 AND ce.linked_task_id IS NULL
            """, (self.user_id,) * 4,
        )
        try:
            rows.extend(self._life_rows(
                """
                SELECT d.id, '财务还款' AS category, a.name AS title,
                       d.due_date || 'T23:59:00.000Z' AS due_at, 'finance' AS color, 'finance' AS source
            FROM debts d JOIN accounts a ON d.account_id = a.id
            WHERE d.user_id = ? AND d.is_deleted = 0 AND d.current_debt_cents > 0 AND d.due_date IS NOT NULL
            """,
                (self.user_id,),
            ))
        except LifeVaultLockedError:
            pass
        if self.life_vault.status()["locked"]:
            private = self._life_private_entities()
            source_types = {"calendar": "calendar_event", "advisor": "advisor_item", "paper": "paper_deadline"}
            rows = [row for row in rows if row["source"] != "finance"
                    and (source_types.get(row["source"], row["source"]), row["id"]) not in private]
        today = date.today()
        rows.extend(self.custom_countdowns())
        for row in rows:
            due = _date_from_iso(row.get("due_at") or row.get("due_date"))
            row["due_date"] = None if due is None else due.isoformat()
            row["days_left"] = None if due is None else (due - today).days
            row["risk"] = _risk_label(row.get("days_left"))
        rows.sort(key=_countdown_sort_key)
        return rows[:limit]

    def upcoming_countdowns(self, limit: int = 8):
        return self.countdown_items(limit)

    def list_in_app_notifications(self, limit: int = 50) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            rows = conn.execute(
                """
                SELECT r.id AS reminder_id, r.entity_type, r.entity_id, r.remind_at,
                       COALESCE(r.title_template, t.title, c.title, d.title, a.title, '提醒') AS title,
                       COALESCE(r.body_template, '') AS body,
                       julianday(r.remind_at) <= julianday(?) AS is_due,
                       COALESCE((SELECT l.status FROM reminder_logs l
                                 WHERE l.reminder_id = r.id AND l.scheduled_at = r.remind_at
                                   AND l.status IN ('sent', 'failed')
                                 ORDER BY l.created_at DESC, l.id DESC LIMIT 1), 'pending') AS status
                FROM reminders r
                LEFT JOIN tasks t ON r.entity_type = 'task' AND t.id = r.entity_id
                    AND t.user_id = r.user_id AND t.is_deleted = 0
                LEFT JOIN calendar_events c ON r.entity_type = 'calendar_event' AND c.id = r.entity_id
                    AND c.user_id = r.user_id AND c.is_deleted = 0
                LEFT JOIN paper_deadlines d ON r.entity_type = 'paper_deadline' AND d.id = r.entity_id
                    AND d.is_deleted = 0
                    AND EXISTS (SELECT 1 FROM papers p WHERE p.id = d.paper_id
                                AND p.user_id = r.user_id AND p.is_deleted = 0)
                LEFT JOIN advisor_items a ON r.entity_type = 'advisor_item' AND a.id = r.entity_id
                    AND a.user_id = r.user_id AND a.is_deleted = 0
                WHERE r.user_id = ? AND r.is_deleted = 0 AND r.is_enabled = 1
                  AND (t.id IS NOT NULL OR c.id IS NOT NULL OR d.id IS NOT NULL OR a.id IS NOT NULL)
                ORDER BY julianday(r.remind_at), r.id LIMIT ?
                """, (utc_now_iso(), self.user_id, max(0, min(int(limit), 500))),
            ).fetchall()
        status = self.life_vault.status()
        private = self._life_private_entities() if status["locked"] else set()
        items = [dict(row, is_due=bool(row["is_due"])) for row in rows
                 if (row["entity_type"], row["entity_id"]) not in private]
        # The OS background worker reads the base database only. Life reminders
        # are available in-app exclusively through the unlocked vault.
        if status["enabled"] and not status["locked"]:
            conn = self.life_vault.require_unlocked()
            items.extend(dict(row, is_due=bool(row["is_due"])) for row in conn.execute(
                """SELECT r.id AS reminder_id, r.entity_type, r.entity_id, r.remind_at,
                          COALESCE(r.title_template, '提醒') AS title,
                          COALESCE(r.body_template, '') AS body,
                          julianday(r.remind_at) <= julianday(?) AS is_due,
                          COALESCE((SELECT l.status FROM main.reminder_logs l
                                    WHERE l.reminder_id=r.id AND l.scheduled_at=r.remind_at
                                      AND l.status IN ('sent','failed')
                                    ORDER BY l.created_at DESC, l.id DESC LIMIT 1), 'pending') AS status
                   FROM main.reminders r
                   WHERE r.user_id=? AND r.is_deleted=0 AND r.is_enabled=1""",
                (utc_now_iso(), self.user_id),
            ))
        items.sort(key=lambda row: (_parse_iso_datetime(row["remind_at"]), row["reminder_id"]))
        return {"items": items[:max(0, min(int(limit), 500))]}

    def _visible_rows(self, entity_type, rows):
        if not self.life_vault.status()["locked"]:
            return rows
        private = self._life_private_entities()
        return [row for row in rows if (entity_type, row["id"]) not in private
                and ("research_project", row.get("project_id")) not in private
                and row.get("data_classification") != "life_private"
                and ("task", row.get("linked_task_id")) not in private]

    def _guard_private_write(self, entity_type, entity_id):
        if (entity_type, entity_id) in self._locked_private_entities():
            raise LifeVaultLockedError("Life vault is locked; private records cannot be changed")
        if entity_id is not None:
            self.life_vault.stores_private_content(entity_type, entity_id, writing=True)

    def _locked_private_entities(self):
        return self._life_private_entities() if self.life_vault.status()["locked"] else set()

    def _life_private_entities(self):
        with self.connection_manager.read_connection() as conn:
            private = private_entity_ids(conn, self.user_id)
            if self.life_vault.status()["locked"]:
                private.update(excluded_attachment_parents(conn, include_missing=True))
                private = private_search_entities(conn, private)
            private.update(("research_asset", row[0]) for row in conn.execute(
                "SELECT id FROM research_assets WHERE user_id=? AND data_classification=?",
                (self.user_id, "life_private"),
            ))
        if self.life_vault.status()["unlocked"]:
            private.update(private_entity_ids(self.life_vault.require_unlocked(), self.user_id))
        return private

    def dismiss_in_app_notification(self, reminder_id: str) -> dict[str, bool]:
        with self.connection_manager.transaction() as conn:
            updated = conn.execute(
                """UPDATE reminders SET is_enabled = 0, updated_at = ?, version = version + 1
                   WHERE id = ? AND user_id = ? AND is_deleted = 0""",
                (utc_now_iso(), reminder_id, self.user_id),
            )
            if updated.rowcount != 1:
                raise ValidationError("提醒记录不存在")
        return {"dismissed": True}

    def get_setting(self, key: str, default: Any = None) -> Any:
        reader = self._life_row if key == "growth.goals" else self._row
        try:
            row = reader(
                "SELECT setting_value_json FROM app_settings WHERE user_id = ? AND setting_key = ?",
                (self.user_id, key),
            )
        except LifeVaultLockedError:
            return []
        if row is None or row.get("setting_value_json") is None:
            return default
        try:
            return json.loads(str(row["setting_value_json"]))
        except (TypeError, json.JSONDecodeError):
            return default

    def set_setting(self, key: str, value: Any) -> None:
        manager = self.life_connection_manager if key == "growth.goals" else self.connection_manager
        with manager.transaction() as conn:
            now = utc_now_iso()
            existing = conn.execute(
                "SELECT id FROM app_settings WHERE user_id = ? AND setting_key = ?",
                (self.user_id, key),
            ).fetchone()
            payload = json.dumps(value, ensure_ascii=False)
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO app_settings(id, user_id, setting_key, setting_value_json, scope, updated_at)
                    VALUES (?, ?, ?, ?, 'user', ?)
                    """,
                    (str(uuid4()), self.user_id, key, payload, now),
                )
            else:
                conn.execute(
                    "UPDATE app_settings SET setting_value_json = ?, updated_at = ? WHERE id = ?",
                    (payload, now, existing["id"]),
                )

    def home_card_keys(self) -> list[str]:
        value = self.get_setting(
            "home.visible_cards",
            ["tasks", "research", "papers", "finance", "state", "review"],
        )
        return [str(item) for item in value] if isinstance(value, list) else []

    def save_home_card_keys(self, keys: list[str]) -> None:
        self.set_setting("home.visible_cards", list(dict.fromkeys(keys)))

    def custom_countdowns(self) -> list[dict[str, Any]]:
        value = self.get_setting("home.custom_countdowns", [])
        today = date.today()
        items: list[dict[str, Any]] = []
        for raw in value if isinstance(value, list) else []:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            due = _date_from_iso(item.get("due_at"))
            item["days_left"] = None if due is None else (due - today).days
            item["risk"] = _risk_label(item.get("days_left"))
            item["source"] = "custom"
            item["color"] = "custom"
            item.setdefault("category", "自定义")
            items.append(item)
        return items

    def add_custom_countdown(self, *, title: str, due_at: str, category: str = "自定义") -> str:
        return self.save_custom_countdown(title=title, due_at=due_at, category=category)

    def save_custom_countdown(self, *, title: str, due_at: str,
                              countdown_id: str | None = None, category: str = "自定义") -> str:
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            raise ValueError("倒计时名称需为 1–80 个字符")
        if not isinstance(due_at, str) or (due := _date_from_iso(due_at)) is None:
            raise ValueError("请选择有效的目标日期")
        if not 1900 <= due.year <= 2100:
            raise ValueError("目标日期需在 1900–2100 年之间")
        if not isinstance(category, str) or len(category.strip()) > 80:
            raise ValueError("倒计时分类无效")
        if countdown_id is not None and (not isinstance(countdown_id, str) or not countdown_id.strip()):
            raise ValueError("倒计时编号无效")
        item_id = countdown_id or str(uuid4())

        def change(items):
            if countdown_id is None:
                if len(items) >= 200:
                    raise ValueError("最多保存 200 个倒计时，请先整理已有内容")
                items.append(dict(id=item_id, title=title.strip(), due_at=due.isoformat(),
                                  category=category.strip() or "自定义"))
                return
            for item in items:
                if isinstance(item, dict) and item.get("id") == countdown_id:
                    item.update(title=title.strip(), due_at=due.isoformat())
                    return
            raise ValueError("倒计时不存在或不属于当前用户，请刷新后重试")

        self._mutate_custom_countdowns(change)
        return item_id

    def delete_custom_countdown(self, countdown_id: str) -> None:
        if not isinstance(countdown_id, str) or not countdown_id.strip():
            raise ValueError("倒计时编号无效")

        def change(items):
            found = next((i for i, item in enumerate(items)
                          if isinstance(item, dict) and item.get("id") == countdown_id), None)
            if found is None:
                raise ValueError("倒计时不存在或不属于当前用户，请刷新后重试")
            items.pop(found)

        self._mutate_custom_countdowns(change)

    def _mutate_custom_countdowns(self, change) -> None:
        # Serialize read-modify-write so two windows adding different countdowns
        # cannot overwrite one another's JSON settings. Scope is always this user.
        conn = self.connection_manager.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT id, setting_value_json FROM app_settings "
                               "WHERE user_id = ? AND setting_key = 'home.custom_countdowns'",
                               (self.user_id,)).fetchone()
            try:
                items = [] if row is None else json.loads(row["setting_value_json"])
            except (TypeError, ValueError) as exc:
                raise ValueError("已有倒计时数据无法读取，请先备份检查；未覆盖原数据") from exc
            if not isinstance(items, list):
                raise ValueError("已有倒计时数据格式异常；未覆盖原数据")
            change(items)
            payload = json.dumps(items, ensure_ascii=False)
            if row is None:
                conn.execute("INSERT INTO app_settings(id,user_id,setting_key,setting_value_json,scope,updated_at) "
                             "VALUES (?,?,'home.custom_countdowns',?,'user',?)",
                             (str(uuid4()), self.user_id, payload, utc_now_iso()))
            else:
                conn.execute("UPDATE app_settings SET setting_value_json = ?, updated_at = ? "
                             "WHERE id = ? AND user_id = ?",
                             (payload, utc_now_iso(), row["id"], self.user_id))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def add_entity_attachment(
        self,
        *,
        entity_type: str,
        entity_id: str,
        source_path: str,
        managed_copy: bool = True,
        role: str | None = None,
        domain_scope: str | None = None,
    ) -> str:
        return self.common.add_attachment(
            user_id=self.user_id,
            source_path=Path(source_path),
            storage_mode="managed_copy" if managed_copy else "reference",
            domain_scope=domain_scope,
            entity_type=entity_type,
            entity_id=entity_id,
            link_role=role,
        )

    def list_entity_attachments(self, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
        if self.life_vault.status()["locked"] and (entity_type, entity_id) in self._life_private_entities():
            return []
        sql = """
            SELECT a.*, al.link_role
            FROM attachment_links al
            JOIN attachments a ON a.id = al.attachment_id AND a.is_deleted = 0
            WHERE al.entity_type = ? AND al.entity_id = ? AND a.user_id = ?
            ORDER BY a.updated_at DESC
            """
        params = (entity_type, entity_id, self.user_id)
        rows = self._content_rows(sql, params, ("attachments", "attachment_links"))
        rows.sort(key=lambda row: row["updated_at"], reverse=True)
        return self._visible_rows("attachment", rows)

    def list_tag_groups(self) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT tg.*, COUNT(t.id) AS tag_count
            FROM tag_groups tg
            LEFT JOIN tags t ON t.group_id = tg.id AND t.is_deleted = 0
            WHERE tg.user_id = ? AND tg.is_deleted = 0
            GROUP BY tg.id
            ORDER BY tg.sort_order, tg.name
            """,
            (self.user_id,),
        )

    def create_tag_group(
        self,
        name: str,
        *,
        color_hex: str | None = None,
        description: str | None = None,
    ) -> str:
        return self.common.create_tag_group(
            user_id=self.user_id,
            name=name,
            color_hex=color_hex,
            description=description,
        )

    def list_tags(self) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT t.*, tg.name AS group_name, COUNT(tr.id) AS relation_count
            FROM tags t
            LEFT JOIN tag_groups tg ON tg.id = t.group_id AND tg.is_deleted = 0
            LEFT JOIN tag_relations tr ON tr.tag_id = t.id
            WHERE t.user_id = ? AND t.is_deleted = 0
            GROUP BY t.id
            ORDER BY COALESCE(tg.sort_order, 9999), COALESCE(tg.name, ''), t.name
            """,
            (self.user_id,),
        )

    def create_tag(
        self,
        name: str,
        *,
        group_id: str | None = None,
        color_hex: str | None = None,
        description: str | None = None,
    ) -> str:
        return self.common.create_tag(
            user_id=self.user_id,
            name=name,
            group_id=group_id,
            color_hex=color_hex,
            description=description,
        )

    def update_tag(self, tag_id: str, changes: dict[str, Any]) -> None:
        tag = self._row(
            "SELECT * FROM tags WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (tag_id, self.user_id),
        )
        if tag is None:
            raise ValueError("标签不存在")
        self.common.update_tag(
            user_id=self.user_id,
            tag_id=tag_id,
            changes=changes,
            expected_version=int(tag["version"]),
        )

    def rename_tag(self, tag_id: str, name: str) -> dict[str, Any]:
        return self.common.rename_tag(user_id=self.user_id, tag_id=tag_id, name=name)

    def delete_tag(self, tag_id: str) -> None:
        self.common.delete_tag(user_id=self.user_id, tag_id=tag_id)

    def tags_for_entity(self, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
        actor = self._actor_user_id()
        if actor is not None:
            self._require_owned(entity_type, entity_id)
        read = self._life_rows if self.life_vault.stores_private_content(entity_type, entity_id) else self._rows
        return read(
            """
            SELECT t.* FROM tag_relations tr
            JOIN tags t ON t.id = tr.tag_id AND t.is_deleted = 0
            WHERE tr.entity_type = ? AND tr.entity_id = ? AND (? IS NULL OR t.user_id = ?)
            ORDER BY t.name
            """,
            (entity_type, entity_id, actor, actor),
        )

    def set_entity_tags(self, entity_type: str, entity_id: str, tag_ids: list[str]) -> None:
        supported = {
            "task", "calendar_event", "research_project", "research_asset",
            "literature_item", "paper", "advisor_item", "review_record", "attachment", "reading_note",
        }
        if entity_type not in supported:
            raise ValueError("该对象暂不支持标签")
        self._require_owned(entity_type, entity_id)
        for tag_id in tag_ids:
            self._require_owned("tag", tag_id)
        private_tag = False
        if self.life_vault.status()["enabled"]:
            tags = {row["id"]: row for row in self.list_tags()}
            if any(tag_id not in tags for tag_id in tag_ids):
                raise ValueError("标签不存在")
            from .life_vault_service import PRIVATE_CONTENT
            private_tag = any(tags[tag_id]["name"].lower() == "life_private" for tag_id in tag_ids)
            if self.life_vault.status()["locked"] and (
                private_tag or (entity_type, entity_id) in self._life_private_entities()
            ):
                raise LifeVaultLockedError("生活域已锁定，禁止在锁定状态下变更私密标签")
            if entity_type in PRIVATE_CONTENT and (
                private_tag or self.life_vault.stores_private_content(entity_type, entity_id, writing=True)
            ):
                self.life_vault.migrate_private_entity(entity_type, entity_id, tag_ids=list(dict.fromkeys(tag_ids)),
                                                       replace_tags=True)
                return
        with self.connection_manager.transaction() as conn:
            if entity_type == "reading_note":
                from youth_research.application.common_service import ensure_reading_note_tags
                ensure_reading_note_tags(conn)
            conn.execute(
                "DELETE FROM tag_relations WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            )
            for tag_id in dict.fromkeys(tag_ids):
                owned = conn.execute(
                    "SELECT 1 FROM tags WHERE id = ? AND user_id = ? AND is_deleted = 0",
                    (tag_id, self.user_id),
                ).fetchone()
                if owned is None:
                    raise ValueError("标签不存在")
                conn.execute(
                    """
                    INSERT INTO tag_relations(id, tag_id, entity_type, entity_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (str(uuid4()), tag_id, entity_type, entity_id, utc_now_iso()),
                )

            if private_tag:
                from .life_vault_service import scrub_private_references

                scrub_private_references(conn, {(entity_type, entity_id)}, private_only=True)
                if entity_type in {"literature_item", "research_project"}:
                    draft_paths = self.life_vault.clean_private_drafts(conn, {(entity_type, entity_id)})
        if private_tag and entity_type in {"literature_item", "research_project"}:
            self.life_vault.finish_private_draft_cleanup(draft_paths)

    def list_attachments(self, limit: int = 1000) -> list[dict[str, Any]]:
        rows = self._content_rows(
            """
            SELECT a.*, COUNT(al.id) AS link_count,
                   GROUP_CONCAT(DISTINCT al.entity_type) AS linked_types
            FROM attachments a
            LEFT JOIN attachment_links al ON al.attachment_id = a.id
            WHERE a.user_id = ? AND a.is_deleted = 0
            GROUP BY a.id
            ORDER BY a.updated_at DESC
            """,
            (self.user_id,),
            ("attachments", "attachment_links"),
        )
        rows.sort(key=lambda row: (row["updated_at"], row["id"]), reverse=True)
        return self._visible_rows("attachment", rows if limit < 0 else rows[:limit])

    def add_attachment(
        self,
        source_path: Path,
        *,
        managed_copy: bool = False,
        category: str | None = None,
        domain_scope: str | None = None,
        notes: str | None = None,
    ) -> str:
        return self.common.add_attachment(
            user_id=self.user_id,
            source_path=source_path,
            storage_mode="managed_copy" if managed_copy else "reference",
            category=category,
            domain_scope=domain_scope,
            notes=notes,
        )

    def _require_attachment_actor(self, user_id):
        from .auth_security_service import AuthorizationError

        if user_id is not None and user_id != self.user_id:
            raise AuthorizationError()

    def verify_attachment(self, attachment_id: str, user_id: str | None = None) -> str:
        self._require_attachment_actor(user_id)
        return self.common.verify_attachment(attachment_id=attachment_id, user_id=self.user_id)

    def open_attachment(self, attachment_id: str, user_id: str | None = None) -> dict[str, Any]:
        return self.preview_attachment(attachment_id, user_id=user_id)

    def preview_attachment(self, attachment_id: str, user_id: str | None = None) -> dict[str, Any]:
        self._require_attachment_actor(user_id)
        preview = self.common.open_attachment(attachment_id=attachment_id, user_id=self.user_id)
        return {
            "preview_type": preview.preview_type,
            "path": preview.path,
            "text": preview.text,
            "mime_type": preview.mime_type,
        }

    def update_attachment_category(self, attachment_id: str, category: str | None) -> None:
        actor = self._actor_user_id()
        if actor is not None:
            self._require_owned("attachment", attachment_id)
        updated = self.common.bulk_update_attachment_category(
            attachment_ids=[attachment_id], user_id=actor,
            category=category,
        )
        if not updated:
            raise ValidationError("Attachment not found")

    def soft_delete_attachment(self, attachment_id: str) -> None:
        now = utc_now_iso()
        with self.common.attachment_manager(attachment_id).transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE attachments
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND user_id = ? AND is_deleted = 0
                """,
                (now, now, attachment_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("附件不存在")

    def service_status(self) -> dict[str, Any] | None:
        return self._row("SELECT * FROM service_status WHERE service_name = 'YouthResearchReminder'")

    def create_backup(self, scope=None) -> Path:
        if scope is None:
            scope = "research" if self.life_vault.status()["enabled"] else "full_legacy"
        return self.backups.create_backup(user_id=self.user_id, scope=scope)

    def list_backups(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            SELECT * FROM backup_records
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (self.user_id, limit),
        )

        if self.life_vault.status()["locked"]:
            from .life_vault_service import locked_private_reference_matcher, sanitized_backup_record

            with self.connection_manager.read_connection() as conn:
                matches = locked_private_reference_matcher(conn, self.user_id)
            rows = [cleaned for row in rows if (cleaned := sanitized_backup_record(row, matches)) is not None]
        return rows

    def validate_backup(self, backup_path: Path) -> dict[str, Any]:
        result = self.backups.validate_backup(backup_path)
        return {"valid": result.valid, "errors": list(result.errors), "manifest": result.manifest}

    def restore_backup(self, backup_path: Path) -> Path:
        self.life_vault.lock()
        result = self.backups.restore_backup(user_id=self.user_id, backup_path=backup_path)
        return result.restored_database_path

    def export_module(self, module: str, output_path: Path) -> Path:
        exports = ExportService(self.life_connection_manager) if module in {"finance", "review"} else self.exports
        if output_path.suffix.lower() == ".xlsx":
            return exports.export_xlsx(user_id=self.user_id, module=module, output_path=output_path)
        return exports.export_csv(user_id=self.user_id, module=module, output_path=output_path)

    def list_operation_logs(self, limit: int = 300) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            SELECT * FROM operation_logs
            WHERE user_id = ?
            ORDER BY occurred_at DESC
            LIMIT ?
            """,
            (self.user_id, limit),
        )
        if self.life_vault.status()["locked"]:
            from .life_vault_service import locked_private_reference_matcher

            with self.connection_manager.read_connection() as conn:
                matches = locked_private_reference_matcher(conn, self.user_id)
            rows = [row for row in rows if not matches(row)]
        return rows

    def record_submission_round(self, *, paper_id: str, **values: Any) -> str:
        self._guard_private_write("paper", paper_id)
        self._require_owned("paper", paper_id)
        return self.research.record_submission_round(paper_id=paper_id, **values)

    def undo_last_operation(self) -> str:
        operation = self._row(
            """
            SELECT * FROM operation_logs
            WHERE user_id = ? AND is_undoable = 1 AND is_undone = 0
              AND module_name = 'common'
              AND entity_type IN ('tag', 'attachment')
            ORDER BY occurred_at DESC
            LIMIT 1
            """,
            (self.user_id,),
        )
        if operation is None and self.life_vault.status()["locked"]:
            operation = self._row(
                "SELECT id FROM operation_logs WHERE user_id=? AND module_name='common' "
                "AND entity_type='tag' AND is_undoable=0 AND is_undone=0 AND after_json=? "
                "ORDER BY occurred_at DESC LIMIT 1",
                (self.user_id, json.dumps({"name": "life_private"})),
            )
        if operation is None:
            raise ValueError("当前没有可撤销的操作")
        self.common.undo_operation(operation_id=str(operation["id"]))
        return f"{operation.get('module_name')} · {operation.get('action_type')}"


    def list_deleted_items(self) -> list[dict[str, Any]]:
        definitions = [
            ("task", "tasks", "title"),
            ("calendar_event", "calendar_events", "title"),
            ("research_project", "research_projects", "name"),
            ("research_asset", "research_assets", "name"),
            ("literature_item", "literature_items", "title"),
            ("paper", "papers", "title"),
            ("advisor_item", "advisor_items", "title"),
        ]
        typed_rows: list[dict[str, Any]] = []
        for entity_type, table, label_column in definitions:
            for row in self._rows(
                f"SELECT id, {label_column} AS display_name, deleted_at FROM {table} "
                "WHERE user_id = ? AND is_deleted = 1 ORDER BY deleted_at DESC",
                (self.user_id,),
            ):
                row["entity_type"] = entity_type
                row["item_key"] = f"direct:{entity_type}:{row['id']}"
                typed_rows.append(row)
        if self.life_vault.status()["locked"]:
            private = self._life_private_entities()
            typed_rows = [row for row in typed_rows if (row["entity_type"], row["id"]) not in private]
        return sorted(typed_rows, key=lambda row: str(row.get("deleted_at") or ""), reverse=True)

    def restore_deleted_item(self, item_key: str) -> None:
        _prefix, entity_type, entity_id = item_key.split(":", 2)
        self._guard_private_write(entity_type, entity_id)
        tables = {
            "task": "tasks", "calendar_event": "calendar_events",
            "research_project": "research_projects", "research_asset": "research_assets",
            "literature_item": "literature_items", "paper": "papers", "advisor_item": "advisor_items",
        }
        table = tables.get(entity_type)
        if table is None:
            raise ValueError("删除项类型不支持恢复")
        with self.connection_manager.transaction() as conn:
            from .resource_ownership import require_owned

            require_owned(conn, self.user_id, entity_type, entity_id, vault=self.life_vault, deleted=True)
            cursor = conn.execute(
                f"""
                UPDATE {table}
                SET is_deleted = 0, deleted_at = NULL, updated_at = ?, version = version + 1
                WHERE id = ? AND user_id = ? AND is_deleted = 1
                """,
                (utc_now_iso(), entity_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("删除项不存在或已恢复")

    def permanently_delete_item(self, item_key: str, confirm_text: str) -> None:
        if confirm_text != "永久删除":
            raise ValueError("请输入“永久删除”进行确认")
        _prefix, entity_type, entity_id = item_key.split(":", 2)
        self._guard_private_write(entity_type, entity_id)
        tables = {
            "task": "tasks", "calendar_event": "calendar_events",
            "research_project": "research_projects", "research_asset": "research_assets",
            "literature_item": "literature_items", "paper": "papers", "advisor_item": "advisor_items",
        }
        table = tables.get(entity_type)
        if table is None:
            raise ValueError("删除项类型不支持永久删除")
        with self.connection_manager.transaction() as conn:
            from .resource_ownership import require_owned

            require_owned(conn, self.user_id, entity_type, entity_id, vault=self.life_vault, deleted=True)
            cursor = conn.execute(
                f"DELETE FROM {table} WHERE id = ? AND user_id = ? AND is_deleted = 1",
                (entity_id, self.user_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("删除项不存在或尚未进入回收状态")

    def search(
        self,
        query: str,
        limit: int = 30,
        entity_types: list[str] | None = None,
    ) -> list[SearchResult]:
        if not query.strip():
            return []
        self.common.rebuild_search_index(user_id=self.user_id)
        results = self.common.search(
            user_id=self.user_id,
            query=query,
            entity_types=entity_types,
            limit=limit,
        )

        remaining = limit - len(results)
        try:
            if remaining > 0 and self.life_vault.status()["unlocked"]:
                from youth_research.application.common_service import _snippet
                specs = (
                    ("task", "main.tasks", "title", "description"),
                    ("calendar_event", "main.calendar_events", "title", "description"),
                    ("reading_note", "main.reading_notes", "title", "markdown_text"),
                    ("reminder", "main.reminders", "title_template", "body_template"),
                    ("transaction", "transactions", "transaction_type", "description"),
                    ("review_record", "review_records", "period_type", "answers_json"),
                )
                for kind, table, title, body in specs:
                    if remaining <= 0 or (entity_types and kind not in entity_types):
                        continue
                    rows = self._life_rows(
                        f"SELECT id, {title} title, {body} body FROM {table} "
                        f"WHERE user_id=? AND is_deleted=0 AND instr(lower(COALESCE({title},'') || ' ' || COALESCE({body},'')), lower(?))>0 ORDER BY id LIMIT ?",
                        (self.user_id, query, remaining),
                    )
                    results.extend(SearchResult(kind, row["id"], row["title"], _snippet(row["body"] or row["title"] or "", query))
                                   for row in rows)
                    remaining -= len(rows)
                if remaining > 0 and (not entity_types or "attachment" in entity_types):
                    needle = query.casefold()
                    attachments = self._life_rows(
                        "SELECT id,display_name,notes,managed_path FROM main.attachments "
                        "WHERE user_id=? AND is_deleted=0 ORDER BY id", (self.user_id,),
                    )
                    for row in attachments:
                        title, body = row["display_name"], row["notes"] or ""
                        if needle not in (title + " " + body).casefold():
                            path = self.life_vault.life_dir / "private_files" / f'{row["id"]}.enc'
                            if not row["managed_path"] or not path.is_file():
                                continue
                            raw = self.life_vault.read_private_attachment_bytes(row["id"])
                            try:
                                body = raw.decode("utf-8")
                            except UnicodeDecodeError:
                                continue
                            if "\x00" in body or needle not in body.casefold():
                                continue
                        results.append(SearchResult("attachment", row["id"], title, _snippet(body or title, query)))
                        remaining -= 1
                        if remaining == 0:
                            break
        except LifeVaultLockedError:
            return [row for row in results if row.entity_type not in {"transaction", "review_record"}]
        return results

    def _content_rows(self, sql, params, private_tables):
        rows = {row["id"]: row for row in self._rows(sql, params)}
        if self.life_vault.status()["unlocked"]:
            sql = re.sub(r"\b(FROM|JOIN) (\w+)", lambda match:
                         f"{match[1]} {'main' if match[2] in private_tables else 'research'}.{match[2]}", sql)
            rows.update((row["id"], row) for row in self._life_rows(sql, params))
        return list(rows.values())

    def _life_rows(self, sql, params=()):
        with self.life_connection_manager.read_connection() as conn:
            return [dict(row) for row in conn.execute(sql, params)]

    def _life_row(self, sql, params=()):
        with self.life_connection_manager.read_connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def _life_scalar(self, sql, params=()):
        with self.life_connection_manager.read_connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return row[0] if row is not None else None

    def _row(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.connection_manager.read_connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return None if row is None else dict(row)

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connection_manager.read_connection() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def _scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        with self.connection_manager.read_connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return None if row is None else row[0]



def _reminder_times(due_at: str | None, offsets: list[int]) -> list[str]:
    if not due_at:
        return []
    value = _parse_iso_datetime(due_at)
    return [
        (value - timedelta(days=int(offset))).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        for offset in offsets
    ]


def _parse_iso_datetime(value: str) -> datetime:
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _next_recurrence_iso(value: Any, frequency: str, interval_value: int = 1) -> str | None:
    if not value:
        return None
    # Recur on the user's calendar (including workdays and month ends).
    current = _parse_iso_datetime(str(value)).astimezone().replace(tzinfo=None)
    interval_value = max(1, int(interval_value))
    if frequency == "daily":
        result = current + timedelta(days=interval_value)
    elif frequency == "workdays":
        result = current
        remaining = interval_value
        while remaining:
            result += timedelta(days=1)
            if result.weekday() < 5:
                remaining -= 1
    elif frequency == "weekly":
        result = current + timedelta(weeks=interval_value)
    elif frequency == "monthly":
        month_index = current.month - 1 + interval_value
        year = current.year + month_index // 12
        month = month_index % 12 + 1
        from calendar import monthrange
        result = current.replace(year=year, month=month, day=min(current.day, monthrange(year, month)[1]))
    elif frequency == "yearly":
        year = current.year + interval_value
        try:
            result = current.replace(year=year)
        except ValueError:
            result = current.replace(year=year, month=2, day=28)
    else:
        result = current + timedelta(days=interval_value)
    return result.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

def _start_of_day(value: date) -> str:
    return datetime.combine(value, time.min).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _weekday_name(value: date) -> str:
    names = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    return names[value.weekday()]


def _date_from_iso(value: Any) -> date | None:
    if not value:
        return None
    try:
        if len(str(value)) == 10:
            return date.fromisoformat(str(value))
        return _parse_iso_datetime(str(value)).astimezone().date()
    except ValueError:
        return None


def _countdown_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
    raw_days = item.get("days_left")
    if raw_days is None:
        return (5, 0, str(item.get("due_at") or ""))
    days = int(raw_days)
    if days < 0:
        bucket = 0
    elif days <= 1:
        bucket = 1
    elif days <= 3:
        bucket = 2
    elif days <= 7:
        bucket = 3
    else:
        bucket = 4
    return (bucket, days, str(item.get("due_at") or ""))


def _risk_label(days_left: int | None) -> str:
    if days_left is None:
        return "未知"
    if days_left < 0:
        return "已逾期"
    if days_left <= 3:
        return "高风险"
    if days_left <= 10:
        return "中风险"
    return "正常"


def _level_name(points: int) -> str:
    if points >= 2000:
        return "Lv.5 学术新星"
    if points >= 1000:
        return "Lv.4 稳定推进"
    if points >= 500:
        return "Lv.3 形成节奏"
    if points >= 100:
        return "Lv.2 开始积累"
    return "Lv.1 新手上路"


