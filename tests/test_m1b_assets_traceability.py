"""M1-B integration against initialized local SQLite archives."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from youth_research import EXPECTED_SCHEMA_VERSION
from youth_research.application.personal_research import PersonalResearch
from youth_research.application.pre_submission_check_service import (
    PRIVACY, SECRET, PreSubmissionCheckService, _contains_secret, _redact_dict, _redact_value, _safe_field,
    masked_label, scan_file,
)
from youth_research.application.research_paper_service import ResearchPaperService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.security_policy import ASSET_TYPE_SCHEMAS, LEGACY_ASSET_TYPE_MAP
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "archive.sqlite"
    user = initialize_database(path).default_user_id
    manager = ConnectionManager(path)
    backend = ResearchPaperService(manager, tmp_path / "managed")
    personal = PersonalResearch(SimpleNamespace(connection_manager=manager, user_id=user, research=backend))
    project = backend.create_project(user_id=user, name="Study")
    return personal, project


def add(research, project, path, name="Data", **kwargs):
    from youth_research.domain.security_policy import canonical_asset_type

    kind = kwargs.pop("asset_type", "data")
    kwargs.setdefault("type_metadata", dict.fromkeys(
        ASSET_TYPE_SCHEMAS[canonical_asset_type(kind)]["required_metadata"], "Documented value",
    ))
    return research.service.research.add_asset(
        user_id=research.user, project_id=project, name=name,
        asset_type=kind, source_path=path, **kwargs,
    )


def test_upgrade_legacy_assets_and_downgrade(archive, tmp_path):
    research, project = archive
    runner = MigrationRunner(research.manager)
    filename = tmp_path / "data.txt"
    filename.write_text("data")
    asset = add(research, project, filename, asset_type="text_data")
    upstream = add(research, project, filename, name="Upstream")
    backend = research.service.research
    version = research.asset_detail(asset_id=asset)["versions"][0]["id"]
    backend.add_asset_dependency(source_asset_id=asset, target_asset_id=upstream)
    experiment = backend.record_experiment(user_id=research.user, project_id=project, name="Run")
    research.experiment_bind(experiment_id=experiment, bindings=[{"role": "data", "version_id": version}])
    paper = backend.create_paper(user_id=research.user, title="Submission")
    research.paper_use(asset_id=asset, version_id=version, paper_id=paper, location="Results")
    tables = ("asset_versions", "asset_dependencies", "experiment_asset_versions", "asset_paper_uses")

    def child_graph():
        with research.manager.read_connection() as conn:
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            graph = {table: {tuple(row) for row in conn.execute(f"SELECT * FROM {table}")} for table in tables}
            assert all(graph.values())
            return graph

    expected = child_graph()
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    runner.rollback("017")
    runner.rollback("016")
    runner.rollback("015")
    assert runner.current_schema_version() == "1.14.0"
    with research.manager.transaction() as conn:
        conn.executemany("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,created_at,updated_at)
            VALUES (?,?,?,?,?,'today','today')""",
            [(key, research.user, project, key, key) for key in LEGACY_ASSET_TYPE_MAP])
    assert child_graph() == expected
    for cycle in range(2):
        assert runner.migrate() == ["015", "016", "017", "018", "019", "020"]
        assert runner.current_schema_version() == EXPECTED_SCHEMA_VERSION == "1.20.0"
        assert child_graph() == expected
        with research.manager.read_connection() as conn:
            mapped = dict(conn.execute("SELECT id,canonical_asset_type FROM research_assets"))
            assert {key: mapped[key] for key in LEGACY_ASSET_TYPE_MAP} == LEGACY_ASSET_TYPE_MAP
            assert mapped[asset] == "structured_table"
        if cycle == 0:
            runner.rollback("020")
            runner.rollback("019")
            runner.rollback("018")
            runner.rollback("017")
            runner.rollback("016")
            runner.rollback("015")
            assert child_graph() == expected
    assert "data" not in {row["id"] for row in research.assets(asset_type="text_data")["items"]}
    assert "data" in {row["id"] for row in research.assets(asset_type="structured_table")["items"]}


@pytest.mark.parametrize("kind", ASSET_TYPE_SCHEMAS)
def test_controlled_metadata(archive, tmp_path, kind):
    research, project = archive
    source = tmp_path / "payload.txt"
    source.write_text("value")
    values = dict(project_id=project, name="Asset", asset_type=kind, source_path=source)
    with pytest.raises(ValidationError, match="Missing required metadata"):
        research.asset_create(**values)
    keys = ASSET_TYPE_SCHEMAS[kind]["required_metadata"]
    metadata = dict.fromkeys(keys, "不适用")
    reasons = dict.fromkeys(keys, "Documented reason")
    if kind == "other":
        with pytest.raises(ValidationError, match="classification_reason"):
            research.asset_create(**values, type_metadata=metadata, na_reasons=reasons)
        metadata["classification_reason"] = "Unique format"
    result = research.asset_create(**values, type_metadata=metadata, na_reasons=reasons)
    assert research.asset_detail(asset_id=result["asset_id"])["asset"]["canonical_asset_type"] == kind
    assert research.assets(asset_type=kind)["total"] == 1


def test_security_and_traceability(archive, tmp_path):
    research, project = archive
    source = tmp_path / "file.txt"
    source.write_text("one")
    research.project_security(project_id=project, default_confidentiality_level="restricted")
    with pytest.raises(ValidationError):
        add(research, project, source, visibility_level="L2")
    with pytest.raises(ValidationError):
        add(research, project, source, data_classification="life_private")
    asset = add(research, project, source, ownership="project", visibility_level="L2")
    detail = research.asset_detail(asset_id=asset)
    assert detail["asset"]["confidentiality_level"] == "restricted"
    version = detail["versions"][0]
    experiment = research.service.research.record_experiment(user_id=research.user, project_id=project, name="Run")
    research.experiment_bind(
        experiment_id=experiment, bindings=[{"version_id": version["id"], "role": "data"}],
        random_seed="42", run_log_path="logs/run.txt", failure_reason="Convergence",
        na_reasons={"config": "Defaults"}, parameters={"iterations": 3},
    )
    detail = research.experiment_detail(experiment_id=experiment)
    assert detail["experiment"]["random_seed"] == "42"
    assert detail["experiment"]["run_log_path"] == "logs/run.txt"
    assert detail["experiment"]["failure_reason"] == "Convergence"
    assert json.loads(detail["experiment"]["na_reasons_json"]) == {"config": "Defaults"}
    assert detail["missing_roles"] == ["code", "environment", "output"]
    assert detail["bindings"][0]["recoverable"] is True
    from pathlib import Path
    healthy = add(research, project, source, name="Healthy")
    healthy_version = research.asset_detail(asset_id=healthy)["versions"][0]["id"]
    research.experiment_bind(
        experiment_id=experiment, bindings=[
            {"role": "data", "version_id": version["id"]},
            {"role": "data", "version_id": healthy_version},
        ],
    )
    Path(version["snapshot_path"]).write_text("changed")
    updated = research.experiment_detail(experiment_id=experiment)
    assert updated["missing_roles"] == ["code", "environment", "output"]
    assert {binding["id"]: binding["recoverable"] for binding in updated["bindings"]} == {
        version["id"]: False, healthy_version: True,
    }


