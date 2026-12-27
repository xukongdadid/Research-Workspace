"""Separate local finance ledgers and preserve legacy platform attribution."""
import json
from datetime import datetime, timezone
from uuid import uuid4

revision = "020"
down_revision = "019"
schema_version = "1.20.0"
name = "finance_account_architecture"
rebuilds_tables = True
MIGRATION_KEY = "v120_to_test_v10"

COLUMNS = {
    "accounts": ("platform", "pre_migration_platform", "institution", "masked_account_no", "book_id"),
    "transactions": ("platform", "transfer_ref", "voucher_id"),
}

OWNER = "id TEXT PRIMARY KEY NOT NULL, user_id TEXT NOT NULL REFERENCES users(id)"
TIMESTAMPS = "created_at TEXT NOT NULL, updated_at TEXT NOT NULL"
LIFECYCLE = f"""
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK(is_deleted IN (0,1)),
    deleted_at TEXT, {TIMESTAMPS}, version INTEGER NOT NULL DEFAULT 1
"""
TABLES = {
    "research_groups": f"{OWNER}, name TEXT NOT NULL, description TEXT, {LIFECYCLE}",
    "research_books": f"""{OWNER}, group_id TEXT NOT NULL REFERENCES research_groups(id),
        name TEXT NOT NULL, project_code TEXT NOT NULL DEFAULT '',
        leader_name TEXT NOT NULL DEFAULT '', funding_source TEXT NOT NULL DEFAULT '',
        period_start TEXT, period_end TEXT,
        budget_cents INTEGER CHECK(budget_cents IS NULL OR budget_cents >= 0),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived')),
        notes TEXT, {LIFECYCLE}""",
    "cross_ledger_vouchers": f"""{OWNER}, voucher_no TEXT NOT NULL,
        voucher_type TEXT NOT NULL CHECK(voucher_type IN ('advance','reimburse','repay')),
        personal_account_id TEXT NOT NULL REFERENCES accounts(id),
        book_id TEXT NOT NULL REFERENCES research_books(id), research_account_id TEXT REFERENCES accounts(id),
        amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','settled','cancelled')),
        occurred_at TEXT NOT NULL, settled_at TEXT, notes TEXT,
        personal_tx_id TEXT REFERENCES transactions(id), research_tx_id TEXT REFERENCES transactions(id),
        {TIMESTAMPS}""",
    "finance_migration_snapshots": f"""{OWNER}, migration_key TEXT NOT NULL,
        old_personal_cash_cents INTEGER NOT NULL, new_personal_cash_cents INTEGER NOT NULL,
        research_moved_cents INTEGER NOT NULL, platform_adjustment_cents INTEGER NOT NULL DEFAULT 0,
        moved_account_count INTEGER NOT NULL DEFAULT 0, summary_json TEXT NOT NULL,
        snapshot_json TEXT NOT NULL, acknowledged_at TEXT, created_at TEXT NOT NULL,
        UNIQUE(user_id, migration_key)""",
    "account_platform_allocations": f"""{OWNER}, account_id TEXT NOT NULL REFERENCES accounts(id),
        platform TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
        updated_at TEXT NOT NULL, UNIQUE(account_id, platform)""",
    "book_transfer_requests": f"""{OWNER}, transfer_ref TEXT NOT NULL,
        source_account_id TEXT NOT NULL REFERENCES accounts(id),
        target_account_id TEXT NOT NULL REFERENCES accounts(id),
        source_book_id TEXT NOT NULL REFERENCES research_books(id),
        target_book_id TEXT NOT NULL REFERENCES research_books(id),
        amount_cents INTEGER NOT NULL CHECK(amount_cents > 0), occurred_at TEXT NOT NULL, notes TEXT,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','cancelled')),
        decided_at TEXT, decision_notes TEXT, transaction_id TEXT REFERENCES transactions(id), {TIMESTAMPS}""",
}


def _default_book(conn, user_id, now):
    group = conn.execute("""SELECT id FROM research_groups WHERE user_id=? AND is_deleted=0
        AND name='默认课题组' AND description='由历史课题组账户自动归集' ORDER BY id LIMIT 1""",
        (user_id,)).fetchone()
    if group is None:
        group_id = uuid4().hex
        conn.execute("""INSERT INTO research_groups(id,user_id,name,description,created_at,updated_at)
            VALUES (?,?,'默认课题组','由历史课题组账户自动归集',?,?)""", (group_id, user_id, now, now))
    else:
        group_id = group[0]
    book = conn.execute("""SELECT id FROM research_books WHERE user_id=? AND group_id=?
        AND name='历史课题经费本子' AND is_deleted=0 ORDER BY id LIMIT 1""", (user_id, group_id)).fetchone()
    if book is not None:
        return book[0]
    book_id = uuid4().hex
    conn.execute("""INSERT INTO research_books(id,user_id,group_id,name,created_at,updated_at)
        VALUES (?,?,?,'历史课题经费本子',?,?)""", (book_id, user_id, group_id, now, now))
    return book_id


