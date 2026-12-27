from __future__ import annotations

import json
import re
from calendar import monthrange
from datetime import date, timedelta
from hashlib import sha256
from typing import Any, Callable, Mapping, Sequence
from uuid import uuid4

from youth_research.application.points_review_service import PointsReviewService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager


DAILY_MAIN_STATUSES = {
    "not_started",
    "draft",
    "partial_completed",
    "completed",
    "locked",
    "abandoned",
}
DAILY_SECTION_STATUSES = {"unfilled", "draft", "completed"}
TASK_RESULTS = {"completed", "incomplete"}
CREATED_BY_VALUES = {"manual", "first_reminder", "fallback_2230"}
PERIOD_TYPES = {"weekly", "monthly"}
EXPENSE_TYPES = {"cash_expense", "credit_expense"}


class ReviewService:
    """Application service for daily and periodic review workflows.

    ``review_records`` remains the compatibility record used by search, exports,
    and the existing points service. The richer state machine lives in the 009
    workflow tables and is always mutated transactionally through this service.
    """

    def __init__(
        self,
        connection_manager: ConnectionManager,
        points_service: PointsReviewService | None = None,
        *,
        local_day: Callable[[Any], str | None] | None = None,
    ) -> None:
        self.connection_manager = connection_manager
        self.points_service = points_service or PointsReviewService(connection_manager)
        # Opt-in for the canonical workbench; legacy callers keep their semantics.
        self.local_day = local_day

    # ------------------------------------------------------------------
    # Daily review lifecycle
    # ------------------------------------------------------------------
    def ensure_daily_review(
        self,
        user_id: str,
        review_date: str,
        created_by: str = "manual",
    ) -> str:
        review_date = _date_key(review_date)
        if created_by not in CREATED_BY_VALUES:
            raise ValidationError("每日复盘创建来源无效")

        with self.connection_manager.transaction() as conn:
            self._require_user(conn, user_id)
            existing = conn.execute(
                """
                SELECT review_id
                FROM daily_review_sessions
                WHERE user_id = ? AND review_date = ?
                """,
                (user_id, review_date),
            ).fetchone()
            if existing is not None:
                return str(existing["review_id"])

            legacy = conn.execute(
                """
                SELECT id
                FROM review_records
                WHERE user_id = ? AND period_type = 'daily'
                  AND period_start = ? AND period_end = ? AND is_deleted = 0
                """,
                (user_id, review_date, review_date),
            ).fetchone()
            now = utc_now_iso()
            review_id = str(legacy["id"]) if legacy is not None else str(uuid4())
            if legacy is None:
                conn.execute(
                    """
                    INSERT INTO review_records(
                        id, user_id, template_id, period_type, period_start,
                        period_end, title, status, created_at, updated_at
                    ) VALUES (?, ?, NULL, 'daily', ?, ?, ?, 'draft', ?, ?)
                    """,
                    (
                        review_id,
                        user_id,
                        review_date,
                        review_date,
                        f"每日复盘 · {review_date}",
                        now,
                        now,
                    ),
                )

            conn.execute(
                """
                INSERT INTO daily_review_sessions(
                    review_id, user_id, review_date, main_status,
                    pending_confirmation, created_by, task_section_status,
                    finance_section_status, summary_section_status,
                    point_snapshot_json, state_snapshot_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'not_started', 0, ?, 'unfilled',
                          'unfilled', 'unfilled', ?, ?, ?, ?)
                """,
                (
                    review_id,
                    user_id,
                    review_date,
                    created_by,
                    _json_dump(self._point_snapshot(conn, user_id, review_date)),
                    _json_dump(self._state_snapshot(conn, user_id, review_date)),
                    now,
                    now,
                ),
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=user_id,
                change_type="created",
                after={"review_date": review_date, "created_by": created_by},
                version_after=1,
            )
            return review_id

    def get_daily_workspace(
        self,
        user_id: str,
        review_date: str,
        create: bool = True,
    ) -> dict[str, Any] | None:
        review_date = _date_key(review_date)
        conn = self.connection_manager.connect()
        try:
            row = conn.execute(
                """
                SELECT review_id
                FROM daily_review_sessions
                WHERE user_id = ? AND review_date = ?
                """,
                (user_id, review_date),
            ).fetchone()
        finally:
            conn.close()

        if row is None:
            if not create:
                return None
            review_id = self.ensure_daily_review(user_id, review_date)
        else:
            review_id = str(row["review_id"])

        session = self._get_session(review_id)
        if session["main_status"] not in {"locked", "abandoned"}:
            self.refresh_live_sources(review_id)
        return self._workspace(review_id)

    def refresh_live_sources(self, review_id: str) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            session = self._require_session(conn, review_id)
            if session["main_status"] in {"locked", "abandoned"}:
                return {
                    "review_id": review_id,
                    "task_count": self._count(conn, "daily_review_task_items", review_id),
                    "finance_count": self._count(conn, "daily_review_finance_items", review_id),
                    "changed": False,
                }

            review_date = str(session["review_date"])
            task_changed, task_count, task_fingerprint = self._refresh_tasks(
                conn, session, review_date
            )
            finance_changed, finance_count, finance_fingerprint = self._refresh_finance(
                conn, session, review_date
            )
            point_snapshot = self._point_snapshot(conn, str(session["user_id"]), review_date)
            state_snapshot = self._state_snapshot(conn, str(session["user_id"]), review_date)
            point_json = _json_dump(point_snapshot)
            state_json = _json_dump(state_snapshot)
            hidden_changed = (
                point_json != (session.get("point_snapshot_json") or "{}")
                or state_json != (session.get("state_snapshot_json") or "{}")
            )
            changed = task_changed or finance_changed or hidden_changed

            if changed:
                before_version = int(session["version"])
                main_status = str(session["main_status"])
                has_auto_data = bool(task_count or finance_count or point_snapshot.get("transactions") or state_snapshot)
                if main_status == "not_started" and has_auto_data:
                    main_status = "draft"
                if self.local_day and (task_changed or finance_changed):
                    if main_status in {"completed", "partial_completed"}:
                        main_status = "draft"
                        self._sync_legacy_status(conn, review_id, "draft", completed_at=None)
                    if finance_changed:
                        conn.execute(
                            "UPDATE daily_review_sessions SET finance_section_status = 'draft', "
                            "finance_confirmed_at = NULL WHERE review_id = ?",
                            (review_id,),
                        )
                now = utc_now_iso()
                conn.execute(
                    """
                    UPDATE daily_review_sessions
                    SET main_status = ?, task_source_fingerprint = ?,
                        finance_source_fingerprint = ?, point_snapshot_json = ?,
                        state_snapshot_json = ?, updated_at = ?, version = version + 1
                    WHERE review_id = ?
                    """,
                    (
                        main_status,
                        task_fingerprint,
                        finance_fingerprint,
                        point_json,
                        state_json,
                        now,
                        review_id,
                    ),
                )
                self._write_history(
                    conn,
                    review_id=review_id,
                    user_id=str(session["user_id"]),
                    change_type="source_refresh",
                    before={
                        "task_fingerprint": session.get("task_source_fingerprint"),
                        "finance_fingerprint": session.get("finance_source_fingerprint"),
                    },
                    after={
                        "task_fingerprint": task_fingerprint,
                        "finance_fingerprint": finance_fingerprint,
                    },
                    version_before=before_version,
                    version_after=before_version + 1,
                )

            return {
                "review_id": review_id,
                "task_count": task_count,
                "finance_count": finance_count,
                "changed": changed,
            }

    def save_task_section(
        self,
        review_id: str,
        decisions: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized = _normalize_decisions(decisions)
        with self.connection_manager.transaction() as conn:
            session = self._require_editable_session(conn, review_id)
            before = self._session_state(session)
            for decision in normalized:
                item = self._resolve_task_item(conn, review_id, decision)
                result_value = decision.get("review_result", decision.get("result"))
                if result_value in {"", "pending", "unreviewed"}:
                    result_value = None
                if result_value is not None and result_value not in TASK_RESULTS:
                    raise ValidationError("任务复盘结果无效")
                followup = decision.get("followup_action")
                if followup == "":
                    followup = None
                if followup not in {None, "postpone", "keep_plan", "cancel"}:
                    raise ValidationError("未完成任务的后续处理方式无效")
                sync_value = decision.get("sync_to_source", item["sync_to_source"])
                now = utc_now_iso()
                conn.execute(
                    """
                    UPDATE daily_review_task_items
                    SET review_result = ?, note = ?, followup_action = ?,
                        followup_due_at = ?, sync_to_source = ?,
                        updated_at = ?, version = version + 1
                    WHERE id = ? AND review_id = ?
                    """,
                    (
                        result_value,
                        _optional_text(decision.get("note")),
                        followup,
                        _optional_text(decision.get("followup_due_at")),
                        int(bool(sync_value)),
                        now,
                        item["id"],
                        review_id,
                    ),
                )

            due_rows = conn.execute(
                """
                SELECT review_result
                FROM daily_review_task_items
                WHERE review_id = ? AND group_type = 'due_today'
                """,
                (review_id,),
            ).fetchall()
            due_complete = all(row["review_result"] in TASK_RESULTS for row in due_rows)
            any_answered = conn.execute(
                """
                SELECT 1 FROM daily_review_task_items
                WHERE review_id = ? AND review_result IS NOT NULL LIMIT 1
                """,
                (review_id,),
            ).fetchone() is not None
            section_status = "completed" if due_complete else ("draft" if any_answered or normalized else "unfilled")
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET task_section_status = ?, main_status = 'draft',
                    last_saved_at = ?, updated_at = ?, version = version + 1
                WHERE review_id = ?
                """,
                (section_status, now, now, review_id),
            )
            after = dict(before)
            after.update(
                {
                    "main_status": "draft",
                    "task_section_status": section_status,
                    "version": int(session["version"]) + 1,
                }
            )
            self._sync_legacy_status(conn, review_id, "draft", completed_at=None)
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                section_type="task",
                change_type="task_saved",
                before=before,
                after=after,
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def mark_task_sync_applied(self, item_id: str) -> bool:
        """Mark one daily-review task sync as applied.

        The boolean mirrors SQLite's previous UI-side update semantics: a
        missing item is a harmless no-op, while an existing item is updated in
        one transaction and has its version advanced.
        """

        with self.connection_manager.transaction() as conn:
            result = conn.execute(
                """
                UPDATE daily_review_task_items
                SET sync_applied = 1, updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (utc_now_iso(), item_id),
            )
            return result.rowcount == 1

    def save_finance_section(self, review_id: str) -> dict[str, Any]:
        self.refresh_live_sources(review_id)
        with self.connection_manager.transaction() as conn:
            session = self._require_editable_session(conn, review_id)
            before = self._session_state(session)
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET finance_section_status = 'completed', finance_confirmed_at = ?,
                    main_status = 'draft', last_saved_at = ?, updated_at = ?,
                    version = version + 1
                WHERE review_id = ?
                """,
                (now, now, now, review_id),
            )
            self._sync_legacy_status(conn, review_id, "draft", completed_at=None)
            after = dict(before)
            after.update(
                {
                    "main_status": "draft",
                    "finance_section_status": "completed",
                    "finance_confirmed_at": now,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                section_type="finance",
                change_type="finance_saved",
                before=before,
                after=after,
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def mark_finance_unconfirmed(self, review_id: str) -> bool:
        """Return an editable review's finance section to draft state.

        Locked, abandoned, or missing reviews remain unchanged and return
        ``False``, preserving the former conditional UI update behavior.
        """

        with self.connection_manager.transaction() as conn:
            result = conn.execute(
                """
                UPDATE daily_review_sessions
                SET finance_section_status = 'draft', finance_confirmed_at = NULL,
                    updated_at = ?, version = version + 1
                WHERE review_id = ? AND main_status NOT IN ('locked','abandoned')
                """,
                (utc_now_iso(), review_id),
            )
            return result.rowcount == 1

    def save_summary(
        self,
        review_id: str,
        markdown: str,
        autosave: bool = False,
    ) -> dict[str, Any]:
        markdown = str(markdown or "")
        plain_text = _markdown_plain_text(markdown)
        section_status = "completed" if plain_text else "unfilled"
        with self.connection_manager.transaction() as conn:
            session = self._require_editable_session(conn, review_id)
            before = self._session_state(session)
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET summary_markdown = ?, summary_plain_text = ?,
                    summary_section_status = ?, main_status = 'draft',
                    last_saved_at = ?, updated_at = ?, version = version + 1
                WHERE review_id = ?
                """,
                (markdown, plain_text or None, section_status, now, now, review_id),
            )
            answers = self._legacy_answers(conn, review_id)
            answers["summary_markdown"] = markdown
            answers["summary"] = plain_text
            conn.execute(
                """
                UPDATE review_records
                SET answers_json = ?, status = 'draft', completed_at = NULL,
                    updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (_json_dump(answers), now, review_id),
            )
            after = dict(before)
            after.update(
                {
                    "main_status": "draft",
                    "summary_section_status": section_status,
                    "summary_markdown": markdown,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                section_type="summary",
                change_type="autosaved" if autosave else "summary_saved",
                before=before,
                after=after,
                metadata={"autosave": bool(autosave)},
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def finalize(self, review_id: str, allow_partial: bool = False) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            session = self._require_editable_session(conn, review_id)
            missing = self._missing(conn, session)
            if _has_missing(missing) and not allow_partial:
                return {"status": str(session["main_status"]), "missing": missing}

            target_status = "partial_completed" if _has_missing(missing) else "completed"
            now = utc_now_iso()
            before = self._session_state(session)
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET main_status = ?, pending_confirmation = 0, submitted_at = ?,
                    last_saved_at = ?, updated_at = ?, version = version + 1
                WHERE review_id = ?
                """,
                (target_status, now, now, now, review_id),
            )
            legacy_status = "completed" if target_status == "completed" else "draft"
            self._sync_legacy_status(
                conn,
                review_id,
                legacy_status,
                completed_at=now if legacy_status == "completed" else None,
            )
            if target_status == "completed":
                self.points_service._award_daily_review(
                    conn,
                    str(session["user_id"]),
                    review_id,
                    str(session["review_date"]),
                    now,
                )
            after = dict(before)
            after.update(
                {
                    "main_status": target_status,
                    "pending_confirmation": 0,
                    "submitted_at": now,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                change_type="finalized",
                before=before,
                after=after,
                metadata={"missing": missing, "allow_partial": bool(allow_partial)},
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
            return {"status": target_status, "missing": missing}

    def mark_cross_day_pending(self, user_id: str, today: str) -> int:
        today = _date_key(today)
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            cursor = conn.execute(
                """
                UPDATE daily_review_sessions
                SET pending_confirmation = 1, updated_at = ?, version = version + 1
                WHERE user_id = ? AND review_date < ? AND pending_confirmation = 0
                  AND main_status NOT IN ('locked','abandoned')
                """,
                (now, user_id, today),
            )
            return int(cursor.rowcount)

    def lock(
        self,
        review_id: str,
        expected_version: int | None = None,
        lock_current: bool = True,
    ) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            session = self._require_session(conn, review_id)
            if session["main_status"] == "locked":
                return dict(session)
            if session["main_status"] == "abandoned":
                raise ValidationError("已放弃复盘需先恢复后才能锁定")
            if expected_version is not None and int(session["version"]) != int(expected_version):
                raise ValidationError("复盘内容已变化，请刷新后重新确认锁定")
            missing = self._missing(conn, session)
            if not lock_current and _has_missing(missing):
                raise ValidationError("请先补齐未完成分区，再执行完成并锁定")

            now = utc_now_iso()
            point_snapshot = self._point_snapshot(
                conn, str(session["user_id"]), str(session["review_date"])
            )
            state_snapshot = self._state_snapshot(
                conn, str(session["user_id"]), str(session["review_date"])
            )
            session["point_snapshot_json"] = _json_dump(point_snapshot)
            session["state_snapshot_json"] = _json_dump(state_snapshot)
            snapshot = self._snapshot_payload(conn, session, captured_at=now)
            before = self._session_state(session)
            where = "review_id = ?"
            params: list[Any] = [
                str(session["main_status"]),
                _json_dump(snapshot),
                _json_dump(point_snapshot),
                _json_dump(state_snapshot),
                now,
                now,
                now,
                review_id,
            ]
            if expected_version is not None:
                where += " AND version = ?"
                params.append(int(expected_version))
            cursor = conn.execute(
                f"""
                UPDATE daily_review_sessions
                SET pre_lock_status = ?, locked_snapshot_json = ?,
                    point_snapshot_json = ?, state_snapshot_json = ?,
                    main_status = 'locked', pending_confirmation = 0,
                    locked_at = ?, last_saved_at = ?, updated_at = ?,
                    version = version + 1
                WHERE {where}
                """,
                tuple(params),
            )
            if cursor.rowcount != 1:
                raise ValidationError("复盘内容已变化，请刷新后重新确认锁定")
            legacy_status = "completed" if session["main_status"] == "completed" else "draft"
            self._sync_legacy_status(
                conn,
                review_id,
                legacy_status,
                completed_at=session.get("submitted_at") if legacy_status == "completed" else None,
            )
            after = dict(before)
            after.update(
                {
                    "pre_lock_status": session["main_status"],
                    "main_status": "locked",
                    "pending_confirmation": 0,
                    "locked_at": now,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                change_type="locked",
                before=before,
                after=after,
                metadata={"lock_current": bool(lock_current), "missing": missing},
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def unlock(self, review_id: str, reason: str) -> dict[str, Any]:
        if not str(reason or "").strip():
            raise ValidationError("解锁复盘必须填写原因")
        with self.connection_manager.transaction() as conn:
            session = self._require_session(conn, review_id)
            if session["main_status"] != "locked":
                raise ValidationError("只有已锁定复盘可以解锁")
            restored_status = str(session.get("pre_lock_status") or "draft")
            if restored_status not in DAILY_MAIN_STATUSES - {"locked", "abandoned"}:
                restored_status = "draft"
            pending = int(str(session["review_date"]) < date.today().isoformat())
            now = utc_now_iso()
            before = self._session_state(session)
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET main_status = ?, pending_confirmation = ?, locked_at = NULL,
                    locked_snapshot_json = NULL, last_saved_at = ?, updated_at = ?,
                    version = version + 1
                WHERE review_id = ?
                """,
                (restored_status, pending, now, now, review_id),
            )
            legacy_status = "completed" if restored_status == "completed" else "draft"
            self._sync_legacy_status(
                conn,
                review_id,
                legacy_status,
                completed_at=session.get("submitted_at") if legacy_status == "completed" else None,
            )
            after = dict(before)
            after.update(
                {
                    "main_status": restored_status,
                    "pending_confirmation": pending,
                    "locked_at": None,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                change_type="unlocked",
                reason=str(reason).strip(),
                before=before,
                after=after,
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def abandon(self, review_id: str, reason: str | None = None) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            session = self._require_session(conn, review_id)
            if session["main_status"] == "locked":
                raise ValidationError("已锁定复盘需先解锁后才能放弃")
            if session["main_status"] == "abandoned":
                return dict(session)
            now = utc_now_iso()
            before = self._session_state(session)
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET pre_lock_status = ?, main_status = 'abandoned',
                    pending_confirmation = 0, abandoned_at = ?,
                    last_saved_at = ?, updated_at = ?, version = version + 1
                WHERE review_id = ?
                """,
                (session["main_status"], now, now, now, review_id),
            )
            self._sync_legacy_status(conn, review_id, "draft", completed_at=None)
            after = dict(before)
            after.update(
                {
                    "pre_lock_status": session["main_status"],
                    "main_status": "abandoned",
                    "pending_confirmation": 0,
                    "abandoned_at": now,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                change_type="abandoned",
                reason=_optional_text(reason),
                before=before,
                after=after,
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def restore(self, review_id: str, reason: str | None = None) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            session = self._require_session(conn, review_id)
            if session["main_status"] != "abandoned":
                raise ValidationError("只有已放弃复盘可以恢复")
            restored_status = str(session.get("pre_lock_status") or "draft")
            if restored_status not in DAILY_MAIN_STATUSES - {"locked", "abandoned"}:
                restored_status = "draft"
            pending = int(str(session["review_date"]) < date.today().isoformat())
            now = utc_now_iso()
            before = self._session_state(session)
            conn.execute(
                """
                UPDATE daily_review_sessions
                SET main_status = ?, pending_confirmation = ?, abandoned_at = NULL,
                    last_saved_at = ?, updated_at = ?, version = version + 1
                WHERE review_id = ?
                """,
                (restored_status, pending, now, now, review_id),
            )
            legacy_status = "completed" if restored_status == "completed" else "draft"
            self._sync_legacy_status(
                conn,
                review_id,
                legacy_status,
                completed_at=session.get("submitted_at") if legacy_status == "completed" else None,
            )
            after = dict(before)
            after.update(
                {
                    "main_status": restored_status,
                    "pending_confirmation": pending,
                    "abandoned_at": None,
                    "version": int(session["version"]) + 1,
                }
            )
            self._write_history(
                conn,
                review_id=review_id,
                user_id=str(session["user_id"]),
                change_type="restored",
                reason=_optional_text(reason),
                before=before,
                after=after,
                version_before=int(session["version"]),
                version_after=int(session["version"]) + 1,
            )
        return self._get_session(review_id)

    def list_daily_reviews(self, user_id: str, limit: int = 366) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT drs.*, rr.title, rr.status AS legacy_status, rr.completed_at
            FROM daily_review_sessions drs
            JOIN review_records rr ON rr.id = drs.review_id
            WHERE drs.user_id = ? AND rr.is_deleted = 0
            ORDER BY drs.review_date DESC
            LIMIT ?
            """,
            (user_id, int(limit)),
        )

    def history(self, review_id: str) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            SELECT * FROM review_change_history
            WHERE review_id = ?
            ORDER BY changed_at, created_at
            """,
            (review_id,),
        )
        for row in rows:
            row["before"] = _json_load(row.get("before_json"), None)
            row["after"] = _json_load(row.get("after_json"), None)
            row["metadata"] = _json_load(row.get("metadata_json"), None)
        return rows

    # ------------------------------------------------------------------
    # Weekly and monthly reviews
    # ------------------------------------------------------------------
    def ensure_periodic_draft(
        self,
        user_id: str,
        period_type: str,
        period_start: str,
        period_end: str,
    ) -> str:
        if period_type not in PERIOD_TYPES:
            raise ValidationError("周期复盘类型无效")
        period_start = _date_key(period_start)
        period_end = _date_key(period_end)
        if period_start > period_end:
            raise ValidationError("周期复盘开始日期不能晚于结束日期")
        with self.connection_manager.transaction() as conn:
            self._require_user(conn, user_id)
            row = conn.execute(
                """
                SELECT id FROM review_records
                WHERE user_id = ? AND period_type = ? AND period_start = ?
                  AND period_end = ? AND is_deleted = 0
                """,
                (user_id, period_type, period_start, period_end),
            ).fetchone()
            now = utc_now_iso()
            review_id = str(row["id"]) if row is not None else str(uuid4())
            if row is None:
                label = "周复盘" if period_type == "weekly" else "月复盘"
                conn.execute(
                    """
                    INSERT INTO review_records(
                        id, user_id, template_id, period_type, period_start,
                        period_end, title, status, created_at, updated_at
                    ) VALUES (?, ?, NULL, ?, ?, ?, ?, 'draft', ?, ?)
                    """,
                    (
                        review_id,
                        user_id,
                        period_type,
                        period_start,
                        period_end,
                        f"{label} · {period_start} 至 {period_end}",
                        now,
                        now,
                    ),
                )
            conn.execute(
                """
                INSERT OR IGNORE INTO periodic_review_details(
                    review_id, period_type, created_at, updated_at
                ) VALUES (?, ?, ?, ?)
                """,
                (review_id, period_type, now, now),
            )
        self.aggregate_periodic(review_id)
        return review_id

    def aggregate_periodic(
        self,
        review_id: str,
        force: bool = False,
        reason: str | None = None,
    ) -> dict[str, Any]:
        with self.connection_manager.transaction() as conn:
            record = self._require_periodic(conn, review_id)
            details = dict(record)
            if details["is_frozen"] and not force:
                return self._periodic_payload(details)

            daily_sessions = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM daily_review_sessions
                    WHERE user_id = ? AND review_date BETWEEN ? AND ?
                      AND main_status IN ('completed','locked','abandoned')
                    ORDER BY review_date
                    """,
                    (record["user_id"], record["period_start"], record["period_end"]),
                ).fetchall()
            ]
            sources = [self._daily_source_payload(conn, item) for item in daily_sessions]
            aggregate = _aggregate_daily_sources(sources)
            source_ids = [str(item["review_id"]) for item in daily_sessions]
            source_fingerprint = _fingerprint(
                [
                    {
                        "review_id": item["review_id"],
                        "version": item["version"],
                        "status": item["main_status"],
                        "locked_at": item.get("locked_at"),
                    }
                    for item in daily_sessions
                ]
            )
            unchanged = source_fingerprint == (details.get("source_fingerprint") or "")
            if unchanged and not force and details.get("last_aggregated_at"):
                return self._periodic_payload(details)

            if force and details.get("last_aggregated_at"):
                self._save_periodic_version(
                    conn,
                    details,
                    change_type="reaggregated",
                    reason=_optional_text(reason) or "强制重新汇总前版本",
                )

            now = utc_now_iso()
            conn.execute(
                """
                UPDATE periodic_review_details
                SET source_review_ids_json = ?, source_fingerprint = ?,
                    task_completed_count = ?, task_incomplete_count = ?,
                    task_completion_rate = ?, total_income_cents = ?,
                    total_expense_cents = ?, net_income_cents = ?,
                    income_category_summary_json = ?,
                    expense_category_summary_json = ?, daily_summaries_json = ?,
                    stage_issues_json = ?, point_summary_json = ?,
                    state_summary_json = ?, aggregate_json = ?,
                    last_aggregated_at = ?, updated_at = ?, version = version + 1
                WHERE review_id = ?
                """,
                (
                    _json_dump(source_ids),
                    source_fingerprint,
                    aggregate["task_completed_count"],
                    aggregate["task_incomplete_count"],
                    aggregate["task_completion_rate"],
                    aggregate["total_income_cents"],
                    aggregate["total_expense_cents"],
                    aggregate["net_income_cents"],
                    _json_dump(aggregate["income_categories"]),
                    _json_dump(aggregate["expense_categories"]),
                    _json_dump(aggregate["daily_summaries"]),
                    _json_dump(aggregate["stage_issues"]),
                    _json_dump(aggregate["point_summary"]),
                    _json_dump(aggregate["state_summary"]),
                    _json_dump(aggregate),
                    now,
                    now,
                    review_id,
                ),
            )
            conn.execute(
                """
                UPDATE review_records
                SET selected_metrics_json = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (_json_dump(aggregate), now, review_id),
            )
            updated = dict(
                conn.execute(
                    "SELECT prd.*, rr.user_id, rr.period_start, rr.period_end, rr.title, rr.status AS legacy_status "
                    "FROM periodic_review_details prd JOIN review_records rr ON rr.id = prd.review_id "
                    "WHERE prd.review_id = ?",
                    (review_id,),
                ).fetchone()
            )
            if not details.get("last_aggregated_at"):
                self._save_periodic_version(conn, updated, change_type="generated")
            return self._periodic_payload(updated)

    def save_periodic_summary(
        self,
        review_id: str,
        markdown: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        markdown = str(markdown or "")
        plain_text = _markdown_plain_text(markdown)
        with self.connection_manager.transaction() as conn:
            details = self._require_periodic(conn, review_id)
            if details["is_frozen"]:
                raise ValidationError("已冻结的周期复盘不可修改")
            if expected_version is not None and int(details["version"]) != int(expected_version):
                raise ValidationError("周期复盘已变化，请刷新后重新保存")
            if (
                (details.get("user_summary_markdown") or "") == markdown
                and (details.get("user_summary_plain_text") or "") == plain_text
            ):
                return self._periodic_payload(details)

            now = utc_now_iso()
            where = "review_id = ?"
            params: list[Any] = [markdown, plain_text or None, now, review_id]
            if expected_version is not None:
                where += " AND version = ?"
                params.append(int(expected_version))
            cursor = conn.execute(
                f"""
                UPDATE periodic_review_details
                SET user_summary_markdown = ?, user_summary_plain_text = ?,
                    updated_at = ?, version = version + 1
                WHERE {where}
                """,
                tuple(params),
            )
            if cursor.rowcount != 1:
                raise ValidationError("周期复盘已变化，请刷新后重新保存")

            answers = self._legacy_answers(conn, review_id)
            answers["periodic_summary_markdown"] = markdown
            answers["periodic_summary"] = plain_text
            conn.execute(
                """
                UPDATE review_records
                SET answers_json = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (_json_dump(answers), now, review_id),
            )
            updated = self._require_periodic(conn, review_id)
            self._save_periodic_version(conn, updated, change_type="manual_update")
            return self._periodic_payload(updated)


    def freeze_periodic(
        self,
        review_id: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        current = self.aggregate_periodic(review_id)
        with self.connection_manager.transaction() as conn:
            details = self._require_periodic(conn, review_id)
            if details["is_frozen"]:
                return self._periodic_payload(details)
            if expected_version is not None and int(details["version"]) != int(expected_version):
                raise ValidationError("周期复盘已变化，请刷新后重新确认冻结")
            now = utc_now_iso()
            where = "review_id = ?"
            params: list[Any] = [now, now, review_id]
            if expected_version is not None:
                where += " AND version = ?"
                params.append(int(expected_version))
            cursor = conn.execute(
                f"""
                UPDATE periodic_review_details
                SET is_frozen = 1, frozen_at = ?, updated_at = ?, version = version + 1
                WHERE {where}
                """,
                tuple(params),
            )
            if cursor.rowcount != 1:
                raise ValidationError("周期复盘已变化，请刷新后重新确认冻结")
            conn.execute(
                """
                UPDATE review_records
                SET status = 'completed', completed_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (now, now, review_id),
            )
            updated = dict(
                conn.execute(
                    "SELECT prd.*, rr.user_id, rr.period_start, rr.period_end, rr.title, rr.status AS legacy_status "
                    "FROM periodic_review_details prd JOIN review_records rr ON rr.id = prd.review_id "
                    "WHERE prd.review_id = ?",
                    (review_id,),
                ).fetchone()
            )
            self._save_periodic_version(conn, updated, change_type="frozen")
            return self._periodic_payload(updated)

    def list_periodic_reviews(
        self,
        user_id: str,
        period_type: str | None = None,
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        if period_type is not None and period_type not in PERIOD_TYPES:
            raise ValidationError("周期复盘类型无效")
        where = ["rr.user_id = ?", "rr.is_deleted = 0"]
        params: list[Any] = [user_id]
        if period_type is not None:
            where.append("prd.period_type = ?")
            params.append(period_type)
        params.append(int(limit))
        rows = self._rows(
            f"""
            SELECT prd.*, rr.user_id, rr.period_start, rr.period_end,
                   rr.title, rr.status AS legacy_status
            FROM periodic_review_details prd
            JOIN review_records rr ON rr.id = prd.review_id
            WHERE {' AND '.join(where)}
            ORDER BY rr.period_start DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [self._periodic_payload(row) for row in rows]

    def startup_maintenance(self, user_id: str, today: str) -> dict[str, Any]:
        today_date = date.fromisoformat(_date_key(today))
        pending_count = self.mark_cross_day_pending(user_id, today_date.isoformat())
        created: list[str] = []
        if today_date.weekday() == 0:
            previous_end = today_date - timedelta(days=1)
            previous_start = previous_end - timedelta(days=6)
            created.append(
                self.ensure_periodic_draft(
                    user_id,
                    "weekly",
                    previous_start.isoformat(),
                    previous_end.isoformat(),
                )
            )
        if today_date.day == 1:
            previous_end = today_date - timedelta(days=1)
            previous_start = date(previous_end.year, previous_end.month, 1)
            created.append(
                self.ensure_periodic_draft(
                    user_id,
                    "monthly",
                    previous_start.isoformat(),
                    previous_end.isoformat(),
                )
            )
        return {"pending_count": pending_count, "periodic_review_ids": created}

    # ------------------------------------------------------------------
    # Internal daily helpers
    # ------------------------------------------------------------------
    def _refresh_tasks(
        self,
        conn,
        session: Mapping[str, Any],
        review_date: str,
    ) -> tuple[bool, int, str]:
        day_sql = lambda column: f"substr({column}, 1, 10)"
        active_clause = "s.is_terminal = 0"
        if self.local_day:
            conn.create_function("review_local_day", 1, self.local_day)
            day_sql = lambda column: f"review_local_day({column})"
            # New future instances are not today's work. Retain existing items so
            # moving a due date or completing elsewhere still refreshes its source.
            active_clause = (
                "(s.is_terminal = 0 AND (COALESCE(t.planned_start_at, t.due_at) IS NULL "
                "OR review_local_day(COALESCE(t.planned_start_at, t.due_at)) <= :day)) "
                "OR t.id IN (SELECT source_task_id FROM daily_review_task_items "
                "WHERE review_id = :review_id)"
            )
        rows = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT t.*, s.code AS status_code, s.name AS status_name,
                       s.is_terminal AS status_is_terminal
                FROM tasks t
                JOIN task_statuses s ON s.id = t.status_id
                WHERE t.user_id = :user_id AND t.is_deleted = 0
                  AND (
                      ({day_sql('t.due_at')} = :day AND s.code <> 'cancelled')
                      OR {day_sql('t.completed_at')} = :day
                      OR {active_clause}
                  )
                ORDER BY
                    CASE
                        WHEN {day_sql('t.due_at')} = :day THEN 0
                        WHEN {day_sql('t.completed_at')} = :day THEN 1
                        ELSE 2
                    END,
                    COALESCE(t.due_at, '9999-12-31'), t.manual_sort_order, t.title
                """,
                {"user_id": session["user_id"], "day": review_date,
                 "review_id": session["review_id"]},
            ).fetchall()
        ]
        existing = {
            str(row["source_task_id"]): dict(row)
            for row in conn.execute(
                """
                SELECT * FROM daily_review_task_items
                WHERE review_id = ? AND source_task_id IS NOT NULL
                """,
                (session["review_id"],),
            ).fetchall()
        }
        now = utc_now_iso()
        changed = False
        current_ids: set[str] = set()
        fingerprint_rows: list[dict[str, Any]] = []
        for task in rows:
            task_id = str(task["id"])
            current_ids.add(task_id)
            group_type = _task_group(task, review_date, self.local_day)
            snapshot = _task_snapshot(task)
            snapshot_json = _json_dump(snapshot)
            prior = existing.get(task_id)
            default_result = (
                "completed"
                if task.get("status_code") == "completed"
                or str(task.get("completed_at") or "")[:10] == review_date
                else None
            )
            if prior is None:
                conn.execute(
                    """
                    INSERT INTO daily_review_task_items(
                        id, review_id, source_task_id, source_version,
                        source_snapshot_json, source_title, source_due_at,
                        source_status, group_type, review_result,
                        sync_to_source, sync_applied, source_deleted,
                        source_changed, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, 0, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        session["review_id"],
                        task_id,
                        task.get("version"),
                        snapshot_json,
                        task.get("title") or "未命名任务",
                        task.get("due_at"),
                        task.get("status_code"),
                        group_type,
                        default_result,
                        now,
                        now,
                    ),
                )
                changed = True
            else:
                source_changed = bool(prior.get("source_changed")) or (
                    int(prior.get("source_version") or 0) != int(task.get("version") or 0)
                    or str(prior.get("source_snapshot_json") or "{}") != snapshot_json
                )
                needs_update = any(
                    [
                        int(prior.get("source_version") or 0) != int(task.get("version") or 0),
                        str(prior.get("source_snapshot_json") or "{}") != snapshot_json,
                        str(prior.get("group_type")) != group_type,
                        bool(prior.get("source_deleted")),
                        bool(prior.get("source_changed")) != source_changed,
                    ]
                )
                if needs_update:
                    result = prior.get("review_result")
                    followup = prior.get("followup_action")
                    followup_due = prior.get("followup_due_at")
                    if self.local_day and prior.get("source_status") != task.get("status_code"):
                        if task.get("status_code") == "completed":
                            result = "completed"
                            followup = followup_due = None
                        elif result == "completed":
                            result = "incomplete"
                    conn.execute(
                        """
                        UPDATE daily_review_task_items
                        SET source_version = ?, source_snapshot_json = ?,
                            source_title = ?, source_due_at = ?, source_status = ?,
                            group_type = ?, source_deleted = 0, source_changed = ?,
                            review_result = ?, followup_action = ?, followup_due_at = ?,
                            updated_at = ?, version = version + 1
                        WHERE id = ?
                        """,
                        (
                            task.get("version"),
                            snapshot_json,
                            task.get("title") or "未命名任务",
                            task.get("due_at"),
                            task.get("status_code"),
                            group_type,
                            int(source_changed),
                            result,
                            followup,
                            followup_due,
                            now,
                            prior["id"],
                        ),
                    )
                    changed = True
            fingerprint_rows.append(
                {"id": task_id, "version": task.get("version"), "group": group_type}
            )

        for task_id, prior in existing.items():
            if task_id in current_ids:
                continue
            source = conn.execute(
                "SELECT is_deleted, version FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            deleted = source is None or bool(source["is_deleted"])
            source_changed = True
            if bool(prior.get("source_deleted")) != deleted or not bool(prior.get("source_changed")):
                conn.execute(
                    """
                    UPDATE daily_review_task_items
                    SET source_deleted = ?, source_changed = ?, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (int(deleted), int(source_changed), now, prior["id"]),
                )
                changed = True
            fingerprint_rows.append(
                {
                    "id": task_id,
                    "version": None if source is None else source["version"],
                    "deleted": deleted,
                    "retained": True,
                }
            )
        return changed, len(existing.keys() | current_ids), _fingerprint(fingerprint_rows)

    def _refresh_finance(
        self,
        conn,
        session: Mapping[str, Any],
        review_date: str,
    ) -> tuple[bool, int, str]:
        day_sql = "substr(t.occurred_at, 1, 10)"
        if self.local_day:
            conn.create_function("review_local_day", 1, self.local_day)
            day_sql = "review_local_day(t.occurred_at)"
        rows = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT t.*, tc.name AS category_name, a.name AS account_name,
                       ca.name AS counterparty_name
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                LEFT JOIN accounts ca ON ca.id = t.counterparty_account_id
                LEFT JOIN transaction_categories tc ON tc.id = t.category_id
                WHERE t.user_id = ? AND t.is_deleted = 0
                  AND {day_sql} = ?
                ORDER BY t.occurred_at, t.created_at
                """,
                (session["user_id"], review_date),
            ).fetchall()
        ]
        existing = {
            str(row["source_transaction_id"]): dict(row)
            for row in conn.execute(
                """
                SELECT * FROM daily_review_finance_items
                WHERE review_id = ? AND source_transaction_id IS NOT NULL
                """,
                (session["review_id"],),
            ).fetchall()
        }
        now = utc_now_iso()
        changed = False
        current_ids: set[str] = set()
        fingerprint_rows: list[dict[str, Any]] = []
        for transaction in rows:
            transaction_id = str(transaction["id"])
            current_ids.add(transaction_id)
            snapshot_json = _json_dump(_finance_snapshot(transaction))
            prior = existing.get(transaction_id)
            if prior is None:
                conn.execute(
                    """
                    INSERT INTO daily_review_finance_items(
                        id, review_id, source_transaction_id, source_version,
                        source_snapshot_json, amount_cents, transaction_type,
                        category_id, category_name, occurred_at, account_id,
                        source_deleted, source_changed, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        session["review_id"],
                        transaction_id,
                        transaction.get("version"),
                        snapshot_json,
                        int(transaction.get("amount_cents") or 0),
                        transaction["transaction_type"],
                        transaction.get("category_id"),
                        transaction.get("category_name"),
                        transaction["occurred_at"],
                        transaction.get("account_id"),
                        now,
                        now,
                    ),
                )
                changed = True
            else:
                source_changed = bool(prior.get("source_changed")) or (
                    int(prior.get("source_version") or 0)
                    != int(transaction.get("version") or 0)
                    or str(prior.get("source_snapshot_json") or "{}") != snapshot_json
                )
                needs_update = any(
                    [
                        int(prior.get("source_version") or 0)
                        != int(transaction.get("version") or 0),
                        str(prior.get("source_snapshot_json") or "{}") != snapshot_json,
                        bool(prior.get("source_deleted")),
                        bool(prior.get("source_changed")) != source_changed,
                    ]
                )
                if needs_update:
                    conn.execute(
                        """
                        UPDATE daily_review_finance_items
                        SET source_version = ?, source_snapshot_json = ?,
                            amount_cents = ?, transaction_type = ?, category_id = ?,
                            category_name = ?, occurred_at = ?, account_id = ?,
                            source_deleted = 0, source_changed = ?, updated_at = ?,
                            version = version + 1
                        WHERE id = ?
                        """,
                        (
                            transaction.get("version"),
                            snapshot_json,
                            int(transaction.get("amount_cents") or 0),
                            transaction["transaction_type"],
                            transaction.get("category_id"),
                            transaction.get("category_name"),
                            transaction["occurred_at"],
                            transaction.get("account_id"),
                            int(source_changed),
                            now,
                            prior["id"],
                        ),
                    )
                    changed = True
            fingerprint_rows.append(
                {"id": transaction_id, "version": transaction.get("version")}
            )

        for transaction_id, prior in existing.items():
            if transaction_id in current_ids:
                continue
            source = conn.execute(
                "SELECT is_deleted, version FROM transactions WHERE id = ?",
                (transaction_id,),
            ).fetchone()
            deleted = source is None or bool(source["is_deleted"]) or bool(self.local_day)
            if bool(prior.get("source_deleted")) != deleted or not bool(prior.get("source_changed")):
                conn.execute(
                    """
                    UPDATE daily_review_finance_items
                    SET source_deleted = ?, source_changed = 1, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (int(deleted), now, prior["id"]),
                )
                changed = True
            fingerprint_rows.append(
                {
                    "id": transaction_id,
                    "version": None if source is None else source["version"],
                    "deleted": deleted,
                    "retained": True,
                }
            )
        return changed, len(existing.keys() | current_ids), _fingerprint(fingerprint_rows)

    def _workspace(self, review_id: str) -> dict[str, Any]:
        conn = self.connection_manager.connect()
        try:
            session = self._require_session(conn, review_id)
            tasks = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM daily_review_task_items
                    WHERE review_id = ?
                    ORDER BY CASE group_type
                        WHEN 'due_today' THEN 0
                        WHEN 'completed_today' THEN 1
                        ELSE 2 END,
                        COALESCE(source_due_at, '9999-12-31'), source_title
                    """,
                    (review_id,),
                ).fetchall()
            ]
            finance_items = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM daily_review_finance_items
                    WHERE review_id = ?
                    ORDER BY occurred_at, created_at
                    """,
                    (review_id,),
                ).fetchall()
            ]
            for item in tasks:
                item["source_snapshot"] = _json_load(item.get("source_snapshot_json"), {})
            for item in finance_items:
                item["source_snapshot"] = _json_load(item.get("source_snapshot_json"), {})
            session_payload = dict(session)
            session_payload["point_snapshot"] = _json_load(
                session_payload.get("point_snapshot_json"), {}
            )
            session_payload["state_snapshot"] = _json_load(
                session_payload.get("state_snapshot_json"), {}
            )
            session_payload["locked_snapshot"] = _json_load(
                session_payload.get("locked_snapshot_json"), None
            )
            return {
                "review_id": review_id,
                "session": session_payload,
                "task_items": tasks,
                "finance_items": finance_items,
                "finance_summary": _finance_summary(finance_items),
                "missing": self._missing(conn, session),
            }
        finally:
            conn.close()

    def _snapshot_payload(
        self,
        conn,
        session: Mapping[str, Any],
        *,
        captured_at: str,
    ) -> dict[str, Any]:
        tasks = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM daily_review_task_items WHERE review_id = ? ORDER BY created_at",
                (session["review_id"],),
            ).fetchall()
        ]
        finance = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM daily_review_finance_items WHERE review_id = ? ORDER BY occurred_at, created_at",
                (session["review_id"],),
            ).fetchall()
        ]
        attachments = [
            dict(row)
            for row in conn.execute(
                """
                SELECT a.id, a.display_name, a.storage_mode, a.original_path,
                       a.managed_path, a.mime_type, a.checksum_sha256,
                       a.verification_status, al.link_role
                FROM attachment_links al
                JOIN attachments a ON a.id = al.attachment_id
                WHERE al.entity_type = 'review_record' AND al.entity_id = ?
                  AND a.is_deleted = 0
                ORDER BY a.created_at
                """,
                (session["review_id"],),
            ).fetchall()
        ]
        session_snapshot = {
            key: value
            for key, value in dict(session).items()
            if key != "locked_snapshot_json"
        }
        return {
            "captured_at": captured_at,
            "session": session_snapshot,
            "task_items": tasks,
            "finance_items": finance,
            "finance_summary": _finance_summary(finance),
            "point_snapshot": _json_load(session.get("point_snapshot_json"), {}),
            "state_snapshot": _json_load(session.get("state_snapshot_json"), {}),
            "attachments": attachments,
        }

    def _daily_source_payload(self, conn, session: Mapping[str, Any]) -> dict[str, Any]:
        if session["main_status"] == "locked" and session.get("locked_snapshot_json"):
            locked = _json_load(session["locked_snapshot_json"], {})
            return {
                "review_id": session["review_id"],
                "review_date": session["review_date"],
                "main_status": "locked",
                "task_items": locked.get("task_items", []),
                "finance_items": locked.get("finance_items", []),
                "summary_markdown": locked.get("session", {}).get("summary_markdown"),
                "summary_plain_text": locked.get("session", {}).get("summary_plain_text"),
                "point_snapshot": locked.get("point_snapshot", {}),
                "state_snapshot": locked.get("state_snapshot", {}),
            }
        task_items = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM daily_review_task_items WHERE review_id = ?",
                (session["review_id"],),
            ).fetchall()
        ]
        finance_items = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM daily_review_finance_items WHERE review_id = ? ORDER BY occurred_at",
                (session["review_id"],),
            ).fetchall()
        ]
        return {
            "review_id": session["review_id"],
            "review_date": session["review_date"],
            "main_status": session["main_status"],
            "task_items": task_items,
            "finance_items": finance_items,
            "summary_markdown": session.get("summary_markdown"),
            "summary_plain_text": session.get("summary_plain_text"),
            "point_snapshot": _json_load(session.get("point_snapshot_json"), {}),
            "state_snapshot": _json_load(session.get("state_snapshot_json"), {}),
        }

    def _missing(self, conn, session: Mapping[str, Any]) -> dict[str, Any]:
        task_rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT id, source_task_id, source_title
                FROM daily_review_task_items
                WHERE review_id = ? AND group_type = 'due_today'
                  AND review_result IS NULL AND source_deleted = 0
                ORDER BY COALESCE(source_due_at, '9999-12-31'), source_title
                """,
                (session["review_id"],),
            ).fetchall()
        ]
        return {
            "tasks": task_rows,
            "finance": session["finance_section_status"] != "completed",
            "summary": session["summary_section_status"] != "completed",
        }

    # ------------------------------------------------------------------
    # Internal periodic and persistence helpers
    # ------------------------------------------------------------------
    def _save_periodic_version(
        self,
        conn,
        details: Mapping[str, Any],
        *,
        change_type: str,
        reason: str | None = None,
    ) -> None:
        version_number = int(
            conn.execute(
                """
                SELECT COALESCE(MAX(version_number), 0) + 1
                FROM periodic_review_versions WHERE review_id = ?
                """,
                (details["review_id"],),
            ).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO periodic_review_versions(
                id, review_id, version_number, change_type,
                source_review_ids_json, source_fingerprint, snapshot_json,
                reason, created_by_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                details["review_id"],
                version_number,
                change_type,
                details.get("source_review_ids_json") or "[]",
                details.get("source_fingerprint"),
                _json_dump(dict(details)),
                reason,
                details.get("user_id"),
                utc_now_iso(),
            ),
        )

    def _periodic_payload(self, row: Mapping[str, Any]) -> dict[str, Any]:
        payload = dict(row)
        for raw_key, parsed_key, default in [
            ("source_review_ids_json", "source_review_ids", []),
            ("income_category_summary_json", "income_categories", {}),
            ("expense_category_summary_json", "expense_categories", {}),
            ("daily_summaries_json", "daily_summaries", []),
            ("stage_issues_json", "stage_issues", []),
            ("point_summary_json", "point_summary", {}),
            ("state_summary_json", "state_summary", {}),
            ("aggregate_json", "aggregate", {}),
        ]:
            payload[parsed_key] = _json_load(payload.get(raw_key), default)
        return payload

    def _require_periodic(self, conn, review_id: str) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT prd.*, rr.user_id, rr.period_start, rr.period_end,
                   rr.title, rr.status AS legacy_status
            FROM periodic_review_details prd
            JOIN review_records rr ON rr.id = prd.review_id
            WHERE prd.review_id = ? AND rr.is_deleted = 0
            """,
            (review_id,),
        ).fetchone()
        if row is None:
            raise ValidationError("周期复盘不存在")
        return dict(row)

    def _write_history(
        self,
        conn,
        *,
        review_id: str,
        user_id: str | None,
        change_type: str,
        section_type: str | None = None,
        reason: str | None = None,
        before: Any = None,
        after: Any = None,
        metadata: Any = None,
        version_before: int | None = None,
        version_after: int | None = None,
    ) -> None:
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO review_change_history(
                id, review_id, section_type, change_type, actor_user_id,
                reason, before_json, after_json, metadata_json,
                version_before, version_after, changed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                review_id,
                section_type,
                change_type,
                user_id,
                reason,
                None if before is None else _json_dump(before),
                None if after is None else _json_dump(after),
                None if metadata is None else _json_dump(metadata),
                version_before,
                version_after,
                now,
                now,
            ),
        )

    def _sync_legacy_status(
        self,
        conn,
        review_id: str,
        status: str,
        *,
        completed_at: str | None,
    ) -> None:
        if status not in {"draft", "completed"}:
            raise ValidationError("兼容复盘状态无效")
        conn.execute(
            """
            UPDATE review_records
            SET status = ?, completed_at = ?, updated_at = ?, version = version + 1
            WHERE id = ? AND is_deleted = 0
            """,
            (status, completed_at, utc_now_iso(), review_id),
        )

    def _legacy_answers(self, conn, review_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT answers_json FROM review_records WHERE id = ?",
            (review_id,),
        ).fetchone()
        return _json_load(None if row is None else row["answers_json"], {})

    def _point_snapshot(self, conn, user_id: str, review_date: str) -> dict[str, Any]:
        day_sql = "substr(pt.occurred_at, 1, 10)"
        if self.local_day:
            conn.create_function("review_local_day", 1, self.local_day)
            day_sql = "review_local_day(pt.occurred_at)"
        rows = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT pt.id, pt.transaction_type, pt.points_delta,
                       pt.description, pt.related_entity_type,
                       pt.related_entity_id, pt.occurred_at
                FROM point_transactions pt
                JOIN point_accounts pa ON pa.id = pt.point_account_id
                WHERE pa.user_id = ? AND {day_sql} = ?
                ORDER BY pt.occurred_at, pt.created_at
                """,
                (user_id, review_date),
            ).fetchall()
        ]
        return {
            "review_date": review_date,
            "points_delta": sum(int(row.get("points_delta") or 0) for row in rows),
            "transactions": rows,
        }

    def _state_snapshot(self, conn, user_id: str, review_date: str) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT * FROM daily_state_checkins
            WHERE user_id = ? AND checkin_date = ?
            """,
            (user_id, review_date),
        ).fetchone()
        return {} if row is None else dict(row)

    def _require_user(self, conn, user_id: str) -> None:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
            raise ValidationError("用户不存在")

    def _require_session(self, conn, review_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM daily_review_sessions WHERE review_id = ?",
            (review_id,),
        ).fetchone()
        if row is None:
            raise ValidationError("每日复盘不存在")
        return dict(row)

    def _require_editable_session(self, conn, review_id: str) -> dict[str, Any]:
        session = self._require_session(conn, review_id)
        if session["main_status"] == "locked":
            raise ValidationError("已锁定复盘不可修改，请先解锁")
        if session["main_status"] == "abandoned":
            raise ValidationError("已放弃复盘不可修改，请先恢复")
        return session

    def _resolve_task_item(
        self,
        conn,
        review_id: str,
        decision: Mapping[str, Any],
    ) -> dict[str, Any]:
        item_id = decision.get("item_id", decision.get("id"))
        source_task_id = decision.get("source_task_id", decision.get("task_id"))
        if item_id is not None:
            row = conn.execute(
                "SELECT * FROM daily_review_task_items WHERE id = ? AND review_id = ?",
                (str(item_id), review_id),
            ).fetchone()
        elif source_task_id is not None:
            row = conn.execute(
                """
                SELECT * FROM daily_review_task_items
                WHERE source_task_id = ? AND review_id = ?
                """,
                (str(source_task_id), review_id),
            ).fetchone()
        else:
            raise ValidationError("任务复盘决定缺少任务标识")
        if row is None:
            raise ValidationError("任务复盘项不存在")
        return dict(row)

    def _get_session(self, review_id: str) -> dict[str, Any]:
        row = self._row(
            "SELECT * FROM daily_review_sessions WHERE review_id = ?",
            (review_id,),
        )
        if row is None:
            raise ValidationError("每日复盘不存在")
        return row

    @staticmethod
    def _session_state(session: Mapping[str, Any]) -> dict[str, Any]:
        keys = [
            "review_id",
            "main_status",
            "pending_confirmation",
            "task_section_status",
            "finance_section_status",
            "summary_section_status",
            "summary_markdown",
            "finance_confirmed_at",
            "submitted_at",
            "locked_at",
            "abandoned_at",
            "version",
        ]
        return {key: session.get(key) for key in keys}

    @staticmethod
    def _count(conn, table: str, review_id: str) -> int:
        return int(
            conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE review_id = ?",
                (review_id,),
            ).fetchone()[0]
        )

    def _row(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        conn = self.connection_manager.connect()
        try:
            row = conn.execute(sql, params).fetchone()
            return None if row is None else dict(row)
        finally:
            conn.close()

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        conn = self.connection_manager.connect()
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()


def _date_key(value: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValidationError("日期格式应为 YYYY-MM-DD") from exc


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _json_load(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _fingerprint(value: Any) -> str:
    return sha256(_json_dump(value).encode("utf-8")).hexdigest()


def _markdown_plain_text(markdown: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", markdown)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[`*_>#~-]+", " ", text)
    return " ".join(text.split()).strip()


def _normalize_decisions(
    decisions: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    if isinstance(decisions, Mapping):
        if any(key in decisions for key in ("id", "item_id", "task_id", "source_task_id")):
            return [dict(decisions)]
        normalized: list[dict[str, Any]] = []
        for key, value in decisions.items():
            if isinstance(value, Mapping):
                item = dict(value)
                item.setdefault("item_id", key)
            else:
                item = {"item_id": key, "review_result": value}
            normalized.append(item)
        return normalized
    return [dict(item) for item in decisions]


def _task_group(task: Mapping[str, Any], review_date: str, local_day=None) -> str:
    day = local_day or (lambda value: str(value or "")[:10])
    if day(task.get("due_at")) == review_date:
        return "due_today"
    if day(task.get("completed_at")) == review_date:
        return "completed_today"
    return "other_in_progress"


def _task_snapshot(task: Mapping[str, Any]) -> dict[str, Any]:
    keys = [
        "id",
        "title",
        "description",
        "source_type",
        "source_ref_id",
        "recurrence_rule_id",
        "recurrence_parent_id",
        "is_recurring_instance",
        "status_id",
        "status_code",
        "status_name",
        "priority",
        "risk_level",
        "planned_start_at",
        "due_at",
        "completed_at",
        "completion_summary",
        "created_at",
        "updated_at",
        "deleted_at",
        "is_deleted",
        "version",
    ]
    return {key: task.get(key) for key in keys}


def _finance_snapshot(transaction: Mapping[str, Any]) -> dict[str, Any]:
    keys = [
        "id",
        "transaction_type",
        "account_id",
        "account_name",
        "counterparty_account_id",
        "counterparty_name",
        "category_id",
        "category_name",
        "amount_cents",
        "occurred_at",
        "description",
        "related_transaction_id",
        "affects_budget",
        "adjustment_direction",
        "adjustment_scope",
        "created_at",
        "updated_at",
        "deleted_at",
        "is_deleted",
        "version",
    ]
    return {key: transaction.get(key) for key in keys}


def _finance_summary(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    active = [item for item in items if not bool(item.get("source_deleted"))]
    income = sum(
        int(item.get("amount_cents") or 0)
        for item in active
        if item.get("transaction_type") == "income"
    )
    expense = sum(
        int(item.get("amount_cents") or 0)
        for item in active
        if item.get("transaction_type") in EXPENSE_TYPES
    )
    income_categories: dict[str, int] = {}
    expense_categories: dict[str, int] = {}
    for item in active:
        category = str(item.get("category_name") or "未分类")
        amount = int(item.get("amount_cents") or 0)
        if item.get("transaction_type") == "income":
            income_categories[category] = income_categories.get(category, 0) + amount
        elif item.get("transaction_type") in EXPENSE_TYPES:
            expense_categories[category] = expense_categories.get(category, 0) + amount
    return {
        "total_income_cents": income,
        "total_expense_cents": expense,
        "net_income_cents": income - expense,
        "income_categories": income_categories,
        "expense_categories": expense_categories,
    }


def _aggregate_daily_sources(sources: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    task_completed_count = 0
    task_incomplete_count = 0
    total_income_cents = 0
    total_expense_cents = 0
    income_categories: dict[str, int] = {}
    expense_categories: dict[str, int] = {}
    daily_summaries: list[dict[str, Any]] = []
    stage_issues: list[dict[str, Any]] = []
    point_days: list[dict[str, Any]] = []
    state_days: list[dict[str, Any]] = []

    for source in sources:
        review_date = str(source.get("review_date"))
        for task in source.get("task_items", []):
            result = task.get("review_result")
            if result == "completed":
                task_completed_count += 1
            elif result == "incomplete":
                task_incomplete_count += 1
                stage_issues.append(
                    {
                        "review_date": review_date,
                        "task": task.get("source_title"),
                        "note": task.get("note"),
                        "followup_action": task.get("followup_action"),
                    }
                )
        finance = _finance_summary(source.get("finance_items", []))
        total_income_cents += finance["total_income_cents"]
        total_expense_cents += finance["total_expense_cents"]
        for key, value in finance["income_categories"].items():
            income_categories[key] = income_categories.get(key, 0) + int(value)
        for key, value in finance["expense_categories"].items():
            expense_categories[key] = expense_categories.get(key, 0) + int(value)
        daily_summaries.append(
            {
                "review_id": source.get("review_id"),
                "review_date": review_date,
                "status": source.get("main_status"),
                "summary_markdown": source.get("summary_markdown"),
                "summary_plain_text": source.get("summary_plain_text"),
            }
        )
        point_snapshot = source.get("point_snapshot") or {}
        point_days.append(
            {
                "review_date": review_date,
                "points_delta": int(point_snapshot.get("points_delta") or 0),
            }
        )
        state_snapshot = source.get("state_snapshot") or {}
        if state_snapshot:
            state_days.append(
                {
                    "review_date": review_date,
                    "mental_score": state_snapshot.get("mental_score"),
                    "physical_score": state_snapshot.get("physical_score"),
                    "sleep_score": state_snapshot.get("sleep_score"),
                    "exercised": state_snapshot.get("exercised"),
                    "notes": state_snapshot.get("notes"),
                }
            )

    task_total = task_completed_count + task_incomplete_count
    state_summary = {
        "days": state_days,
        "checkin_days": len(state_days),
        "mental_average": _average(state_days, "mental_score"),
        "physical_average": _average(state_days, "physical_score"),
        "sleep_average": _average(state_days, "sleep_score"),
        "exercise_days": sum(1 for row in state_days if bool(row.get("exercised"))),
    }
    return {
        "source_count": len(sources),
        "task_completed_count": task_completed_count,
        "task_incomplete_count": task_incomplete_count,
        "task_completion_rate": None if task_total == 0 else task_completed_count / task_total,
        "total_income_cents": total_income_cents,
        "total_expense_cents": total_expense_cents,
        "net_income_cents": total_income_cents - total_expense_cents,
        "income_categories": income_categories,
        "expense_categories": expense_categories,
        "daily_summaries": daily_summaries,
        "stage_issues": stage_issues,
        "point_summary": {
            "points_delta": sum(row["points_delta"] for row in point_days),
            "days": point_days,
        },
        "state_summary": state_summary,
    }


def _average(rows: Sequence[Mapping[str, Any]], key: str) -> float | None:
    values = [float(row[key]) for row in rows if row.get(key) is not None]
    return None if not values else round(sum(values) / len(values), 2)


def _has_missing(missing: Mapping[str, Any]) -> bool:
    return bool(missing.get("tasks") or missing.get("finance") or missing.get("summary"))