def test_submission_failures_and_masking(archive, tmp_path):
    research, project = archive
    source = tmp_path / "data.txt"
    source.write_text("original")
    data = add(research, project, source)
    secret = "sk-synthetic-1234567890"
    source.write_text(f"{secret}\n-----BEGIN PRIVATE KEY-----\nsynthetic")
    external = research.service.research.add_asset(
        user_id=research.user, project_id=project, name="External", asset_type="external_resource",
        external_url="https://example.invalid", storage_mode="external_link",
        na_reasons=dict.fromkeys(ASSET_TYPE_SCHEMAS["external_resource"]["required_metadata"], "Documented reason"),
        description=r"Read C:\Users\researcher\external.txt",
    )
    research.service.research.record_experiment(user_id=research.user, project_id=project, name="Run")
    research.service.research.add_asset_dependency(source_asset_id=data, target_asset_id=external)
    with pytest.raises(ValidationError):
        research.service.research.add_asset_dependency(source_asset_id=external, target_asset_id=data)
    with research.manager.transaction() as conn:
        conn.execute("""INSERT INTO asset_dependencies
            (id,source_asset_id,target_asset_id,relation_type,created_at) VALUES (?,?,?,'depends_on','today')""",
            (str(uuid4()), external, data))
    service = PreSubmissionCheckService(research)
    result = service.run_check(project)
    items = {item["rule_code"]: item["status"] for item in result["items"]}
    assert list(items.values()) == ["passed", "failed", "failed", "failed", "needs_confirm", "passed", "failed", "needs_confirm"]
    assert secret not in json.dumps(result)
    assert "BEGIN PRIVATE KEY" not in json.dumps(result)
    assert "\u6587\u4ef6\u5185\u5bb9" in result["items"][3]["detail_text"]
    with pytest.raises(ValidationError) as error:
        service.confirm_or_register_exception(result["id"], "R5_path_portability", "exception", secret)
    assert secret not in str(error.value)
    result = service.confirm_or_register_exception(result["id"], "R5_path_portability", "exception", "Documented migration")
    assert result["items"][4]["status"] == "exception"
    with research.manager.read_connection() as conn:
        assert secret not in "\n".join(conn.iterdump())


def test_submission_scope_confirmation(archive, tmp_path):
    research, project = archive
    source = tmp_path / "notes.txt"
    source.write_text("reproducible")
    asset = add(research, project, source, asset_type="document",
                type_metadata={"author": "Researcher", "version": 1, "confidentiality": "internal", "status": "draft"})
    service = PreSubmissionCheckService(research)
    run = service.run_check(project, [asset])
    assert run["status"] == "needs_confirm"
    assert run["summary"]["assets"][0]["file"] == "notes.txt"
    assert all(item["status"] == "passed" for item in run["items"][:7])
    result = service.confirm_or_register_exception(run["id"], "R8_scope_confirmation", "confirm")
    assert result["status"] == "passed"



def test_external_license_and_snapshot_note(archive):
    research, project = archive
    metadata = dict(source="Publisher", version="2026", license="CC BY", fetched_at="2026-12-19",
                    snapshot_note="Publisher record", snapshot_inability_reason="Publisher prohibits local copies")
    asset = research.asset_create(project_id=project, name="Reference", asset_type="external_resource",
                                  storage_mode="external_link", external_url="https://example.invalid",
                                  type_metadata=metadata)["asset_id"]
    assert research.asset_detail(asset_id=asset)["asset"]["license_info"] == "CC BY"
    research.asset_update(asset_id=asset, license_info="", type_metadata=dict(metadata, license="CC0"))
    assert research.asset_detail(asset_id=asset)["asset"]["license_info"] == "CC0"
    with research.manager.transaction() as conn:
        conn.execute("UPDATE research_assets SET license_info='' WHERE id=?", (asset,))
    run = PreSubmissionCheckService(research).run_check(project, confirmed=True)
    assert run["status"] == "passed"


def test_paper_pinned_snapshot(archive, tmp_path):
    from pathlib import Path

    research, project = archive
    source = tmp_path / "original.txt"
    source.write_text("submitted")
    asset = add(research, project, source)
    v1 = research.asset_detail(asset_id=asset)["versions"][0]
    paper = research.service.research.create_paper(user_id=research.user, title="Submission")
    research.paper_use(asset_id=asset, version_id=v1["id"], paper_id=paper, location="Methods")
    working = tmp_path / "working.txt"
    working.write_text("revision")
    research.service.research.create_asset_version(
        user_id=research.user, asset_id=asset, version_label="v2", change_notes="password=synthetic-v2",
        source_path=working,
    )
    research.asset_update(asset_id=asset, description="Bearer synthetic-v2")
    service = PreSubmissionCheckService(research)
    working.write_text("token=synthetic-working")
    for deleted in (False, True):
        if deleted:
            working.unlink()
        run = service.run_check(project, paper_id=paper)
        assert [run["items"][i]["status"] for i in (1, 3, 6)] == ["passed", "failed", "passed"]
        scope = run["summary"]["assets"][0]
        assert scope["version_label"] == "v1"
        assert scope["file"] == Path(v1["snapshot_path"]).name
        assert service.run_check(project)["items"][3]["status"] == "failed"
    Path(v1["snapshot_path"]).write_text("corrupt")
    run = service.run_check(project, paper_id=paper)
    assert [run["items"][i]["status"] for i in (1, 6)] == ["failed"] * 2


@pytest.mark.parametrize("secret", [
    "sk-synthetic-example", "AKIAABCDEFGHIJKLMNOP", "ghp_abcdefghijklmnop",
    "xoxb-synthetic-token", "-----BEGIN RSA PRIVATE KEY-----", "password=synthetic",
    "0123456789abcdef0123456789abcdef",
    "secret=synthetic", "token=synthetic", "api_key=synthetic", "Bearer synthetic-token",
])
def test_metadata_credentials_never_enter_check_output(archive, tmp_path, caplog, secret):
    research, project = archive
    source = tmp_path / "document.txt"
    source.write_text("clean")
    asset = add(research, project, source, asset_type="document",
                type_metadata=dict(author="Researcher", version=1, confidentiality="internal", status="draft"))
    service = PreSubmissionCheckService(research)
    for description, author in ((secret, "Researcher"), ("Clean description", secret)):
        research.asset_update(
            asset_id=asset, description=description,
            type_metadata=dict(author=author, version=1, confidentiality="internal", status="draft"),
        )
        run = service.run_check(project)
        item = run["items"][3]
        assert item["status"] == "failed"
        assert "\u8d44\u4ea7\u63cf\u8ff0\u6216\u5143\u6570\u636e" in item["detail_text"]
        assert secret not in json.dumps(run, ensure_ascii=False)
        if author == secret:
            assert run["summary"]["assets"][0]["metadata"]["author"] == "***"
    with pytest.raises(ValidationError, match="无效的检查规则编号"):
        service.confirm_or_register_exception(run["id"], "invalid", "exception", "routine")
    with pytest.raises(ValidationError, match="masked"):
        service.confirm_or_register_exception(run["id"], "R5_path_portability", "exception", secret)
    with pytest.raises(ValidationError, match="unavailable"):
        service.confirm_or_register_exception(run["id"], item["rule_code"], "exception", "routine")
    with research.manager.read_connection() as conn:
        for table in ("pre_submission_check_items", "pre_submission_check_runs"):
            assert secret not in repr([tuple(row) for row in conn.execute(f"SELECT * FROM {table}")])
    assert secret not in caplog.text


