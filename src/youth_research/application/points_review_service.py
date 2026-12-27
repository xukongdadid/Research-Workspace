from __future__ import annotations

from contextlib import contextmanager

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import uuid4

from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager

POINT_SCALE = 100
MONEY_QUANT = Decimal("0.01")
ORDINARY_TASK_REWARDS = {
    "low": 10 * POINT_SCALE,
    "medium": 20 * POINT_SCALE,
    "high": 50 * POINT_SCALE,
    "urgent": 100 * POINT_SCALE,
}
BET_LIMITS = {
    "low": 50 * POINT_SCALE,
    "medium": 100 * POINT_SCALE,
    "high": 300 * POINT_SCALE,
    "urgent": 500 * POINT_SCALE,
}
PERIODIC_TASK_REWARD = 5 * POINT_SCALE
DAILY_REVIEW_REWARD = 5 * POINT_SCALE
STREAK_REWARD = 5 * POINT_SCALE
DIRECT_LEVEL_TO_POINTS = 1200 * POINT_SCALE


@dataclass(frozen=True)
class MetricsSummary:
    completed_tasks: int
    unfinished_tasks: int
    points_delta: int

    def to_dict(self) -> dict[str, int]:
        return {
            "completed_tasks": self.completed_tasks,
            "unfinished_tasks": self.unfinished_tasks,
            "points_delta": self.points_delta,
        }


@dataclass(frozen=True)
class PointAccountSummary:
    available_points: int
    frozen_points: int
    lifetime_earned_points: int
    current_level: int
    level_progress_points: int
    next_level_required_points: int
    urgent_task_ready: int
    urgent_task_required: int
    waiting_for_urgent_task: bool

    @property
    def available_display(self) -> str:
        return format_points(self.available_points)

    @property
    def frozen_display(self) -> str:
        return format_points(self.frozen_points)

    @property
    def lifetime_display(self) -> str:
        return format_points(self.lifetime_earned_points)

    @property
    def progress_display(self) -> str:
        capped = min(self.level_progress_points, self.next_level_required_points)
        return f"{format_points(capped)}/{format_points(self.next_level_required_points)}"


@dataclass(frozen=True)
class RewardQuote:
    reward_kind: str
    level_delta: int
    point_delta: int
    description: str


