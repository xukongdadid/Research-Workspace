"""Canonical daily-review orchestration. No module copies or ledger writes.

All mutations, including existing task/points/event services, share one SQLite
write transaction. The borrowed connections support UnitOfWork's explicit BEGIN
using savepoints, and cannot commit or close the outer transaction.
"""
from __future__ import annotations

import json
import re
from contextlib import contextmanager, nullcontext
from copy import copy
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from youth_research.application.life_vault_service import daily_review_research_writes
from youth_research.application.points_review_service import PointsReviewService
from youth_research.application.review_service import ReviewService, _finance_summary
from youth_research.application.task_calendar_service import TaskCalendarService, ValidationError
from youth_research.application.task_completion_reversal_service import TaskCompletionReversalService
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.repositories import OptimisticLockError


class _BorrowedConnection:
    def __init__(self, connection, *, attached_research=False):
        self._connection = connection
        self._attached_research = attached_research
        self._savepoints: list[str] = []

    def execute(self, sql, parameters=()):
        if sql.strip().rstrip(";").upper() in {"BEGIN", "BEGIN IMMEDIATE", "BEGIN DEFERRED"}:
            name = "daily_review_" + uuid4().hex
            cursor = self._connection.execute(f"SAVEPOINT {name}")
            self._savepoints.append(name)
            return cursor
        if self._attached_research:
            sql = re.sub(
                r"\b(FROM|JOIN|UPDATE|INTO) (tasks|calendar_events|task_dependencies|tags|tag_relations)\b",
                r"\1 research.\2", sql, flags=re.IGNORECASE,
            )
        return self._connection.execute(sql, parameters)

    def commit(self):
        if self._savepoints:
            self._connection.execute(f"RELEASE SAVEPOINT {self._savepoints.pop()}")

    def rollback(self):
        if self._savepoints:
            name = self._savepoints.pop()
            self._connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
            self._connection.execute(f"RELEASE SAVEPOINT {name}")

    def close(self):
        # Read-only service helpers routinely close borrowed connections.
        pass

    def __getattr__(self, name):
        return getattr(self._connection, name)


class _BoundManager:
    def __init__(self, connection, *, attached_research=False):
        self._connection = connection
        self._attached_research = attached_research

    @contextmanager
    def read_connection(self):
        yield self.connect()

    def connect(self):
        return _BorrowedConnection(self._connection, attached_research=self._attached_research)

    @contextmanager
    def transaction(self):
        conn = self.connect()
        conn.execute("BEGIN")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


class _ReviewPointsService(PointsReviewService):
    def _task_reward_already_paid(self, conn, task_id):
        # A revoked award is not a paid completion. Keep all normal point rules,
        # while allowing complete -> reopen -> complete -> reopen in this flow.
        return conn.execute(
            "SELECT 1 FROM point_transactions p WHERE p.task_id = ? "
            "AND p.transaction_type IN ('task_reward', 'periodic_task_reward') "
            "AND NOT EXISTS (SELECT 1 FROM task_completion_revisions r "
            "WHERE r.point_award_transaction_id = p.id AND r.action_type = 'reopened' "
            "AND r.completion_record_status = 'revoked') LIMIT 1", (task_id,),
        ).fetchone() is not None