def test_managed_paths_duplicate_names_and_import_metadata(archive, tmp_path):
    research, project = archive
    source = tmp_path / "data.csv"
    source.write_text("column\n1")
    metadata = dict(author="Researcher", version=1, confidentiality="internal", status="draft")
    research.asset_import(project_id=project, paths=[source], asset_type="document",
                          type_metadata=metadata, secondary_type="dataset")
    imported = research.assets()["items"][0]
    assert imported["secondary_type"] == "dataset"
    assert json.loads(imported["type_metadata_json"]) == metadata
    research.asset_update(asset_id=imported["id"], description=r"C:\Users\alice\data.csv")
    add(research, project, source, name=imported["name"], asset_type="document", type_metadata=metadata)
    service = PreSubmissionCheckService(research)
    run = service.run_check(project, [imported["id"]], confirmed=True)
    assert run["items"][1]["status"] == "failed"
    assert run["items"][4]["status"] == "needs_confirm"
    assert run["items"][6]["status"] == run["items"][7]["status"] == "passed"
    research.asset_update(asset_id=imported["id"], type_metadata=dict(
        metadata, external_dependency_source="Archive", external_dependency_version="1",
    ))
    assert service.run_check(project, [imported["id"]])["items"][4]["status"] == "passed"

def test_creation_paths_enforce_schema(archive, tmp_path):
    from youth_research.application.workbench_ui_service import WorkbenchUiService
    from youth_research.flutter_bridge import Bridge

    research, project = archive
    source = tmp_path / "data.txt"
    source.write_text("data")
    ui = object.__new__(WorkbenchUiService)
    ui.user_id = research.user
    ui.research = research.service.research
    bridge = object.__new__(Bridge)
    bridge.service = ui
    values = dict(project_id=project, asset_type="text_data", name="Data", source_path=str(source))
    batch = research.asset_import(project_id=project, paths=[source], asset_type="text_data")
    assert batch["items"][0]["status"] == "error"
    assert "Missing required metadata" in batch["items"][0]["error"]
    for create in (
        lambda: research.asset_create(**values),
        lambda: bridge.dispatch("create_research_asset", values),
        lambda: ui.research.add_asset(user_id=research.user, **values),
    ):
        with pytest.raises(ValidationError, match="Missing required metadata"):
            create()


def test_export_scope_secrets_and_malformed_json(archive, tmp_path):
    from zipfile import ZipFile

    research, project = archive
    backend = research.service.research
    source = tmp_path / "source.txt"
    source.write_text("clean")
    asset = add(research, project, source)
    older = research.asset_detail(asset_id=asset)["versions"][0]["id"]
    pinned = research.asset_version(asset_id=asset, version_label="v2", change_notes="Reviewed")["version_id"]
    paper = backend.create_paper(user_id=research.user, title="Submission")
    research.paper_use(asset_id=asset, version_id=pinned, paper_id=paper, location="Methods")
    experiment = backend.record_experiment(user_id=research.user, project_id=project, name="Run")
    research.experiment_bind(experiment_id=experiment, bindings=[{"role": "data", "version_id": pinned}],
                             na_reasons={"code": "不适用", "parameters": "N/A"})
    metadata = research.asset_detail(asset_id=asset)["asset"]["type_metadata_json"]
    secrets = ("sk-synthetic-older", "password=synthetic-current", "Bearer synthetic-experiment")
    with research.manager.transaction() as conn:
        conn.execute("UPDATE asset_versions SET change_notes=? WHERE id=?", (secrets[0], older))
        conn.execute("UPDATE research_assets SET description=?,type_metadata_json=? WHERE id=?",
                     (secrets[1], "{broken", asset))
        conn.execute("UPDATE experiment_records SET run_log_excerpt=?,parameters_json=? WHERE id=?",
                     (secrets[2], "not-json", experiment))
    service = PreSubmissionCheckService(research)
    for paper_scope in (None, paper):
        run = service.run_check(project, paper_id=paper_scope)
        assert [run["items"][index]["status"] for index in (0, 2, 3)] == ["failed"] * 3
        assert all(secret not in json.dumps(run) for secret in secrets)
        assert "\u5143\u6570\u636e" in run["items"][3]["detail_text"]
        assert run["summary"]["experiment_ids"] == [experiment]
        assert set(run["summary"]["assets"][0]["version_ids"]) == (
            {pinned} if paper_scope else {older, pinned}
        )
    assert research.asset_detail(asset_id=asset)["malformed_fields"] == ["type_metadata_json"]
    detail = research.experiment_detail(experiment_id=experiment)
    assert detail["malformed_fields"] == ["parameters_json"]
    assert "code" in detail["missing_roles"]
    with research.manager.transaction() as conn:
        conn.execute("UPDATE research_assets SET description=NULL,type_metadata_json=? WHERE id=?", (metadata, asset))
        conn.execute("UPDATE experiment_records SET run_log_excerpt=NULL,parameters_json='{}' WHERE id=?", (experiment,))
    with pytest.raises(ValidationError, match=r"\*\*\*"):
        research.export_package(project_id=project, output_path=tmp_path / "blocked.zip")
    assert not (tmp_path / "blocked.zip").exists()
    # The old version still carries a secret, so only the project check may see it.
    assert service.run_check(project, paper_id=paper)["items"][3]["status"] == "passed"
    assert service.run_check(project)["items"][3]["status"] == "failed"
    for name, selection, expected in (
        ("paper", {"paper_id": paper}, {pinned}),
        ("project", {"project_id": project}, {older, pinned}),
    ):
        if name == "project":
            with research.manager.transaction() as conn:
                conn.execute("UPDATE asset_versions SET change_notes='Cleaned' WHERE id=?", (older,))
        package = research.export_package(output_path=tmp_path / f"{name}.zip", **selection)
        with ZipFile(package["path"]) as archive_zip:
            assert {row["id"] for row in json.loads(archive_zip.read("manifest.json"))["versions"]} == expected
            for member in archive_zip.namelist():
                assert all(secret.encode() not in archive_zip.read(member) for secret in secrets)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be"])
