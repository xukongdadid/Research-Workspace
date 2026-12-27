"""Finance-only workflow extensions; all writes reuse the validated ledger service.

The snapshot carries an initial page and independent SQL totals. Subsequent pages
use the ledger endpoint. All financial dates use the archive's configured timezone.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timezone

from .finance_service import VALID_PLATFORMS


CATEGORY_ACTIONS = {
    "create_finance_category", "update_finance_category", "delete_finance_category",
}


def extend_finance_definition(definition, *, field, choice, operation):
    """Extend the existing catalog without duplicating or weakening its actions."""
    money = lambda key, label, **kw: field(key, label, "money", **kw)
    timestamp = lambda: field("occurred_at", "发生时间", "datetime", required=False)
    reason = field("reason", "原因", "textarea")
    actions = definition["actions"]
    by_key = {item["key"]: item for item in actions}
    for key in ("record_transfer", "record_repayment", "adjust_account_balance"):
        by_key[key]["fields"].append(timestamp())
    for key in ("record_cash_expense", "record_credit_expense"):
        by_key[key]["fields"].append(field("affects_budget", "计入月度预算", "bool", required=False, default=True))
    for key in ("record_income", "record_cash_expense", "record_credit_expense"):
        by_key[key]["fields"].append(field("platform", "关联平台", "select",
            required=False, options=list(VALID_PLATFORMS.items())))
    by_key["create_savings_goal"]["fields"].append(field("notes", "备注", "textarea", required=False))
    account_types = by_key["create_account"]["fields"][1]["options"]
    account_types.extend([
        dict(value="other_cash", label="其他现金账户"),
        dict(value="meituan_monthly", label="美团月付"),
        dict(value="douyin_monthly", label="抖音月付"),
    ])
    by_key["create_account"]["fields"][3]["label"] = "期初余额 / 信用账户期初欠款（元）"
    savings_fields = [field("name", "目标名称"), money("target_cents", "目标金额（元）"),
                      money("current_cents", "已存金额（元）"),
                      field("target_date", "目标日期", "date", required=False),
                      field("notes", "备注", "textarea", required=False)]
    actions.extend([
        operation("update_finance_transaction", "编辑流水", [
            choice("transaction_id", "流水", "transactions"),
            choice("account_id", "账户", "accounts"),
            money("amount_cents", "金额（元）"),
            field("occurred_at", "发生时间", "datetime"),
            choice("counterparty_account_id", "对方账户（转账 / 还款）", "accounts", False),
            choice("category_id", "分类", "categories", False),
            field("description", "备注", "textarea", required=False),
            field("platform", "关联平台", "select", required=False, options=list(VALID_PLATFORMS.items())),
            field("affects_budget", "计入月度预算（仅支出）", "bool", required=False, default=True),
        ], edit_source="transactions", confirm="修改将先撤回原流水，再按新金额记账；若校验失败，原流水和余额均不变。"),
        operation("set_account_status", "账户状态", [choice("account_id", "账户", "accounts"),
            field("status", "状态", "select", options=[("active", "启用"), ("disabled", "停用")])], edit_source="accounts"),
        operation("delete_account", "删除账户", [choice("account_id", "账户", "accounts"), reason],
                  confirm="仅允许删除余额及欠款均为零的账户；历史流水保留。确认删除？"),
        operation("adjust_debt_balance", "校准信用欠款", [choice("credit_account_id", "信用账户", "credit"),
            money("target_debt_cents", "实际欠款（元）"), timestamp(), reason],
            confirm="校准将生成调整流水，不计入收入、支出或预算。"),
        operation("update_savings_goal", "编辑储蓄目标", [choice("goal_id", "目标", "savings"), *savings_fields], edit_source="savings"),
        operation("set_savings_goal_status", "储蓄目标状态", [choice("goal_id", "目标", "savings"),
            field("status", "状态", "select", options=[("active", "进行中"), ("paused", "暂停"), ("completed", "已完成"), ("cancelled", "取消")])],
            edit_source="savings", confirm="仅更新目标状态；已存金额保持实际记录，金额变动请使用进度调整。"),
        operation("delete_savings_goal", "删除储蓄目标", [choice("goal_id", "目标", "savings"), reason],
            confirm="仅删除目标记录，不改变账户余额。确认删除？"),
        operation("create_finance_category", "新增分类", [field("name", "分类名称"),
            field("transaction_type", "适用类型", "select", default="expense",
                options=[("expense", "支出"), ("income", "收入"), ("transfer", "转账"), ("repayment", "还款")])]),
        operation("update_finance_category", "重命名分类", [choice("category_id", "分类", "categories"), field("name", "分类名称")], edit_source="categories"),
        operation("delete_finance_category", "删除分类", [choice("category_id", "分类", "categories"), reason],
            confirm="只能删除没有历史流水的分类。确认删除？"),
    ])
    return definition


def finance_snapshot(service, definition, sections):
    accounts = service.list_accounts()
    categories = service.list_transaction_categories()
    transactions = service.list_transactions(limit=20)
    budgets = service.list_budgets(limit=-1)
    from youth_research.application.finance_analytics import archive_timezone, decorate_transactions, aggregate
    conn = service.life_connection_manager.connect()
    try:
        tz = archive_timezone(conn)
        decorate_transactions(transactions,tz)
        from youth_research.application.finance_analytics import local_moment
        month_keys = {local_moment(row[0],tz).strftime('%Y-%m') for row in conn.execute('SELECT occurred_at FROM transactions WHERE user_id=? AND is_deleted=0',(service.user_id,))}
        months = {m: aggregate(conn,service.user_id,month_key=m)[0] for m in month_keys}
        for budget in budgets:
            budget['spent_cents'] = aggregate(conn,service.user_id,month_key=budget['month_key'],fund_scope=budget['fund_scope'])[0]['spent_cents']
        summary = asdict(service.finance.summary(user_id=service.user_id,month_key=datetime.now(tz).strftime('%Y-%m')))
    finally:
        conn.close()
    return dict(
        definition=definition, sections=sections, summary=summary,
        data=dict(accounts=accounts, categories=categories, transactions=transactions, budgets=budgets,
            savings=service.list_savings_goals(),
            cash=[a for a in accounts if a["is_cash_account"] and a["status"] == "active"],
            credit=[a for a in accounts if a["is_credit_account"] and a["status"] == "active"],
            income_categories=[c for c in categories if c["transaction_type"] == "income"],
            expense_categories=[c for c in categories if c["transaction_type"] == "expense"]),
        ledger=dict(complete=False, paginated=True, total_count=sum(m['transaction_count'] for m in months.values()), date_basis="archive", timezone=str(tz), monthly_totals=months),
    )