class PointsReviewService:
    def __init__(self, connection_manager: ConnectionManager) -> None:
        self.connection_manager = connection_manager

    def adjust_points(self, *, user_id: str, delta: int | float | Decimal | str, description: str) -> Decimal:
        delta_units = to_point_units(delta)
        if delta_units == 0:
            raise ValidationError("积分调整不能为 0")
        with self.connection_manager.transaction() as conn:
            account = self._point_account(conn, user_id)
            account, _ = self._apply_account_change(
                conn,
                account,
                points_delta=delta_units,
                transaction_type="manual_adjustment",
                description=description,
                lifetime_delta=max(delta_units, 0),
                counts_toward_lifetime=delta_units > 0,
            )
            if delta_units > 0:
                account = self._advance_level(conn, user_id, account, reason=description)
            self._log(conn, user_id, "points", "update", "point_account", account["id"], reason=description)
            return units_to_decimal(account["balance_points"])

    def account_summary(self, *, user_id: str) -> PointAccountSummary:
        with self.connection_manager.transaction() as conn:
            account = self._point_account(conn, user_id)
            self._ensure_level_progress(conn, account)
            ready = self._eligible_urgent_task_count(conn, user_id)
            threshold = _level_threshold_for_target(min(int(account["current_level"]) + 1, 100))
            required = 1 if 50 <= int(account["current_level"]) < 100 else 0
            waiting = bool(required and account["level_progress_points"] >= threshold and ready <= 0)
            return PointAccountSummary(
                available_points=int(account["balance_points"]),
                frozen_points=int(account["frozen_points"]),
                lifetime_earned_points=int(account["lifetime_earned"]),
                current_level=int(account["current_level"]),
                level_progress_points=int(account["level_progress_points"]),
                next_level_required_points=threshold,
                urgent_task_ready=ready,
                urgent_task_required=required,
                waiting_for_urgent_task=waiting,
            )

    def place_bet(
        self,
        *,
        user_id: str,
        task_id: str,
        stake_points: int | float | Decimal | str,
        completion_reward: int | float | Decimal | str | None = None,
        failure_penalty: int | float | Decimal | str = 0,
        overdue_penalty: int | float | Decimal | str = 0,
    ) -> str:
        stake_units = to_point_units(stake_points)
        reward_units = 0 if completion_reward is None else to_point_units(completion_reward)
        failure_units = to_point_units(failure_penalty)
        overdue_units = to_point_units(overdue_penalty)
        if min(stake_units, reward_units, failure_units, overdue_units) < 0:
            raise ValidationError("积分押注参数不能为负")
        with self.connection_manager.transaction() as conn:
            task = self._task(conn, task_id)
            self._validate_task_can_bet(conn, task, stake_units)
            account = self._point_account(conn, user_id)
            bet_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO point_bets(
                    id, user_id, task_id, stake_points, completion_reward,
                    failure_penalty, overdue_penalty, status, locked_due_at,
                    locked_priority, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
                """,
                (
                    bet_id,
                    user_id,
                    task_id,
                    stake_units,
                    reward_units,
                    failure_units,
                    overdue_units,
                    task.get("due_at"),
                    task.get("priority"),
                    now,
                    now,
                ),
            )
            if stake_units:
                self._apply_account_change(
                    conn,
                    account,
                    points_delta=-stake_units,
                    frozen_delta=stake_units,
                    transaction_type="stake",
                    description="任务押注冻结",
                    point_bet_id=bet_id,
                    task_id=task_id,
                    occurred_at=now,
                )
            self._log(conn, user_id, "points", "create", "point_bet", bet_id)
            return bet_id

    def complete_task_with_points(
        self,
        *,
        user_id: str,
        task_id: str,
        completed_at: str,
        summary: str,
        expected_version: int,
    ) -> dict[str, Any]:
        if not summary.strip():
            raise ValidationError("完成任务必须填写总结")
        with self.connection_manager.transaction() as conn:
            task = self._task(conn, task_id)
            if task.get("completed_at"):
                raise ValidationError("任务已经完成，不能重复结算")
            completed_status = self._status_by_code(conn, user_id, "completed")
            now = utc_now_iso()
            cursor = conn.execute(
                """
                UPDATE tasks
                SET status_id = ?, completed_at = ?, completion_summary = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND version = ? AND is_deleted = 0
                """,
                (completed_status["id"], completed_at, summary.strip(), now, task_id, expected_version),
            )
            if cursor.rowcount != 1:
                raise ValidationError("任务完成失败")

            account = self._point_account(conn, user_id)
            bet = self._active_bet(conn, task_id)
            if bet is not None:
                account = self._settle_bet_for_completion(conn, account, bet, task, completed_at)

            reward_units = self._task_completion_reward(conn, user_id, task, bet)
            if reward_units > 0 and not self._task_reward_already_paid(conn, task_id):
                tx_type = "periodic_task_reward" if _is_periodic_task(task) else "task_reward"
                account, _ = self._apply_account_change(
                    conn,
                    account,
                    points_delta=reward_units,
                    transaction_type=tx_type,
                    description="周期任务奖励" if tx_type == "periodic_task_reward" else "任务基础完成奖励",
                    task_id=task_id,
                    related_entity_type="task",
                    related_entity_id=task_id,
                    lifetime_delta=reward_units,
                    counts_toward_lifetime=True,
                    occurred_at=completed_at,
                )
                account = self._award_streak_milestones(conn, user_id, account, completed_at)
                self._advance_level(conn, user_id, account, reason="任务完成奖励", task_id=task_id)
            self._log(
                conn,
                user_id,
                "task",
                "update",
                "task",
                task_id,
                before=task,
                after={"completed_at": completed_at, "summary": summary.strip()},
            )
            return self._task(conn, task_id)

    def mark_task_failed_with_points(self, *, user_id: str, task_id: str, reason: str) -> None:
        if not reason.strip():
            raise ValidationError("标记未完成必须填写原因")
        with self.connection_manager.transaction() as conn:
            task = self._task(conn, task_id)
            cancelled = self._status_by_code(conn, user_id, "cancelled")
            now = utc_now_iso()
            conn.execute(
                "UPDATE tasks SET status_id = ?, updated_at = ?, version = version + 1 WHERE id = ? AND is_deleted = 0",
                (cancelled["id"], now, task_id),
            )
            bet = self._active_bet(conn, task_id)
            if bet is not None:
                account = self._point_account(conn, user_id)
                due_at = str(bet.get("locked_due_at") or task.get("due_at") or "")
                if due_at and now > due_at:
                    self._settle_bet_failed(conn, account, bet, due_at, reason="押注逾期失败")
                else:
                    self._cancel_active_bet(conn, account, bet, reason=reason.strip())
            self._log(conn, user_id, "task", "update", "task", task_id, before=task, reason=reason.strip())

    def settle_overdue_bets(self, *, user_id: str) -> int:
        now = utc_now_iso()
        settled = 0
        with self.connection_manager.transaction() as conn:
            rows = conn.execute(
                """
                SELECT pb.*, t.completed_at, t.status_id
                FROM point_bets pb
                JOIN tasks t ON t.id = pb.task_id AND t.is_deleted = 0
                WHERE pb.user_id = ? AND pb.status = 'active'
                  AND COALESCE(pb.locked_due_at, t.due_at) IS NOT NULL
                  AND COALESCE(pb.locked_due_at, t.due_at) < ?
                  AND t.completed_at IS NULL
                """,
                (user_id, now),
            ).fetchall()
            for row in rows:
                account = self._point_account(conn, user_id)
                due_at = str(row["locked_due_at"] or "")
                self._settle_bet_failed(conn, account, dict(row), due_at, reason="软件启动时结算逾期押注")
                settled += 1
        return settled

    def cancel_bet(self, *, user_id: str, bet_id: str, reason: str) -> None:
        if not reason.strip():
            raise ValidationError("取消押注必须填写原因")
        with self.connection_manager.transaction() as conn:
            bet = self._bet(conn, bet_id, user_id=user_id)
            if bet["status"] != "active":
                raise ValidationError("只有进行中的押注可以取消")
            account = self._point_account(conn, user_id)
            self._cancel_active_bet(conn, account, bet, reason=reason.strip())

    def collect_metrics(self, *, user_id: str, period_start: str, period_end: str) -> MetricsSummary:
        conn = self.connection_manager.connect()
        try:
            completed = conn.execute(
                """
                SELECT COUNT(*) FROM tasks
                WHERE user_id = ? AND is_deleted = 0 AND completed_at >= ? AND completed_at <= ?
                """,
                (user_id, period_start, period_end),
            ).fetchone()[0]
            unfinished = conn.execute(
                """
                SELECT COUNT(*) FROM tasks
                WHERE user_id = ? AND is_deleted = 0 AND (completed_at IS NULL) AND due_at >= ? AND due_at <= ?
                """,
                (user_id, period_start, period_end),
            ).fetchone()[0]
            points_delta = conn.execute(
                """
                SELECT COALESCE(SUM(pt.points_delta), 0)
                FROM point_transactions pt
                JOIN point_accounts pa ON pt.point_account_id = pa.id
                WHERE pa.user_id = ? AND pt.occurred_at >= ? AND pt.occurred_at <= ?
                """,
                (user_id, period_start, period_end),
            ).fetchone()[0]
            return MetricsSummary(completed, unfinished, points_delta)
        finally:
            conn.close()

    def create_review(
        self,
        *,
        user_id: str,
        period_type: str,
        period_start: str,
        period_end: str,
        selected_metrics: dict[str, Any] | None = None,
    ) -> str:
        with self.connection_manager.transaction() as conn:
            template = conn.execute(
                """
                SELECT id FROM review_templates
                WHERE user_id = ? AND period_type = ? AND is_default = 1 AND is_deleted = 0
                """,
                (user_id, period_type),
            ).fetchone()
            now = utc_now_iso()
            review_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO review_records(
                    id, user_id, template_id, period_type, period_start, period_end, title,
                    selected_metrics_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)
                """,
                (
                    review_id,
                    user_id,
                    None if template is None else template["id"],
                    period_type,
                    period_start,
                    period_end,
                    f"{period_type} review {period_start}",
                    None if selected_metrics is None else json.dumps(selected_metrics, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            return review_id

    def save_review_answers(self, *, review_id: str, answers: dict[str, Any], complete: bool = False) -> None:
        with self.connection_manager.transaction() as conn:
            review = self._review(conn, review_id)
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE review_records
                SET answers_json = ?, status = ?, completed_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (
                    json.dumps(answers, ensure_ascii=False),
                    "completed" if complete else "draft",
                    now if complete else None,
                    now,
                    review_id,
                ),
            )
            if complete and review["period_type"] == "daily" and review.get("status") != "completed":
                self._award_daily_review(conn, str(review["user_id"]), review_id, str(review["period_start"]), now)

    def generate_ai_review_suggestion(self, *, review_id: str, suggestion: str, save: bool = False) -> str:
        if save:
            with self.connection_manager.transaction() as conn:
                conn.execute(
                    "UPDATE review_records SET ai_suggestion = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (suggestion, utc_now_iso(), review_id),
                )
        return suggestion

    def upsert_daily_state(
        self,
        *,
        user_id: str,
        checkin_date: str,
        mental_score: int,
        physical_score: int,
        sleep_score: int,
        exercised: bool,
        notes: str | None = None,
    ) -> str:
        for score in (mental_score, physical_score, sleep_score):
            if score < 1 or score > 5:
                raise ValidationError("状态评分必须在 1 到 5 之间")
        with self.connection_manager.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM daily_state_checkins WHERE user_id = ? AND checkin_date = ?",
                (user_id, checkin_date),
            ).fetchone()
            now = utc_now_iso()
            if existing:
                conn.execute(
                    """
                    UPDATE daily_state_checkins
                    SET mental_score = ?, physical_score = ?, sleep_score = ?, exercised = ?, notes = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (mental_score, physical_score, sleep_score, int(exercised), notes, now, existing["id"]),
                )
                return existing["id"]
            checkin_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO daily_state_checkins(
                    id, user_id, checkin_date, mental_score, physical_score, sleep_score,
                    exercised, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (checkin_id, user_id, checkin_date, mental_score, physical_score, sleep_score, int(exercised), notes, now, now),
            )
            return checkin_id

    def list_reward_categories(self, *, user_id: str) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT * FROM reward_categories
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY is_system DESC, sort_order, name
            """,
            (user_id,),
        )

    def create_reward_category(self, *, user_id: str, name: str) -> str:
        if not name.strip():
            raise ValidationError("奖励分类名称不能为空")
        with self.connection_manager.transaction() as conn:
            category_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO reward_categories(id, user_id, name, is_system, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, 0, 100, ?, ?)
                """,
                (category_id, user_id, name.strip(), now, now),
            )
            return category_id

    def list_reward_items(
        self,
        *,
        user_id: str,
        keyword: str | None = None,
        category_id: str | None = None,
        redeemable: bool | None = None,
    ) -> list[dict[str, Any]]:
        account = self.account_summary(user_id=user_id)
        now = _parse_iso(utc_now_iso())
        where = ["ri.user_id = ?", "ri.is_deleted = 0"]
        params: list[Any] = [user_id]
        if keyword:
            where.append("(ri.name LIKE ? OR ri.description LIKE ?)")
            params.extend([f"%{keyword.strip()}%", f"%{keyword.strip()}%"])
        if category_id:
            where.append("ri.category_id = ?")
            params.append(category_id)
        rows = self._rows(
            f"""
            SELECT ri.*, rc.name AS category_name,
                   (SELECT COUNT(*) FROM reward_redemptions rr
                    WHERE rr.reward_item_id = ri.id AND rr.status = 'pending') AS pending_count
            FROM reward_items ri
            JOIN reward_categories rc ON rc.id = ri.category_id
            WHERE {' AND '.join(where)}
            ORDER BY rc.sort_order, ri.cost_points, ri.name
            """,
            tuple(params),
        )
        results = []
        for row in rows:
            cooldown_ends = _cooldown_ends_at(row.get("last_redeemed_at"), int(row.get("cooldown_hours") or 168))
            in_cooldown = bool(cooldown_ends and _parse_iso(cooldown_ends) > now)
            can_redeem = bool(row["is_enabled"]) and account.available_points >= int(row["cost_points"]) and not in_cooldown
            row.update(
                {
                    "cooldown_ends_at": cooldown_ends,
                    "cooldown_status": ("已停用" if not row["is_enabled"] else "冷却中" if in_cooldown else "可兑换"),
                    "can_redeem": can_redeem,
                    "cost_display": format_points(row["cost_points"]),
                }
            )
            if redeemable is None or bool(redeemable) == bool(can_redeem):
                results.append(row)
        return results

    def create_reward_item(
        self,
        *,
        user_id: str,
        category_id: str | None = None,
        name: str,
        cost_points: int | float | Decimal | str,
        description: str | None = None,
    ) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValidationError("奖励名称不能为空")
        if len(name.strip()) > 80:
            raise ValidationError("奖励名称不能超过 80 个字符")
        try:
            cost_units = to_point_units(cost_points)
        except (ArithmeticError, ValueError) as error:
            raise ValidationError("奖励积分必须是有效数字") from error
        if cost_units > 2**63 - 1:
            raise ValidationError("奖励积分超出范围")
        if cost_units <= 0:
            raise ValidationError("奖励所需积分必须大于 0")
        with self.connection_manager.transaction() as conn:
            if not category_id:
                default = conn.execute(
                    """SELECT id FROM reward_categories
                       WHERE name = ? AND user_id = ? AND is_deleted = 0
                       ORDER BY created_at, id LIMIT 1""", ("个人奖励", user_id),
                ).fetchone()
                category_id = default["id"] if default else str(uuid4())
                if default is None:
                    now = utc_now_iso()
                    conn.execute(
                        """INSERT INTO reward_categories
                           (id, user_id, name, is_system, sort_order, created_at, updated_at)
                           VALUES (?, ?, ?, 0, 100, ?, ?)""",
                        (category_id, user_id, "个人奖励", now, now),
                    )
            category = conn.execute(
                "SELECT id FROM reward_categories WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (category_id, user_id),
            ).fetchone()
            if category is None:
                raise ValidationError("奖励分类不存在")
            reward_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO reward_items(
                    id, user_id, category_id, name, description, cost_points,
                    cooldown_hours, is_system, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 168, 0, ?, ?)
                """,
                (reward_id, user_id, category_id, name.strip(), description, cost_units, now, now),
            )
            return reward_id

    def toggle_reward_item(self, *, user_id: str, reward_item_id: str, enabled: bool) -> None:
        if not isinstance(enabled, bool):
            raise ValidationError("奖励启用状态无效")
        with self.connection_manager.transaction() as conn:
            updated = conn.execute(
                """UPDATE reward_items SET is_enabled = ?, updated_at = ?, version = version + 1
                   WHERE id = ? AND user_id = ? AND is_deleted = 0 AND is_system = 0""",
                (int(enabled), utc_now_iso(), reward_item_id, user_id),
            )
            if not updated.rowcount:
                raise ValidationError("奖励不存在")

    def delete_reward_item(self, *, user_id: str, reward_item_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            deleted = conn.execute(
                """UPDATE reward_items SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                   WHERE id = ? AND user_id = ? AND is_deleted = 0 AND is_system = 0""",
                (now, now, reward_item_id, user_id),
            )
            if not deleted.rowcount:
                raise ValidationError("奖励不存在")

    def redeem_reward(self, *, user_id: str, reward_item_id: str) -> str:
        with self.connection_manager.transaction() as conn:
            reward = self.get_reward_item(conn, user_id, reward_item_id)
            if not reward["is_enabled"]:
                raise ValidationError("该奖励已停用")
            now = utc_now_iso()
            cooldown_ends = _cooldown_ends_at(reward.get("last_redeemed_at"), int(reward.get("cooldown_hours") or 168))
            if cooldown_ends and _parse_iso(cooldown_ends) > _parse_iso(now):
                raise ValidationError("该奖励仍在冷却中")
            account = self._point_account(conn, user_id)
            cost = int(reward["cost_points"])
            if account["balance_points"] < cost or account["balance_points"] < 0:
                raise ValidationError("当前积分不足，不能兑换奖励")
            redemption_id = str(uuid4())
            cooldown_ends = _add_hours(now, int(reward.get("cooldown_hours") or 168))
            conn.execute(
                """
                INSERT INTO reward_redemptions(
                    id, user_id, reward_item_id, reward_name, category_name, cost_points,
                    status, redeemed_at, cooldown_ends_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                """,
                (
                    redemption_id,
                    user_id,
                    reward_item_id,
                    reward["name"],
                    reward["category_name"],
                    cost,
                    now,
                    cooldown_ends,
                    now,
                    now,
                ),
            )
            self._apply_account_change(
                conn,
                account,
                points_delta=-cost,
                transaction_type="reward_redemption",
                description=f"兑换奖励：{reward['name']}",
                related_entity_type="reward_redemption",
                related_entity_id=redemption_id,
                reward_redemption_id=redemption_id,
                occurred_at=now,
            )
            conn.execute(
                "UPDATE reward_items SET last_redeemed_at = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (now, now, reward_item_id),
            )
            self._log(conn, user_id, "points", "create", "reward_redemption", redemption_id)
            return redemption_id

    def fulfill_redemption(
        self,
        *,
        user_id: str,
        redemption_id: str,
        fulfilled_at: str,
        note: str,
        proof_path: str | None = None,
    ) -> None:
        if not fulfilled_at.strip() or not note.strip():
            raise ValidationError("兑现时必须填写实际兑现时间和说明")
        with self.connection_manager.transaction() as conn:
            redemption = self._redemption(conn, user_id, redemption_id)
            if redemption["status"] != "pending":
                raise ValidationError("只有待兑现奖励可以确认兑现")
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE reward_redemptions
                SET status = 'fulfilled', fulfilled_at = ?, fulfillment_note = ?, proof_path = ?,
                    updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (fulfilled_at, note.strip(), proof_path, now, redemption_id),
            )
            self._log(conn, user_id, "points", "update", "reward_redemption", redemption_id, reason="已兑现")

    def cancel_redemption(self, *, user_id: str, redemption_id: str, reason: str = "取消待兑现奖励") -> None:
        with self.connection_manager.transaction() as conn:
            redemption = self._redemption(conn, user_id, redemption_id)
            if redemption["status"] != "pending":
                raise ValidationError("只有待兑现奖励可以取消")
            cost = int(redemption["cost_points"])
            fee = _round_units(Decimal(cost) * Decimal("0.10"))
            refund = cost - fee
            now = utc_now_iso()
            account = self._point_account(conn, user_id)
            account, _ = self._apply_account_change(
                conn,
                account,
                points_delta=refund,
                transaction_type="redemption_refund",
                description=f"取消奖励退款：{redemption['reward_name']}",
                related_entity_type="reward_redemption",
                related_entity_id=redemption_id,
                reward_redemption_id=redemption_id,
                occurred_at=now,
            )
            self._write_point_transaction(
                conn,
                point_account_id=account["id"],
                transaction_type="redemption_cancel_fee",
                points_delta=0,
                balance_after=account["balance_points"],
                frozen_after=account["frozen_points"],
                lifetime_after=account["lifetime_earned"],
                description=f"取消手续费：{format_points(fee)}",
                related_entity_type="reward_redemption",
                related_entity_id=redemption_id,
                reward_redemption_id=redemption_id,
                metadata={"fee_points": fee, "reason": reason},
                occurred_at=now,
            )
            conn.execute(
                """
                UPDATE reward_redemptions
                SET status = 'cancelled', cancelled_at = ?, cancel_fee_points = ?, refund_points = ?,
                    updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (now, fee, refund, now, redemption_id),
            )
            self._log(conn, user_id, "points", "update", "reward_redemption", redemption_id, reason=reason)

    def list_reward_redemptions(self, *, user_id: str, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        where = ["user_id = ?"]
        params: list[Any] = [user_id]
        if status:
            where.append("status = ?")
            params.append(status)
        params.append(limit)
        rows = self._rows(
            f"""
            SELECT * FROM reward_redemptions
            WHERE {' AND '.join(where)}
            ORDER BY redeemed_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        for row in rows:
            row["cost_display"] = format_points(row["cost_points"])
            row["refund_display"] = format_points(row.get("refund_points") or 0)
            row["fee_display"] = format_points(row.get("cancel_fee_points") or 0)
        return rows

    def list_point_bets(self, *, user_id: str, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        where = ["pb.user_id = ?"]
        params: list[Any] = [user_id]
        if status:
            where.append("pb.status = ?")
            params.append(status)
        params.append(limit)
        rows = self._rows(
            f"""
            SELECT pb.*, t.title AS task_title, t.priority AS task_priority, t.due_at AS task_due_at
            FROM point_bets pb
            JOIN tasks t ON t.id = pb.task_id
            WHERE {' AND '.join(where)}
            ORDER BY pb.created_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        for row in rows:
            row["stake_display"] = format_points(row["stake_points"])
            row["reward_display"] = format_points(row.get("completion_reward") or 0)
            row["status_label"] = _bet_status_label(row.get("status"))
        return rows

    def list_point_transactions(self, *, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            SELECT pt.* FROM point_transactions pt
            JOIN point_accounts pa ON pa.id = pt.point_account_id
            WHERE pa.user_id = ?
            ORDER BY pt.occurred_at DESC, pt.created_at DESC
            LIMIT ?
            """,
            (user_id, limit),
        )
        for row in rows:
            row["points_display"] = format_signed_points(row["points_delta"])
            row["balance_display"] = format_points(row["balance_after"])
            row["frozen_display"] = format_signed_points(row.get("frozen_delta") or 0)
            row["lifetime_display"] = "是" if row.get("counts_toward_lifetime") else "否"
            row["level_change_display"] = "是" if row.get("triggered_level_change") else "否"
            row["type_label"] = _transaction_type_label(row.get("transaction_type"))
        return rows

    def quote_research_achievement_reward(
        self,
        *,
        achievement_type: str,
        recognition_level: str | None,
        author_role: str,
    ) -> RewardQuote:
        normalized_role = str(author_role or "").strip()
        normalized_level = str(recognition_level or "").strip()
        if achievement_type == "software_copyright":
            points = {"first": 100, "second": 60, "third": 30}.get(normalized_role, 0)
            return RewardQuote("points" if points else "none", 0, points * POINT_SCALE, "软件著作权登记奖励")
        if achievement_type == "patent":
            if normalized_role == "first":
                return RewardQuote("level", 1, 0, "专利受理直升 1 级")
            points = {"second": 720, "third": 360}.get(normalized_role, 0)
            return RewardQuote("points" if points else "none", 0, points * POINT_SCALE, "专利完成人积分奖励")

        base_levels = _achievement_base_levels(achievement_type, normalized_level)
        if base_levels <= 0:
            return RewardQuote("none", 0, 0, "暂不认定奖励")
        if normalized_role in {"first", "corresponding", "co_first", "co_corresponding"}:
            return RewardQuote("level", base_levels, 0, "科研成果等级奖励")
        ratio = {"second": Decimal("0.60"), "third": Decimal("0.30")}.get(normalized_role, Decimal("0"))
        points = _round_units(Decimal(base_levels * DIRECT_LEVEL_TO_POINTS) * ratio)
        return RewardQuote("points" if points else "none", 0, points, "科研成果作者积分奖励")

    @contextmanager
    def _achievement_transaction(self):
        from .life_vault_service import LifeConnectionManager, _authorize_research_access
        import sqlite3

        manager = self.connection_manager
        with manager.transaction() as conn:
            if not isinstance(manager, LifeConnectionManager) or not manager.vault.status()["enabled"]:
                yield conn
                return

            def authorize(action, table, column, database, trigger):
                if database == "research" and table == "research_achievements" and action in {
                    sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE,
                }:
                    return sqlite3.SQLITE_OK
                return _authorize_research_access(action, table, column, database, trigger)

            conn.set_authorizer(authorize)
            try:
                yield conn
            finally:
                conn.set_authorizer(_authorize_research_access)

    def confirm_research_achievement_reward(
        self,
        *,
        user_id: str,
        achievement_type: str,
        title: str,
        unique_identifier: str,
        recognition_level: str | None,
        author_role: str,
        trigger_status: str,
        occurred_at: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        if not title.strip() or not unique_identifier.strip():
            raise ValidationError("成果标题和唯一标识不能为空")
        quote = self.quote_research_achievement_reward(
            achievement_type=achievement_type,
            recognition_level=recognition_level,
            author_role=author_role,
        )
        with self._achievement_transaction() as conn:
            account = self._point_account(conn, user_id)
            before_level = int(account["current_level"])
            before_progress = int(account["level_progress_points"])
            now = utc_now_iso()
            achievement_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO research_achievements(
                    id, user_id, achievement_type, title, unique_identifier,
                    recognition_level, author_role, trigger_status, status, metadata_json,
                    occurred_at, confirmed_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?)
                """,
                (
                    achievement_id,
                    user_id,
                    achievement_type,
                    title.strip(),
                    unique_identifier.strip(),
                    recognition_level,
                    author_role,
                    trigger_status,
                    None if metadata is None else json.dumps(metadata, ensure_ascii=False),
                    occurred_at or now,
                    now,
                    now,
                    now,
                ),
            )
            account = self._apply_achievement_quote(conn, user_id, account, quote, achievement_id)
            record_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO achievement_reward_records(
                    id, user_id, achievement_id, reward_kind, level_delta, point_delta,
                    status, balance_after, level_before, level_after, progress_before,
                    progress_after, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    user_id,
                    achievement_id,
                    quote.reward_kind,
                    quote.level_delta,
                    quote.point_delta,
                    account["balance_points"],
                    before_level,
                    account["current_level"],
                    before_progress,
                    account["level_progress_points"],
                    now,
                    now,
                ),
            )
            self._log(conn, user_id, "points", "create", "research_achievement", achievement_id)
            return record_id

    def revoke_research_achievement_reward(self, *, user_id: str, reward_record_id: str, reason: str) -> None:
        if not reason.strip():
            raise ValidationError("撤销成果奖励必须填写原因")
        with self._achievement_transaction() as conn:
            record = conn.execute(
                """
                SELECT arr.*, ra.id AS achievement_id
                FROM achievement_reward_records arr
                JOIN research_achievements ra ON ra.id = arr.achievement_id
                WHERE arr.id = ? AND arr.user_id = ?
                """,
                (reward_record_id, user_id),
            ).fetchone()
            if record is None:
                raise ValidationError("成果奖励记录不存在")
            record = dict(record)
            if record["status"] == "revoked":
                raise ValidationError("成果奖励已经撤销")
            account = self._point_account(conn, user_id)
            now = utc_now_iso()
            if record["reward_kind"] == "points" and int(record["point_delta"]):
                self._apply_account_change(
                    conn,
                    account,
                    points_delta=-int(record["point_delta"]),
                    transaction_type="achievement_revocation",
                    description=reason.strip(),
                    related_entity_type="research_achievement",
                    related_entity_id=record["achievement_id"],
                    lifetime_delta=-int(record["point_delta"]),
                    occurred_at=now,
                )
            elif record["reward_kind"] == "level" and int(record["level_delta"]):
                level_before = int(account["current_level"])
                target_level = max(0, level_before - int(record["level_delta"]))
                conn.execute(
                    """
                    UPDATE point_accounts
                    SET current_level = ?, updated_at = ?, level_updated_at = ?, version = version + 1
                    WHERE id = ?
                    """,
                    (target_level, now, now, account["id"]),
                )
                conn.execute(
                    """
                    UPDATE level_progresses
                    SET current_level = ?, updated_at = ?, version = version + 1
                    WHERE point_account_id = ?
                    """,
                    (target_level, now, account["id"]),
                )
                self._write_level_change(
                    conn,
                    user_id=user_id,
                    account_id=account["id"],
                    from_level=level_before,
                    to_level=target_level,
                    progress_before=int(account["level_progress_points"]),
                    progress_after=int(account["level_progress_points"]),
                    change_type="revocation_downgrade",
                    related_entity_type="research_achievement",
                    related_entity_id=record["achievement_id"],
                    description=reason.strip(),
                    occurred_at=now,
                )
            conn.execute(
                "UPDATE achievement_reward_records SET status = 'revoked', revoked_at = ?, updated_at = ? WHERE id = ?",
                (now, now, reward_record_id),
            )
            conn.execute(
                "UPDATE research_achievements SET status = 'revoked', revoked_at = ?, updated_at = ? WHERE id = ?",
                (now, now, record["achievement_id"]),
            )

    def _apply_account_change(
        self,
        conn,
        account: dict[str, Any],
        *,
        points_delta: int = 0,
        frozen_delta: int = 0,
        transaction_type: str,
        description: str,
        point_bet_id: str | None = None,
        task_id: str | None = None,
        reward_redemption_id: str | None = None,
        achievement_reward_record_id: str | None = None,
        related_entity_type: str | None = None,
        related_entity_id: str | None = None,
        lifetime_delta: int = 0,
        counts_toward_lifetime: bool = False,
        metadata: dict[str, Any] | None = None,
        occurred_at: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        new_balance = int(account["balance_points"]) + int(points_delta)
        new_frozen = int(account.get("frozen_points") or 0) + int(frozen_delta)
        if new_frozen < 0:
            raise ValidationError("冻结积分不能为负")
        new_lifetime = max(0, int(account.get("lifetime_earned") or 0) + int(lifetime_delta))
        new_spent = int(account.get("lifetime_spent") or 0) + abs(min(int(points_delta), 0))
        new_progress = max(0, int(account.get("level_progress_points") or 0) + int(lifetime_delta))
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE point_accounts
            SET balance_points = ?, frozen_points = ?, lifetime_earned = ?, lifetime_spent = ?,
                level_progress_points = ?, updated_at = ?, version = version + 1
            WHERE id = ?
            """,
            (new_balance, new_frozen, new_lifetime, new_spent, new_progress, now, account["id"]),
        )
        conn.execute(
            """
            UPDATE level_progresses
            SET progress_points = ?, lifetime_earned_points = ?, updated_at = ?, version = version + 1
            WHERE point_account_id = ?
            """,
            (new_progress, new_lifetime, now, account["id"]),
        )
        tx_id = self._write_point_transaction(
            conn,
            point_account_id=account["id"],
            point_bet_id=point_bet_id,
            task_id=task_id,
            reward_redemption_id=reward_redemption_id,
            achievement_reward_record_id=achievement_reward_record_id,
            related_entity_type=related_entity_type,
            related_entity_id=related_entity_id,
            transaction_type=transaction_type,
            points_delta=points_delta,
            balance_after=new_balance,
            frozen_delta=frozen_delta,
            frozen_after=new_frozen,
            lifetime_delta=lifetime_delta,
            lifetime_after=new_lifetime,
            level_before=int(account.get("current_level") or 0),
            level_after=int(account.get("current_level") or 0),
            counts_toward_lifetime=counts_toward_lifetime,
            description=description,
            metadata=metadata,
            occurred_at=occurred_at or now,
        )
        return self._point_account(conn, account["user_id"]), tx_id

    def _write_point_transaction(
        self,
        conn,
        *,
        point_account_id: str,
        transaction_type: str,
        points_delta: int,
        balance_after: int,
        frozen_delta: int = 0,
        frozen_after: int = 0,
        lifetime_delta: int = 0,
        lifetime_after: int = 0,
        level_before: int | None = None,
        level_after: int | None = None,
        counts_toward_lifetime: bool = False,
        triggered_level_change: bool = False,
        description: str,
        point_bet_id: str | None = None,
        task_id: str | None = None,
        reward_redemption_id: str | None = None,
        achievement_reward_record_id: str | None = None,
        related_entity_type: str | None = None,
        related_entity_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        occurred_at: str | None = None,
    ) -> str:
        now = utc_now_iso()
        tx_id = str(uuid4())
        conn.execute(
            """
            INSERT INTO point_transactions(
                id, point_account_id, point_bet_id, task_id, reward_redemption_id,
                achievement_reward_record_id, related_entity_type, related_entity_id,
                transaction_type, points_delta, balance_after, frozen_delta, frozen_after,
                lifetime_delta, lifetime_after, level_before, level_after,
                counts_toward_lifetime, triggered_level_change, description, metadata_json,
                occurred_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx_id,
                point_account_id,
                point_bet_id,
                task_id,
                reward_redemption_id,
                achievement_reward_record_id,
                related_entity_type,
                related_entity_id,
                transaction_type,
                int(points_delta),
                int(balance_after),
                int(frozen_delta),
                int(frozen_after),
                int(lifetime_delta),
                int(lifetime_after),
                level_before,
                level_after,
                int(counts_toward_lifetime),
                int(triggered_level_change),
                description,
                None if metadata is None else json.dumps(metadata, ensure_ascii=False, default=str),
                occurred_at or now,
                now,
            ),
        )
        return tx_id

    def _settle_bet_for_completion(self, conn, account: dict[str, Any], bet: dict[str, Any], task: dict[str, Any], completed_at: str) -> dict[str, Any]:
        due_at = str(bet.get("locked_due_at") or task.get("due_at") or "")
        if due_at and completed_at > due_at:
            return self._settle_bet_failed(conn, account, bet, due_at, reason="押注到期未完成")
        stake = int(bet.get("stake_points") or 0)
        if stake:
            account, _ = self._apply_account_change(
                conn,
                account,
                points_delta=stake,
                frozen_delta=-stake,
                transaction_type="stake_return",
                description="押注成功返还",
                point_bet_id=bet["id"],
                task_id=bet["task_id"],
                occurred_at=completed_at,
            )
        conn.execute(
            "UPDATE point_bets SET status = 'won', settled_at = ?, updated_at = ? WHERE id = ? AND status = 'active'",
            (completed_at, utc_now_iso(), bet["id"]),
        )
        return account

    def _settle_bet_failed(self, conn, account: dict[str, Any], bet: dict[str, Any], occurred_at: str, reason: str) -> dict[str, Any]:
        stake = int(bet.get("stake_points") or 0)
        account, _ = self._apply_account_change(
            conn,
            account,
            points_delta=0,
            frozen_delta=-stake,
            transaction_type="bet_failed",
            description=reason,
            point_bet_id=bet["id"],
            task_id=bet["task_id"],
            metadata={"forfeited_points": stake},
            occurred_at=occurred_at,
        )
        conn.execute(
            "UPDATE point_bets SET status = 'lost', settled_at = ?, updated_at = ? WHERE id = ? AND status = 'active'",
            (occurred_at, utc_now_iso(), bet["id"]),
        )
        return account

    def _cancel_active_bet(self, conn, account: dict[str, Any], bet: dict[str, Any], reason: str) -> dict[str, Any]:
        stake = int(bet.get("stake_points") or 0)
        account, _ = self._apply_account_change(
            conn,
            account,
            points_delta=stake,
            frozen_delta=-stake,
            transaction_type="bet_cancel_return",
            description="押注取消返还",
            point_bet_id=bet["id"],
            task_id=bet["task_id"],
            metadata={"reason": reason},
        )
        now = utc_now_iso()
        conn.execute(
            "UPDATE point_bets SET status = 'cancelled', settled_at = ?, cancel_reason = ?, updated_at = ? WHERE id = ? AND status = 'active'",
            (now, reason, now, bet["id"]),
        )
        return account

    def _task_completion_reward(self, conn, user_id: str, task: dict[str, Any], bet: dict[str, Any] | None) -> int:
        if _is_periodic_task(task):
            return PERIODIC_TASK_REWARD
        if bet is not None and int(bet.get("completion_reward") or 0) > 0:
            return int(bet["completion_reward"])
        rule = conn.execute(
            """
            SELECT reward_points FROM task_reward_rules
            WHERE user_id = ? AND task_id = ? AND is_deleted = 0
            ORDER BY updated_at DESC LIMIT 1
            """,
            (user_id, task["id"]),
        ).fetchone()
        if rule is not None:
            return int(rule["reward_points"])
        priority = str(task.get("priority") or "medium")
        default = conn.execute(
            """
            SELECT reward_points FROM task_reward_rules
            WHERE user_id = ? AND task_kind = 'ordinary' AND priority = ? AND is_default = 1 AND is_deleted = 0
            ORDER BY updated_at DESC LIMIT 1
            """,
            (user_id, priority),
        ).fetchone()
        return int(default["reward_points"]) if default is not None else ORDINARY_TASK_REWARDS.get(priority, ORDINARY_TASK_REWARDS["medium"])

    def _task_reward_already_paid(self, conn, task_id: str) -> bool:
        row = conn.execute(
            """
            SELECT 1 FROM point_transactions
            WHERE task_id = ? AND transaction_type IN ('task_reward','periodic_task_reward')
            LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        return row is not None

    def _award_daily_review(self, conn, user_id: str, review_id: str, period_start: str, occurred_at: str) -> None:
        row = conn.execute(
            """
            SELECT 1 FROM point_transactions
            WHERE related_entity_type = 'review_day' AND related_entity_id = ?
              AND transaction_type = 'daily_review_reward'
            LIMIT 1
            """,
            (period_start,),
        ).fetchone()
        if row is not None:
            return
        account = self._point_account(conn, user_id)
        account, _ = self._apply_account_change(
            conn,
            account,
            points_delta=DAILY_REVIEW_REWARD,
            transaction_type="daily_review_reward",
            description="日复盘完成奖励",
            related_entity_type="review_day",
            related_entity_id=period_start,
            lifetime_delta=DAILY_REVIEW_REWARD,
            counts_toward_lifetime=True,
            metadata={"review_id": review_id},
            occurred_at=occurred_at,
        )
        self._advance_level(conn, user_id, account, reason="日复盘奖励")

    def _award_streak_milestones(self, conn, user_id: str, account: dict[str, Any], completed_at: str) -> dict[str, Any]:
        day_streak = self._completed_day_streak(conn, user_id, completed_at[:10])
        task_count = int(conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE user_id = ? AND is_deleted = 0 AND completed_at IS NOT NULL",
            (user_id,),
        ).fetchone()[0])
        for milestone_type, value in (("days", day_streak), ("tasks", task_count)):
            milestones = conn.execute(
                """
                SELECT * FROM streak_milestones
                WHERE user_id = ? AND milestone_type = ? AND threshold_value <= ? AND is_deleted = 0
                ORDER BY threshold_value
                """,
                (user_id, milestone_type, value),
            ).fetchall()
            for milestone in milestones:
                exists = conn.execute(
                    "SELECT 1 FROM streak_milestone_awards WHERE user_id = ? AND milestone_id = ?",
                    (user_id, milestone["id"]),
                ).fetchone()
                if exists is not None:
                    continue
                account, tx_id = self._apply_account_change(
                    conn,
                    account,
                    points_delta=STREAK_REWARD,
                    transaction_type="streak_reward",
                    description=f"连续{'天数' if milestone_type == 'days' else '任务数'}里程碑奖励：{milestone['threshold_value']}",
                    related_entity_type="streak_milestone",
                    related_entity_id=milestone["id"],
                    lifetime_delta=STREAK_REWARD,
                    counts_toward_lifetime=True,
                    occurred_at=completed_at,
                )
                conn.execute(
                    """
                    INSERT INTO streak_milestone_awards(id, user_id, milestone_id, awarded_at, transaction_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (str(uuid4()), user_id, milestone["id"], completed_at, tx_id, utc_now_iso()),
                )
        return account

    def _advance_level(self, conn, user_id: str, account: dict[str, Any], *, reason: str, task_id: str | None = None) -> dict[str, Any]:
        account = self._point_account(conn, user_id)
        while int(account["current_level"]) < 100:
            current_level = int(account["current_level"])
            target_level = current_level + 1
            threshold = _level_threshold_for_target(target_level)
            progress = int(account["level_progress_points"])
            if progress < threshold:
                break
            urgent_task_id = None
            if target_level >= 51:
                urgent_task_id = self._next_unused_urgent_task(conn, user_id)
                if urgent_task_id is None:
                    break
            before_progress = progress
            after_progress = progress - threshold
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE point_accounts
                SET current_level = ?, level_progress_points = ?, level_updated_at = ?, updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (target_level, after_progress, now, now, account["id"]),
            )
            conn.execute(
                """
                UPDATE level_progresses
                SET current_level = ?, progress_points = ?, updated_at = ?, version = version + 1
                WHERE point_account_id = ?
                """,
                (target_level, after_progress, now, account["id"]),
            )
            change_id = self._write_level_change(
                conn,
                user_id=user_id,
                account_id=account["id"],
                from_level=current_level,
                to_level=target_level,
                progress_before=before_progress,
                progress_after=after_progress,
                change_type="points_upgrade",
                related_entity_type="task" if task_id else None,
                related_entity_id=task_id,
                description=reason,
                occurred_at=now,
            )
            if urgent_task_id is not None:
                conn.execute(
                    """
                    INSERT INTO urgent_task_level_usage(
                        id, user_id, task_id, level_change_record_id, consumed_for_level, consumed_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(uuid4()), user_id, urgent_task_id, change_id, target_level, now, now),
                )
            account = self._point_account(conn, user_id)
        return account

    def _write_level_change(
        self,
        conn,
        *,
        user_id: str,
        account_id: str,
        from_level: int,
        to_level: int,
        progress_before: int,
        progress_after: int,
        change_type: str,
        related_entity_type: str | None,
        related_entity_id: str | None,
        description: str,
        occurred_at: str,
    ) -> str:
        change_id = str(uuid4())
        conn.execute(
            """
            INSERT INTO level_change_records(
                id, user_id, point_account_id, from_level, to_level, progress_before,
                progress_after, change_type, related_entity_type, related_entity_id,
                description, occurred_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                change_id,
                user_id,
                account_id,
                from_level,
                to_level,
                progress_before,
                progress_after,
                change_type,
                related_entity_type,
                related_entity_id,
                description,
                occurred_at,
                utc_now_iso(),
            ),
        )
        account = self._point_account(conn, user_id)
        self._write_point_transaction(
            conn,
            point_account_id=account_id,
            transaction_type="level_up" if to_level >= from_level else "level_down",
            points_delta=0,
            balance_after=int(account["balance_points"]),
            frozen_after=int(account["frozen_points"]),
            lifetime_after=int(account["lifetime_earned"]),
            level_before=from_level,
            level_after=to_level,
            triggered_level_change=True,
            description=description,
            related_entity_type=related_entity_type,
            related_entity_id=related_entity_id,
            occurred_at=occurred_at,
        )
        return change_id

    def _apply_achievement_quote(self, conn, user_id: str, account: dict[str, Any], quote: RewardQuote, achievement_id: str) -> dict[str, Any]:
        now = utc_now_iso()
        if quote.reward_kind == "points" and quote.point_delta:
            account, _ = self._apply_account_change(
                conn,
                account,
                points_delta=quote.point_delta,
                transaction_type="achievement_point_reward",
                description=quote.description,
                related_entity_type="research_achievement",
                related_entity_id=achievement_id,
                lifetime_delta=quote.point_delta,
                counts_toward_lifetime=True,
                occurred_at=now,
            )
            return self._advance_level(conn, user_id, account, reason=quote.description)
        if quote.reward_kind == "level" and quote.level_delta:
            level_before = int(account["current_level"])
            level_after = min(100, level_before + quote.level_delta)
            overflow_levels = max(0, level_before + quote.level_delta - 100)
            conn.execute(
                """
                UPDATE point_accounts
                SET current_level = ?, level_updated_at = ?, updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (level_after, now, now, account["id"]),
            )
            conn.execute(
                """
                UPDATE level_progresses
                SET current_level = ?, updated_at = ?, version = version + 1
                WHERE point_account_id = ?
                """,
                (level_after, now, account["id"]),
            )
            self._write_level_change(
                conn,
                user_id=user_id,
                account_id=account["id"],
                from_level=level_before,
                to_level=level_after,
                progress_before=int(account["level_progress_points"]),
                progress_after=int(account["level_progress_points"]),
                change_type="achievement_upgrade",
                related_entity_type="research_achievement",
                related_entity_id=achievement_id,
                description=quote.description,
                occurred_at=now,
            )
            account = self._point_account(conn, user_id)
            if overflow_levels:
                account, _ = self._apply_account_change(
                    conn,
                    account,
                    points_delta=overflow_levels * DIRECT_LEVEL_TO_POINTS,
                    transaction_type="lv100_conversion",
                    description="Lv.100 超出等级折算积分",
                    related_entity_type="research_achievement",
                    related_entity_id=achievement_id,
                    lifetime_delta=overflow_levels * DIRECT_LEVEL_TO_POINTS,
                    counts_toward_lifetime=True,
                    occurred_at=now,
                )
            return account
        self._write_point_transaction(
            conn,
            point_account_id=account["id"],
            transaction_type="achievement_level_reward",
            points_delta=0,
            balance_after=int(account["balance_points"]),
            frozen_after=int(account["frozen_points"]),
            lifetime_after=int(account["lifetime_earned"]),
            description=quote.description,
            related_entity_type="research_achievement",
            related_entity_id=achievement_id,
            occurred_at=now,
        )
        return account

    def _point_account(self, conn, user_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM point_accounts WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValidationError("积分账户不存在")
        data = dict(row)
        self._ensure_level_progress(conn, data)
        return dict(conn.execute("SELECT * FROM point_accounts WHERE id = ?", (data["id"],)).fetchone())

    def _ensure_level_progress(self, conn, account: dict[str, Any]) -> None:
        row = conn.execute("SELECT id FROM level_progresses WHERE point_account_id = ?", (account["id"],)).fetchone()
        if row is not None:
            return
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO level_progresses(
                id, user_id, point_account_id, current_level, progress_points,
                lifetime_earned_points, urgent_unlocks_waiting, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                str(uuid4()),
                account["user_id"],
                account["id"],
                int(account.get("current_level") or 0),
                int(account.get("level_progress_points") or 0),
                int(account.get("lifetime_earned") or 0),
                now,
                now,
            ),
        )

    def _active_bet(self, conn, task_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM point_bets WHERE task_id = ? AND status = 'active'", (task_id,)).fetchone()
        return None if row is None else dict(row)

    def _bet(self, conn, bet_id: str, *, user_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM point_bets WHERE id = ? AND user_id = ?", (bet_id, user_id)).fetchone()
        if row is None:
            raise ValidationError("积分押注不存在")
        return dict(row)

    def _task(self, conn, task_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM tasks WHERE id = ? AND is_deleted = 0", (task_id,)).fetchone()
        if row is None:
            raise ValidationError("任务不存在")
        return dict(row)

    def _review(self, conn, review_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM review_records WHERE id = ? AND is_deleted = 0", (review_id,)).fetchone()
        if row is None:
            raise ValidationError("复盘记录不存在")
        return dict(row)

    def get_reward_item(self, conn, user_id: str, reward_item_id: str) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT ri.*, rc.name AS category_name
            FROM reward_items ri
            JOIN reward_categories rc ON rc.id = ri.category_id
            WHERE ri.id = ? AND ri.user_id = ? AND ri.is_deleted = 0
            """,
            (reward_item_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("奖励不存在")
        return dict(row)

    def _redemption(self, conn, user_id: str, redemption_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reward_redemptions WHERE id = ? AND user_id = ?", (redemption_id, user_id)).fetchone()
        if row is None:
            raise ValidationError("兑换记录不存在")
        return dict(row)

    def _status_by_code(self, conn, user_id: str, code: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM task_statuses WHERE user_id = ? AND code = ? AND is_deleted = 0",
            (user_id, code),
        ).fetchone()
        if row is None:
            raise ValidationError(f"任务状态不存在：{code}")
        return dict(row)

    def _validate_task_can_bet(self, conn, task: dict[str, Any], stake_units: int) -> None:
        if not task.get("due_at"):
            raise ValidationError("没有截止时间的任务不能发起积分押注")
        if _is_periodic_task(task):
            raise ValidationError("周期任务不允许发起积分押注")
        status = conn.execute("SELECT code FROM task_statuses WHERE id = ?", (task["status_id"],)).fetchone()
        if status and status["code"] in {"completed", "cancelled", "archived"}:
            raise ValidationError("当前任务状态不允许发起押注")
        existing = conn.execute("SELECT 1 FROM point_bets WHERE task_id = ?", (task["id"],)).fetchone()
        if existing is not None:
            raise ValidationError("该任务已经存在积分押注记录")
        priority = str(task.get("priority") or "medium")
        limit = BET_LIMITS.get(priority, BET_LIMITS["medium"])
        if stake_units > limit:
            raise ValidationError(f"{_priority_label(priority)}优先级最大押注为 {format_points(limit)}")

    def _eligible_urgent_task_count(self, conn, user_id: str) -> int:
        return int(conn.execute(
            """
            SELECT COUNT(*)
            FROM tasks t
            WHERE t.user_id = ? AND t.is_deleted = 0 AND t.priority = 'urgent'
              AND t.completed_at IS NOT NULL AND t.completion_summary IS NOT NULL
              AND TRIM(t.completion_summary) != '' AND t.due_at IS NOT NULL
              AND t.completed_at <= t.due_at
              AND NOT EXISTS (SELECT 1 FROM urgent_task_level_usage u WHERE u.task_id = t.id)
            """,
            (user_id,),
        ).fetchone()[0])

    def _next_unused_urgent_task(self, conn, user_id: str) -> str | None:
        row = conn.execute(
            """
            SELECT t.id
            FROM tasks t
            WHERE t.user_id = ? AND t.is_deleted = 0 AND t.priority = 'urgent'
              AND t.completed_at IS NOT NULL AND t.completion_summary IS NOT NULL
              AND TRIM(t.completion_summary) != '' AND t.due_at IS NOT NULL
              AND t.completed_at <= t.due_at
              AND NOT EXISTS (SELECT 1 FROM urgent_task_level_usage u WHERE u.task_id = t.id)
            ORDER BY t.completed_at
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return None if row is None else str(row["id"])

    def _completed_day_streak(self, conn, user_id: str, anchor_day: str) -> int:
        rows = conn.execute(
            """
            SELECT DISTINCT substr(completed_at, 1, 10) AS day
            FROM tasks
            WHERE user_id = ? AND is_deleted = 0 AND completed_at IS NOT NULL
            ORDER BY day DESC
            """,
            (user_id,),
        ).fetchall()
        days = {str(row["day"]) for row in rows}
        try:
            cursor = datetime.fromisoformat(anchor_day).date()
        except ValueError:
            return 0
        streak = 0
        while cursor.isoformat() in days:
            streak += 1
            cursor = cursor - timedelta(days=1)
        return streak

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        conn = self.connection_manager.connect()
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def _log(self, conn, user_id: str, module: str, action: str, entity_type: str, entity_id: str, before=None, after=None, reason=None) -> None:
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


def to_point_units(value: int | float | Decimal | str) -> int:
    decimal_value = Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return int((decimal_value * POINT_SCALE).to_integral_value(rounding=ROUND_HALF_UP))


def units_to_decimal(units: int) -> Decimal:
    return (Decimal(int(units)) / POINT_SCALE).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def format_points(units: Any) -> str:
    return f"{units_to_decimal(int(units or 0)):.2f}"


def format_signed_points(units: Any) -> str:
    value = int(units or 0)
    sign = "+" if value > 0 else ""
    return f"{sign}{format_points(value)}"


def _round_units(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _is_periodic_task(task: dict[str, Any]) -> bool:
    return bool(task.get("recurrence_rule_id") or task.get("is_recurring_instance"))


def _level_threshold_for_target(target_level: int) -> int:
    if target_level <= 0:
        return 100 * POINT_SCALE
    if target_level <= 9:
        return 100 * POINT_SCALE
    if target_level <= 19:
        return 200 * POINT_SCALE
    if target_level <= 29:
        return 300 * POINT_SCALE
    if target_level <= 39:
        return 500 * POINT_SCALE
    if target_level <= 49:
        return 800 * POINT_SCALE
    return 1200 * POINT_SCALE


def _parse_iso(value: str) -> datetime:
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _add_hours(value: str, hours: int) -> str:
    return (_parse_iso(value) + timedelta(hours=hours)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _cooldown_ends_at(last_redeemed_at: Any, cooldown_hours: int) -> str | None:
    if not last_redeemed_at:
        return None
    return _add_hours(str(last_redeemed_at), cooldown_hours)


def _achievement_base_levels(achievement_type: str, recognition_level: str) -> int:
    key = recognition_level.lower().replace(" ", "_").replace("-", "_")
    if achievement_type == "journal_paper":
        return {"q4": 1, "quartile_4": 1, "q3": 2, "quartile_3": 2, "q2": 3, "quartile_2": 3, "q1": 5, "quartile_1": 5}.get(key, 0)
    if achievement_type == "conference_paper":
        return {"non_designated": 1, "school_c": 2, "c": 2, "school_b": 3, "b": 3, "school_a": 5, "a": 5}.get(key, 0)
    return 0


def _bet_status_label(value: Any) -> str:
    return {"active": "进行中", "won": "成功", "lost": "失败", "cancelled": "已取消"}.get(str(value), str(value or ""))


def _priority_label(value: Any) -> str:
    return {"low": "低", "medium": "中", "high": "高", "urgent": "紧急"}.get(str(value), str(value or ""))


def _transaction_type_label(value: Any) -> str:
    labels = {
        "initial": "初始账户",
        "stake": "押注冻结",
        "stake_return": "押注返还",
        "task_reward": "普通任务奖励",
        "periodic_task_reward": "周期任务奖励",
        "daily_review_reward": "日复盘奖励",
        "streak_reward": "连续完成奖励",
        "bet_failed": "押注失败",
        "bet_cancel_return": "押注取消返还",
        "achievement_point_reward": "科研成果积分奖励",
        "achievement_level_reward": "科研成果等级奖励",
        "achievement_revocation": "科研成果奖励撤销",
        "reward_redemption": "奖励兑换",
        "redemption_refund": "奖励取消退款",
        "redemption_cancel_fee": "奖励取消手续费",
        "level_up": "等级升级",
        "level_down": "等级回退",
        "lv100_conversion": "Lv.100 等级折算积分",
        "manual_adjustment": "手动调整",
    }
    return labels.get(str(value), str(value or ""))
