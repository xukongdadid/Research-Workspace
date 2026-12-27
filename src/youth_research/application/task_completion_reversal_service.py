from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from youth_research.application.points_review_service import PointsReviewService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager


class TaskCompletionReversalService:
    """Reopen a completed task from a valid daily review and reverse its points."""

    def __init__(self, connection_manager: ConnectionManager) -> None:
        self.connection_manager = connection_manager
        self._points = PointsReviewService(connection_manager)

    def reopen_completed_task_with_points(
        self,
        *,
        user_id: str,
        task_id: str,
        review_id: str,
        review_task_item_id: str | None = None,
        reason: str,
        from_task_list: bool = False,
    ) -> dict[str, Any]:
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValidationError("重新打开已完成任务必须填写原因")

        with self.connection_manager.transaction() as conn:
            task = self._points._task(conn, task_id)
            if task["user_id"] != user_id:
                raise ValidationError("任务不存在")
            status = conn.execute(
                "SELECT code FROM task_statuses WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (task["status_id"], user_id),
            ).fetchone()
            if task.get("completed_at") is None or status is None or status["code"] != "completed":
                raise ValidationError("仅已完成任务可以撤销完成")

            session = conn.execute(
                """
                SELECT drs.review_id
                FROM daily_review_sessions drs
                JOIN review_records rr ON rr.id = drs.review_id
                WHERE drs.review_id = ? AND drs.user_id = ?
                  AND rr.user_id = ? AND rr.period_type = 'daily' AND rr.is_deleted = 0
                """,
                (review_id, user_id, user_id),
            ).fetchone()
            if session is None:
                raise ValidationError("每日复盘记录不存在或不属于当前用户")

            review_item = self._review_task_item(
                conn,
                review_id=review_id,
                task_id=task_id,
                review_task_item_id=review_task_item_id,
                allow_missing=from_task_list,
            )
            reward = self._latest_unreversed_reward(conn, task_id)
            if reward is None and not from_task_list:
                raise ValidationError("未找到可冲正的任务完成奖励")
            reward_units = 0 if reward is None else int(reward["points_delta"])
            if reward is not None and reward_units <= 0:
                raise ValidationError("任务完成奖励流水无效")

            already_reopened = conn.execute(
                """
                SELECT 1
                FROM task_completion_revisions
                WHERE task_id = ? AND action_type = 'reopened'
                  AND task_version_after = ?
                LIMIT 1
                """,
                (task_id, int(task["version"])),
            ).fetchone()
            if already_reopened is not None:
                raise ValidationError("本次任务完成已经撤销")

            won_bet_row = conn.execute(
                """
                SELECT * FROM point_bets
                WHERE task_id = ? AND user_id = ? AND status = 'won'
                LIMIT 1
                """,
                (task_id, user_id),
            ).fetchone()
            won_bet = None if won_bet_row is None else dict(won_bet_row)
            refrozen_stake = int((won_bet or {}).get("stake_points") or 0)
            attachment_snapshot = self._task_attachment_snapshot(conn, user_id, task_id)

            now = utc_now_iso()
            reward_id = None if reward is None else reward["id"]
            review_item_id = None if review_item is None else review_item["id"]
            reversal_transaction_id = None
            if reward_units or refrozen_stake:
                account = self._points._point_account(conn, user_id)
                _, reversal_transaction_id = self._points._apply_account_change(
                    conn,
                    account,
                    points_delta=-(reward_units + refrozen_stake),
                    frozen_delta=refrozen_stake,
                    transaction_type="manual_adjustment",
                    description="撤销任务完成并冲正积分",
                    point_bet_id=None if won_bet is None else won_bet["id"],
                    task_id=task_id,
                    related_entity_type="task_completion_reversal",
                    related_entity_id=task_id,
                    lifetime_delta=-reward_units,
                    metadata={
                        "related_entity_type": "task_completion_reversal",
                        "review_id": review_id,
                        "review_task_item_id": review_item_id,
                        "reward_transaction_id": reward_id,
                        "reward_points_reversed": reward_units,
                        "bet_id": None if won_bet is None else won_bet["id"],
                        "stake_points_refrozen": refrozen_stake,
                    },
                    occurred_at=now,
                )
            if won_bet is not None:
                cursor = conn.execute(
                    """
                    UPDATE point_bets
                    SET status = 'active', settled_at = NULL, updated_at = ?
                    WHERE id = ? AND user_id = ? AND status = 'won'
                    """,
                    (now, won_bet["id"], user_id),
                )
                if cursor.rowcount != 1:
                    raise ValidationError("押注状态已经变化，请重试")

            in_progress = self._points._status_by_code(conn, user_id, "in_progress")
            task_version_before = int(task["version"])
            cursor = conn.execute(
                """
                UPDATE tasks
                SET status_id = ?, completed_at = NULL, updated_at = ?, version = version + 1
                WHERE id = ? AND user_id = ? AND version = ?
                  AND completed_at IS NOT NULL AND is_deleted = 0
                """,
                (in_progress["id"], now, task_id, user_id, task_version_before),
            )
            if cursor.rowcount != 1:
                raise ValidationError("任务状态已经变化，请重试")
            reopened_task = self._points._task(conn, task_id)

            conn.execute(
                """
                INSERT INTO task_completion_revisions(
                    id, review_id, review_task_item_id, task_id, action_type,
                    completion_record_status, previous_completed_at,
                    previous_completion_summary, previous_attachments_json,
                    point_award_transaction_id, point_reversal_transaction_id,
                    task_version_before, task_version_after, before_json, after_json,
                    reason, applied_at, created_at, version
                ) VALUES (?, ?, ?, ?, 'reopened', 'revoked', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    str(uuid4()),
                    review_id,
                    review_item_id,
                    task_id,
                    task.get("completed_at"),
                    task.get("completion_summary"),
                    json.dumps(attachment_snapshot, ensure_ascii=False, default=str),
                    reward_id,
                    reversal_transaction_id,
                    task_version_before,
                    int(reopened_task["version"]),
                    json.dumps(task, ensure_ascii=False, default=str),
                    json.dumps(reopened_task, ensure_ascii=False, default=str),
                    clean_reason,
                    now,
                    now,
                ),
            )
            self._points._log(
                conn,
                user_id,
                "task",
                "update",
                "task",
                task_id,
                before=task,
                after={
                    **reopened_task,
                    "point_reversal_transaction_id": reversal_transaction_id,
                    "refrozen_stake_points": refrozen_stake,
                },
                reason=clean_reason,
            )
            return reopened_task

    @staticmethod
    def _review_task_item(
        conn,
        *,
        review_id: str,
        task_id: str,
        review_task_item_id: str | None,
        allow_missing: bool,
    ) -> dict[str, Any] | None:
        if review_task_item_id is None:
            row = conn.execute(
                """
                SELECT * FROM daily_review_task_items
                WHERE review_id = ? AND source_task_id = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (review_id, task_id),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM daily_review_task_items
                WHERE id = ? AND review_id = ? AND source_task_id = ?
                """,
                (review_task_item_id, review_id, task_id),
            ).fetchone()
        if row is None:
            if allow_missing and review_task_item_id is None:
                return None
            raise ValidationError("复盘任务项不存在或与任务不匹配")
        return dict(row)

    @staticmethod
    def _latest_unreversed_reward(conn, task_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT pt.*
            FROM point_transactions pt
            WHERE pt.task_id = ?
              AND pt.transaction_type IN ('task_reward','periodic_task_reward')
              AND NOT EXISTS (
                  SELECT 1
                  FROM task_completion_revisions tcr
                  WHERE tcr.point_award_transaction_id = pt.id
                    AND tcr.action_type = 'reopened'
                    AND tcr.completion_record_status = 'revoked'
              )
            ORDER BY pt.occurred_at DESC, pt.created_at DESC
            LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        return None if row is None else dict(row)

    @staticmethod
    def _task_attachment_snapshot(conn, user_id: str, task_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT a.id, a.display_name, a.storage_mode, a.original_path,
                   a.managed_path, a.mime_type, a.checksum_sha256, al.link_role
            FROM attachment_links al
            JOIN attachments a ON a.id = al.attachment_id
            WHERE al.entity_type = 'task' AND al.entity_id = ?
              AND a.user_id = ? AND a.is_deleted = 0
            ORDER BY al.created_at, a.id
            """,
            (task_id, user_id),
        ).fetchall()
        return [dict(row) for row in rows]
