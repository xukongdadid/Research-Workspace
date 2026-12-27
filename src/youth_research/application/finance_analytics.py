"""Shared archive-timezone ledger semantics for dashboards, budgets and exports."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def archive_timezone(conn):
    database = "research" if any(row[1] == "research" for row in conn.execute("PRAGMA database_list")) else "main"
    row = conn.execute(f"SELECT value_json FROM {database}.archive_preferences WHERE key='timezone'").fetchone()
    name = json.loads(row[0]) if row else 'Asia/Shanghai'
    # Windows has no IANA database by default. China's modern civil time is UTC+8.
    return timezone(timedelta(hours=8), 'Asia/Shanghai') if name == 'Asia/Shanghai' else ZoneInfo(name)


def local_moment(value, tz):
    moment = datetime.fromisoformat(value.replace('Z','+00:00'))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz)


def bounds(month_key, tz):
    year, month = map(int,month_key.split('-'))
    start = datetime(year,month,1,tzinfo=tz)
    end = datetime(year+1,1,1,tzinfo=tz) if month == 12 else datetime(year,month+1,1,tzinfo=tz)
    return start.isoformat(), end.isoformat()


PLATFORM_BUCKET = """COALESCE(NULLIF(t.platform, ''), (
    SELECT NULLIF(original.platform, '') FROM transactions original WHERE original.id=t.refund_of
), '__unassigned__')"""


def aggregate(conn, user_id, *, month_key=None, day_key=None, fund_scope='all', category_id=None,
              account_id=None, query=None, start_date=None, end_date=None, transaction_type=None, platform=None):
    tz = archive_timezone(conn)
    where = ['t.user_id=?','t.is_deleted=0']
    values = [user_id]
    if month_key:
        start, end = bounds(month_key,tz)
        where += ['julianday(t.occurred_at)>=julianday(?)','julianday(t.occurred_at)<julianday(?)']
        values += [start,end]
    if day_key:
        start = datetime.fromisoformat(day_key).replace(tzinfo=tz)
        where += ['julianday(t.occurred_at)>=julianday(?)','julianday(t.occurred_at)<julianday(?)']
        values += [start.isoformat(),(start+timedelta(days=1)).isoformat()]
    if fund_scope != 'all':
        where.append('a.fund_scope=?'); values.append(fund_scope)
    if platform:
        where.append(f'{PLATFORM_BUCKET}=?')
        values.append(platform)
    if account_id:
        where.append('(t.account_id=? OR t.counterparty_account_id=?)'); values += [account_id,account_id]
    if category_id == '__none__':
        where.append('t.category_id IS NULL AND NOT EXISTS(SELECT 1 FROM transaction_splits s WHERE s.transaction_id=t.id)')
        category_id = None
    if category_id:
        where.append('(t.category_id=? OR EXISTS(SELECT 1 FROM transaction_splits s WHERE s.transaction_id=t.id AND s.category_id=?))')
        values += [category_id,category_id]
    if query:
        where.append("""(COALESCE(t.description,'') LIKE ? OR a.name LIKE ?
            OR EXISTS(SELECT 1 FROM transaction_categories qc WHERE qc.id=t.category_id AND qc.name LIKE ?)
            OR EXISTS(SELECT 1 FROM transaction_splits qs JOIN transaction_categories qc ON qc.id=qs.category_id WHERE qs.transaction_id=t.id AND qc.name LIKE ?)
            OR printf('%.2f',t.amount_cents/100.0) LIKE ?)"""); values += [f'%{query}%']*5
    if start_date:
        where.append('julianday(t.occurred_at)>=julianday(?)'); values.append(datetime.fromisoformat(start_date).replace(tzinfo=tz).isoformat())
    if end_date:
        where.append('julianday(t.occurred_at)<julianday(?)'); values.append((datetime.fromisoformat(end_date).replace(tzinfo=tz)+timedelta(days=1)).isoformat())
    if transaction_type:
        if transaction_type == 'refund':
            where.append('t.refund_of IS NOT NULL')
        elif transaction_type == 'expense':
            where.append("(t.transaction_type IN ('cash_expense','credit_expense') OR t.refund_of IS NOT NULL)")
        else:
            where.append('t.transaction_type=? AND t.refund_of IS NULL'); values.append(transaction_type)
    amount = 't.amount_cents'
    # A category view shows only that category's share, without duplicating the payment.
    if category_id:
        amount = "CASE WHEN EXISTS(SELECT 1 FROM transaction_splits s WHERE s.transaction_id=t.id) THEN COALESCE((SELECT SUM(s.amount_cents) FROM transaction_splits s WHERE s.transaction_id=t.id AND s.category_id=?),0) ELSE t.amount_cents END"
    amount_values = [category_id] if category_id else []
    predicate = ' AND '.join(where)
    row = conn.execute(f'''WITH entries AS (SELECT t.*, {amount} AS share FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE {predicate})
        SELECT COUNT(*) AS transaction_count,
        COALESCE(SUM(CASE WHEN transaction_type='income' AND refund_of IS NULL THEN share ELSE 0 END),0) AS income_cents,
        COALESCE(SUM(CASE WHEN refund_of IS NOT NULL THEN -share WHEN transaction_type IN ('cash_expense','credit_expense') THEN share ELSE 0 END),0) AS expense_cents,
        COALESCE(SUM(CASE WHEN affects_budget=0 THEN 0 WHEN refund_of IS NOT NULL THEN -share WHEN transaction_type IN ('cash_expense','credit_expense') THEN share ELSE 0 END),0) AS spent_cents FROM entries''',amount_values+values).fetchone()
    return dict(row), predicate, values


def decorate_transactions(rows, tz):
    for row in rows:
        moment = local_moment(row['occurred_at'],tz)
        row['local_date'] = moment.date().isoformat()
        row['local_month'] = moment.strftime('%Y-%m')
        amount = int(row['amount_cents'])
        row['name'] = f"{row.get('account_name','')} · {amount // 100}.{amount % 100:02d} · {row.get('description') or row['transaction_type']}"
        if row.get('refund_of'):
            row['display_type'] = 'refund'
    return rows
