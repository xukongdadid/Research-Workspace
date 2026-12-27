from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager

VALID_PLATFORMS = {
    "wechat": "微信", "alipay": "支付宝", "unionpay": "云闪付",
    "bank_app": "手机银行", "cash_channel": "现金渠道", "other": "其他",
}


def normalize_platform(platform: str | None, fund_scope: str = "personal") -> str | None:
    if fund_scope != "personal" or platform is None:
        return None
    value = platform.strip()
    if value and value not in VALID_PLATFORMS:
        raise ValidationError("无效的关联平台")
    return value or None


CASH_ACCOUNT_TYPES = {"bank", "wechat", "alipay", "cash", "other_cash", "wallet"}
CREDIT_ACCOUNT_TYPES = {"credit_card", "huabei", "meituan_monthly", "douyin_monthly", "other_credit"}
ACCOUNT_TYPES = CASH_ACCOUNT_TYPES | CREDIT_ACCOUNT_TYPES
SAVINGS_STATUSES = {"active", "completed", "paused", "cancelled"}
FUND_SCOPES = {"personal", "research_group"}


@dataclass(frozen=True)
class FinanceSummary:
    available_cash_cents: int
    personal_available_cash_cents: int
    research_group_available_cash_cents: int
    total_credit_debt_cents: int
    month_income_cents: int
    month_budget_spent_cents: int
    month_budget_cents: int
    month_budget_remaining_cents: int
    month_expense_cents: int
    today_expense_cents: int
    cash_account_count: int
    personal_cash_account_count: int
    research_group_cash_account_count: int
    credit_account_count: int
    overdue_debt_count: int
    month_key: str = ''
    locked: bool = False
    personal_excluded_cash_cents: int = 0
    personal_excluded_cash_count: int = 0
    personal_credit_debt_cents: int = 0
    personal_credit_account_count: int = 0
    personal_overdue_debt_count: int = 0
    personal_income_cents: int = 0
    personal_expense_cents: int = 0
    research_group_income_cents: int = 0
    research_group_expense_cents: int = 0
    research_book_count: int = 0
    research_account_count: int = 0