class DailyReviewWorkbench:
    def __init__(self, service: WorkbenchUiService):
        self.service = service
        self.connection_manager = service.life_connection_manager
        self.user_id = service.user_id

    @contextmanager
    def _unit(self, *, write=True):
        conn = self.connection_manager.connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            user = conn.execute("SELECT 1 FROM users WHERE id = ? AND is_deleted = 0",
                                (self.user_id,)).fetchone()
            if user is None:
                raise ValidationError("用户不存在")
            enabled = self.service.life_vault.status()["enabled"]
            manager = _BoundManager(conn, attached_research=enabled)
            tz = self._timezone(conn)
            local_day = lambda value: _local_day(value, tz)
            reviews = ReviewService(manager, local_day=local_day)
            # Do not run the facade constructor: it performs unrelated maintenance.
            facade = copy(self.service)
            facade.connection_manager = manager
            facade.tasks = TaskCalendarService(manager, attached_research=enabled)
            facade.points = _ReviewPointsService(manager)
            permissions = daily_review_research_writes(conn) if enabled else nullcontext()
            with permissions:
                yield manager.connect(), reviews, facade, tz
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _timezone(self, conn):
        row = conn.execute("SELECT timezone FROM user_profiles WHERE user_id = ?",
                           (self.user_id,)).fetchone()
        name = str(row[0] if row else "Asia/Shanghai")
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError as exc:
            # Windows may not bundle tzdata; China's current zone has no DST.
            if name == "Asia/Shanghai":
                return timezone(timedelta(hours=8), name)
            raise ValidationError("用户时区不可用") from exc

    @staticmethod
    def _date(value, tz, *, optional=False):
        if value is None and optional:
            return datetime.now(tz).date().isoformat()
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValidationError("日期格式应为 YYYY-MM-DD")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValidationError("日期格式应为 YYYY-MM-DD") from exc
        if parsed > datetime.now(tz).date():
            raise ValidationError("不允许未来日复盘")
        return value

    def _existing(self, conn, day):
        row = conn.execute(
            "SELECT s.* FROM daily_review_sessions s JOIN review_records r ON r.id = s.review_id "
            "WHERE s.user_id = ? AND s.review_date = ? AND r.user_id = ? AND r.is_deleted = 0",
            (self.user_id, day, self.user_id),
        ).fetchone()
        return None if row is None else dict(row)

    def _require_review(self, conn, day):
        row = self._existing(conn, day)
        if row is None:
            raise ValidationError("每日复盘不存在或不属于当前用户，请先刷新")
        return row

    def snapshot(self, review_date=None):
        with self._unit() as (conn, reviews, _, tz):
            day = self._date(review_date, tz, optional=True)
            if self._existing(conn, day) is None:
                review_id = reviews.ensure_daily_review(self.user_id, day)
                self._require_review(conn, day)
                answers = _answers(conn, review_id)
                summary = _legacy_summary(answers)
                if summary:
                    # Import old prose without replacing any old answers or status.
                    conn.execute(
                        "UPDATE daily_review_sessions SET summary_markdown = ?, summary_plain_text = ?, "
                        "summary_section_status = 'completed' WHERE review_id = ?",
                        (summary, summary, review_id),
                    )
            workspace = reviews.get_daily_workspace(self.user_id, day)
            return self._decorate(conn, workspace)

    def save(self, *, review_date, expected_version, task_decisions, research_note,
             research_project_ids, finance_note, finance_confirmed, summary, complete):
        _integer(expected_version, "expected_version")
        for label, value in (("research_note", research_note), ("finance_note", finance_note),
                             ("summary", summary)):
            _text(value, label)
        if type(finance_confirmed) is not bool or type(complete) is not bool:
            raise ValidationError("finance_confirmed / complete 必须为布尔值")
        if not isinstance(task_decisions, list) or not isinstance(research_project_ids, list):
            raise ValidationError("task_decisions / research_project_ids 必须为列表")
        with self._unit() as (conn, reviews, facade, tz):
            day = self._date(review_date, tz)
            session = self._require_review(conn, day)
            review_id = session["review_id"]
            reviews._require_editable_session(conn, review_id)
            _version(session["version"], expected_version, "复盘版本")
            self._projects(conn, research_project_ids)
            # A changed source invalidates even a client that still holds the old
            # session version. Refresh is inside the transaction and rolls back too.
            reviews.refresh_live_sources(review_id)
            _version(reviews._get_session(review_id)["version"], expected_version, "来源版本")
            decisions = self._decisions(conn, review_id, task_decisions, tz)
            old = {item["id"]: item for item in reviews._workspace(review_id)["task_items"]}
            answers = _answers(conn, review_id)
            answers.update(research_note=research_note, research_project_ids=research_project_ids,
                           finance_note=finance_note)
            conn.execute(
                "UPDATE review_records SET answers_json = ?, updated_at = ?, version = version + 1 "
                "WHERE id = ? AND user_id = ?",
                (json.dumps(answers, ensure_ascii=False), utc_now_iso(), review_id, self.user_id),
            )
            # Persist prose before side effects to exercise rollback across all sections.
            reviews.save_summary(review_id, summary)
            reviews.save_task_section(review_id, decisions)
            for decision in decisions:
                self._sync_task(conn, facade, reviews, review_id, day, tz, decision, old[decision["id"]])
            reviews.refresh_live_sources(review_id)
            # Recompute section status against the resulting source set; future
            # recurring instances were deliberately excluded by the date policy.
            reviews.save_task_section(review_id, [])
            if finance_confirmed:
                reviews.save_finance_section(review_id)
            else:
                reviews.mark_finance_unconfirmed(review_id)
            result = reviews.finalize(review_id) if complete else None
            # Reward transactions created by finalize need a refresh, but must not
            # produce a second submission or mark the review draft.
            reviews.refresh_live_sources(review_id)
            workspace = self._decorate(conn, reviews._workspace(review_id))
            if result is not None:
                workspace["finalize_result"] = result
            return workspace

    def _projects(self, conn, project_ids):
        seen = set()
        for project_id in project_ids:
            _text(project_id, "project_id", nonempty=True)
            if project_id in seen:
                raise ValidationError("关联项目不能重复")
            seen.add(project_id)
            if conn.execute(
                "SELECT 1 FROM research_projects WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (project_id, self.user_id),
            ).fetchone() is None:
                raise ValidationError("项目不存在或不属于当前用户")

    def _decisions(self, conn, review_id, values, tz):
        normalized, seen = [], set()
        allowed = {"id", "source_version", "review_result", "note", "followup_action", "followup_due_at"}
        for value in values:
            if not isinstance(value, dict) or set(value) - allowed or allowed - {"followup_due_at"} - set(value):
                raise ValidationError("任务决定字段无效")
            item_id = _text(value["id"], "id", nonempty=True)
            if item_id in seen:
                raise ValidationError("任务决定不能重复")
            seen.add(item_id)
            _integer(value["source_version"], "source_version")
            result, followup = value["review_result"], value["followup_action"]
            if result is not None and (not isinstance(result, str) or result not in {"completed", "incomplete"}):
                raise ValidationError("任务复盘结果无效")
            if followup is not None and (not isinstance(followup, str) or followup not in {"keep_plan", "postpone", "cancel"}):
                raise ValidationError("未完成任务的后续处理方式无效")
            note = _text(value["note"], "note")
            if followup and result != "incomplete":
                raise ValidationError("仅未完成任务可以设置后续处理")
            if result == "incomplete" and not note.strip():
                raise ValidationError("未完成或撤销完成必须填写原因")
            item = conn.execute(
                "SELECT i.*, t.user_id AS task_user_id, t.version AS task_version, "
                "t.is_deleted AS task_deleted FROM daily_review_task_items i "
                "JOIN tasks t ON t.id = i.source_task_id WHERE i.id = ? AND i.review_id = ?",
                (item_id, review_id),
            ).fetchone()
            if item is None or item["task_user_id"] != self.user_id or item["task_deleted"]:
                raise ValidationError("任务不存在或不属于当前复盘用户")
            _version(item["source_version"], value["source_version"], "任务来源版本")
            _version(item["task_version"], value["source_version"], "任务版本")
            decision = dict(value, sync_to_source=True)
            due = value.get("followup_due_at")
            if due is not None:
                _text(due, "followup_due_at", nonempty=True)
                if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", due):
                    raise ValidationError("延期时间必须为 ISO 日期时间")
                try:
                    moment = datetime.fromisoformat(due.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValidationError("延期时间无效") from exc
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=tz)
                decision["followup_due_at"] = moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if followup == "postpone" and due is None:
                raise ValidationError("延期必须填写新截止时间")
            if due is not None and followup != "postpone":
                raise ValidationError("只有延期可以设置新截止时间")
            normalized.append(decision)
        return normalized

    def _sync_task(self, conn, facade, reviews, review_id, day, tz, decision, old):
        result = decision["review_result"]
        if result is None:
            return
        same_due = old.get("followup_due_at") == decision.get("followup_due_at")
        if old.get("followup_due_at") and decision.get("followup_due_at"):
            same_due = _same_instant(old["followup_due_at"], decision["followup_due_at"], tz)
        if (old["sync_applied"] and old["review_result"] == result
                and old.get("followup_action") == decision.get("followup_action") and same_due):
            # Full-form retransmission or a prose-only edit must not replay an
            # old postpone over a later canonical task change.
            return
        task_id = old["source_task_id"]
        task = facade.require_task(task_id)
        status = conn.execute("SELECT code FROM task_statuses WHERE id = ?", (task["status_id"],)).fetchone()[0]
        if result == "completed" and status != "completed":
            completed_at = datetime.now(tz)
            if completed_at.date().isoformat() != day:
                completed_at = datetime.combine(date.fromisoformat(day), time(23, 59, 59), tzinfo=tz)
            summary = self._task_note(decision["note"].strip() or "每日复盘确认完成")
            facade.complete_task(task_id, summary=summary, completed_at=completed_at.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
        elif result == "incomplete":
            if status == "completed":
                TaskCompletionReversalService(reviews.connection_manager).reopen_completed_task_with_points(
                    user_id=self.user_id, task_id=task_id, review_id=review_id,
                    review_task_item_id=decision["id"], reason=decision["note"],
                )
                status = "in_progress"
            followup = decision["followup_action"]
            if followup == "postpone":
                new_due = decision["followup_due_at"]
                if not _same_instant(task.get("due_at"), new_due, tz):
                    facade.postpone_task(task_id, new_due_at=new_due, reason=self._task_note(decision["note"]))
            elif followup == "cancel" and status not in {"failed", "cancelled"}:
                facade.points.mark_task_failed_with_points(user_id=self.user_id, task_id=task_id, reason=decision["note"])
        reviews.mark_task_sync_applied(decision["id"])

    def _task_note(self, note):
        return "Daily review follow-up" if self.service.life_vault.status()["enabled"] else note

    def unlock(self, *, review_date, reason):
        _text(reason, "reason", nonempty=True)
        with self._unit() as (conn, reviews, _, tz):
            day = self._date(review_date, tz)
            session = self._require_review(conn, day)
            if session["main_status"] == "locked":
                reviews.unlock(session["review_id"], reason)
            elif session["main_status"] == "abandoned":
                reviews.restore(session["review_id"], reason)
            else:
                raise ValidationError("只有已锁定或已放弃复盘可以恢复")
            return self._decorate(conn, reviews.get_daily_workspace(self.user_id, day))

    def _decorate(self, conn, workspace):
        answers = _answers(conn, workspace["review_id"])
        workspace.update(
            research_note=_string(answers.get("research_note")),
            research_project_ids=_project_ids(answers),
            finance_note=_string(answers.get("finance_note")),
            projects=[dict(row) for row in conn.execute(
                "SELECT id, name AS title, name, status FROM research_projects "
                "WHERE user_id = ? AND is_deleted = 0 ORDER BY updated_at DESC", (self.user_id,))],
            history=self._history(conn),
        )
        if not workspace["session"].get("summary_markdown"):
            workspace["session"]["summary_markdown"] = _legacy_summary(answers)
        for item in workspace["task_items"]:
            item["is_recurring"] = _recurring(item["source_snapshot"])
        workspace["finance_items"] = [i for i in workspace["finance_items"] if not i["source_deleted"]]
        workspace["finance_summary"] = _finance_summary(workspace["finance_items"])
        return workspace

    def _history(self, conn):
        return [dict(row) for row in conn.execute(
            "SELECT r.id AS review_id, r.period_start AS review_date, "
            "COALESCE(s.main_status, r.status) AS main_status, s.version, r.title "
            "FROM review_records r LEFT JOIN daily_review_sessions s ON s.review_id = r.id "
            "WHERE r.user_id = ? AND r.period_type = 'daily' AND r.is_deleted = 0 "
            "ORDER BY r.period_start DESC LIMIT 366", (self.user_id,))]

    def module_snapshot(self, *, module, project_id=None, limit=20):
        if not isinstance(module, str) or module not in {"research", "finance", "plan"}:
            raise ValidationError("复盘模块无效")
        _integer(limit, "limit")
        limit = min(limit, 20)
        with self._unit(write=False) as (conn, reviews, _, tz):
            if project_id is not None:
                self._projects(conn, [project_id])
                if module != "research":
                    raise ValidationError("仅科研模块支持项目筛选")
            result = []
            # No ensure/get/refresh here: module inspection must never write.
            rows = conn.execute(
                "SELECT r.*, s.main_status, s.finance_section_status, s.finance_source_fingerprint "
                "FROM review_records r LEFT JOIN daily_review_sessions s ON s.review_id = r.id "
                "WHERE r.user_id = ? AND r.period_type = 'daily' AND r.is_deleted = 0 "
                "ORDER BY r.period_start DESC", (self.user_id,))
            for row in rows:
                answers = _decode(row["answers_json"])
                base = dict(review_id=row["id"], review_date=row["period_start"],
                            status=row["main_status"] or row["status"])
                if module == "research":
                    ids = _project_ids(answers)
                    note = _string(answers.get("research_note"))
                    if note.strip() and (project_id is None or not ids or project_id in ids):
                        result.append(dict(base, content=note))
                elif module == "finance":
                    note = _string(answers.get("finance_note"))
                    confirmed = row["finance_section_status"] == "completed"
                    if confirmed and row["main_status"] not in {"locked", "abandoned"}:
                        confirmed = self._finance_still_confirmed(conn, row, tz)
                    if note.strip() or row["finance_section_status"] in {"draft", "completed"}:
                        label = "当日正式流水已核对" if confirmed else "当日正式流水待核对"
                        result.append(dict(base, content="\n".join(filter(None, [note, label]))))
                else:
                    tasks = [dict(t) for t in conn.execute(
                        "SELECT i.*, t.title AS live_title, t.is_deleted AS live_deleted, "
                        "s.code AS live_status FROM daily_review_task_items i "
                        "LEFT JOIN tasks t ON t.id = i.source_task_id AND t.user_id = ? "
                        "LEFT JOIN task_statuses s ON s.id = t.status_id WHERE i.review_id = ?",
                        (self.user_id, row["id"]),
                    )]
                    tasks.sort(key=lambda t: not _recurring(_decode(t["source_snapshot_json"])))
                    for task in tasks:
                        reviewed = task["review_result"]
                        if reviewed is None and not task["note"]:
                            continue
                        title = task["source_title"]
                        if row["main_status"] not in {"locked", "abandoned"} and task["live_status"] and not task["live_deleted"]:
                            title = task["live_title"]
                            if task["live_status"] == "completed":
                                reviewed = "completed"
                            elif reviewed == "completed":
                                reviewed = "incomplete"
                        recurring = _recurring(_decode(task["source_snapshot_json"]))
                        label = {"completed": "已完成", "incomplete": "未完成"}.get(reviewed, "待复盘")
                        content = f"{'周期计划' if recurring else '任务'} · {title}：{label}"
                        if task["note"]:
                            content += "\n" + task["note"]
                        if reviewed == "incomplete":
                            followup = {"keep_plan": "保持原计划", "cancel": "取消计划",
                                        "postpone": f"延期至 {task['followup_due_at'] or '待确定'}"}.get(task["followup_action"])
                            if followup:
                                content += "\n后续：" + followup
                        result.append(dict(base, content=content, task_title=title,
                                           source_task_id=task["source_task_id"], review_result=reviewed,
                                           is_recurring=recurring))
                if len(result) >= limit:
                    break
            return {"items": result[:limit]}

    def _finance_still_confirmed(self, conn, review, tz):
        saved = {row["source_transaction_id"]: row["source_version"] for row in conn.execute(
            "SELECT source_transaction_id, source_version FROM daily_review_finance_items "
            "WHERE review_id = ? AND source_deleted = 0", (review["id"],))}
        current = {row["id"]: row["version"] for row in conn.execute(
            "SELECT id, version, occurred_at FROM transactions WHERE user_id = ? AND is_deleted = 0",
            (self.user_id,)) if _local_day(row["occurred_at"], tz) == review["period_start"]}
        return saved == current


def _local_day(value, tz):
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            # Date-only task deadlines represent a local calendar date.
            if len(str(value)) == 10:
                return moment.date().isoformat()
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(tz).date().isoformat()
    except (ValueError, TypeError):
        return None


def _same_instant(left, right, tz):
    def parse(value):
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment if moment.tzinfo else moment.replace(tzinfo=tz)
    return bool(left) and parse(left) == parse(right)


def _integer(value, label):
    if type(value) is not int or value < 1:
        raise ValidationError(f"{label} 必须为正整数")


def _text(value, label, *, nonempty=False):
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise ValidationError(f"{label} 必须为{'非空' if nonempty else ''}字符串")
    return value


def _version(actual, expected, label):
    if actual != expected:
        raise OptimisticLockError(f"{label}冲突，请刷新后重试")


def _decode(value):
    try:
        result = json.loads(value or "{}")
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def _answers(conn, review_id):
    return _decode(conn.execute("SELECT answers_json FROM review_records WHERE id = ?", (review_id,)).fetchone()[0])


def _string(value):
    return value if isinstance(value, str) else ""


def _project_ids(answers):
    values = answers.get("research_project_ids")
    return [v for v in values if isinstance(v, str)] if isinstance(values, list) else []


def _legacy_summary(answers):
    for key in ("summary_markdown", "summary"):
        if _string(answers.get(key)).strip():
            return answers[key]
    return "\n\n".join(f"{label}\n{answers[key]}" for key, label in (
        ("achievements", "进展与收获"), ("problems", "问题与原因"), ("next_actions", "下一步行动"),
    ) if _string(answers.get(key)).strip())


def _recurring(snapshot):
    return bool(snapshot.get("recurrence_rule_id") or snapshot.get("is_recurring_instance")
                or snapshot.get("recurrence_parent_id"))
