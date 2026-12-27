from __future__ import annotations

import json
import logging
import sys
import traceback
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from youth_research.application.workbench_ui_service import WorkbenchUiService  # noqa: E402
from youth_research.bootstrap import bootstrap_app  # noqa: E402


logger = logging.getLogger("youth_research.flutter_bridge")


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "__dict__") and not isinstance(value, (str, bytes, int, float, bool)):
        return {str(key): _jsonable(item) for key, item in vars(value).items()}
    return value


class Bridge:
    def __init__(self) -> None:
        self.context = bootstrap_app()
        self.service = WorkbenchUiService.from_context(self.context)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "hello":
            return {
                "application": self.context.config.display_name,
                "schema_version": self.context.database.schema_version,
                "user_id": self.context.database.default_user_id,
            }
        if method == "home_snapshot":
            snapshot = self.service.dashboard()
            return {
                "dashboard": snapshot,
                "projects": self.service.list_projects(limit=8),
                "advisor_items": self.service.list_advisor_items(limit=8),
                "reviews": self.service.list_reviews(limit=8),
                "tasks": self.service.list_tasks(limit=80),
            }
        if method == "dashboard":
            return self.service.dashboard()
        if method == "list_tasks":
            return self.service.list_tasks(
                limit=_optional_int(params.get("limit")),
                due_from=params.get("due_from"),
                due_to=params.get("due_to"),
            )
        if method == "list_projects":
            return self.service.list_projects(limit=_optional_int(params.get("limit")))
        if method == "list_papers":
            return self.service.list_papers(limit=_optional_int(params.get("limit")))
        if method == "list_advisor_items":
            return self.service.list_advisor_items(limit=_optional_int(params.get("limit")))
        if method == "list_reviews":
            return self.service.list_reviews(limit=_optional_int(params.get("limit")))
        if method == "list_literature":
            return self.service.list_literature(limit=_optional_int(params.get("limit")))
        if method == "point_summary":
            return self.service.point_account_summary()
        if method == "complete_task":
            self.service.complete_task(
                str(params["task_id"]),
                summary=str(params.get("summary") or "Flutter 首页完成"),
            )
            return {"task_id": str(params["task_id"]), "completed": True}
        if method == "postpone_task":
            return self.service.postpone_task(
                str(params["task_id"]),
                new_due_at=str(params["new_due_at"]),
                reason=str(params.get("reason") or "Flutter 首页延期"),
            )
        if method == "create_task":
            allowed = {
                "title",
                "status_code",
                "due_at",
                "priority",
                "risk_level",
                "description",
                "planned_start_at",
                "source_type",
                "parent_task_id",
                "reminder_offsets",
                "recurrence_frequency",
            }
            payload = {key: value for key, value in params.items() if key in allowed}
            return {"task_id": self.service.create_task(**payload)}
        if method == "search":
            return self.service.search(str(params.get("query") or ""), limit=int(params.get("limit") or 30))
        raise ValueError(f"Unsupported bridge method: {method}")


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def main() -> int:
    try:
        bridge = Bridge()
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1

    for raw_line in sys.stdin:
        line = raw_line.lstrip("\ufeff").strip()
        if not line:
            continue
        request_id: Any = None
        try:
            request = json.loads(line)
            request_id = request.get("id")
            method = str(request.get("method") or "")
            params = request.get("params") or {}
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            result = bridge.dispatch(method, params)
            response = {"id": request_id, "ok": True, "result": _jsonable(result)}
        except Exception as exc:
            logger.exception("Flutter bridge request failed: %s", request_id)
            response = {
                "id": request_id,
                "ok": False,
                "error": {"type": type(exc).__name__, "message": str(exc)},
            }
        sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
