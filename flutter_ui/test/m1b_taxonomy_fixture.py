"""Produce real backend responses for the asset taxonomy widget test."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from youth_research.application.personal_workbench import PersonalWorkbench
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        database = root / "test.sqlite"
        user = initialize_database(database).default_user_id
        manager = ConnectionManager(database)
        paths = SimpleNamespace(
            base_dir=root, projects_dir=root / "managed", attachments_dir=root / "attachments",
            backup_dir=root / "backups", settings_dir=root / "settings",
        )
        service = WorkbenchUiService(manager, user, paths)
        workbench = PersonalWorkbench(service)

        request = workbench.dispatch
        project = service.research.create_project(user_id=user, name="Taxonomy")
        schema_response = request("assets/schemas", {})
        source = root / "asset.txt"
        source.write_text("fixture", encoding="utf-8")
        lists, details = {}, {}
        for kind in ("text_data", "simulation_code", "external_resource", "other"):
            keys = schema_response["schemas"][kind]["required_metadata"]
            asset = request("assets/create", dict(
                project_id=project, asset_type=kind, name=f"Fixture {kind}", source_path=source,
                type_metadata=dict.fromkeys(keys, "Fixture metadata"),
            ))["asset_id"]
            with manager.transaction() as conn:
                conn.execute("UPDATE research_assets SET type_metadata_json='broken' WHERE id=?", (asset,))
            details[asset] = request("assets/detail", {"asset_id": asset})
            lists[kind] = request("assets/list", {"asset_type": kind})
        lists[""] = request("assets/list", {})
        workbench.close()
        print(json.dumps(dict(schemas=schema_response, lists=lists, details=details)))


if __name__ == "__main__":
    main()