def test_scan_text_encodings_and_binary_notice(tmp_path, encoding):
    from youth_research.application.pre_submission_check_service import scan_file

    path = tmp_path / "local.txt"
    path.write_bytes("password=synthetic".encode(encoding))
    assert scan_file(path) == (True, False, False)
    path.write_bytes(b"\x89PNG\x00\xff")
    assert scan_file(path) == (False, False, True)
    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"%PDF-1.7 broken")
    assert scan_file(pdf) == (False, False, True)


def test_paper_scope_keeps_bound_upstream_version(archive, tmp_path):
    research, project = archive
    backend = research.service.research
    source = tmp_path / "data.txt"
    source.write_text("clean")
    upstream = add(research, project, source, name="Input")
    downstream = add(research, project, source, name="Output")
    backend.add_asset_dependency(source_asset_id=downstream, target_asset_id=upstream)
    input_version = research.asset_detail(asset_id=upstream)["versions"][0]["id"]
    output_version = research.asset_detail(asset_id=downstream)["versions"][0]["id"]
    research.asset_version(asset_id=upstream, version_label="v2", change_notes="password=synthetic-unpinned")
    experiment = backend.record_experiment(user_id=research.user, project_id=project, name="Run")
    research.experiment_bind(experiment_id=experiment, bindings=[
        {"role": "data", "version_id": input_version},
        {"role": "output", "version_id": output_version},
    ])
    paper = backend.create_paper(user_id=research.user, title="Submission")
    research.paper_use(asset_id=downstream, version_id=output_version, paper_id=paper, location="Results")
    run = PreSubmissionCheckService(research).run_check(project, paper_id=paper)
    assert run["items"][3]["status"] == "passed"
    assert {version for asset in run["summary"]["assets"] for version in asset["version_ids"]} == {
        input_version, output_version,
    }
    result = research.export_package(paper_id=paper, output_path=tmp_path / "paper.zip")
    assert result["version_count"] == 2

@pytest.mark.parametrize("recoverable", [True, False])
def test_paper_scope_resolves_unpinned_dependency(archive, tmp_path, recoverable):
    from pathlib import Path
    from zipfile import ZipFile

    research, project = archive
    backend = research.service.research
    source = tmp_path / "input.txt"
    source.write_text("clean")
    upstream = add(research, project, source, name="Upstream")
    downstream = add(research, project, source, name="Downstream")
    backend.add_asset_dependency(source_asset_id=downstream, target_asset_id=upstream)
    version = research.asset_detail(asset_id=upstream)["versions"][0]
    paper = backend.create_paper(user_id=research.user, title="Submission")
    research.paper_use(asset_id=downstream, paper_id=paper, location="Results",
                       version_id=research.asset_detail(asset_id=downstream)["versions"][0]["id"])
    experiment = backend.record_experiment(user_id=research.user, project_id=project, name="Upstream run")
    binding = {"experiment_id": experiment, "role": "data", "version_id": version["id"]}
    research.experiment_bind(experiment_id=experiment, bindings=[binding])
    if not recoverable:
        private_name = r"C:\Users\alice\data.csv"
        with research.manager.transaction() as conn:
            conn.execute("UPDATE research_assets SET name=? WHERE id=?", (private_name, upstream))
        Path(version["snapshot_path"]).unlink()
    run = PreSubmissionCheckService(research).run_check(project, paper_id=paper, confirmed=True)
    scoped = next(row for row in run["summary"]["assets"] if row["asset_id"] == upstream)
    output = tmp_path / "paper.zip"
    if recoverable:
        assert scoped["version_ids"] == [version["id"]]
        assert run["summary"]["experiment_ids"] == [experiment]
        assert run["summary"]["bindings"] == [binding]
        assert run["items"][2]["status"] == "failed"
        assert run["items"][2]["target_entity_id"] == experiment
        research.experiment_bind(
            experiment_id=experiment, parameters={"seed": 7},
            na_reasons=dict.fromkeys(("code", "config", "environment", "output"), "Manual data capture"),
        )
        assert PreSubmissionCheckService(research).run_check(project, paper_id=paper, confirmed=True)["status"] == "passed"
        research.export_package(paper_id=paper, output_path=output)
        with ZipFile(output) as archive_file:
            manifest = json.loads(archive_file.read("manifest.json"))
            assert [row["id"] for row in manifest["experiments"]] == [experiment]
            assert manifest["bindings"] == [binding]
            exported = next(row for row in manifest["versions"] if row["asset_id"] == upstream)
            assert exported["id"] == version["id"]
            assert archive_file.read(exported["package_path"]) == b"clean"
    else:
        assert scoped["version_ids"] == []
        for index in (1, 6):
            assert run["items"][index]["status"] == "failed"
            assert private_name not in run["items"][index]["detail_text"]
        assert "Missing recoverable version: ***" in run["items"][1]["detail_text"]
        with pytest.raises(ValidationError, match=r"\*\*\*") as error:
            research.export_package(paper_id=paper, output_path=output)
        assert private_name not in str(error.value)
        assert not output.exists()


def test_experiment_findings_route_to_experiment(archive):
    research, project = archive
    experiment = research.service.research.record_experiment(
        user_id=research.user, project_id=project, name="Run",
    )
    research.experiment_bind(
        experiment_id=experiment, parameters={"path": "/home/research/input", "contact": "example@example.org"},
    )
    run = PreSubmissionCheckService(research).run_check(project)
    for index in (2, 3, 4):
        item = run["items"][index]
        assert (item["target_entity_type"], item["target_entity_id"]) == ("experiment", experiment)
    assert "example@example.org" not in json.dumps(run)


@pytest.mark.parametrize("value", [
    "example@example.org", "13800138000", "11010519491231002X", "life_private", "life",
    "https://example.org/%31%33%38%30%30%31%33%38%30%30%30",
])
def test_r4_masks_privacy(archive, tmp_path, value):
    research, project = archive
    # The scanner still flags external paths with a life component.
    folder = tmp_path / "external" / "life" if value == "life" else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "data.txt"
    path.write_text(value if value not in {"life", "life_private"} else "clean")
    asset = add(research, project, path)
    if value == "life_private":
        with research.manager.transaction() as conn:
            conn.execute("UPDATE research_assets SET data_classification=? WHERE id=?", (value, asset))
    run = PreSubmissionCheckService(research).run_check(project)
    if value in {"life", "life_private"}:
        assert run["items"][3]["status"] == "failed"
        assert "F30" in run["items"][3]["detail_text"]
        assert value not in json.dumps(run, ensure_ascii=False)
        return
    assert run["items"][3]["status"] == "needs_confirm"
    assert "***" in run["items"][3]["detail_text"]
    assert value not in json.dumps(run, ensure_ascii=False)

    rule = "R4_secrets_privacy_scan"
    service = PreSubmissionCheckService(research)
    for reason in (None, "   ", "Bearer fake-test-token", "身份证"):
        with pytest.raises(ValidationError):
            service.confirm_or_register_exception(run["id"], rule, "confirm", reason)
    reason = "Reviewed the source and confirmed permitted use."
    result = service.confirm_or_register_exception(run["id"], rule, "confirm", reason)
    assert result["items"][3]["status"] == "passed"
    assert result["items"][3]["exception_reason"] == reason