def _apply_finance_020(conn):
    now = datetime.now(timezone.utc).isoformat()
    users = conn.execute("""SELECT id FROM users u WHERE
        (EXISTS (SELECT 1 FROM accounts WHERE user_id=u.id)
         OR EXISTS (SELECT 1 FROM transactions WHERE user_id=u.id))
        AND NOT EXISTS (SELECT 1 FROM finance_migration_snapshots
                        WHERE user_id=u.id AND migration_key=?)""", (MIGRATION_KEY,)).fetchall()
    for (user_id,) in users:
        conn.execute("""UPDATE transactions SET platform=(SELECT account_type FROM accounts WHERE id=account_id)
            WHERE user_id=? AND platform IS NULL AND account_id IN (
                SELECT id FROM accounts WHERE user_id=? AND fund_scope='personal'
                AND account_type IN ('wechat','alipay') AND pre_migration_platform IS NULL)""", (user_id, user_id))
        conn.execute("""UPDATE accounts SET pre_migration_platform=account_type,
            platform=COALESCE(platform, account_type) WHERE user_id=? AND fund_scope='personal'
            AND account_type IN ('wechat','alipay') AND pre_migration_platform IS NULL""", (user_id,))
        if conn.execute("""SELECT 1 FROM accounts WHERE user_id=? AND fund_scope='research_group'
                           AND book_id IS NULL""", (user_id,)).fetchone():
            book_id = _default_book(conn, user_id, now)
            conn.execute("""UPDATE accounts SET book_id=? WHERE user_id=? AND fund_scope='research_group'
                            AND book_id IS NULL""", (book_id, user_id))
        conn.execute("UPDATE accounts SET platform=NULL WHERE user_id=? AND fund_scope='research_group'", (user_id,))
        accounts = conn.execute("""SELECT id,name,balance_cents,include_in_available,status
            FROM accounts WHERE user_id=? AND fund_scope='research_group' AND is_deleted=0
            AND is_cash_account=1 ORDER BY id""", (user_id,)).fetchall()
        moved = sum(balance for _, _, balance, included, status in accounts if included and status == "active")
        personal = conn.execute("""SELECT COALESCE(SUM(balance_cents),0) FROM accounts WHERE user_id=?
            AND fund_scope='personal' AND is_deleted=0 AND is_cash_account=1
            AND include_in_available=1 AND status='active'""", (user_id,)).fetchone()[0]
        income, expense = conn.execute("""SELECT
            COALESCE(SUM(CASE WHEN transaction_type='income' AND refund_of IS NULL THEN amount_cents ELSE 0 END),0),
            COALESCE(SUM(CASE WHEN refund_of IS NOT NULL THEN -amount_cents
                WHEN transaction_type IN ('cash_expense','credit_expense') THEN amount_cents ELSE 0 END),0)
            FROM transactions WHERE user_id=? AND is_deleted=0""", (user_id,)).fetchone()
        summary = {"moved_accounts": [
            {"id": identity, "name": name, "balance_cents": balance} for identity, name, balance, _, _ in accounts
        ]}
        snapshot = {**summary, "old_income_cents": income, "old_expense_cents": expense}
        conn.execute("""INSERT INTO finance_migration_snapshots
            (id,user_id,migration_key,old_personal_cash_cents,new_personal_cash_cents,research_moved_cents,
             moved_account_count,summary_json,snapshot_json,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id,migration_key) DO NOTHING""",
            (uuid4().hex, user_id, MIGRATION_KEY, personal + moved, personal, moved, len(accounts),
             json.dumps(summary, ensure_ascii=False), json.dumps(snapshot, ensure_ascii=False), now))


def finance_schema_needs_sync(conn):
    return any(set(columns) - _columns(conn, table) for table, columns in COLUMNS.items()) or any(
        not _columns(conn, table) for table in TABLES
    ) or "'wallet'" not in _account_ddl(conn)


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA main.table_info({table})")}


def _account_ddl(conn):
    return conn.execute("SELECT sql FROM main.sqlite_master WHERE name='accounts'").fetchone()[0]


def _set_wallet_support(conn, enabled):
    ddl = _account_ddl(conn)
    if ("'wallet'" in ddl) == enabled:
        return
    if not enabled:
        conn.execute("UPDATE accounts SET account_type='other_cash' WHERE account_type='wallet'")
    allowed = "'bank','wechat'"
    with_wallet = "'bank','wallet','wechat'"
    old, new = (allowed, with_wallet) if enabled else (with_wallet, allowed)
    definition = ddl[ddl.index("("):].replace(old, new, 1)
    objects = conn.execute("""SELECT sql FROM main.sqlite_master WHERE tbl_name='accounts'
        AND type IN ('index','trigger') AND sql IS NOT NULL""").fetchall()
    columns = ",".join(row[1] for row in conn.execute("PRAGMA main.table_info(accounts)"))
    conn.execute(f"CREATE TABLE main.finance_020_accounts {definition}")
    conn.execute(f"INSERT INTO main.finance_020_accounts ({columns}) SELECT {columns} FROM main.accounts")
    conn.execute("DROP TABLE main.accounts")
    conn.execute("ALTER TABLE main.finance_020_accounts RENAME TO accounts")
    for (sql,) in objects:
        conn.execute(sql)


def sync_life_finance_schema(conn):
    _set_wallet_support(conn, True)
    for table, columns in COLUMNS.items():
        existing = _columns(conn, table)
        for column in columns:
            if column not in existing:
                conn.execute(f"ALTER TABLE main.{table} ADD COLUMN {column} TEXT DEFAULT NULL")
    for table, ddl in TABLES.items():
        conn.execute(f"CREATE TABLE IF NOT EXISTS main.{table} ({ddl})")
    _apply_finance_020(conn)


def reconcile_applied(conn):
    if finance_schema_needs_sync(conn):
        sync_life_finance_schema(conn)


def upgrade(conn):
    sync_life_finance_schema(conn)
    conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (schema_version,))


def downgrade(conn):
    for table in reversed(TABLES):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    for table, columns in COLUMNS.items():
        existing = _columns(conn, table)
        for column in columns:
            if column in existing:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    _set_wallet_support(conn, False)
    conn.execute("UPDATE schema_meta SET value='1.19.0' WHERE key='schema_version'")
