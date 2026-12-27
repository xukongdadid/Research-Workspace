from __future__ import annotations

import sqlite3
from uuid import uuid4

revision = "006"
down_revision = "005"
schema_version = "1.5.0"
name = "finance_workspace"


FINANCE_CATEGORIES = [
    ("奖学金", "income", 10),
    ("助研津贴", "income", 20),
    ("工资", "income", 30),
    ("家庭支持", "income", 40),
    ("报销", "income", 50),
    ("兼职收入", "income", 60),
    ("其他收入", "income", 90),
    ("餐饮", "expense", 110),
    ("住宿", "expense", 120),
    ("交通", "expense", 130),
    ("学习科研", "expense", 140),
    ("电子设备", "expense", 150),
    ("医疗健康", "expense", 160),
    ("社交", "expense", 170),
    ("娱乐", "expense", 180),
    ("日用品", "expense", 190),
    ("其他支出", "expense", 200),
    ("账户转账", "transfer", 210),
    ("信用还款", "repayment", 220),
]


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        "ALTER TABLE accounts ADD COLUMN include_in_available INTEGER NOT NULL DEFAULT 1 "
        "CHECK (include_in_available IN (0,1))"
    )
    conn.execute(
        "ALTER TABLE accounts ADD COLUMN status TEXT NOT NULL DEFAULT 'active' "
        "CHECK (status IN ('active','disabled'))"
    )
    conn.execute(
        "UPDATE accounts SET include_in_available = CASE WHEN is_cash_account = 1 THEN 1 ELSE 0 END"
    )
    conn.execute(
        "ALTER TABLE transactions ADD COLUMN adjustment_direction TEXT "
        "CHECK (adjustment_direction IN ('increase','decrease'))"
    )
    conn.execute(
        "ALTER TABLE transactions ADD COLUMN adjustment_scope TEXT "
        "CHECK (adjustment_scope IN ('cash_balance','credit_debt'))"
    )
    _seed_finance_categories(conn)
    conn.execute(
        """
        INSERT INTO schema_meta(key, value, updated_at)
        VALUES ('schema_version', '1.5.0', datetime('now'))
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """
    )


def downgrade(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE transactions DROP COLUMN adjustment_scope")
    conn.execute("ALTER TABLE transactions DROP COLUMN adjustment_direction")
    conn.execute("ALTER TABLE accounts DROP COLUMN status")
    conn.execute("ALTER TABLE accounts DROP COLUMN include_in_available")
    conn.execute(
        """
        UPDATE schema_meta
        SET value = '1.4.0', updated_at = datetime('now')
        WHERE key = 'schema_version'
        """
    )


def _seed_finance_categories(conn: sqlite3.Connection) -> None:
    now = conn.execute("SELECT datetime('now')").fetchone()[0]
    user_ids = [str(row[0]) for row in conn.execute("SELECT id FROM users").fetchall()]
    for user_id in user_ids:
        for category_name, transaction_type, sort_order in FINANCE_CATEGORIES:
            exists = conn.execute(
                """
                SELECT 1 FROM transaction_categories
                WHERE user_id = ? AND transaction_type = ? AND name = ?
                """,
                (user_id, transaction_type, category_name),
            ).fetchone()
            if exists is None:
                conn.execute(
                    """
                    INSERT INTO transaction_categories(
                        id, user_id, name, transaction_type, is_system, sort_order,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (str(uuid4()), user_id, category_name, transaction_type, sort_order, now, now),
                )