@pytest.mark.parametrize("kind", ["simulation_code", "model", "external_resource"])
def test_r6_requires_license(archive, tmp_path, kind):
    research, project = archive
    path = tmp_path / "payload.txt"
    path.write_text("clean")
    asset = add(research, project, path, asset_type=kind)
    metadata = dict.fromkeys(ASSET_TYPE_SCHEMAS[kind]["required_metadata"], "Documented value")
    metadata.pop("license", None)
    with research.manager.transaction() as conn:
        conn.execute("UPDATE research_assets SET license_info='', type_metadata_json=? WHERE id=?",
                     (json.dumps(metadata), asset))
    assert PreSubmissionCheckService(research).run_check(project)["items"][5]["status"] == "failed"


@pytest.mark.parametrize(("level", "classification"), [
    ("restricted", "research_internal"),
    ("confidential", "research_internal"),
    ("internal", "confidential"),
])
def test_r6_requires_access_scope(archive, tmp_path, level, classification):
    research, project = archive
    path = tmp_path / "payload.txt"
    path.write_text("clean")
    add(research, project, path, confidentiality_level=level, data_classification=classification)
    assert PreSubmissionCheckService(research).run_check(project)["items"][5]["status"] == "failed"


@pytest.mark.parametrize("case", ["absent", "ordinary_note", "generic_na", "explicit", "corrupt", "missing"])
def test_r7_external_snapshot_boundary(archive, tmp_path, case):
    research, project = archive
    metadata = dict(source="Publisher", version="1", license="CC BY", fetched_at="2026-12-19")
    if case != "generic_na":
        metadata["snapshot_note"] = "Downloaded from publisher"
    if case in {"explicit", "corrupt", "missing"}:
        metadata["snapshot_inability_reason"] = "Publisher prohibits local copies"
    asset = research.asset_create(
        project_id=project, name="Reference", asset_type="external_resource",
        storage_mode="external_link", external_url="https://example.invalid",
        type_metadata=metadata,
        na_reasons={"snapshot_note": "Not applicable"} if case == "generic_na" else {},
    )["asset_id"]
    if case == "absent":
        metadata.pop("snapshot_note")
        with research.manager.transaction() as conn:
            conn.execute("UPDATE research_assets SET type_metadata_json=? WHERE id=?",
                         (json.dumps(metadata), asset))
    if case in {"corrupt", "missing"}:
        path = tmp_path / "recorded.txt"
        if case == "corrupt":
            path.write_text("corrupt")
        with research.manager.transaction() as conn:
            conn.execute("UPDATE asset_versions SET snapshot_path=?, checksum_sha256=? WHERE asset_id=?",
                         (str(path), "0" * 64, asset))
    items = PreSubmissionCheckService(research).run_check(project)["items"]
    assert items[6]["status"] == ("passed" if case == "explicit" else "failed")
    assert items[1]["status"] == ("failed" if case in {"corrupt", "missing"} else "passed")


def test_scan_limit_and_io_outside_write_transaction(archive, tmp_path, monkeypatch):
    from youth_research.application import pre_submission_check_service as checks

    research, project = archive
    path = tmp_path / "large.txt"
    with path.open("wb") as stream:
        stream.truncate(checks.MAX_SCAN_BYTES + 1)
    add(research, project, path, name="First", storage_mode="reference")
    add(research, project, path, name="Second", storage_mode="reference")
    assert checks.scan_file(path) == (False, False, checks.SCAN_LIMIT_NOTICE)
    calls = {"scan_file": [], "verified_file": []}
    for name in calls:
        def guard(*args, original=getattr(checks, name), operation=name, **kwargs):
            assert getattr(research.manager._local, "transaction", None) is None
            calls[operation].append((args, tuple(sorted(kwargs.items()))))
            return original(*args, **kwargs)
        monkeypatch.setattr(checks, name, guard)
    item = checks.PreSubmissionCheckService(research).run_check(project)["items"][3]
    assert item["status"] == "needs_confirm"
    assert item["detail_text"] == checks.SCAN_LIMIT_NOTICE
    assert calls["scan_file"].count(((str(path),), (("file_name", str(path)),))) == 1
    assert len(calls["verified_file"]) == len(set(calls["verified_file"]))


def test_batch_import_continues_after_validation_error(archive, tmp_path, monkeypatch):
    research, project = archive
    backend = research.service.research
    original = backend.add_asset

    def add_asset(**kwargs):
        assert kwargs["enforce_schema"] is True
        if kwargs["source_path"].stem == "bad":
            raise ValidationError("Invalid file metadata")
        return original(**kwargs)

    monkeypatch.setattr(backend, "add_asset", add_asset)
    paths = [tmp_path / f"{name}.txt" for name in ("first", "bad", "last")]
    for path in paths:
        path.write_text("clean")
    result = research.asset_import(project_id=project, paths=paths, asset_type="text_data",
                                  type_metadata=dict.fromkeys(ASSET_TYPE_SCHEMAS["text_data"]["required_metadata"], "Valid"))
    assert [row["status"] for row in result["items"]] == ["imported", "error", "imported"]
    assert result["items"][1]["error"] == "Invalid file metadata"


def test_paper_scope_rejects_foreign_and_ambiguous_inputs(archive):
    research, project = archive
    backend = research.service.research
    paper = backend.create_paper(user_id=research.user, title="Submission")
    with research.manager.transaction() as conn:
        conn.execute("""INSERT INTO users (id, username, display_name, created_at, updated_at)
            VALUES ('foreign', 'foreign', 'Foreign', 'today', 'today')""")
    foreign_paper = backend.create_paper(user_id="foreign", title="Foreign paper")
    service = PreSubmissionCheckService(research)
    for check in (service.run_check, research.export_package):
        with pytest.raises(ValidationError):
            check(project_id=project, paper_id=foreign_paper)
        with pytest.raises(ValidationError):
            check(project_id=project, paper_id=paper, asset_ids=["asset"])
    other = backend.create_project(user_id=research.user, name="Other")
    backend.link_project_paper(project_id=other, paper_id=paper)
    for check in (service.run_check, research.export_package):
        with pytest.raises(ValidationError):
            check(project_id=project, paper_id=paper)


def test_project_security_audit(archive):
    research, project = archive
    research.project_security(project_id=project, default_confidentiality_level="confidential")
    with research.manager.read_connection() as conn:
        row = conn.execute("""SELECT * FROM operation_logs WHERE module_name='research'
            AND action_type='update' AND entity_type='research_project' AND entity_id=?""", (project,)).fetchone()
    assert row["user_id"] == research.user
    assert json.loads(row["before_json"]) == {"default_confidentiality_level": "internal"}
    assert json.loads(row["after_json"]) == {"default_confidentiality_level": "confidential"}


