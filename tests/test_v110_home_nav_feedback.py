from datetime import date, timedelta
from pathlib import Path

import pytest

from test_v120_optimizations import bridge
from youth_research.application.task_calendar_service import ValidationError
from youth_research.infrastructure.database.unit_of_work import UnitOfWork


def test_version():
    assert (Path(__file__).resolve().parents[1] / "VERSION").read_text(
        encoding="utf-8"
    ).strip() == "opentest-V0.1"


def test_reopen_via_bridge_and_service(bridge):
    service = bridge.service
    task = service.create_task(title="Task to reopen")
    original = service.points.account_summary(user_id=service.user_id)
    for reopen in (
        lambda: bridge.dispatch("reopen_task", {"task_id": task}),
        lambda: service.reopen_task(task, "Correction"),
    ):
        service.complete_task(task)
        assert reopen() == {"task_id": task, "reopened": True}
        with service.connection_manager.transaction() as conn:
            row = conn.execute(
                """SELECT t.completed_at, s.code FROM tasks t
                JOIN task_statuses s ON s.id = t.status_id WHERE t.id = ?""",
                (task,),
            ).fetchone()
            assert row["code"] in {"not_started", "in_progress"}
            assert row["completed_at"] is None
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert service.points.account_summary(user_id=service.user_id).available_points == original.available_points


def test_reopen_rejects_missing_foreign_and_open(bridge):
    service = bridge.service
    open_task = service.create_task(title="Open")
    foreign_task = service.create_task(title="Foreign")
    service.complete_task(foreign_task)
    with UnitOfWork(service.connection_manager) as uow:
        owner = uow.users.create_user("other", "Other")
        uow.conn.execute("UPDATE tasks SET user_id = ? WHERE id = ?", (owner, foreign_task))
    for task in ("missing", foreign_task, open_task):
        with pytest.raises(ValidationError):
            service.reopen_task(task)


def test_countdowns_have_local_dates_and_unknowns_sort_last(bridge, monkeypatch):
    today = date.today()
    deadlines = [-2, 3, 926, None, None]
    rows = [
        {"id": str(index), "due_at": (today + timedelta(days=days)).isoformat()
         if days is not None else (None if index == 3 else "invalid")}
        for index, days in enumerate(deadlines)
    ]
    monkeypatch.setattr(bridge.service, "_rows", lambda *args: list(reversed(rows)))
    monkeypatch.setattr(bridge.service, "custom_countdowns", lambda: [])
    items = bridge.service.countdown_items()
    assert [item["days_left"] for item in items] == deadlines
    assert [item["due_date"] for item in items] == [
        (today + timedelta(days=days)).isoformat() if days is not None else None
        for days in deadlines
    ]

