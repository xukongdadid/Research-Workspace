from contextlib import closing
from dataclasses import replace
from pathlib import Path
import shutil
import sqlite3
import tomllib
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from youth_research import EXPECTED_SCHEMA_VERSION
from youth_research.application.backup_migration_service import (
    BackupService,
    BackupValidationResult,
    MigrationBlockedError,
    MigrationUpgradeService,
)
from youth_research.domain import security_policy as policy
from youth_research.flutter_bridge import Bridge
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner

ROOT = Path(__file__).resolve().parents[1]


def test_release_artifacts():
    def read(path):
        return (ROOT / path).read_text(encoding="utf-8")

    assert read("VERSION").strip() == "opentest-V0.1"
    assert tomllib.loads(read("pyproject.toml"))["project"]["version"] == "0.1.0"
    assert "version: 0.1.0+1" in read("flutter_ui/pubspec.yaml").splitlines()
    assert (ROOT / "LICENSE").is_file()
    assert not (ROOT / ("packaging/licenses/" + "Sync" + "fusion-LICENSE.txt")).exists()
    assert not (ROOT / "docs/acceptance").exists()
    for path, expected in {
        "flutter_ui/windows/runner/Runner.rc": (
            "#define VERSION_AS_NUMBER 0,1,0,0", '#define VERSION_AS_STRING "0.1.0"',
        ),
        "flutter_ui/windows/runner/main.cpp": (r'L"\u79D1\u7814\u5DE5\u4F5C\u7AD9 opentest-V0.1 - Connecting archive..."',),
        "packaging/windows_installer.iss": ("AppVersion=0.1.0", "opentest-V0.1-Windows-x64-Setup"),
        "packaging/installer-info.txt": ("opentest-V0.1", "科研工作站", "Research Workspace"),
        "src/youth_research/__init__.py": ("open-source",),
        "README.md": ("Research Workspace", "科研工作站"),
        "RELEASE_NOTES.md": ("opentest-V0.1",),
        "THIRD_PARTY_NOTICES.md": ("pdfrx",),
        "scripts/build_release.ps1": ("opentest-V0.1-windows-x64",),
        "scripts/build_installer.ps1": ("opentest-V0.1-windows-x64", "opentest-V0.1-Windows-x64-Setup"),
    }.items():
        content = read(path)
        for value in expected:
            assert value in content, (path, value)
        for stale in ("1.1.0", "1.2.0", "1,1,0,0", "1,2,0,0", "V1.1.0", "V1.2.0"):
            assert stale not in content, (path, stale)
        for stale in (
            "TEST-" "V1.0", "internal-" "pilot", "All rights " "reserved",
            "Doctor_workspace_" "fukang", "Fukang" "King", "Sync" "fusion",
        ):
            assert stale.casefold() not in content.casefold(), (path, stale)


def test_fresh_database_and_live_bridge(tmp_path):
    path = tmp_path / "fresh.sqlite"
    database = initialize_database(path)
    assert database.schema_version == EXPECTED_SCHEMA_VERSION
    manager = ConnectionManager(path)
    bridge = Bridge.__new__(Bridge)
    bridge.service = SimpleNamespace(connection_manager=manager)
    bridge.context = SimpleNamespace(
        config=SimpleNamespace(display_name="科研工作站"), database=database,
    )
    expected = {
        "app_version": "0.1.0", "release_name": "opentest-V0.1",
        "build_number": "0.1.0+1", "schema_version": EXPECTED_SCHEMA_VERSION,
        "expected_schema_version": EXPECTED_SCHEMA_VERSION, "channel": "open-source",
        "min_upgrade_version": "0.1.0", "version_consistent": True,
    }
    assert bridge.dispatch("version/baseline", {}) == expected
    assert bridge.dispatch("hello", {}) == {
        **expected, "application": "科研工作站", "user_id": database.default_user_id,
    }
    with manager.transaction() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        conn.execute("UPDATE schema_meta SET value='1.10.0' WHERE key='schema_version'")
    assert bridge.dispatch("version/baseline", {}) == {
        **expected, "schema_version": "1.10.0", "version_consistent": False,
    }


@pytest.mark.parametrize("schema_meta_exists", [False, True], ids=["missing-table", "null-version"])
def test_baseline_without_schema_version(tmp_path, schema_meta_exists):
    manager = ConnectionManager(tmp_path / "no-version.sqlite")
    with manager.transaction() as conn:
        if schema_meta_exists:
            conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO schema_meta VALUES ('schema_version', NULL)")

    bridge = Bridge.__new__(Bridge)
    bridge.service = SimpleNamespace(connection_manager=manager)
    baseline = bridge.dispatch("version/baseline", {})
    assert baseline["schema_version"] is None
    assert baseline["version_consistent"] is False