@pytest.mark.parametrize("controls, expected", [
    ({}, "passed"),
    ({"type_metadata": {"external_dependency_source": "/home/user/data",
                        "external_dependency_version": "v1"}}, "needs_confirm"),
    ({"description": "/home/user/data", "na_reasons": dict.fromkeys(
        ("external_dependency_source", "external_dependency_version"), "Unknown")}, "needs_confirm"),
])
def test_r5_portability_uses_actual_nonlocal_source(archive, tmp_path, controls, expected):
    research, project = archive
    path = tmp_path / "data.txt"
    path.write_text("clean")
    metadata = dict.fromkeys(ASSET_TYPE_SCHEMAS["structured_table"]["required_metadata"], "Documented")
    metadata.update(controls.get("type_metadata", {}))
    add(research, project, path, type_metadata=metadata,
        description=controls.get("description", "https://example.org/home/data"),
        na_reasons=controls.get("na_reasons", {}))
    assert PreSubmissionCheckService(research).run_check(project)["items"][4]["status"] == expected


def test_experiment_parameters_must_be_objects(archive):
    research, project = archive
    experiment = research.service.research.record_experiment(user_id=research.user, project_id=project, name="Run")
    for fields in ({"parameters": [1]}, {"parameters": "text"}, {"environment": 3}):
        with pytest.raises(ValidationError):
            research.experiment_bind(experiment_id=experiment, **fields)
    with research.manager.transaction() as conn:
        conn.execute("UPDATE experiment_records SET parameters_json='[1]' WHERE id=?", (experiment,))
    assert PreSubmissionCheckService(research).run_check(project)["items"][2]["status"] == "failed"



@pytest.mark.parametrize("flag, value", [("enforce_schema", False), ("legacy_compat", True)])
def test_public_asset_endpoints_reject_schema_controls(tmp_path, monkeypatch, flag, value):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    try:
        import_params = {"paths": [], flag: value}
        for endpoint, payload in (
            ("assets/create", {flag: value}),
            ("assets/update", {"asset_id": "asset", flag: value}),
            ("assets/import", {"project_id": "project", **import_params}),
            ("jobs/start", {"kind": "assets/import", "params": import_params}),
        ):
            with pytest.raises(ValidationError, match="Schema validation controls"):
                bridge.dispatch(f"workbench/{endpoint}", payload)
    finally:
        bridge.personal.close()


def test_research_hashes_pass_scan_and_export(archive, tmp_path):
    research, project = archive
    source = tmp_path / "payload.txt"
    source.write_text("clean", encoding="utf-8")
    commit = hashlib.sha1(b"reviewed source").hexdigest()
    checksum = "a" * 10 + "13800138000" + "b" * 43
    metadata_id = "d1810282-3372-40fb-9e24-2b2df6668721"
    fields = {
        "simulation_code": ("commit_sha", commit),
        "model": ("checksum_sha256", checksum),
        "result_output": ("checksum_sha256", checksum),
        "environment_def": ("environment_hash", checksum),
    }
    for kind, (key, value) in fields.items():
        metadata = dict.fromkeys(ASSET_TYPE_SCHEMAS[kind]["required_metadata"], "Documented")
        add(research, project, source, name=kind, asset_type=kind,
            type_metadata={**metadata, key: value, "id": metadata_id})
    experiment = research.service.research.record_experiment(
        user_id=research.user, project_id=project, name="Run",
    )
    with research.manager.transaction() as conn:
        conn.execute("UPDATE experiment_records SET code_commit=? WHERE id=?", (commit, experiment))

    run = PreSubmissionCheckService(research).run_check(project)
    assert run["items"][3]["status"] == "passed"
    assert len(run["summary"]["assets"]) == len(fields)
    for asset in run["summary"]["assets"]:
        key, value = fields[asset["canonical_asset_type"]]
        assert asset["metadata"][key] == value
        assert asset["metadata"]["id"] == metadata_id
    assert run["summary"]["experiments"] == [{"id": experiment, "code_commit": commit}]
    output = tmp_path / "submission.zip"
    research.export_package(project_id=project, output_path=output)
    assert output.is_file()


def test_bare_credential_in_config_file_fails_r4(archive, tmp_path):
    research, project = archive
    secret = "0123456789abcdef0123456789abcdef"
    config = tmp_path / "config.txt"
    config.write_text(f"setting: {secret}", encoding="utf-8")
    add(research, project, config, asset_type="config_params")

    run = PreSubmissionCheckService(research).run_check(project)
    assert run["items"][3]["status"] == "failed"
    assert secret not in json.dumps(run)
    with pytest.raises(ValidationError, match=r"\*\*\*"):
        research.export_package(project_id=project, output_path=tmp_path / "blocked.zip")


def test_r8_redacts_external_scope_metadata(archive):
    research, project = archive
    secret = "synthetic-r8-credential"
    asset = research.asset_create(
        project_id=project, name="Reference", asset_type="external_resource",
        storage_mode="external_link",
        external_url=f"https://reader:synthetic-userinfo@example.org/dataset/v1?token={secret}#private",
        data_classification="restricted", confidentiality_level="restricted",
        license_info=f"token={secret}", classification_reason=f"token={secret}",
        type_metadata={
            "source": "Publisher", "version": "v1", "license": "CC BY",
            "fetched_at": "2026-12-19", "snapshot_note": f"token={secret}",
            "snapshot_inability_reason": "Publisher prohibits copies", "access_scope": "Team",
        },
    )["asset_id"]
    run = PreSubmissionCheckService(research).run_check(project)
    assert run["summary"]["project_name"] == "Study"
    summary = run["summary"]["assets"][0]
    assert summary["asset_id"] == asset
    assert summary["data_classification"] == "restricted"
    assert summary["canonical_asset_type"] == "external_resource"
    assert summary["metadata"]["source"] == "Publisher"
    assert summary["metadata"]["snapshot_note"] == "***"
    assert summary["external_url"] == "https://example.org/dataset/v1"
    assert summary["name"] == "Reference"
    assert summary["license_info"] == summary["classification_reason"] == "***"
    assert run["items"][3]["status"] == "failed"
    assert all(value not in json.dumps(run) for value in (secret, "synthetic-userinfo", "#private"))