class FinanceService:
    def __init__(self, connection_manager: ConnectionManager) -> None:
        self.connection_manager = connection_manager

    def create_finance_category(self, *, user_id: str, name: str, transaction_type: str) -> str:
        self._require_text(name, "分类名称不能为空")
        if transaction_type not in {"income", "expense", "transfer", "repayment"}:
            raise ValidationError("分类类型无效")
        with self.connection_manager.transaction() as conn:
            existing = conn.execute(
                "SELECT id, is_deleted FROM transaction_categories "
                "WHERE user_id = ? AND transaction_type = ? AND name = ?",
                (user_id, transaction_type, name.strip()),
            ).fetchone()
            if existing and not existing["is_deleted"]:
                raise ValidationError("该类型下已有同名分类")
            now = utc_now_iso()
            if existing:
                category_id = str(existing["id"])
                conn.execute(
                    "UPDATE transaction_categories SET is_deleted = 0, deleted_at = NULL, "
                    "updated_at = ?, version = version + 1 WHERE id = ?",
                    (now, category_id),
                )
            else:
                category_id = str(uuid4())
                conn.execute(
                    "INSERT INTO transaction_categories "
                    "(id, user_id, name, transaction_type, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (category_id, user_id, name.strip(), transaction_type, now, now),
                )
            self._log(conn, user_id, "finance", "create", "transaction_category", category_id)
            return category_id

    def update_finance_category(self, *, user_id: str, category_id: str, name: str) -> None:
        self._require_text(name, "分类名称不能为空")
        with self.connection_manager.transaction() as conn:
            category = self._require_owned_row(conn, "transaction_categories", user_id, category_id)
            duplicate = conn.execute(
                "SELECT 1 FROM transaction_categories WHERE user_id = ? AND transaction_type = ? "
                "AND name = ? AND id != ?",
                (user_id, category["transaction_type"], name.strip(), category_id),
            ).fetchone()
            if duplicate:
                raise ValidationError("该类型下已有同名分类（含已删除分类）")
            conn.execute(
                "UPDATE transaction_categories SET name = ?, updated_at = ?, version = version + 1 "
                "WHERE id = ?",
                (name.strip(), utc_now_iso(), category_id),
            )
            self._log(conn, user_id, "finance", "update", "transaction_category", category_id)

    def delete_finance_category(self, *, user_id: str, category_id: str, reason: str) -> None:
        self._require_text(reason, "删除分类必须填写原因")
        with self.connection_manager.transaction() as conn:
            self._require_owned_row(conn, "transaction_categories", user_id, category_id)
            # Preserve historical classification and transaction editability.
            if conn.execute(
                "SELECT 1 FROM transactions WHERE user_id = ? AND category_id = ? LIMIT 1",
                (user_id, category_id),
            ).fetchone():
                raise ValidationError("分类已有历史流水，不能删除；可重命名分类")
            if conn.execute(
                "SELECT 1 FROM transaction_categories WHERE parent_id = ? AND is_deleted = 0 LIMIT 1",
                (category_id,),
            ).fetchone():
                raise ValidationError("请先处理此分类的子分类")
            now = utc_now_iso()
            conn.execute(
                "UPDATE transaction_categories SET is_deleted = 1, deleted_at = ?, updated_at = ?, "
                "version = version + 1 WHERE id = ?",
                (now, now, category_id),
            )
            self._log(conn, user_id, "finance", "delete", "transaction_category", category_id, reason)

    def create_account(
        self,
        *,
        user_id: str,
        name: str,
        account_type: str,
        opening_balance_cents: int = 0,
        credit_limit_cents: int | None = None,
        due_date: str | None = None,
        notes: str | None = None,
        include_in_available: bool = True,
        fund_scope: str = "personal",
        platform: str | None = None,
        institution: str | None = None,
        masked_account_no: str | None = None,
        book_id: str | None = None,
    ) -> str:
        self._require_text(name, "账户名称不能为空")
        self._require_account_type(account_type)
        self._require_fund_scope(fund_scope)
        self._require_amount(opening_balance_cents, allow_zero=True)
        if credit_limit_cents is not None:
            self._require_amount(credit_limit_cents, allow_zero=True)
        if due_date:
            _parse_due_date(due_date)
        is_cash = account_type in CASH_ACCOUNT_TYPES
        is_credit = account_type in CREDIT_ACCOUNT_TYPES
        account_balance = opening_balance_cents if is_cash else 0
        with self.connection_manager.transaction() as conn:
            if book_id:
                if fund_scope != "research_group":
                    raise ValidationError("个人账户不能绑定课题本子")
                self._require_owned_row(conn, "research_books", user_id, book_id)
            now = utc_now_iso()
            account_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO accounts(
                    id, user_id, name, account_type, balance_cents, is_cash_account,
                    is_credit_account, credit_limit_cents, notes, include_in_available,
                    fund_scope, status, created_at, updated_at, platform, institution, masked_account_no, book_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    user_id,
                    name.strip(),
                    account_type,
                    account_balance,
                    int(is_cash),
                    int(is_credit),
                    credit_limit_cents,
                    notes,
                    int(is_cash and include_in_available),
                    fund_scope,
                    now,
                    now,
                    normalize_platform(platform, fund_scope), institution, masked_account_no,
                    book_id if fund_scope == "research_group" else None,
                ),
            )
            if is_credit:
                debt_id = self._ensure_debt(conn, user_id, account_id, due_date=due_date)
                if opening_balance_cents:
                    self._adjust_debt(conn, debt_id, opening_balance_cents)
            self._log(conn, user_id, "finance", "create", "account", account_id)
            return account_id

    def update_account(
        self,
        *,
        user_id: str,
        account_id: str,
        name: str,
        credit_limit_cents: int | None = None,
        due_date: str | None = None,
        notes: str | None = None,
        include_in_available: bool = True,
        fund_scope: str | None = None,
        platform: str | None = None,
        institution: str | None = None,
        masked_account_no: str | None = None,
        book_id: str | None = None,
    ) -> None:
        self._require_text(name, "账户名称不能为空")
        if fund_scope is not None:
            self._require_fund_scope(fund_scope)
        if credit_limit_cents is not None:
            self._require_amount(credit_limit_cents, allow_zero=True)
        if due_date:
            _parse_due_date(due_date)
        with self.connection_manager.transaction() as conn:
            account = self._require_account(conn, user_id, account_id)
            scope = fund_scope or account["fund_scope"]
            if book_id:
                if scope != "research_group":
                    raise ValidationError("个人账户不能绑定课题本子")
                self._require_owned_row(conn, "research_books", user_id, book_id)
            conn.execute(
                """
                UPDATE accounts
                SET name = ?, credit_limit_cents = ?, notes = ?, include_in_available = ?,
                    fund_scope = ?, platform = ?, institution = ?, masked_account_no = ?, book_id = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (
                    name.strip(),
                    credit_limit_cents if account["is_credit_account"] else None,
                    notes,
                    int(bool(include_in_available) and bool(account["is_cash_account"])),
                    scope,
                    normalize_platform(platform, scope), institution, masked_account_no,
                    (book_id or account["book_id"]) if scope == "research_group" else None,
                    utc_now_iso(),
                    account_id,
                ),
            )
            if account["is_credit_account"]:
                debt_id = self._ensure_debt(conn, user_id, account_id)
                conn.execute(
                    "UPDATE debts SET due_date = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (due_date, utc_now_iso(), debt_id),
                )
                if due_date:
                    self._replace_debt_reminders(conn, user_id, debt_id, due_date)
                else:
                    self._clear_debt_reminders(conn, user_id, debt_id)
            self._log(conn, user_id, "finance", "update", "account", account_id)

    def set_account_status(self, *, user_id: str, account_id: str, status: str) -> None:
        if status not in {"active", "disabled"}:
            raise ValidationError("账户状态无效")
        with self.connection_manager.transaction() as conn:
            self._require_account(conn, user_id, account_id)
            conn.execute(
                """
                UPDATE accounts
                SET status = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (status, utc_now_iso(), account_id),
            )
            self._log(conn, user_id, "finance", "update", "account", account_id, reason=f"status={status}")

    def delete_account(self, *, user_id: str, account_id: str, reason: str) -> None:
        self._require_text(reason, "删除账户必须填写原因")
        with self.connection_manager.transaction() as conn:
            account = self._require_account(conn, user_id, account_id)
            debt = self._debt_by_account(conn, user_id, account_id)
            if account["is_cash_account"] and int(account["balance_cents"]) != 0:
                raise ValidationError("账户余额不为 0，请先转账或校准余额")
            if debt is not None and int(debt["current_debt_cents"]) != 0:
                raise ValidationError("账户仍有欠款，请先还清或校准欠款")
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE accounts
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (now, now, account_id),
            )
            conn.execute(
                """
                UPDATE debts
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE account_id = ? AND is_deleted = 0
                """,
                (now, now, account_id),
            )
            self._clear_debt_reminders(conn, user_id, debt["id"] if debt else "")
            self._log(conn, user_id, "finance", "delete", "account", account_id, reason=reason)

    def adjust_account_balance(
        self,
        *,
        user_id: str,
        account_id: str,
        target_balance_cents: int,
        occurred_at: str,
        reason: str,
    ) -> str:
        self._require_amount(target_balance_cents, allow_zero=True)
        self._require_text(reason, "余额校准必须填写原因")
        _parse_timestamp(occurred_at)
        with self.connection_manager.transaction() as conn:
            account = self._require_account(conn, user_id, account_id)
            if not account["is_cash_account"]:
                raise ValidationError("只有现金类账户可以校准余额")
            delta = target_balance_cents - int(account["balance_cents"])
            if delta == 0:
                raise ValidationError("目标余额与当前余额相同")
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="adjustment",
                account_id=account_id,
                amount_cents=abs(delta),
                occurred_at=occurred_at,
                description=reason.strip(),
                affects_budget=0,
                adjustment_direction="increase" if delta > 0 else "decrease",
                adjustment_scope="cash_balance",
            )
            self._adjust_account_balance(conn, account_id, delta)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id, reason=reason)
            return transaction_id

    def adjust_debt_balance(
        self,
        *,
        user_id: str,
        credit_account_id: str,
        target_debt_cents: int,
        occurred_at: str,
        reason: str,
    ) -> str:
        self._require_amount(target_debt_cents, allow_zero=True)
        self._require_text(reason, "欠款校准必须填写原因")
        _parse_timestamp(occurred_at)
        with self.connection_manager.transaction() as conn:
            account = self._require_account(conn, user_id, credit_account_id)
            if not account["is_credit_account"]:
                raise ValidationError("只有信用账户可以校准欠款")
            debt_id = self._ensure_debt(conn, user_id, credit_account_id)
            debt = self._debt_by_account(conn, user_id, credit_account_id)
            current = int(debt["current_debt_cents"] if debt else 0)
            delta = target_debt_cents - current
            if delta == 0:
                raise ValidationError("目标欠款与当前欠款相同")
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="adjustment",
                account_id=credit_account_id,
                amount_cents=abs(delta),
                occurred_at=occurred_at,
                description=reason.strip(),
                affects_budget=0,
                adjustment_direction="increase" if delta > 0 else "decrease",
                adjustment_scope="credit_debt",
            )
            self._adjust_debt(conn, debt_id, delta)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id, reason=reason)
            return transaction_id

    def create_or_update_budget(
        self,
        *,
        user_id: str,
        month_key: str,
        total_budget_cents: int,
        notes: str | None = None,
        fund_scope: str | None = None,
    ) -> str:
        if fund_scope not in {None, "all", "personal", "research_group"}:
            raise ValidationError("预算资金范围无效")
        self._require_month_key(month_key)
        self._require_amount(total_budget_cents, allow_zero=True)
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            row = conn.execute(
                "SELECT id FROM budgets WHERE user_id = ? AND month_key = ? AND is_deleted = 0",
                (user_id, month_key),
            ).fetchone()
            if row is None:
                budget_id = str(uuid4())
                conn.execute(
                    """
                    INSERT INTO budgets(id, user_id, month_key, total_budget_cents, notes, created_at, updated_at, fund_scope)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (budget_id, user_id, month_key, total_budget_cents, notes, now, now, fund_scope or "personal"),
                )
                action = "create"
            else:
                budget_id = str(row["id"])
                conn.execute(
                    """
                    UPDATE budgets
                    SET total_budget_cents = ?, notes = ?, updated_at = ?, fund_scope = COALESCE(?,fund_scope), version = version + 1
                    WHERE id = ?
                    """,
                    (total_budget_cents, notes, now, fund_scope, budget_id),
                )
                action = "update"
            self._log(conn, user_id, "finance", action, "budget", budget_id)
            return budget_id

    def create_savings_goal(
        self,
        *,
        user_id: str,
        name: str,
        target_cents: int,
        current_cents: int = 0,
        target_date: str | None = None,
        notes: str | None = None,
    ) -> str:
        self._validate_savings_values(name, target_cents, current_cents, target_date)
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            goal_id = str(uuid4())
            status = "active"
            conn.execute(
                """
                INSERT INTO savings_goals(
                    id, user_id, name, target_cents, current_cents, target_date,
                    status, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (goal_id, user_id, name.strip(), target_cents, current_cents, target_date, status, notes, now, now),
            )
            self._log(conn, user_id, "finance", "create", "savings_goal", goal_id)
            return goal_id

    def update_savings_goal(
        self,
        *,
        user_id: str,
        goal_id: str,
        name: str,
        target_cents: int,
        current_cents: int,
        target_date: str | None = None,
        notes: str | None = None,
        status: str | None = None,
    ) -> None:
        self._validate_savings_values(name, target_cents, current_cents, target_date)
        if status is not None and status not in SAVINGS_STATUSES:
            raise ValidationError("储蓄目标状态无效")
        resolved_status = status
        with self.connection_manager.transaction() as conn:
            goal = self._require_owned_row(conn, "savings_goals", user_id, goal_id)
            resolved_status = resolved_status or goal["status"]
            if goal["status"] == "cancelled" and resolved_status == "active":
                resolved_status = "paused"
            conn.execute(
                """
                UPDATE savings_goals
                SET name = ?, target_cents = ?, current_cents = ?, target_date = ?,
                    notes = ?, status = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (
                    name.strip(), target_cents, current_cents, target_date, notes,
                    resolved_status, utc_now_iso(), goal_id,
                ),
            )
            self._log(conn, user_id, "finance", "update", "savings_goal", goal_id, reason=f"current_cents: {goal['current_cents']} -> {current_cents}; target_cents: {goal['target_cents']} -> {target_cents}")

    def update_savings_goal_progress(self, *, goal_id: str, current_cents: int) -> None:
        self._require_amount(current_cents, allow_zero=True)
        with self.connection_manager.transaction() as conn:
            goal = self._require_row(conn, "savings_goals", goal_id)
            if current_cents > int(goal["target_cents"]):
                raise ValidationError("当前储蓄金额不能超过目标金额")
            status = goal["status"]
            conn.execute(
                """
                UPDATE savings_goals
                SET current_cents = ?, status = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (current_cents, status, utc_now_iso(), goal_id),
            )
            self._log(conn, goal['user_id'], 'finance', 'update', 'savings_goal', goal_id, reason=f"current_cents: {goal['current_cents']} -> {current_cents}")

    def adjust_savings_goal(self, *, user_id: str, goal_id: str, delta_cents: int) -> None:
        if isinstance(delta_cents, bool) or not isinstance(delta_cents, int) or delta_cents == 0:
            raise ValidationError("储蓄调整金额不能为 0")
        with self.connection_manager.transaction() as conn:
            goal = self._require_owned_row(conn, "savings_goals", user_id, goal_id)
            current = int(goal["current_cents"]) + delta_cents
            if current < 0 or current > int(goal["target_cents"]):
                raise ValidationError("调整后的储蓄金额必须在 0 和目标金额之间")
            status = goal["status"]
            conn.execute(
                """
                UPDATE savings_goals
                SET current_cents = ?, status = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (current, status, utc_now_iso(), goal_id),
            )
            self._log(conn, user_id, "finance", "update", "savings_goal", goal_id, reason=f"delta={delta_cents}")

    def set_savings_goal_status(self, *, user_id: str, goal_id: str, status: str) -> None:
        if status not in SAVINGS_STATUSES:
            raise ValidationError("储蓄目标状态无效")
        with self.connection_manager.transaction() as conn:
            goal = self._require_owned_row(conn, "savings_goals", user_id, goal_id)
            current = int(goal["current_cents"])
            conn.execute(
                """
                UPDATE savings_goals
                SET current_cents = ?, status = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (current, status, utc_now_iso(), goal_id),
            )
            self._log(conn, user_id, "finance", "update", "savings_goal", goal_id, reason=f"status={status}")

    def delete_savings_goal(self, *, user_id: str, goal_id: str, reason: str) -> None:
        self._require_text(reason, "删除储蓄目标必须填写原因")
        with self.connection_manager.transaction() as conn:
            self._require_owned_row(conn, "savings_goals", user_id, goal_id)
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE savings_goals
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (now, now, goal_id),
            )
            self._log(conn, user_id, "finance", "delete", "savings_goal", goal_id, reason=reason)

    def record_income(
        self,
        *,
        user_id: str,
        account_id: str,
        amount_cents: int,
        occurred_at: str,
        category_id: str | None = None,
        description: str | None = None,
        platform: str | None = None,
    ) -> str:
        self._require_amount(amount_cents)
        _parse_timestamp(occurred_at)
        with self.connection_manager.transaction() as conn:
            self._require_category(conn, user_id, category_id, "income")
            account = self._require_active_account(conn, user_id, account_id)
            if not account["is_cash_account"]:
                raise ValidationError("收入必须进入现金类账户")
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="income",
                account_id=account_id,
                amount_cents=amount_cents,
                occurred_at=occurred_at,
                category_id=category_id,
                description=description,
                platform=platform,
                affects_budget=0,
            )
            self._adjust_account_balance(conn, account_id, amount_cents)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id)
            return transaction_id

    def record_cash_expense(
        self,
        *,
        user_id: str,
        account_id: str,
        amount_cents: int,
        occurred_at: str,
        category_id: str | None = None,
        description: str | None = None,
        affects_budget: bool = True,
        platform: str | None = None,
    ) -> str:
        self._require_amount(amount_cents)
        _parse_timestamp(occurred_at)
        with self.connection_manager.transaction() as conn:
            self._require_category(conn, user_id, category_id, "expense")
            account = self._require_active_account(conn, user_id, account_id)
            if not account["is_cash_account"]:
                raise ValidationError("现金支出必须来自现金类账户")
            self._ensure_sufficient_balance(account, amount_cents)
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="cash_expense",
                account_id=account_id,
                amount_cents=amount_cents,
                occurred_at=occurred_at,
                category_id=category_id,
                description=description,
                platform=platform,
                affects_budget=int(affects_budget),
            )
            self._adjust_account_balance(conn, account_id, -amount_cents)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id)
            return transaction_id

    def record_credit_expense(
        self,
        *,
        user_id: str,
        credit_account_id: str,
        amount_cents: int,
        occurred_at: str,
        category_id: str | None = None,
        description: str | None = None,
        due_date: str | None = None,
        affects_budget: bool = True,
        platform: str | None = None,
    ) -> str:
        self._require_amount(amount_cents)
        _parse_timestamp(occurred_at)
        if due_date:
            _parse_due_date(due_date)
        with self.connection_manager.transaction() as conn:
            self._require_category(conn, user_id, category_id, "expense")
            account = self._require_active_account(conn, user_id, credit_account_id)
            if not account["is_credit_account"]:
                raise ValidationError("信用消费必须使用信用类账户")
            debt_id = self._ensure_debt(conn, user_id, credit_account_id, due_date=due_date)
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="credit_expense",
                account_id=credit_account_id,
                amount_cents=amount_cents,
                occurred_at=occurred_at,
                category_id=category_id,
                description=description,
                platform=platform,
                affects_budget=int(affects_budget),
            )
            self._adjust_debt(conn, debt_id, amount_cents)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id)
            return transaction_id

    def record_credit_repayment(
        self,
        *,
        user_id: str,
        cash_account_id: str,
        credit_account_id: str,
        amount_cents: int,
        occurred_at: str,
        description: str | None = None,
        category_id: str | None = None,
    ) -> str:
        self._require_amount(amount_cents)
        _parse_timestamp(occurred_at)
        with self.connection_manager.transaction() as conn:
            self._require_category(conn, user_id, category_id, "repayment")
            cash = self._require_active_account(conn, user_id, cash_account_id)
            credit = self._require_active_account(conn, user_id, credit_account_id)
            if not cash["is_cash_account"]:
                raise ValidationError("信用还款必须从现金类账户扣款")
            if not credit["is_credit_account"]:
                raise ValidationError("信用还款目标必须是信用类账户")
            self._ensure_sufficient_balance(cash, amount_cents)
            debt = self._debt_by_account(conn, user_id, credit_account_id)
            if debt is None or int(debt["current_debt_cents"]) < amount_cents:
                raise ValidationError("还款金额不能超过当前欠款")
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="credit_repayment",
                account_id=cash_account_id,
                counterparty_account_id=credit_account_id,
                amount_cents=amount_cents,
                occurred_at=occurred_at,
                category_id=category_id,
                description=description,
                affects_budget=0,
            )
            self._adjust_account_balance(conn, cash_account_id, -amount_cents)
            self._adjust_debt(conn, str(debt["id"]), -amount_cents)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id)
            return transaction_id

    def transfer(
        self,
        *,
        user_id: str,
        from_account_id: str,
        to_account_id: str,
        amount_cents: int,
        occurred_at: str,
        description: str | None = None,
        category_id: str | None = None,
    ) -> str:
        self._require_amount(amount_cents)
        _parse_timestamp(occurred_at)
        if from_account_id == to_account_id:
            raise ValidationError("转出和转入账户不能相同")
        with self.connection_manager.transaction() as conn:
            self._require_category(conn, user_id, category_id, "transfer")
            source = self._require_active_account(conn, user_id, from_account_id)
            target = self._require_active_account(conn, user_id, to_account_id)
            if not source["is_cash_account"] or not target["is_cash_account"]:
                raise ValidationError("转账仅支持现金类账户之间进行")
            self._ensure_sufficient_balance(source, amount_cents)
            transaction_id = self._insert_transaction(
                conn,
                user_id=user_id,
                transaction_type="transfer",
                account_id=from_account_id,
                counterparty_account_id=to_account_id,
                amount_cents=amount_cents,
                occurred_at=occurred_at,
                category_id=category_id,
                description=description,
                affects_budget=0,
            )
            self._adjust_account_balance(conn, from_account_id, -amount_cents)
            self._adjust_account_balance(conn, to_account_id, amount_cents)
            self._log(conn, user_id, "finance", "create", "transaction", transaction_id)
            return transaction_id

    def update_transaction(
        self,
        *,
        user_id: str,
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
        self._require_amount(amount_cents)
        _parse_timestamp(occurred_at)
        with self.connection_manager.transaction() as conn:
            transaction = self._require_transaction(conn, user_id, transaction_id)
            if transaction["voucher_id"] is not None or transaction["transfer_ref"] is not None:
                raise ValidationError("往来单和内部划转的关联流水不能直接修改或删除")
            if conn.execute('SELECT 1 FROM transactions WHERE refund_of=? AND is_deleted=0',(transaction_id,)).fetchone():
                raise ValidationError('原支出已有退款，请先撤销退款后再修改')
            if conn.execute('SELECT 1 FROM transaction_splits WHERE transaction_id=?',(transaction_id,)).fetchone():
                raise ValidationError('拆分付款请撤销后重新录入，避免分类合计与金额不一致')
            tx_type = str(transaction["transaction_type"])
            if tx_type == "adjustment":
                raise ValidationError("校准交易不可编辑，请删除后重新校准")
            self._reverse_transaction(conn, user_id, transaction)
            budget_flag = self._apply_transaction_effect(
                conn,
                user_id=user_id,
                transaction_type=tx_type,
                account_id=account_id,
                counterparty_account_id=counterparty_account_id,
                amount_cents=amount_cents,
                category_id=category_id,
                affects_budget=affects_budget,
            )
            account = self._require_account(conn, user_id, account_id)
            new_platform = normalize_platform(transaction["platform"] if platform is None else platform,
                                              account["fund_scope"])
            conn.execute(
                """
                UPDATE transactions
                SET reconciled_at = NULL, account_id = ?, counterparty_account_id = ?, category_id = ?,
                    amount_cents = ?, occurred_at = ?, description = ?, affects_budget = ?,
                    platform = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (
                    account_id, counterparty_account_id, category_id, amount_cents,
                    _iso(_parse_timestamp(occurred_at)), description, budget_flag, new_platform, utc_now_iso(), transaction_id,
                ),
            )
            self._log(conn, user_id, "finance", "update", "transaction", transaction_id)

    def delete_transaction_with_reverse(
        self,
        *,
        user_id: str,
        transaction_id: str,
        confirm_reverse: bool,
        reason: str,
    ) -> None:
        if not confirm_reverse:
            raise ValidationError("删除交易需要二次确认反向记账")
        self._require_text(reason, "删除交易必须填写原因")
        with self.connection_manager.transaction() as conn:
            transaction = self._require_transaction(conn, user_id, transaction_id)
            if transaction["voucher_id"] is not None or transaction["transfer_ref"] is not None:
                raise ValidationError("往来单和内部划转的关联流水不能直接修改或删除")
            if conn.execute('SELECT 1 FROM transactions WHERE refund_of=? AND is_deleted=0',(transaction_id,)).fetchone():
                raise ValidationError('原支出已有退款，请先撤销退款后再删除')
            self._reverse_transaction(conn, user_id, transaction)
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE transactions
                SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (now, now, transaction_id),
            )
            self._log(conn, user_id, "finance", "delete", "transaction", transaction_id, reason=reason)

    def set_debt_due_date(
        self,
        *,
        user_id: str,
        credit_account_id: str,
        due_date: str,
        create_reminders: bool = True,
    ) -> str:
        _parse_due_date(due_date)
        with self.connection_manager.transaction() as conn:
            account = self._require_account(conn, user_id, credit_account_id)
            if not account["is_credit_account"]:
                raise ValidationError("只有信用账户可以设置还款日期")
            debt_id = self._ensure_debt(conn, user_id, credit_account_id, due_date=due_date)
            if create_reminders:
                self._replace_debt_reminders(conn, user_id, debt_id, due_date)
            self._log(conn, user_id, "finance", "update", "debt", debt_id, reason=f"due_date={due_date}")
            return debt_id

    def summary(self, *, user_id: str, month_key: str, today_key: str | None = None) -> FinanceSummary:
        self._require_month_key(month_key)
        from youth_research.application.finance_analytics import archive_timezone, aggregate
        conn = self.connection_manager.connect()
        try:
            tz = archive_timezone(conn)
            today_value = date.fromisoformat(today_key) if today_key else datetime.now(tz).date()
            totals, _, _ = aggregate(conn,user_id,month_key=month_key)
            daily, _, _ = aggregate(conn,user_id,day_key=today_value.isoformat())
            budget_row = conn.execute("SELECT * FROM budgets WHERE user_id=? AND month_key=? AND is_deleted=0",(user_id,month_key)).fetchone()
            scoped, _, _ = aggregate(conn,user_id,month_key=month_key,fund_scope=budget_row['fund_scope'] if budget_row else 'personal')
            available_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(balance_cents), 0),
                    COALESCE(SUM(CASE WHEN fund_scope = 'personal' THEN balance_cents ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN fund_scope = 'research_group' THEN balance_cents ELSE 0 END), 0)
                FROM accounts
                WHERE user_id = ? AND is_cash_account = 1 AND include_in_available = 1
                  AND status = 'active' AND is_deleted = 0
                """,
                (user_id,),
            ).fetchone()
            available_cash = int(available_row[0])
            personal_available_cash = int(available_row[1])
            research_group_available_cash = int(available_row[2])
            credit_debt = conn.execute(
                """
                SELECT COALESCE(SUM(current_debt_cents), 0)
                FROM debts
                WHERE user_id = ? AND is_deleted = 0
                """,
                (user_id,),
            ).fetchone()[0]
            income = totals['income_cents']
            month_expense = totals['expense_cents']
            spent = scoped['spent_cents']
            today_expense = daily['expense_cents']
            budget = budget_row['total_budget_cents'] if budget_row else 0
            account_counts = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN is_cash_account = 1 AND include_in_available = 1 THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN is_cash_account = 1 AND include_in_available = 1 AND fund_scope = 'personal' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN is_cash_account = 1 AND include_in_available = 1 AND fund_scope = 'research_group' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN is_credit_account = 1 THEN 1 ELSE 0 END), 0)
                FROM accounts
                WHERE user_id = ? AND status = 'active' AND is_deleted = 0
                """,
                (user_id,),
            ).fetchone()
            overdue_count = conn.execute(
                """
                SELECT COUNT(*)
                FROM debts
                WHERE user_id = ? AND current_debt_cents > 0 AND due_date IS NOT NULL
                  AND substr(due_date, 1, 10) < ? AND is_deleted = 0
                """,
                (user_id, today_value.isoformat()),
            ).fetchone()[0]
            personal, _, _ = aggregate(conn, user_id, fund_scope='personal')
            research, _, _ = aggregate(conn, user_id, fund_scope='research_group')
            excluded = conn.execute("""SELECT COALESCE(SUM(balance_cents),0), COUNT(*) FROM accounts
                WHERE user_id=? AND is_deleted=0 AND fund_scope='personal' AND is_cash_account=1
                AND (status!='active' OR include_in_available=0)""", (user_id,)).fetchone()
            debt = conn.execute("""SELECT COALESCE(SUM(d.current_debt_cents),0),
                COUNT(CASE WHEN d.current_debt_cents>0 AND substr(d.due_date,1,10)<? THEN 1 END)
                FROM debts d JOIN accounts a ON a.id=d.account_id
                WHERE d.user_id=? AND d.is_deleted=0 AND a.is_deleted=0 AND a.fund_scope='personal'""",
                (today_value.isoformat(), user_id)).fetchone()
            counts = conn.execute("""SELECT
                (SELECT COUNT(*) FROM accounts WHERE user_id=? AND is_deleted=0
                    AND fund_scope='personal' AND is_credit_account=1),
                (SELECT COUNT(*) FROM research_books WHERE user_id=? AND is_deleted=0),
                (SELECT COUNT(*) FROM accounts WHERE user_id=? AND is_deleted=0 AND fund_scope='research_group')
                """, (user_id, user_id, user_id)).fetchone()
            return FinanceSummary(
                personal_excluded_cash_cents=excluded[0],
                personal_excluded_cash_count=excluded[1],
                personal_credit_debt_cents=debt[0],
                personal_overdue_debt_count=debt[1],
                personal_credit_account_count=counts[0],
                personal_income_cents=personal['income_cents'],
                personal_expense_cents=personal['expense_cents'],
                research_group_income_cents=research['income_cents'],
                research_group_expense_cents=research['expense_cents'],
                research_book_count=counts[1],
                research_account_count=counts[2],
                month_key=month_key,
                available_cash_cents=int(available_cash),
                personal_available_cash_cents=personal_available_cash,
                research_group_available_cash_cents=research_group_available_cash,
                total_credit_debt_cents=int(credit_debt),
                month_income_cents=int(income),
                month_budget_spent_cents=int(spent),
                month_budget_cents=int(budget),
                month_budget_remaining_cents=int(budget) - int(spent),
                month_expense_cents=int(month_expense),
                today_expense_cents=int(today_expense),
                cash_account_count=int(account_counts[0]),
                personal_cash_account_count=int(account_counts[1]),
                research_group_cash_account_count=int(account_counts[2]),
                credit_account_count=int(account_counts[3]),
                overdue_debt_count=int(overdue_count),
            )
        finally:
            conn.close()

    def _apply_transaction_effect(
        self,
        conn,
        *,
        user_id: str,
        transaction_type: str,
        account_id: str,
        counterparty_account_id: str | None,
        amount_cents: int,
        category_id: str | None,
        affects_budget: bool,
    ) -> int:
        if transaction_type == "income":
            self._require_category(conn, user_id, category_id, "income")
            account = self._require_active_account(conn, user_id, account_id)
            if not account["is_cash_account"]:
                raise ValidationError("收入必须进入现金类账户")
            self._adjust_account_balance(conn, account_id, amount_cents)
            return 0
        if transaction_type == "cash_expense":
            self._require_category(conn, user_id, category_id, "expense")
            account = self._require_active_account(conn, user_id, account_id)
            if not account["is_cash_account"]:
                raise ValidationError("现金支出必须来自现金类账户")
            self._ensure_sufficient_balance(account, amount_cents)
            self._adjust_account_balance(conn, account_id, -amount_cents)
            return int(affects_budget)
        if transaction_type == "credit_expense":
            self._require_category(conn, user_id, category_id, "expense")
            account = self._require_active_account(conn, user_id, account_id)
            if not account["is_credit_account"]:
                raise ValidationError("信用消费必须使用信用类账户")
            debt_id = self._ensure_debt(conn, user_id, account_id)
            self._adjust_debt(conn, debt_id, amount_cents)
            return int(affects_budget)
        if transaction_type == "transfer":
            self._require_category(conn, user_id, category_id, "transfer")
            if not counterparty_account_id or account_id == counterparty_account_id:
                raise ValidationError("转出和转入账户不能相同")
            source = self._require_active_account(conn, user_id, account_id)
            target = self._require_active_account(conn, user_id, counterparty_account_id)
            if not source["is_cash_account"] or not target["is_cash_account"]:
                raise ValidationError("转账仅支持现金类账户之间进行")
            self._ensure_sufficient_balance(source, amount_cents)
            self._adjust_account_balance(conn, account_id, -amount_cents)
            self._adjust_account_balance(conn, counterparty_account_id, amount_cents)
            return 0
        if transaction_type == "credit_repayment":
            self._require_category(conn, user_id, category_id, "repayment")
            if not counterparty_account_id:
                raise ValidationError("请选择信用还款账户")
            cash = self._require_active_account(conn, user_id, account_id)
            credit = self._require_active_account(conn, user_id, counterparty_account_id)
            if not cash["is_cash_account"] or not credit["is_credit_account"]:
                raise ValidationError("还款账户类型无效")
            self._ensure_sufficient_balance(cash, amount_cents)
            debt = self._debt_by_account(conn, user_id, counterparty_account_id)
            if debt is None or int(debt["current_debt_cents"]) < amount_cents:
                raise ValidationError("还款金额不能超过当前欠款")
            self._adjust_account_balance(conn, account_id, -amount_cents)
            self._adjust_debt(conn, str(debt["id"]), -amount_cents)
            return 0
        raise ValidationError(f"不支持修改的交易类型：{transaction_type}")

    def _reverse_transaction(self, conn, user_id: str, transaction: dict[str, Any]) -> None:
        # Soft-deleted zero-balance accounts keep their historical ledger. Do not
        # silently reverse only one side when an account can no longer be updated.
        self._require_account(conn, user_id, str(transaction["account_id"]))
        if transaction.get("counterparty_account_id"):
            self._require_account(conn, user_id, str(transaction["counterparty_account_id"]))
        amount = int(transaction["amount_cents"])
        tx_type = str(transaction["transaction_type"])
        if tx_type == "income":
            account = self._require_account(conn, user_id, str(transaction["account_id"]))
            self._ensure_sufficient_balance(account, amount)
            self._adjust_account_balance(conn, str(transaction["account_id"]), -amount)
        elif tx_type == "cash_expense":
            self._adjust_account_balance(conn, str(transaction["account_id"]), amount)
        elif tx_type == "credit_expense":
            debt = self._debt_by_account(conn, user_id, str(transaction["account_id"]))
            if debt is None or int(debt["current_debt_cents"]) < amount:
                raise ValidationError("无法反向信用消费：欠款不足")
            self._adjust_debt(conn, str(debt["id"]), -amount)
        elif tx_type == "credit_repayment":
            self._adjust_account_balance(conn, str(transaction["account_id"]), amount)
            target_id = str(transaction["counterparty_account_id"])
            debt = self._debt_by_account(conn, user_id, target_id)
            debt_id = self._ensure_debt(conn, user_id, target_id) if debt is None else str(debt["id"])
            self._adjust_debt(conn, debt_id, amount)
        elif tx_type == "transfer":
            source_id = str(transaction["account_id"])
            target_id = str(transaction["counterparty_account_id"])
            target = self._require_account(conn, user_id, target_id)
            self._ensure_sufficient_balance(target, amount)
            self._adjust_account_balance(conn, source_id, amount)
            self._adjust_account_balance(conn, target_id, -amount)
        elif tx_type == "adjustment":
            direction = transaction.get("adjustment_direction")
            scope = transaction.get("adjustment_scope")
            original_delta = amount if direction == "increase" else -amount
            if scope == "cash_balance":
                if original_delta > 0:
                    account = self._require_account(conn, user_id, str(transaction["account_id"]))
                    self._ensure_sufficient_balance(account, amount)
                self._adjust_account_balance(conn, str(transaction["account_id"]), -original_delta)
            elif scope == "credit_debt":
                account_id = str(transaction["account_id"])
                debt = self._debt_by_account(conn, user_id, account_id)
                debt_id = self._ensure_debt(conn, user_id, account_id) if debt is None else str(debt["id"])
                if original_delta > 0 and debt is not None and int(debt["current_debt_cents"]) < amount:
                    raise ValidationError("无法反向欠款校准：当前欠款不足")
                self._adjust_debt(conn, debt_id, -original_delta)
            else:
                raise ValidationError("校准交易缺少校准范围")
        else:
            raise ValidationError(f"不支持反向记账的交易类型：{tx_type}")

    def _insert_transaction(
        self,
        conn,
        *,
        user_id: str,
        transaction_type: str,
        account_id: str,
        amount_cents: int,
        occurred_at: str,
        counterparty_account_id: str | None = None,
        category_id: str | None = None,
        description: str | None = None,
        affects_budget: int = 1,
        adjustment_direction: str | None = None,
        adjustment_scope: str | None = None,
        platform: str | None = None,
    ) -> str:
        if platform:
            account = self._require_account(conn, user_id, account_id)
            platform = normalize_platform(platform, account["fund_scope"])
        platform = platform or None
        transaction_id = str(uuid4())
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO transactions(
                id, user_id, transaction_type, account_id, counterparty_account_id,
                category_id, amount_cents, occurred_at, description, affects_budget,
                adjustment_direction, adjustment_scope, created_at, updated_at, platform
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                transaction_id, user_id, transaction_type, account_id,
                counterparty_account_id, category_id, amount_cents, _iso(_parse_timestamp(occurred_at)),
                description, affects_budget, adjustment_direction, adjustment_scope,
                now, now, platform,
            ),
        )
        return transaction_id

    def _ensure_debt(self, conn, user_id: str, account_id: str, due_date: str | None = None) -> str:
        row = self._debt_by_account(conn, user_id, account_id)
        if row is not None:
            if due_date is not None:
                conn.execute(
                    "UPDATE debts SET due_date = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (due_date, utc_now_iso(), row["id"]),
                )
            return str(row["id"])
        now = utc_now_iso()
        debt_id = str(uuid4())
        conn.execute(
            """
            INSERT INTO debts(id, user_id, account_id, current_debt_cents, due_date, created_at, updated_at)
            VALUES (?, ?, ?, 0, ?, ?, ?)
            """,
            (debt_id, user_id, account_id, due_date, now, now),
        )
        return debt_id

    def _replace_debt_reminders(self, conn, user_id: str, debt_id: str, due_date: str) -> None:
        self._clear_debt_reminders(conn, user_id, debt_id)
        now = utc_now_iso()
        for days_before in (7, 3, 1, 0):
            remind_at = debt_reminder_time(due_date, days_before)
            label = "今天" if days_before == 0 else f"{days_before} 天后"
            conn.execute(
                """
                INSERT INTO reminders(
                    id, user_id, entity_type, entity_id, remind_at, title_template,
                    body_template, created_at, updated_at
                ) VALUES (?, ?, 'debt', ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()), user_id, debt_id, remind_at, "信用欠款还款提醒",
                    f"{label}需要处理信用欠款还款。", now, now,
                ),
            )

    def _clear_debt_reminders(self, conn, user_id: str, debt_id: str) -> None:
        if not debt_id:
            return
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE reminders
            SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
            WHERE user_id = ? AND entity_type = 'debt' AND entity_id = ? AND is_deleted = 0
            """,
            (now, now, user_id, debt_id),
        )

    def _adjust_account_balance(self, conn, account_id: str, delta_cents: int) -> None:
        if delta_cents < 0 and conn.execute("""
            SELECT 1 FROM accounts a JOIN account_platform_allocations p
              ON p.account_id=a.id AND p.user_id=a.user_id
            WHERE a.id=? AND a.is_deleted=0
            GROUP BY a.id HAVING a.balance_cents + ? < SUM(p.amount_cents)
            """, (account_id, delta_cents)).fetchone():
            raise ValidationError("变更后余额低于平台拆分金额，请先调整平台拆分")
        conn.execute(
            """
            UPDATE accounts
            SET balance_cents = balance_cents + ?, updated_at = ?, version = version + 1
            WHERE id = ? AND is_deleted = 0
            """,
            (delta_cents, utc_now_iso(), account_id),
        )

    def _adjust_debt(self, conn, debt_id: str, delta_cents: int) -> None:
        current = conn.execute(
            "SELECT user_id, current_debt_cents FROM debts WHERE id = ? AND is_deleted = 0",
            (debt_id,),
        ).fetchone()
        if current is None:
            raise ValidationError("欠款记录不存在")
        if int(current["current_debt_cents"]) + delta_cents < 0:
            raise ValidationError("欠款金额不能小于 0")
        conn.execute(
            """
            UPDATE debts
            SET current_debt_cents = current_debt_cents + ?,
                status = CASE
                    WHEN current_debt_cents + ? = 0 THEN 'paid'
                    WHEN due_date IS NOT NULL AND substr(due_date, 1, 10) < date('now') THEN 'overdue'
                    ELSE 'active'
                END,
                updated_at = ?, version = version + 1
            WHERE id = ? AND is_deleted = 0
            """,
            (delta_cents, delta_cents, utc_now_iso(), debt_id),
        )
        refreshed = conn.execute(
            "SELECT user_id, current_debt_cents, due_date FROM debts WHERE id = ?",
            (debt_id,),
        ).fetchone()
        previous = int(current["current_debt_cents"])
        updated = int(refreshed["current_debt_cents"])
        if updated == 0:
            self._clear_debt_reminders(conn, str(refreshed["user_id"]), debt_id)
        elif previous == 0 and refreshed["due_date"]:
            self._replace_debt_reminders(conn, str(refreshed["user_id"]), debt_id, str(refreshed["due_date"]))

    def _require_active_account(self, conn, user_id: str, account_id: str) -> dict[str, Any]:
        account = self._require_account(conn, user_id, account_id)
        if account.get("status") != "active":
            raise ValidationError("账户已停用，不能继续记账")
        return account

    def _require_account(self, conn, user_id: str, account_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (account_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("账户不存在")
        return dict(row)

    def _require_transaction(self, conn, user_id: str, transaction_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM transactions WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (transaction_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("交易不存在或已删除")
        return dict(row)

    def _require_row(self, conn, table_name: str, entity_id: str) -> dict[str, Any]:
        row = conn.execute(
            f"SELECT * FROM {table_name} WHERE id = ? AND is_deleted = 0",
            (entity_id,),
        ).fetchone()
        if row is None:
            raise ValidationError("记录不存在")
        return dict(row)

    def _require_owned_row(self, conn, table_name: str, user_id: str, entity_id: str) -> dict[str, Any]:
        row = conn.execute(
            f"SELECT * FROM {table_name} WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (entity_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("记录不存在")
        return dict(row)

    def _require_category(
        self,
        conn,
        user_id: str,
        category_id: str | None,
        expected_type: str,
    ) -> None:
        if category_id is None:
            return
        row = conn.execute(
            """
            SELECT transaction_type FROM transaction_categories
            WHERE id = ? AND user_id = ? AND is_deleted = 0
            """,
            (category_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("交易分类不存在")
        if str(row["transaction_type"]) != expected_type:
            raise ValidationError("交易分类与交易类型不匹配")

    def _debt_by_account(self, conn, user_id: str, account_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM debts WHERE user_id = ? AND account_id = ? AND is_deleted = 0",
            (user_id, account_id),
        ).fetchone()
        return None if row is None else dict(row)

    def _ensure_sufficient_balance(self, account: dict[str, Any], amount_cents: int) -> None:
        if int(account["balance_cents"]) < amount_cents:
            raise ValidationError("账户余额不足")

    def _require_account_type(self, account_type: str) -> None:
        if account_type not in ACCOUNT_TYPES:
            raise ValidationError("账户类型无效")

    def _require_fund_scope(self, fund_scope: str) -> None:
        if fund_scope not in FUND_SCOPES:
            raise ValidationError("资金归属无效")

    def _require_amount(self, amount_cents: int, allow_zero: bool = False) -> None:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
            raise ValidationError("金额必须使用整数分")
        if amount_cents < 0 or (amount_cents == 0 and not allow_zero):
            raise ValidationError("金额必须大于 0")

    def _require_month_key(self, month_key: str) -> None:
        if not re_month_key(month_key):
            raise ValidationError("月份必须使用 YYYY-MM")

    def _require_text(self, value: str, message: str) -> None:
        if not value or not value.strip():
            raise ValidationError(message)

    def _validate_savings_values(
        self,
        name: str,
        target_cents: int,
        current_cents: int,
        target_date: str | None,
    ) -> None:
        self._require_text(name, "储蓄目标名称不能为空")
        self._require_amount(target_cents)
        self._require_amount(current_cents, allow_zero=True)
        if current_cents > target_cents:
            raise ValidationError("当前储蓄金额不能超过目标金额")
        if target_date:
            try:
                date.fromisoformat(target_date)
            except ValueError as exc:
                raise ValidationError("日期格式应为 YYYY-MM-DD") from exc

    def _log(
        self,
        conn,
        user_id: str,
        module: str,
        action: str,
        entity_type: str,
        entity_id: str,
        reason: str | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO operation_logs(
                id, user_id, module_name, action_type, entity_type, entity_id,
                reason, is_undoable, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (str(uuid4()), user_id, module, action, entity_type, entity_id, reason, utc_now_iso()),
        )


def re_month_key(month_key: str) -> bool:
    if len(month_key) != 7 or month_key[4] != "-":
        return False
    year = month_key[:4]
    month = month_key[5:]
    return year.isdigit() and month.isdigit() and 1 <= int(month) <= 12


def month_bounds(month_key: str) -> tuple[str, str]:
    year = int(month_key[:4])
    month = int(month_key[5:])
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    return (_iso(start), _iso(end))


def debt_reminder_time(due_date: str, days_before: int) -> str:
    moment = _parse_due_date(due_date)
    return _iso(moment - timedelta(days=days_before))


def _parse_timestamp(value: str) -> datetime:
    if not value:
        raise ValidationError("交易时间不能为空")
    normalized = value.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError("交易时间格式无效") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _parse_due_date(value: str) -> datetime:
    try:
        if "T" not in value:
            return datetime.fromisoformat(value).replace(
                hour=9, minute=0, second=0, microsecond=0, tzinfo=timezone.utc
            )
        return _parse_timestamp(value)
    except ValueError as exc:
        raise ValidationError("日期格式应为 YYYY-MM-DD") from exc


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