def test_migration_records_schema_version_without_history_table(tmp_path):
    manager = ConnectionManager(tmp_path / "no-history.sqlite")
    runner = MigrationRunner(manager)
    migration = runner.list_migrations()[-1]
    with manager.transaction() as conn:
        conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
        conn.execute("INSERT INTO schema_meta VALUES ('schema_version', '0.1.0', '')")
        runner._record_success(conn, migration, "0.1.0")
        row = conn.execute("SELECT value, updated_at FROM schema_meta WHERE key='schema_version'").fetchone()
        assert row["value"] == migration.schema_version
        assert row["updated_at"]


@pytest.mark.parametrize("last_revision", ["011", "012"])
def test_legacy_upgrade(tmp_path, last_revision):
    db = tmp_path / "legacy.sqlite"
    manager = ConnectionManager(db)
    runner = MigrationRunner(manager)
    legacy = tmp_path / "migrations"
    legacy.mkdir()
    for migration in runner.list_migrations():
        if migration.revision <= last_revision:
            shutil.copyfile(migration.path, legacy / migration.path.name)
    shutil.copyfile(runner.migrations_dir / "001_initial_schema.sql", legacy / "001_initial_schema.sql")
    user = initialize_database(db, migrations_dir=legacy).default_user_id
    now = "2026-01-01T00:00:00Z"
    with manager.transaction() as conn:
        conn.execute("UPDATE schema_meta SET value='1.10.0' WHERE key='schema_version'")
        status = conn.execute("SELECT id FROM task_statuses LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO tasks(id,user_id,title,status_id,created_at,updated_at) VALUES ('t',?,?,?,?,?)",
            (user, "task", status, now, now),
        )
        conn.execute(
            "INSERT INTO literature_items(id,user_id,title,created_at,updated_at) VALUES ('l',?,?,?,?)",
            (user, "paper", now, now),
        )
        conn.execute(
            "INSERT INTO research_projects(id,user_id,name,created_at,updated_at) VALUES ('p',?,?,?,?)",
            (user, "project", now, now),
        )
        conn.execute(
            "INSERT INTO accounts(id,user_id,name,account_type,is_cash_account,is_credit_account,"
            "created_at,updated_at) VALUES ('a',?,'Cash','cash',1,0,?,?)",
            (user, now, now),
        )
        conn.execute(
            "INSERT INTO transactions(id,user_id,transaction_type,account_id,amount_cents,"
            "occurred_at,created_at,updated_at) VALUES ('x',?,'income','a',100,?,?,?)",
            (user, now, now, now),
        )
        tables = ("tasks", "literature_items", "research_projects", "accounts", "transactions", "reward_items")
        before = {table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() for table in tables}

    service = BackupService(manager, backup_root=tmp_path / "backups")
    expected = ["012", "013", "014", "015", "016", "017", "018", "019", "020"] if last_revision == "011" else ["013", "014", "015", "016", "017", "018", "019", "020"]
    assert MigrationUpgradeService(manager, service).migrate_with_pre_backup(user_id=user) == expected
    backup, = service.backup_root.glob("*.zip")
    assert service.validate_backup(backup).valid
    backup_db = tmp_path / "backup.sqlite"
    with ZipFile(backup) as archive:
        backup_db.write_bytes(archive.read("database/youth_research.sqlite3"))
    with closing(sqlite3.connect(backup_db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == "1.10.0"
        assert conn.execute("SELECT 1 FROM schema_meta WHERE key='baseline_frozen_at'").fetchone() is None

    assert runner.current_schema_version() == EXPECTED_SCHEMA_VERSION
    with manager.read_connection() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        for table, previous in before.items():
            assert previous
            columns = ", ".join(previous[0].keys())
            actual = conn.execute(f"SELECT {columns} FROM {table} ORDER BY id").fetchall()
            assert actual == previous
        assert conn.execute("SELECT value FROM schema_meta WHERE key='baseline_frozen_at'").fetchone()[0]
    assert runner.migrate() == []
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    runner.rollback("017")
    runner.rollback("016")
    runner.rollback("015")
    runner.rollback("014")
    runner.rollback("013")
    assert runner.current_schema_version() == "1.12.0"
    assert runner.migrate() == ["013", "014", "015", "016", "017", "018", "019", "020"]


def test_upgrade_blocks_invalid_backup(tmp_path, monkeypatch):
    db = tmp_path / "legacy.sqlite"
    user = initialize_database(db).default_user_id
    manager = ConnectionManager(db)
    runner = MigrationRunner(manager)
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    runner.rollback("017")
    runner.rollback("016")
    runner.rollback("015")
    runner.rollback("014")
    runner.rollback("013")
    before = runner.current_schema_version()
    service = BackupService(manager, backup_root=tmp_path / "backups")

    def reject_backup(path):
        assert path.is_file()
        return BackupValidationResult(False, ["checksum mismatch"], None)

    monkeypatch.setattr(service, "validate_backup", reject_backup)
    with pytest.raises(MigrationBlockedError, match="checksum mismatch") as blocked:
        MigrationUpgradeService(manager, service).migrate_with_pre_backup(user_id=user)
    assert blocked.value.backup_path.is_file()
    assert "013" in [migration.revision for migration in runner.pending_migrations()]
    assert runner.current_schema_version() == before


def test_authorization_matrix():
    Role, Level, Domain, Action = policy.UserRole, policy.VisibilityLevel, policy.DomainScope, policy.Action
    Subject, Resource = policy.AccessSubject, policy.AccessResource
    student = Subject("student-a", Role.STUDENT, life_unlocked=True)
    peer = Subject("student-b", Role.STUDENT, life_unlocked=True, project_id="project",
                   project_membership=policy.ProjectRole.CONTRIBUTOR, membership_active=True)
    advisor = Subject("advisor-a", Role.ADVISOR, in_guidance_scope=True)
    outsider = Subject("advisor-b", Role.ADVISOR)
    head = Subject("head", Role.DEPARTMENT_HEAD, in_org_scope=True)
    admin = Subject("admin", Role.ADMIN, in_org_scope=True)
    auditor = Subject("auditor", Role.AUDITOR, in_org_scope=True)
    subjects = (student, peer, advisor, outsider, head, admin, auditor)
    life = Resource(student.user_id, Domain.LIFE, Level.L0_LIFE_PRIVATE)
    private = Resource(student.user_id, Domain.RESEARCH, Level.L1_RESEARCH_PRIVATE)
    shared = replace(private, visibility=Level.L2_PROJECT_COLLAB, project_id="project")
    reading = replace(private, visibility=Level.L3_ADVISOR_READING)
    pending = replace(shared, visibility=Level.L4_SUBMISSION_CANDIDATE, state=policy.ResourceState.PENDING)
    archived = replace(shared, visibility=Level.L5_ARCHIVED_READONLY, state=policy.ResourceState.ARCHIVED)
    audit = Resource(student.user_id, Domain.SYSTEM, Level.L6_SECURITY_METADATA, metadata_only=True)
    for resource, readers in (
        (life, {student}), (private, {student}), (shared, {peer}),
        (reading, {student, advisor, head}), (pending, {student, advisor, head}),
        (archived, {student, peer}), (audit, {admin, auditor}),
    ):
        for subject in subjects:
            assert policy.authorize_access(subject, resource, Action.PUBLISH) == (False, policy.DENIED)
            decision = policy.authorize_access(subject, resource, Action.READ)
            assert decision == ((True, "") if subject in readers else (False, policy.DENIED))

    def allowed(subject, resource, action):
        return policy.authorize_access(subject, resource, action)[0]

    assert policy.DENIED == "无权访问此内容或内容不存在"
    assert not allowed(replace(student, life_unlocked=False), life, Action.READ)
    assert allowed(student, private, Action.SHARE)
    assert not allowed(peer, private, Action.SHARE)
    assert not allowed(replace(peer, membership_active=False), shared, Action.READ)
    assert not allowed(replace(peer, project_id="another"), shared, Action.READ)
    assert not allowed(peer, shared, Action.DELETE)
    project_advisor = replace(advisor, project_id="project", membership_active=True,
                              project_membership=policy.ProjectRole.VIEWER)
    assert allowed(project_advisor, shared, Action.READ)
    assert not allowed(project_advisor, shared, Action.UPDATE)
    for flagged in (replace(reading, allow_fulltext=True), replace(reading, private_content=True)):
        assert allowed(student, flagged, Action.READ)
        assert allowed(student, flagged, Action.EXPORT)
        for supervisor in (advisor, head):
            assert policy.authorize_access(supervisor, flagged, Action.READ) == (False, policy.DENIED)
    owner_member = replace(peer, user_id=student.user_id)
    manager = replace(peer, project_membership=policy.ProjectRole.MANAGER)
    for action in (Action.EXPORT, Action.DOWNLOAD):
        assert allowed(student, private, action)
        assert not allowed(peer, private, action)
        assert allowed(owner_member, shared, action)
        assert allowed(manager, shared, action)
        assert not allowed(peer, shared, action)
        assert not allowed(replace(manager, membership_active=False), shared, action)
    assert not allowed(auditor, replace(audit, metadata_only=False), Action.READ)
    for privileged_user in (admin, auditor):
        assert not allowed(replace(privileged_user, in_org_scope=False), audit, Action.READ)
        assert not allowed(privileged_user, replace(audit, allow_fulltext=True), Action.READ)
        assert not allowed(privileged_user, replace(audit, private_content=True), Action.READ)
    assert allowed(student, pending, Action.REVOKE)
    assert not allowed(student, pending, Action.UPDATE)
    assert not allowed(advisor, replace(pending, rejecting=True), Action.REVIEW)
    for reason in (None, 42, "   "):
        rejection = replace(pending, rejecting=True, review_reason=reason)
        assert policy.authorize_access(advisor, rejection, Action.REVIEW) == (False, policy.DENIED)
    assert allowed(advisor, replace(pending, rejecting=True, review_reason="Incomplete"), Action.REVIEW)
    assert allowed(head, pending, Action.APPROVE_ARCHIVE)
    for supervisor in (advisor, head):
        assert not allowed(supervisor, archived, Action.READ)
    for action in (Action.CREATE, Action.UPDATE, Action.DELETE, Action.DOWNLOAD, Action.EXPORT):
        assert not allowed(student, archived, action)
    grantee = replace(student, valid_grant=True)
    confidential = replace(archived, confidentiality=policy.ConfidentialityLevel.CONFIDENTIAL)
    for action in (Action.EXPORT, Action.DOWNLOAD):
        assert allowed(grantee, archived, action)
        assert not allowed(grantee, confidential, action)
    for action in (Action.CREATE, Action.UPDATE, Action.DELETE):
        assert not allowed(grantee, archived, action)


def test_asset_catalog():
    assert policy.CANONICAL_ASSET_TYPES == {
        "experiment_record": policy.AssetType(
            "实验/仿真记录",
            ("goal", "hypothesis", "plan", "inputs_outputs", "parameters", "status", "conclusion", "logs"),
        ),
        "text_data": policy.AssetType(
            "文本数据",
            ("source", "collected_at", "authorization", "desensitization_level", "encoding", "delimiter", "field_dictionary", "missing_value_policy", "unit", "record_count"),
        ),
        "structured_table": policy.AssetType(
            "表格/结构化数据",
            ("schema_doc", "primary_key", "record_count", "quality_report"),
        ),
        "simulation_code": policy.AssetType(
            "仿真源代码",
            ("language_version", "dependencies", "os_env", "compiler", "solver", "io_spec", "gpu_parallel", "no_server_exec", "entry_command", "commit_sha", "license"),
        ),
        "analysis_code": policy.AssetType(
            "分析代码",
            ("repo_snapshot", "commit_sha", "dependencies", "parameters", "io_links"),
        ),
        "config_params": policy.AssetType(
            "配置与参数",
            ("runtime_config", "parameter_set", "secrets_stripped"),
        ),
        "environment_def": policy.AssetType(
            "环境定义",
            ("os", "dependency_lock", "environment_hash"),
        ),
        "model": policy.AssetType(
            "模型",
            ("format", "version", "training_data_version", "license", "checksum_sha256"),
        ),
        "result_output": policy.AssetType(
            "结果与输出",
            ("experiment_version_id", "logs", "checksum_sha256"),
        ),
        "figure": policy.AssetType(
            "图表",
            ("editable_source", "caption", "paper_location"),
        ),
        "document": policy.AssetType(
            "文档",
            ("author", "version", "confidentiality", "status"),
        ),
        "achievement": policy.AssetType(
            "成果",
            ("proof_material", "contributors", "project_link", "license"),
        ),
        "external_resource": policy.AssetType(
            "外部资源登记",
            ("source", "version", "license", "fetched_at", "snapshot_note"),
        ),
        "other": policy.AssetType(
            "其他",
            ("classification_reason",),
        ),
    }
    assert policy.LEGACY_ASSET_TYPE_MAP == {
        "experiment": "experiment_record",
        "data": "structured_table",
        "code": "simulation_code",
        "config": "config_params",
        "model": "model",
        "result": "result_output",
        "figure": "figure",
        "document": "document",
        "achievement": "achievement",
        "other": "other",
    }
