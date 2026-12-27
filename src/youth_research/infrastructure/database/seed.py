from __future__ import annotations

import sqlite3
from uuid import uuid4

from youth_research.domain.entities.base import utc_now_iso

DEFAULT_USERNAME = "local_user"
DEFAULT_DISPLAY_NAME = "本地用户"

TASK_STATUSES = [
    ("not_started", "待开始", 10, False),
    ("in_progress", "进行中", 20, False),
    ("completed", "已完成", 90, True),
    ("overdue", "已逾期", 80, False),
    ("paused", "已暂停", 60, False),
    ("cancelled", "已取消", 95, True),
    ("waiting_advisor", "等待导师反馈", 40, False),
    ("waiting_collaborator", "等待他人协作", 45, False),
    ("waiting_material", "等待材料", 50, False),
    ("waiting_dependency", "等待前置任务", 35, False),
]

ADVISOR_ITEM_TYPES = [
    ("task_assignment", "任务布置", 10),
    ("reply_pending", "消息待回复", 20),
    ("report_prepare", "汇报准备", 30),
    ("feedback_revision", "反馈修改", 40),
    ("meeting_note", "会议纪要", 50),
    ("verbal_request", "口头要求", 60),
    ("long_term_advice", "长期建议", 70),
]

TRANSACTION_CATEGORIES = [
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

REVIEW_TEMPLATES = {
    "daily": [
        ("today_done", "今天完成了什么？", "long_text", True, 10),
        ("today_blocked", "今天卡住我的问题是什么？", "long_text", False, 20),
        ("tomorrow_focus", "明天最重要的一件事是什么？", "text", True, 30),
    ],
    "weekly": [
        ("weekly_progress", "本周科研和论文推进如何？", "long_text", True, 10),
        ("weekly_risk", "下周最需要提前处理的风险是什么？", "long_text", False, 20),
    ],
    "monthly": [
        ("monthly_summary", "本月最重要的成长和问题是什么？", "long_text", True, 10),
        ("monthly_finance", "本月财务风险是否可控？", "long_text", False, 20),
    ],
}

REWARD_CATEGORIES = [
    ("娱乐", 10),
    ("购物", 20),
    ("休息", 30),
    ("社交", 40),
]

REWARD_ITEMS = [
    ("娱乐", "看一部电影", "完整看完一部想看的电影，不一边内疚一边快进。", 3500),
    ("购物", "买一本书", "给近期研究或生活补一本真正会翻开的书。", 5000),
    ("休息", "半天无负担休息", "提前安排半天休息，不补偿性加班。", 8000),
    ("社交", "约朋友吃饭", "兑现一次和朋友的线下见面。", 6000),
]

TASK_REWARD_RULES = [
    ("low", 1000),
    ("medium", 2000),
    ("high", 5000),
    ("urgent", 10000),
]

STREAK_MILESTONES = {
    "days": [3, 7, 14, 30],
    "tasks": [10, 25, 50, 100],
}

def seed_defaults(conn: sqlite3.Connection) -> str:
    user_id = _get_or_create_default_user(conn)
    seed_user_defaults(conn, user_id)
    _seed_service_status(conn)
    return user_id


def seed_user_defaults(conn: sqlite3.Connection, user_id: str) -> None:
    _seed_task_statuses(conn, user_id)
    _seed_advisor_types(conn, user_id)
    _seed_transaction_categories(conn, user_id)
    _seed_point_account(conn, user_id)
    _seed_point_rule_template(conn, user_id)
    _seed_level_progress(conn, user_id)
    _seed_task_reward_rules(conn, user_id)
    _seed_streak_milestones(conn, user_id)
    _seed_reward_categories(conn, user_id)
    _seed_reward_items(conn, user_id)
    _seed_review_templates(conn, user_id)
    _seed_app_settings(conn, user_id)


def _get_or_create_default_user(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT id FROM users WHERE username = ?", (DEFAULT_USERNAME,)).fetchone()
    if row is not None:
        return str(row["id"])

    now = utc_now_iso()
    user_id = str(uuid4())
    conn.execute(
        """
        INSERT INTO users(id, username, display_name, status, created_at, updated_at)
        VALUES (?, ?, ?, 'active', ?, ?)
        """,
        (user_id, DEFAULT_USERNAME, DEFAULT_DISPLAY_NAME, now, now),
    )
    conn.execute(
        """
        INSERT INTO user_profiles(
            id, user_id, timezone, locale, created_at, updated_at
        ) VALUES (?, ?, 'Asia/Shanghai', 'zh-CN', ?, ?)
        """,
        (str(uuid4()), user_id, now, now),
    )
    return user_id


def _seed_task_statuses(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for code, name, sort_order, is_terminal in TASK_STATUSES:
        if _exists(conn, "task_statuses", "user_id = ? AND code = ?", (user_id, code)):
            continue
        conn.execute(
            """
            INSERT INTO task_statuses(
                id, user_id, name, code, sort_order, is_system, is_terminal, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (str(uuid4()), user_id, name, code, sort_order, int(is_terminal), now, now),
        )


def _seed_advisor_types(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for code, name, sort_order in ADVISOR_ITEM_TYPES:
        if _exists(conn, "advisor_item_types", "user_id = ? AND code = ?", (user_id, code)):
            continue
        conn.execute(
            """
            INSERT INTO advisor_item_types(
                id, user_id, name, code, is_system, sort_order, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (str(uuid4()), user_id, name, code, sort_order, now, now),
        )


def _seed_transaction_categories(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for name, transaction_type, sort_order in TRANSACTION_CATEGORIES:
        if _exists(
            conn,
            "transaction_categories",
            "user_id = ? AND transaction_type = ? AND name = ?",
            (user_id, transaction_type, name),
        ):
            continue
        conn.execute(
            """
            INSERT INTO transaction_categories(
                id, user_id, name, transaction_type, is_system, sort_order, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (str(uuid4()), user_id, name, transaction_type, sort_order, now, now),
        )


def _seed_point_account(conn: sqlite3.Connection, user_id: str) -> None:
    if _exists(conn, "point_accounts", "user_id = ?", (user_id,)):
        return
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO point_accounts(
            id, user_id, balance_points, lifetime_earned, lifetime_spent, created_at, updated_at
        ) VALUES (?, ?, 0, 0, 0, ?, ?)
        """,
        (str(uuid4()), user_id, now, now),
    )


def _seed_point_rule_template(conn: sqlite3.Connection, user_id: str) -> None:
    if _exists(conn, "point_rule_templates", "user_id = ? AND is_default = 1", (user_id,)):
        return
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO point_rule_templates(
            id, user_id, name, stake_points, completion_reward, failure_penalty,
            overdue_penalty, reward_description, penalty_description, is_default,
            created_at, updated_at
        ) VALUES (?, ?, '默认任务押注', 1000, 2000, 0, 0, '完成后返还押注并按任务奖励规则结算', '押注失败扣除冻结积分', 1, ?, ?)
        """,
        (str(uuid4()), user_id, now, now),
    )

def _seed_level_progress(conn: sqlite3.Connection, user_id: str) -> None:
    account = conn.execute("SELECT * FROM point_accounts WHERE user_id = ?", (user_id,)).fetchone()
    if account is None:
        return
    if _exists(conn, "level_progresses", "user_id = ?", (user_id,)):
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
            str(uuid4()), user_id, account["id"], int(account["current_level"] or 0),
            int(account["level_progress_points"] or 0), int(account["lifetime_earned"] or 0), now, now,
        ),
    )


def _seed_task_reward_rules(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for priority, reward_points in TASK_REWARD_RULES:
        if _exists(
            conn,
            "task_reward_rules",
            "user_id = ? AND task_kind = 'ordinary' AND priority = ? AND is_default = 1",
            (user_id, priority),
        ):
            continue
        conn.execute(
            """
            INSERT INTO task_reward_rules(
                id, user_id, priority, task_kind, reward_points, is_default, created_at, updated_at
            ) VALUES (?, ?, ?, 'ordinary', ?, 1, ?, ?)
            """,
            (str(uuid4()), user_id, priority, reward_points, now, now),
        )
    if not _exists(
        conn,
        "task_reward_rules",
        "user_id = ? AND task_kind = 'periodic' AND is_default = 1",
        (user_id,),
    ):
        conn.execute(
            """
            INSERT INTO task_reward_rules(
                id, user_id, priority, task_kind, reward_points, is_default, created_at, updated_at
            ) VALUES (?, ?, NULL, 'periodic', 500, 1, ?, ?)
            """,
            (str(uuid4()), user_id, now, now),
        )


def _seed_streak_milestones(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for milestone_type, thresholds in STREAK_MILESTONES.items():
        for threshold in thresholds:
            if _exists(
                conn,
                "streak_milestones",
                "user_id = ? AND milestone_type = ? AND threshold_value = ?",
                (user_id, milestone_type, threshold),
            ):
                continue
            conn.execute(
                """
                INSERT INTO streak_milestones(
                    id, user_id, milestone_type, threshold_value, reward_points,
                    is_system, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 500, 1, ?, ?)
                """,
                (str(uuid4()), user_id, milestone_type, threshold, now, now),
            )


def _seed_reward_categories(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for name, sort_order in REWARD_CATEGORIES:
        if _exists(conn, "reward_categories", "user_id = ? AND name = ?", (user_id, name)):
            continue
        conn.execute(
            """
            INSERT INTO reward_categories(
                id, user_id, name, is_system, sort_order, created_at, updated_at
            ) VALUES (?, ?, ?, 1, ?, ?, ?)
            """,
            (str(uuid4()), user_id, name, sort_order, now, now),
        )


def _seed_reward_items(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for category_name, name, description, cost_points in REWARD_ITEMS:
        category = conn.execute(
            "SELECT id FROM reward_categories WHERE user_id = ? AND name = ? AND is_deleted = 0",
            (user_id, category_name),
        ).fetchone()
        if category is None:
            continue
        if _exists(conn, "reward_items", "user_id = ? AND name = ? AND is_deleted = 0", (user_id, name)):
            continue
        conn.execute(
            """
            INSERT INTO reward_items(
                id, user_id, category_id, name, description, cost_points,
                cooldown_hours, is_system, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 168, 1, ?, ?)
            """,
            (str(uuid4()), user_id, category["id"], name, description, cost_points, now, now),
        )

def _seed_review_templates(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    for period_type, fields in REVIEW_TEMPLATES.items():
        template_name = {"daily": "默认每日复盘", "weekly": "默认每周复盘", "monthly": "默认每月复盘"}[period_type]
        row = conn.execute(
            "SELECT id FROM review_templates WHERE user_id = ? AND period_type = ? AND name = ?",
            (user_id, period_type, template_name),
        ).fetchone()
        if row is None:
            template_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO review_templates(
                    id, user_id, name, period_type, is_default, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (template_id, user_id, template_name, period_type, now, now),
            )
        else:
            template_id = str(row["id"])

        for field_key, prompt, field_type, required, sort_order in fields:
            if _exists(
                conn,
                "review_template_fields",
                "template_id = ? AND field_key = ?",
                (template_id, field_key),
            ):
                continue
            conn.execute(
                """
                INSERT INTO review_template_fields(
                    id, template_id, field_key, prompt, field_type, is_required, sort_order,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    template_id,
                    field_key,
                    prompt,
                    field_type,
                    int(required),
                    sort_order,
                    now,
                    now,
                ),
            )


def _seed_app_settings(conn: sqlite3.Connection, user_id: str) -> None:
    now = utc_now_iso()
    settings = {
        "timezone": '"Asia/Shanghai"',
        "close_behavior": '"ask"',
        "ai_call_record_enabled": "true",
    }
    for key, value in settings.items():
        if _exists(conn, "app_settings", "user_id = ? AND setting_key = ?", (user_id, key)):
            continue
        conn.execute(
            """
            INSERT INTO app_settings(id, user_id, setting_key, setting_value_json, scope, updated_at)
            VALUES (?, ?, ?, ?, 'user', ?)
            """,
            (str(uuid4()), user_id, key, value, now),
        )


def _seed_service_status(conn: sqlite3.Connection) -> None:
    if _exists(conn, "service_status", "service_name = ?", ("YouthResearchReminder",)):
        return
    conn.execute(
        """
        INSERT INTO service_status(
            id, service_name, status, process_id, last_heartbeat_at, last_error, restart_count, updated_at
        ) VALUES (?, 'YouthResearchReminder', 'stopped', NULL, NULL, NULL, 0, ?)
        """,
        (str(uuid4()), utc_now_iso()),
    )


def _exists(
    conn: sqlite3.Connection,
    table: str,
    where_clause: str,
    params: tuple[object, ...],
) -> bool:
    row = conn.execute(f"SELECT 1 FROM {table} WHERE {where_clause} LIMIT 1", params).fetchone()
    return row is not None