def test_nested_credentials_do_not_enter_check_records(archive, tmp_path, caplog, capsys):
    research, project = archive
    source = tmp_path / "config.txt"
    source.write_text("runtime configuration")
    appid = "202612180001"
    key = "0123456789abcdef0123456789abcdef"
    config_params = {
        "runtime_config": json.dumps({"appid": appid, "key": key}),
        "key_count": 2,
        "secrets_stripped": True,
    }
    required = ASSET_TYPE_SCHEMAS["config_params"]["required_metadata"]
    add(
        research, project, source, asset_type="config_params",
        type_metadata={**dict.fromkeys(required, "Documented"), **config_params},
    )
    checks = PreSubmissionCheckService(research)
    run = checks.run_check(project)
    assert run["items"][3]["status"] == "failed"
    metadata = run["summary"]["assets"][0]["metadata"]
    assert json.loads(metadata["runtime_config"]) == {"appid": "***", "key": "***"}
    assert metadata["key_count"] == 2 and metadata["secrets_stripped"] is True
    for reason in (f"key={key}", json.dumps({"key": key}), json.dumps(json.dumps({"key": key}))):
        with pytest.raises(ValidationError, match="credentials or private information"):
            checks.confirm_or_register_exception(run["run_id"], run["items"][4]["rule_code"], "exception", reason)
    with research.manager.read_connection() as conn:
        summary = conn.execute("SELECT summary_json FROM pre_submission_check_runs").fetchone()[0]
        details = [row[0] for row in conn.execute("SELECT detail_text FROM pre_submission_check_items")]
        dump = [line for line in conn.iterdump() if line.startswith('INSERT INTO "pre_submission_check_')]
    assert len(dump) == 9
    captured = capsys.readouterr()
    for output in (json.dumps(run), summary, *details, *dump, caplog.text, captured.out, captured.err):
        assert appid not in output and key not in output


@pytest.mark.parametrize("detail_kind", ["asset", "experiment"])
def test_snapshot_detail_hashing_allows_concurrent_write(archive, tmp_path, monkeypatch, detail_kind):
    research, project = archive
    source = tmp_path / "data.txt"
    source.write_text("data")
    asset = add(research, project, source)
    backend = research.service.research
    version = research.asset_detail(asset_id=asset)["versions"][0]["id"]
    experiment = backend.record_experiment(user_id=research.user, project_id=project, name="Run")
    research.experiment_bind(experiment_id=experiment, bindings=[{"role": "data", "version_id": version}])
    started, written = Event(), Event()
    file_info = backend._file_info

    def delayed_file_info(path):
        started.set()
        assert written.wait(5), "Writer stalled while detail hashing was in progress"
        return file_info(path)

    monkeypatch.setattr(backend, "_file_info", delayed_file_info)
    monkeypatch.setattr(research.manager, "busy_timeout_ms", 250)
    detail = getattr(research, f"{detail_kind}_detail")
    identity = asset if detail_kind == "asset" else experiment
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(detail, **{f"{detail_kind}_id": identity})
        try:
            assert started.wait(5)
            with research.manager.transaction() as conn:
                conn.execute("UPDATE research_projects SET name=? WHERE id=?", ("Updated", project))
        finally:
            written.set()
        result = future.result(timeout=5)
    assert result["versions" if detail_kind == "asset" else "bindings"][0]["recoverable"]


@pytest.mark.parametrize("authorization", ["公开数据授权", "With consent"])
def test_text_data_authorization_and_f14_update(archive, tmp_path, authorization):
    research, project = archive
    source = tmp_path / "data.txt"
    source.write_text("clean", encoding="utf-8")
    metadata = dict.fromkeys(ASSET_TYPE_SCHEMAS["text_data"]["required_metadata"], "Documented")
    metadata["authorization"] = authorization
    asset = add(research, project, source, asset_type="text_data", type_metadata=metadata)
    research.asset_update(
        asset_id=asset, data_classification="public_reference", ownership="project",
        visibility_level="L2", confidentiality_level="confidential",
    )
    stored = research.asset_detail(asset_id=asset)["asset"]
    assert (stored["ownership"], stored["visibility_level"]) == ("project", "L2")
    assert stored["data_classification"] == "public_reference"
    assert stored["confidentiality_level"] == "confidential"
    run = PreSubmissionCheckService(research).run_check(project, [asset])
    assert run["items"][3]["status"] == "passed"
    assert run["summary"]["assets"][0]["metadata"]["authorization"] == authorization
    output = tmp_path / "submission.zip"
    research.export_package(project_id=project, output_path=output)
    assert output.is_file()


def test_seed_update_preserves_broken_binding_and_malformed_json(archive, tmp_path):
    from pathlib import Path

    research, project = archive
    source = tmp_path / "data.txt"
    source.write_text("clean")
    asset = add(research, project, source)
    version = research.asset_detail(asset_id=asset)["versions"][0]
    experiment = research.service.research.record_experiment(
        user_id=research.user, project_id=project, name="Seed update",
    )
    binding = {"role": "data", "version_id": version["id"]}
    research.experiment_bind(experiment_id=experiment, bindings=[binding])
    Path(version["snapshot_path"]).write_text("changed")
    with research.manager.transaction() as conn:
        conn.execute(
            "UPDATE experiment_records SET parameters_json=?, environment_json=? WHERE id=?",
            ("{broken parameters", "{broken environment", experiment),
        )

    research.experiment_bind(
        experiment_id=experiment, bindings=None, parameters=None, environment=None, random_seed="99",
    )
    saved = research.experiment_detail(experiment_id=experiment)
    assert saved["experiment"]["random_seed"] == "99"
    assert saved["experiment"]["parameters_json"] == "{broken parameters"
    assert saved["experiment"]["environment_json"] == "{broken environment"
    assert [(b["role"], b["version_id"], b["recoverable"]) for b in saved["bindings"]] == [
        ("data", version["id"], False),
    ]
    research.experiment_bind(experiment_id=experiment, bindings=[binding])


@pytest.mark.parametrize("value", [
    "\u7535\u8bdd13800138000", "\u624b\u673a13800138000", "\u8bc1\u4ef611010519491231002X",
])
def test_chinese_adjacent_privacy(archive, tmp_path, value):
    research, project = archive
    assert PRIVACY.search(value)
    assert _redact_value(value) == "***"
    assert _redact_dict({"description": value}) == {"description": "***"}
    path = tmp_path / "data.txt"
    path.write_text(value, encoding="utf-8")
    add(research, project, path, name=value)
    service = PreSubmissionCheckService(research)
    run = service.run_check(project)
    assert run["items"][3]["status"] == "needs_confirm"
    assert run["summary"]["assets"][0]["name"] == "***"
    with research.manager.read_connection() as conn:
        summary = conn.execute("SELECT summary_json FROM pre_submission_check_runs").fetchone()[0]
    assert value not in json.dumps(json.loads(summary), ensure_ascii=False)
    with pytest.raises(ValidationError, match="private information"):
        service.confirm_or_register_exception(run["id"], "R4_secrets_privacy_scan", "confirm", value)


@pytest.mark.parametrize("value", [
    "--token=abc123", "-token=abc123", "--password=abc123", "--secret=abc123",
    "--api-key=abc123", "X-Auth-Token: abc123", "X-API-Key: abc123",
    "Authorization: Bearer abc123", "\u4ee4\u724ctoken=abc123456",
    "0123456789abcdef0123456789abcdef", "0123456789abcdefghijklmnopqrstuv",
    "thisIsAVeryLongIdentifierNameThatExceedsThirtyTwoChars",
    "cord19datasetidentifier000000001",
])
def test_r4_token_precision(archive, tmp_path, value):
    research, project = archive
    expected = not value.startswith(("thisIs", "cord19"))
    assert bool(SECRET.search(value)) is expected
    assert _contains_secret(value) is expected
    path = tmp_path / "config.txt"
    path.write_text(value, encoding="utf-8")
    assert scan_file(path) == (expected, False, False)
    add(research, project, path)
    service = PreSubmissionCheckService(research)
    run = service.run_check(project)
    assert run["items"][3]["status"] == ("failed" if expected else "passed")
    if expected:
        assert "\u6587\u4ef6\u5185\u5bb9" in run["items"][3]["detail_text"]
        with pytest.raises(ValidationError, match="masked credentials"):
            service.confirm_or_register_exception(run["id"], "R8_scope_confirmation", "confirm", value)



