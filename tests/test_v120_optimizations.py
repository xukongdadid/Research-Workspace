from datetime import date
from types import SimpleNamespace

import pytest

from youth_research.application.lunar_calendar import lunar_hint
from youth_research.application.personal_research import PersonalResearch, STAGES
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.flutter_bridge import Bridge
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("YOUTH_RESEARCH_RUN_MODE", "test")
    database = tmp_path / "test.db"
    user = initialize_database(database).default_user_id
    bridge = Bridge.__new__(Bridge)
    bridge.service = WorkbenchUiService(
        ConnectionManager(database),
        user,
        SimpleNamespace(
            base_dir=tmp_path,
            projects_dir=tmp_path / "projects",
            attachments_dir=tmp_path / "attachments",
            backup_dir=tmp_path / "backups",
            settings_dir=tmp_path / "settings",
        ),
    )
    return bridge


@pytest.mark.parametrize(("day", "expected"), [
    (date(1899, 12, 31), "农历暂不支持该年份"),
    (date(1900, 1, 1), "农历腊月初一"),
    (date(1900, 1, 31), "农历正月初一"),
    (date(2023, 3, 22), "农历闰二月初一"),
    (date(2026, 12, 17), "农历冬月初九"),
    (date(2101, 1, 1), "农历暂不支持该年份"),
])
def test_lunar_hint(day, expected):
    assert lunar_hint(day) == expected


def test_lunar_supported_through_end_of_2100():
    assert lunar_hint(date(2100, 12, 31)).startswith("农历")
    assert "不支持" not in lunar_hint(date(2100, 12, 31))


def test_level_name(bridge):
    snapshot = bridge.service.dashboard()
    assert "·" in snapshot.level_name and "?" not in snapshot.level_name


def test_stage_summary_and_validation(bridge):
    service = bridge.service
    project = service.research.create_project(user_id=service.user_id, name="项目")
    stages = PersonalResearch(service)

    def update(stage, status, expected):
        stages.stages(project_id=project, stage=stage, status=status)
        with service.connection_manager.transaction() as connection:
            row = connection.execute("SELECT current_stage FROM research_projects WHERE id=?", (project,)).fetchone()
        assert row["current_stage"] == expected

    update(STAGES[4], "completed", STAGES[4])
    update(STAGES[3], "needs_review", STAGES[3])
    update(STAGES[1], "in_progress", STAGES[1])
    update(STAGES[2], "in_progress", STAGES[2])
    update(STAGES[2], "not_started", STAGES[1])
    update(STAGES[1], "not_started", STAGES[3])
    update(STAGES[3], "not_started", STAGES[4])
    update(STAGES[4], "not_started", STAGES[0])
    for identity, stage, status in [(project, "未知", "completed"), (project, STAGES[0], "bad"), ("foreign", STAGES[0], "completed")]:
        with pytest.raises(ValidationError):
            stages.stages(project_id=identity, stage=stage, status=status)
    other_user = PersonalResearch(SimpleNamespace(
        connection_manager=service.connection_manager, user_id="other-user",
    ))
    with pytest.raises(ValidationError, match="不属于当前用户"):
        other_user.stages(project_id=project, stage=STAGES[0], status="completed")
    with pytest.raises(ValidationError, match="项目状态"):
        bridge.dispatch("update_project", {"project_id": project, "changes": {"status": "bad"}})


def test_reward_lifecycle(bridge):
    service = bridge.service
    for name, cost in [(" ", 1), ("a" * 81, 1), ("奖励", 0), ("奖励", -1), ("奖励", "bad"), ("奖励", "NaN")]:
        with pytest.raises(ValidationError):
            bridge.dispatch("reward_items/create", {"name": name, "cost_points": cost})
    first = bridge.dispatch("reward_items/create", {"name": "散步", "cost_points": "1.25"})
    assert first["item"]["category_name"] == "个人奖励"
    category = service.points.create_reward_category(user_id=service.user_id, name="自定义")
    second = bridge.dispatch("reward_items/create", {"name": "读书", "cost_points": 2, "category_id": category})
    assert second["item"]["category_id"] == category
    assert category in {entry["id"] for entry in bridge.dispatch("point_shop", {})["categories"]}
    params = {"reward_item_id": first["reward_item_id"]}
    with pytest.raises(ValidationError, match="积分不足"):
        bridge.dispatch("redeem_reward", params)
    with service.connection_manager.transaction() as connection:
        connection.execute("UPDATE point_accounts SET balance_points=-100 WHERE user_id=?", (service.user_id,))
    with pytest.raises(ValidationError, match="积分不足"):
        bridge.dispatch("redeem_reward", params)
    with service.connection_manager.transaction() as connection:
        connection.execute("UPDATE point_accounts SET balance_points=1000 WHERE user_id=?", (service.user_id,))
    assert bridge.dispatch("reward_items/toggle", {**params, "enabled": False})["updated"]
    with pytest.raises(ValidationError, match="已停用"):
        bridge.dispatch("redeem_reward", params)
    bridge.dispatch("reward_items/toggle", {**params, "enabled": True})
    assert bridge.dispatch("redeem_reward", params)["redemption_id"]
    with pytest.raises(ValidationError, match="冷却"):
        bridge.dispatch("redeem_reward", params)
    assert bridge.dispatch("reward_items/delete", params)["deleted"]
    assert first["reward_item_id"] not in {entry["id"] for entry in service.list_reward_items()}
    for invalid in (params, {"reward_item_id": "missing"}):
        with pytest.raises(ValidationError, match="奖励不存在"):
            bridge.dispatch("reward_items/delete", invalid)


def test_task_update(bridge):
    task = bridge.dispatch("create_task", {"title": "计划"})
    params = {"task_id": task["task_id"], "title": "计划", "due_at": "", "planned_start_at": " "}
    with pytest.raises(ValidationError, match="任务状态"):
        bridge.dispatch("update_task", {**params, "status_code": "bad"})
    assert bridge.dispatch("update_task", params)["updated"]
    row = bridge.service.require_task(task["task_id"])
    assert row["due_at"] is None and row["planned_start_at"] is None


def test_finance_onboarding_account_contract(bridge):
    for name, account_type in (("微信", "wechat"), ("支付宝", "alipay"), ("银行卡", "bank")):
        identity = bridge.dispatch("workflow_execute", {
            "action": "create_account",
            "values": {"name": name, "account_type": account_type, "fund_scope": "personal",
                       "include_in_available": True},
        })
        assert any(row["id"] == identity and row["name"] == name for row in bridge.service.list_accounts())
