from datetime import date, datetime, time, timedelta
from pathlib import Path
import tomllib
from types import SimpleNamespace

import pytest

from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.flutter_bridge import Bridge
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.unit_of_work import UnitOfWork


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



def test_product_version():
    root = Path(__file__).resolve().parents[1]
    assert (root / "VERSION").read_text(encoding="utf-8").strip() == "opentest-V0.1"
    assert tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"] == "0.1.0"


def test_dashboard_series(bridge):
    service = bridge.service
    empty = service.dashboard()
    today = date.fromisoformat(empty.today)
    assert empty.daily_completion_7d == [
        {"date": (today - timedelta(days=offset)).isoformat(), "due": 0, "completed": 0}
        for offset in range(6, -1, -1)
    ]
    due = datetime.combine(today - timedelta(days=1), time(18)).isoformat() + "+08:00"
    task = service.create_task(title="Yesterday", due_at=due)
    service.complete_task(task, completed_at=today.isoformat() + "T00:15:00+08:00")
    recent = service.dashboard().daily_completion_7d
    assert recent[-2]["due"] == 1
    assert recent[-1]["completed"] == 1


@pytest.mark.parametrize("action", ["complete", "postpone", "delete"])
def test_tasks_batch_atomic(bridge, action):
    service = bridge.service
    task = service.create_task(title="First", due_at="2099-01-01T00:00:00Z")
    other = service.create_task(title="Second", due_at="2099-01-01T00:00:00Z")
    params = {"action": action, "new_due_at": "2099-01-02T00:00:00Z"}
    before = service.require_task(task)
    with pytest.raises(ValidationError):
        bridge.dispatch("tasks/batch", {**params, "task_ids": [task, "missing"]})
    assert service.require_task(task) == before
    assert bridge.dispatch("tasks/batch", {**params, "task_ids": [task, other]}) == {"updated": 2}
    assert service.require_task(task) != before


@pytest.mark.parametrize("params", [
    {"action": "complete", "task_ids": []},
    {"action": "unknown"},
    {"action": "postpone"},
    {"action": "postpone", "new_due_at": "bad-date"},
])
def test_tasks_batch_validation(bridge, params):
    task = bridge.service.create_task(title="Task")
    with pytest.raises(ValidationError):
        bridge.dispatch("tasks/batch", {"task_ids": [task], **params})


def test_literature_batch(bridge):
    service = bridge.service
    item = service.create_literature({"title": "Paper", "keywords": "old", "read_status": "queued", "priority": "medium"})
    method = "literature/batch_update"
    values = {"literature_ids": [item], "read_status": "read", "add_tags": ["old", "new", "new"]}
    for updates in ({"literature_ids": []}, {"literature_ids": [item, "missing"]}, {"read_status": "invalid"}):
        with pytest.raises(ValidationError):
            bridge.dispatch(method, {**values, **updates})
        assert service.list_literature()[0]["keywords"] == "old"
    bridge.dispatch(method, values)
    row = service.list_literature()[0]
    assert row["keywords"] == "old, new"
    assert row["read_status"] == "read"


def test_appearance_settings_persist(bridge):
    for key, value in (
        ("appearance.theme", "dark"),
        ("appearance.density", "compact"),
        ("reader.panel_width", 510),
    ):
        bridge.dispatch("set_setting", {"key": key, "value": value})
        assert bridge.dispatch("settings_snapshot", {})[key] == value

def test_foreign_task_rejects_entire_batch(bridge):
    service = bridge.service
    first = service.create_task(title="First")
    foreign = service.create_task(title="Foreign")
    with UnitOfWork(service.connection_manager) as uow:
        user = uow.users.create_user("other", "Other user")
        uow.conn.execute("UPDATE tasks SET user_id = ? WHERE id = ?", (user, foreign))
    before = service.require_task(first)
    with pytest.raises(ValidationError):
        bridge.dispatch("tasks/batch", {"action": "complete", "task_ids": [first, foreign]})
    assert service.require_task(first) == before