@pytest.mark.parametrize(("metadata", "raw"), [
    ({"contact": value}, value)
    for value in (
        "+8613800138000", "008613800138000", "138-0013-8000", "138 0013 8000",
        "110105-19491231-002X", "110105 19491231 002X", "110105-1949-1231-002X",
    )
] + [
    ({"contact": 13800138000}, "13800138000"),
    ({"contact": 13800138000.0}, "13800138000"),
    ({"contact": '{"phone": 13800138000}'}, "13800138000"),
    ({"contacts": [13800138000]}, "13800138000"),
    ({"id": "13800138000"}, "13800138000"),
    ({"user_id": "110105194912310021"}, "110105194912310021"),
    ({"sha256": "110105194912310021"}, "110105194912310021"),
    ({"user_id": "13800138000-"}, "13800138000-"),
    ({"user_id": "13800138000-01"}, "13800138000-01"),
    ({"id": "a110105194912310021"}, "a110105194912310021"),
    ({"sha256": "110105194912310021a"}, "110105194912310021a"),
    (
        {"contact": "https://example.org/%31%33%38%30%30%31%33%38%30%30%30"},
        "https://example.org/%31%33%38%30%30%31%33%38%30%30%30",
    ),
])
def test_r4_redacts_contact_metadata(archive, tmp_path, metadata, raw):
    assert not _safe_field(*next(iter(metadata.items())))
    research, project = archive
    path = tmp_path / "data.txt"
    path.write_text("Public dataset", encoding="utf-8")
    required = dict.fromkeys(ASSET_TYPE_SCHEMAS["text_data"]["required_metadata"], "Documented")
    add(research, project, path, asset_type="text_data", type_metadata=required | metadata)
    service = PreSubmissionCheckService(research)
    run = service.run_check(project)
    item = run["items"][3]
    assert item["status"] == "needs_confirm"
    assert "***" in item["detail_text"]
    assert raw not in item["detail_text"]
    assert masked_label(raw) == "***"
    with research.manager.read_connection() as conn:
        summary = conn.execute("SELECT summary_json FROM pre_submission_check_runs").fetchone()[0]
        assert json.loads(summary)["assets"][0]["metadata"][next(iter(metadata))] in (
            "***", '{"phone": "***"}', ["***"],
        )
        assert raw not in summary
        # Source assets retain their metadata. Check the persisted output rows.
        for line in conn.iterdump():
            if line.startswith('INSERT INTO "pre_submission_check_'):
                assert raw not in line
    for reason in (raw, json.dumps(metadata)):
        with pytest.raises(ValidationError, match="private information"):
            service.confirm_or_register_exception(run["id"], item["rule_code"], "register_exception", reason)


@pytest.mark.parametrize("raw", ["13800138000", "13800138000a"])
def test_r4_redacts_private_experiment_commit(archive, raw):
    research, project = archive
    assert not _safe_field("code_commit", raw)
    experiment = research.service.research.record_experiment(
        user_id=research.user, project_id=project, name="Run",
    )
    with research.manager.transaction() as conn:
        conn.execute("UPDATE experiment_records SET code_commit=? WHERE id=?", (raw, experiment))

    service = PreSubmissionCheckService(research)
    run = service.run_check(project)
    item = run["items"][3]
    assert item["status"] == "needs_confirm"
    assert "***" in item["detail_text"]
    assert raw not in item["detail_text"]
    with research.manager.read_connection() as conn:
        summary = conn.execute("SELECT summary_json FROM pre_submission_check_runs").fetchone()[0]
        for line in conn.iterdump():
            if line.startswith('INSERT INTO "pre_submission_check_'):
                assert raw not in line
    assert json.loads(summary)["experiments"] == [{"id": experiment, "code_commit": "***"}]
    assert raw not in summary
    for reason in (raw, json.dumps({"code_commit": raw})):
        with pytest.raises(ValidationError, match="private information"):
            service.confirm_or_register_exception(run["id"], item["rule_code"], "register_exception", reason)


@pytest.mark.parametrize("label", ["+8613800138000", r"C:\Users\Researcher\snapshot"])
def test_export_checksum_error_masks_version_label(archive, tmp_path, label):
    research, project = archive
    path = tmp_path / "data.txt"
    path.write_text("Original data", encoding="utf-8")
    asset = add(research, project, path)
    with research.manager.transaction() as conn:
        conn.execute("UPDATE asset_versions SET version_label=? WHERE asset_id=?", (label, asset))
        snapshot = conn.execute(
            "SELECT snapshot_path FROM asset_versions WHERE asset_id=?", (asset,),
        ).fetchone()[0]

    def corrupt_snapshot(_index, _total, name):
        if name == label:
            Path(snapshot).write_text("Modified data", encoding="utf-8")

    output = tmp_path / "materials.zip"
    with pytest.raises(ValidationError, match=r"快照校验失败：\*\*\*") as error:
        research.export_package(project_id=project, output_path=output, progress=corrupt_snapshot)
    assert label not in str(error.value)
    assert not output.exists()


def test_r12_uuid_fields_and_standalone_values_are_not_private():
    from youth_research.application.pre_submission_check_service import _contains_privacy, _contains_secret

    value = "ab7a4927-5716-4c11-9ca3-19929523254e"
    for fields in ({"created_by_user_id": value}, {"custom_id": value}, {"notes": value}, [value]):
        assert not _contains_privacy(fields)
    for value in ("13812345678", "139-1234-5678", "11010519491231002X"):
        assert _contains_privacy({"notes": value})
        assert _contains_privacy({"custom_id": value})
    assert _contains_secret({"password": "ab7a4927-5716-4c11-9ca3-19929523254e"})
    assert _contains_secret({"notes": "token=example-secret"})


def test_r13_privacy_scan_ignores_embedded_uuids():
    from youth_research.application.pre_submission_check_service import _contains_privacy, _contains_secret

    identity = "ab7a4927-5716-4c11-9ca3-19929523254e"
    assert not _contains_privacy({"description": f"ref {identity}",
                                  "original_path": rf"C:\tmp\{identity}\data.csv"})
    assert not _contains_privacy({"description": "ref ab7a4927-5716-4c11-9ca3-13812345678e"})
    for private_data in ("phone 13812345678", "ID 11010519491231002X", "person@example.org"):
        assert _contains_privacy({"description": f"ref {identity} {private_data}"})
    assert _contains_secret({"description": f"ref {identity} api_key=example-secret"})
