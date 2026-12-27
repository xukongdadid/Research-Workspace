import importlib
import os

import pytest

from youth_research import EXPECTED_SCHEMA_VERSION
from youth_research.infrastructure.crypto.life_vault_crypto import (
    LifeVaultCryptoError, decrypt_aes_gcm, encrypt_aes_gcm,
    generate_recovery_code, unwrap_key_store, wrap_key_store,
)
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner


def test_vault_migration_rollback_and_idempotent_upgrade(tmp_path):
    path = tmp_path / "archive.sqlite"
    initialize_database(path)
    manager = ConnectionManager(path)
    runner = MigrationRunner(manager)
    assert runner.current_schema_version() == EXPECTED_SCHEMA_VERSION == "1.20.0"
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    runner.rollback("017")
    runner.rollback("016")
    assert runner.current_schema_version() == "1.15.0"
    assert runner.migrate() == ["016", "017", "018", "019", "020"]
    migration = importlib.import_module(
        "youth_research.infrastructure.database.migrations.016_life_vault_isolation"
    )
    with manager.transaction() as conn:
        migration.upgrade(conn)
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(backup_records)")}
        assert columns["domain_scope"][4] == "'research'"
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(life_vault_configs)")}
        assert columns["sync_enabled"][4] == "0"


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows CNG")
def test_cng_roundtrip_and_tampering():
    key = os.urandom(32)
    aad = b"profile-A"
    payload = b"synthetic vault data"
    blob = encrypt_aes_gcm(key, payload, aad)
    assert decrypt_aes_gcm(key, blob, aad) == payload
    assert decrypt_aes_gcm(key, encrypt_aes_gcm(key, b"", aad), aad) == b""
    for index in (0, 8, 20, 36):
        tampered = bytearray(blob)
        tampered[index] ^= 1
        with pytest.raises(LifeVaultCryptoError):
            decrypt_aes_gcm(key, bytes(tampered), aad)
    for wrong_key, wrong_aad, wrong_blob in (
        (os.urandom(32), aad, blob), (key, b"profile-B", blob), (key, aad, blob[:35])
    ):
        with pytest.raises(LifeVaultCryptoError):
            decrypt_aes_gcm(wrong_key, wrong_blob, wrong_aad)


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows CNG and DPAPI")
def test_two_credential_slots_are_bound_to_archive():
    key = os.urandom(32)
    password = os.urandom(16).hex()
    recovery = generate_recovery_code()
    envelope = wrap_key_store(key, password, recovery, aad=b"profile-A")
    assert unwrap_key_store(envelope, password, aad=b"profile-A") == key
    assert unwrap_key_store(envelope, recovery, recovery=True, aad=b"profile-A") == key
    with pytest.raises(LifeVaultCryptoError):
        unwrap_key_store(envelope, password, aad=b"profile-B")
    for slot in (False, True):
        with pytest.raises(LifeVaultCryptoError):
            unwrap_key_store(envelope, "incorrect credential", recovery=slot, aad=b"profile-A")


@pytest.fixture
def vault_bridge(tmp_path, monkeypatch):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path / "archive"))
    monkeypatch.delenv("YOUTH_RESEARCH_PINNED_PROFILE", raising=False)
    bridge = Bridge()
    try:
        yield bridge
    finally:
        bridge.service.life_vault.lock()
        if bridge._personal is not None:
            bridge._personal.close()


def test_life_migration_routing_and_home(vault_bridge):
    from youth_research.application.daily_review_workbench import DailyReviewWorkbench
    from youth_research.application.life_vault_service import LifeVaultLockedError
    from youth_research.application.personal_finance import PersonalFinance

    bridge = vault_bridge
    service = bridge.service
    vault = service.life_vault
    finance = PersonalFinance(service)
    account = service.create_account(name="Test wallet", account_type="cash", opening_cents=100000)
    finance.record(account_id=account, amount_cents=99123, description="SyntheticPrivatePayee991")
    service.create_or_complete_today_review(completed=True, note="SecretDiaryEntry882")
    assert service.search("SyntheticPrivatePayee991")
    assert service.search("SecretDiaryEntry882")
    credit = service.create_account(name="PrivateCreditCard993", account_type="credit_card",
                                    credit_limit_cents=100000)
    service.record_credit_expense(credit_account_id=credit, amount_cents=1700, description="Credit charge")
    service.set_debt_due_date(credit, "2030-01-02")
    assert any(item.get("source") == "finance" and item["title"] == "PrivateCreditCard993"
               for item in service.upcoming_countdowns())
    event = service.create_event(title="TaggedPrivateCalendar993", start_at="2030-01-01T10:00:00Z")
    private_tag = service.create_tag("life_private")
    service.set_entity_tags("calendar_event", event, [private_tag])
    service.replace_reminders(entity_type="calendar_event", entity_id=event,
                              title="TaggedPrivateCalendar993", remind_times=["2029-12-30T08:00:00Z"])
    assert service.search("TaggedPrivateCalendar993")

    enabled = bridge.dispatch("life_vault/enable", {"passphrase": "test password"})
    assert enabled["unlocked"]
    assert "recovery_code" not in bridge.dispatch("life_vault/status", {})
    raw = service.paths.database_path.read_bytes()
    assert b"SyntheticPrivatePayee991" not in raw
    assert b"SecretDiaryEntry882" not in raw
    assert b"PrivateCreditCard993" not in raw
    assert service.search("SyntheticPrivatePayee991")[0].entity_type == "transaction"
    assert service.search("SecretDiaryEntry882")[0].entity_type == "review_record"
    with service.connection_manager.read_connection() as conn:
        assert not conn.execute("SELECT 1 FROM global_search_fts WHERE entity_type IN ('transaction','review_record')").fetchall()

    finance.record(account_id=account, amount_cents=124, description="persisted in vault")
    assert DailyReviewWorkbench(service).snapshot()
    goal = service.add_growth_goal(title="Encrypted personal goal", dimension="health", horizon="semester")
    service.update_growth_goal(goal, {"next_action": "Persisted step"})
    preview = bridge.dispatch("workbench/jobs/start", {
        "kind": "finance/import_preview", "params": {"content": "date,amount\n2030-01-01,12"},
    })
    assert bridge.dispatch("workbench/jobs/list", {"job_id": preview["job_id"]})["items"]
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT 1 FROM background_jobs WHERE id=?", (preview["job_id"],)).fetchone() is None

    vault.lock()
    for method, params in [
        ("workbench/finance/ledger", {}), ("daily_review_snapshot", {}),
        ("growth_snapshot", {}), ("point_shop", {}),
        ("workflow_execute", {"action": "record_income"}),
        ("workflow_execute", {"action": "structured_review"}),
        ("review_search_target", {}), ("add_growth_goal", {}),
        ("export_finance", {}),
    ]:
        with pytest.raises(LifeVaultLockedError):
            bridge.dispatch(method, params)
    assert service.search("SyntheticPrivatePayee991") == []
    assert service.search("TaggedPrivateCalendar993") == []
    assert not bridge.dispatch("workbench/jobs/list", {"job_id": preview["job_id"]})["items"]
    home = bridge.dispatch("home_snapshot", {})
    assert home["life_vault_locked"] and home["reviews"] == []
    assert home["today_review"] is None
    assert home["dashboard"].finance.locked
    assert all(item.get("source") != "finance" for item in service.upcoming_countdowns())
    assert all(item["title"] != "TaggedPrivateCalendar993" for item in service.upcoming_countdowns())
    notifications = service.list_in_app_notifications()["items"]
    assert all(item["entity_type"] not in {"review_record", "debt"} for item in notifications)
    assert all(item["entity_id"] != event for item in notifications)

    with pytest.raises(LifeVaultCryptoError):
        vault.unlock(passphrase="wrong password")
    assert vault.status()["locked"]
    rotated = vault.unlock(recovery_code=enabled["recovery_code"])
    assert rotated["recovery_code"] != enabled["recovery_code"]
    assert any(row["description"] == "persisted in vault" for row in finance.ledger()["items"])
    assert service.growth_goals()[0]["next_action"] == "Persisted step"
    vault.lock()
    with pytest.raises(LifeVaultCryptoError):
        vault.unlock(recovery_code=enabled["recovery_code"])
    assert vault.status()["locked"]
    assert vault.unlock(passphrase="test password")["unlocked"]


def test_idle_lock_and_separated_backups(vault_bridge, tmp_path):
    from pathlib import Path
    from zipfile import ZipFile
    from youth_research.application.life_vault_service import LifeVaultLockedError
    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    vault = service.life_vault
    seconds = [0]
    vault.clock = lambda: seconds[0]
    service.create_account(name="PrivateBackupWallet991", account_type="cash")
    vault.enable("test password", auto_lock_minutes=1)
    seconds[0] = 60
    with pytest.raises(LifeVaultLockedError):
        service.list_accounts()
    assert vault.status()["locked"]

    life_backup = Path(vault.create_life_backup(tmp_path / "life.zip")["path"])
    research_backup = service.create_backup()
    with ZipFile(research_backup) as archive:
        assert not any("life_vault.enc" in name or "life-vault.key.json" in name for name in archive.namelist())
        assert b"PrivateBackupWallet991" not in archive.read("database/youth_research.sqlite3")
    original = vault.vault_path.read_bytes(), vault.key_path.read_bytes()
    service.restore_backup(research_backup)
    assert (vault.vault_path.read_bytes(), vault.key_path.read_bytes()) == original
    assert vault.status()["enabled"]

    with pytest.raises(LifeVaultCryptoError):
        vault.restore_life_backup(life_backup, "wrong password")
    tampered = tmp_path / "tampered.zip"
    with ZipFile(life_backup) as source, ZipFile(tampered, "w") as target:
        for name in source.namelist():
            payload = source.read(name)
            target.writestr(name, payload + b"x" if name == "files/life_vault.enc" else payload)
    with pytest.raises(ValidationError):
        vault.restore_life_backup(tampered, "test password")
    assert (vault.vault_path.read_bytes(), vault.key_path.read_bytes()) == original
    vault.vault_path.write_bytes(b"damaged")
    assert vault.restore_life_backup(life_backup, "test password")["locked"]
    vault.unlock(passphrase="test password")
    assert service.list_accounts()[0]["name"] == "PrivateBackupWallet991"


def test_profile_switch_closes_outgoing_vault(vault_bridge, tmp_path, monkeypatch):
    from types import SimpleNamespace

    bridge = vault_bridge
    old_vault = bridge.service.life_vault
    old_vault.enable("profile A passphrase")
    profile = SimpleNamespace(profile_id="profile-B", root=tmp_path / "profile-b",
                              summary=lambda: {"profile_id": "profile-B"})
    bridge.catalog = SimpleNamespace(get=lambda profile_id: profile, remember=lambda selected: None)
    monkeypatch.setattr("youth_research.reminder_service.runtime.worker_is_running", lambda path: False)
    assert bridge.open_profile(profile.profile_id)["storage"]["profile_id"] == "profile-B"
    assert old_vault.status()["locked"]
    assert not bridge.service.life_vault.status()["enabled"]


def test_life_backup_rejects_other_user(vault_bridge, tmp_path):
    from youth_research.application.life_vault_service import LifeVaultService
    from youth_research.application.task_calendar_service import ValidationError

    source = vault_bridge.service.life_vault
    source.enable("test password")
    backup = source.create_life_backup(tmp_path / "source.zip")["path"]
    target_db = tmp_path / "target" / "database" / "youth_research.db"
    initialize_database(target_db)
    target = LifeVaultService(ConnectionManager(target_db), "different-user")
    with pytest.raises(ValidationError):
        target.restore_life_backup(backup, "test password")
    assert not target.vault_path.exists()
    assert not target.key_path.exists()


def test_daily_review_write_and_failed_finance_transaction_are_durable(vault_bridge):
    from youth_research.application.daily_review_workbench import DailyReviewWorkbench

    service = vault_bridge.service
    vault = service.life_vault
    project = service.create_project(name="Research source project")
    vault.enable("test password")
    reviews = DailyReviewWorkbench(service)
    session = reviews.snapshot()["session"]
    day = session["review_date"]
    reviews.save(review_date=day, expected_version=session["version"],
                 task_decisions=[], research_note="Encrypted research reflection",
                 research_project_ids=[project], finance_note="", finance_confirmed=True,
                 summary="Durable daily review text", complete=False)

    encrypted = vault.vault_path.read_bytes()
    with pytest.raises(RuntimeError, match="test rollback"):
        with service.life_connection_manager.transaction():
            service.create_account(name="Rolled back account", account_type="cash")
            raise RuntimeError("test rollback")
    assert vault.vault_path.read_bytes() == encrypted
    vault.lock()
    vault.unlock(passphrase="test password")
    assert not any(row["name"] == "Rolled back account" for row in service.list_accounts())
    assert reviews.snapshot(day)["session"]["summary_plain_text"] == "Durable daily review text"
    assert b"Durable daily review text" not in service.paths.database_path.read_bytes()

@pytest.mark.skipif(os.name != "nt", reason="Requires Windows CNG")
def test_aes256_gcm_known_answer(monkeypatch):
    from youth_research.infrastructure.crypto import life_vault_crypto as crypto

    # AES-256, 96-bit zero IV, one zero plaintext block, no AAD.
    nonce = bytes(12)
    plaintext = bytes(16)
    ciphertext = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18")
    tag = bytes.fromhex("d0d1c8a799996bf0265b98b5d48ab919")
    monkeypatch.setattr(crypto.os, "urandom", lambda length: bytes(length))
    blob = crypto.MAGIC + nonce + tag + ciphertext
    assert encrypt_aes_gcm(bytes(32), plaintext) == blob
    assert decrypt_aes_gcm(bytes(32), blob) == plaintext


def test_invalid_credential_type():
    with pytest.raises(LifeVaultCryptoError):
        unwrap_key_store(b"{}", ["test password"])


@pytest.mark.parametrize("failure", ["vacuum", "checkpoint", "busy"])
def test_enable_returns_recovery_after_cleanup_failure(vault_bridge, monkeypatch, failure):
    import sqlite3
    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    vault = service.life_vault
    connect = service.connection_manager.connect
    attempts = []

    class CleanupFailure:
        def __init__(self):
            self.conn = connect()

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def execute(self, sql, *args):
            if sql == "VACUUM" and failure == "vacuum":
                attempts.append(sql)
                raise sqlite3.OperationalError("injected VACUUM lock")
            if sql.startswith("PRAGMA wal_checkpoint") and failure != "vacuum":
                attempts.append(sql)
                if failure == "busy":
                    return self.conn.execute("SELECT 1, 0, 0")
                raise sqlite3.OperationalError("injected checkpoint lock")
            return self.conn.execute(sql, *args)

    with service.connection_manager.transaction() as conn:
        for state in ("queued", "running"):
            conn.execute("INSERT INTO background_jobs(id,user_id,kind,status,created_at,updated_at) "
                         "VALUES(?,?,'finance/import_preview',?,'now','now')",
                         (state, service.user_id, state))
    with pytest.raises(ValidationError):
        vault.enable(123)
    with pytest.raises(ValidationError):
        vault.update_settings(sync_enabled=1)
    with pytest.raises(ValidationError):
        vault.update_settings(sync_enabled=True)
    assert vault.update_settings(sync_enabled=True, sync_confirmed=True)["sync_enabled"]
    monkeypatch.setattr(service.connection_manager, "connect", CleanupFailure)
    result = vault.enable("test password")
    assert result["enabled"] and len(attempts) == 3
    with vault.connection_manager.read_connection() as conn:
        assert {row[0] for row in conn.execute("SELECT status FROM background_jobs")} == {"queued", "running"}
    vault.lock()
    assert vault.unlock(recovery_code=result["recovery_code"])["unlocked"]


def test_private_reads_and_research_backup(vault_bridge, tmp_path):
    import json
    from zipfile import ZipFile
    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    tag = service.create_tag("life_private")
    task = service.create_task(title="PrivateTaskR1", domain_scope="life_private",
                               due_at="2030-01-01T10:00:00Z")
    event = service.create_event(title="PrivateEventR1", start_at="2030-01-01T10:00:00Z")
    service.set_entity_tags("calendar_event", event, [tag])
    service.replace_reminders(entity_type="calendar_event", entity_id=event, title="PrivateEventR1",
                              remind_times=["2029-12-30T08:00:00Z"])
    source = tmp_path / "PrivateAttachmentR1.txt"
    source.write_text("PrivateAttachmentR1")
    attachment = service.add_attachment(source, managed_copy=True, domain_scope="life_private")
    literature = service.create_literature({"title": "Public reference", "read_status": "queued", "priority": "medium"})
    service.save_literature_note(literature_id=literature, title="PrivateNoteR1",
                                 markdown_text="PrivateNoteR1", domain_scope="life_private")
    service.soft_delete_task(service.create_task(title="PrivateDeletedR1", domain_scope="life_private"))
    service.common.move_to_recycle_bin(user_id=service.user_id, entity_type="attachment",
                                       entity_id=attachment, display_name="PrivateRecycleR1")
    with service.connection_manager.transaction() as conn:
        conn.execute("INSERT INTO operation_receipts VALUES(?,?,?,?,?)",
                     (service.user_id, "private-op", "hash",
                      json.dumps({"task_id": task, "note": "PrivateReceiptR1"}), "now"))
    service.life_vault.enable("test password", lock_after_enable=True)
    for path in (service.life_vault.vault_path, service.life_vault.key_path):
        with pytest.raises(ValidationError):
            service.add_attachment(path)
    assert bridge.dispatch("settings_snapshot", {})["growth.goals"] == []
    assert service.search("PrivateTaskR1") == []
    assert service.list_literature_notes(literature_id=literature) == []
    results = [service.list_tasks(), service.list_calendar_events(), service.list_attachments(),
               service.list_deleted_items(), service.upcoming_countdowns(), bridge.dispatch("notifications/list", {})]
    from youth_research.application.workflow_service import CATALOG
    results.extend(bridge.dispatch("workflow_snapshot", {"section": section["key"]}) for section in CATALOG)
    assert all(marker not in repr(results) for marker in (
        "PrivateTaskR1", "PrivateEventR1", "PrivateAttachmentR1", "PrivateDeletedR1",
    ))
    with ZipFile(service.create_backup()) as archive:
        assert "review_template_fields" not in json.loads(archive.read("metadata/templates.json"))
        for entry in archive.namelist():
            assert "PrivateAttachmentR1" not in entry
            payload = archive.read(entry)
            for marker in ("PrivateTaskR1", "PrivateEventR1", "PrivateAttachmentR1", "PrivateNoteR1",
                           "PrivateDeletedR1", "PrivateRecycleR1", "PrivateReceiptR1"):
                assert marker.encode() not in payload, entry


def test_restore_rotates_recovery_and_rebinds_fresh(vault_bridge, tmp_path):
    from youth_research.application.life_vault_service import LifeVaultService
    from youth_research.application.task_calendar_service import ValidationError

    source = vault_bridge.service
    source.create_account(name="Rebound wallet", account_type="cash", opening_cents=0)
    vault = source.life_vault
    original = vault.enable("source password")["recovery_code"]
    backup = vault.create_life_backup()["path"]
    result = vault.restore_life_backup(backup, original, recovery=True, new_passphrase="new password")
    with pytest.raises(LifeVaultCryptoError):
        vault.unlock(recovery_code=original)
    assert vault.unlock(recovery_code=result["recovery_code"])["unlocked"]
    database = tmp_path / "other" / "database" / "archive.sqlite"
    database.parent.mkdir(parents=True)
    user = initialize_database(database).default_user_id
    target = LifeVaultService(ConnectionManager(database), user)
    assert user != source.user_id
    with pytest.raises(ValidationError):
        target.restore_life_backup(backup, "source password")
    target.restore_life_backup(backup, "source password", allow_rebind_fresh=True)
    assert target.unlock(passphrase="source password")["unlocked"]
    try:
        with target.connection_manager.read_connection() as conn:
            assert conn.execute("SELECT user_id FROM accounts WHERE name='Rebound wallet'").fetchone()[0] == user
    finally:
        target.lock()

def test_daily_review_task_writes_share_vault_unit(vault_bridge, monkeypatch):
    from youth_research.application.daily_review_workbench import DailyReviewWorkbench

    service = vault_bridge.service
    vault = service.life_vault
    from datetime import date, timedelta

    day = (date.today() - timedelta(days=2)).isoformat()
    due = f"{day}T10:00:00Z"
    recurring = service.create_task(title="Recurring review task", due_at=due, recurrence_frequency="daily")
    completed = service.create_task(title="Completed review task", due_at=due)
    service.complete_task(completed, completed_at=due)
    vault.enable("test password")
    goal = service.add_growth_goal(title="Private growth task", dimension="health", horizon="semester")
    task = service.create_task_from_growth_goal(goal)
    assert ("task", task) in service._life_private_entities()

    review = DailyReviewWorkbench(service)
    snapshot = review.snapshot(day)
    decisions = [
        dict(id=row["id"], source_version=row["source_version"], note="Follow up",
             review_result="completed" if row["source_task_id"] == recurring else "incomplete",
             followup_action=None if row["source_task_id"] == recurring else "postpone",
             **({} if row["source_task_id"] == recurring else {"followup_due_at": "2030-01-07T10:00:00Z"}))
        for row in snapshot["task_items"] if row["source_task_id"] in {recurring, completed}
    ]
    assert len(decisions) == 2
    payload = dict(review_date=day, expected_version=snapshot["session"]["version"],
                   task_decisions=decisions, research_note="", research_project_ids=[],
                   finance_note="", finance_confirmed=False, summary="Rollback test", complete=False)
    sync = review._sync_task

    def fail_after_sync(*args):
        sync(*args)
        raise RuntimeError("injected review failure")

    with monkeypatch.context() as patch:
        patch.setattr(DailyReviewWorkbench, "_sync_task", lambda self, *args: fail_after_sync(*args))
        with pytest.raises(RuntimeError, match="injected"):
            vault_bridge.dispatch("daily_review_save", payload)
    assert service.require_task(recurring)["completed_at"] is None
    assert service.require_task(completed)["completed_at"]
    assert len([row for row in service.list_tasks() if row["title"] == "Recurring review task"]) == 1
    vault_bridge.dispatch("daily_review_save", payload)
    assert service.require_task(recurring)["completed_at"]
    assert service.require_task(completed)["completed_at"] is None
    assert service.require_task(completed)["due_at"].startswith("2030-01-07")
    assert len([row for row in service.list_tasks() if row["title"] == "Recurring review task"]) == 2


@pytest.mark.parametrize("kind", ["asset", "attachment", "note"])
def test_f30_inspects_private_scope(vault_bridge, tmp_path, kind):
    from test_m1b_assets_traceability import add
    from youth_research.application.personal_research import PersonalResearch
    from youth_research.application.pre_submission_check_service import PreSubmissionCheckService
    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    research = PersonalResearch(service)
    project = service.create_project(name="F30 study")
    filename = tmp_path / "public.txt"
    filename.write_text("public data")
    asset = add(research, project, filename)
    marker = "PrivateF30R1"
    if kind == "asset":
        service.set_entity_tags("research_asset", asset, [service.create_tag("life_private")])
    elif kind == "attachment":
        attachment = service.add_attachment(filename, notes=marker, domain_scope="life_private")
        service.common.link_attachment(attachment_id=attachment, entity_type="research_asset", entity_id=asset)
    else:
        literature = service.create_literature({"title": "Public reference", "read_status": "queued", "priority": "medium"})
        service.save_literature_note(literature_id=literature, project_id=project,
                                     title=marker, markdown_text=marker, domain_scope="life_private")
    result = PreSubmissionCheckService(research).run_check(project)
    assert "F30:" in repr(result)
    assert marker not in repr(result)
    with pytest.raises(ValidationError, match="F30"):
        research.export_package(project_id=project)

def test_auto_lock_during_dashboard_and_active_transaction(vault_bridge, monkeypatch):
    service = vault_bridge.service
    vault = service.life_vault
    now = [0]
    vault.clock = lambda: now[0]
    vault.enable("test password", auto_lock_minutes=1)
    with vault.connection_manager.transaction() as conn:
        now[0] = 61
        assert vault.status()["unlocked"]
        assert conn.execute("SELECT count(*) FROM accounts").fetchone()[0] >= 0
    assert vault.status()["locked"]

    vault.unlock(passphrase="test password")
    point_summary = service.point_account_summary

    def expire_after_points():
        result = point_summary()
        now[0] += 61
        return result

    monkeypatch.setattr(service, "point_account_summary", expire_after_points)
    dashboard = service.dashboard()
    assert dashboard.finance.locked and dashboard.today_review is None
    assert dashboard.point_balance == 0


def test_backup_defaults_checksum_and_missing_downgrade_table(vault_bridge):
    import json
    from hashlib import sha256
    from zipfile import ZipFile

    service = vault_bridge.service
    with ZipFile(service.create_backup()) as archive:
        assert json.loads(archive.read("manifest.json"))["domain_scope"] == "full_legacy"
    vault = service.life_vault
    vault.enable("test password")
    with ZipFile(vault.create_life_backup()["path"]) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["checksum_sha256"] == sha256(archive.read("checksums.sha256")).hexdigest()
    with ZipFile(service.create_backup()) as archive:
        assert json.loads(archive.read("manifest.json"))["domain_scope"] == "research"

    import sqlite3
    from contextlib import closing

    migration = importlib.import_module(
        "youth_research.infrastructure.database.migrations.016_life_vault_isolation"
    )
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE schema_meta(key TEXT, value TEXT)")
        migration.downgrade(conn)

def test_f30_scans_managed_filenames_without_matching_uuid_directories():
    from youth_research.application.pre_submission_check_service import _contains_privacy

    path = r"C:\managed\b09ef518-b133-4a40-a133-23079895cb42\input.txt"
    assert not _contains_privacy({"snapshot_path": path})
    assert _contains_privacy({"snapshot_path": path.replace("input.txt", "13800138000.txt")})

@pytest.mark.parametrize("operation", ["unlock", "change_passphrase"])
def test_recovery_update_failure_preserves_credentials(vault_bridge, monkeypatch, operation):
    vault = vault_bridge.service.life_vault
    recovery = vault.enable("old password")["recovery_code"]
    vault.lock()
    envelope = vault.key_path.read_bytes()
    encrypted = vault.vault_path.read_bytes()

    def reject(**updates):
        raise RuntimeError("injected config write failure")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_update", reject)
        with pytest.raises(RuntimeError, match="injected config write failure"):
            if operation == "unlock":
                vault.unlock(recovery_code=recovery)
            else:
                vault.change_passphrase(recovery, "new password", recovery=True)
    assert vault.key_path.read_bytes() == envelope
    assert vault.vault_path.read_bytes() == encrypted
    assert vault.unlock(recovery_code=recovery)["recovery_code"] != recovery


@pytest.mark.parametrize("enabled,confirmed", [(1, True), ("false", True), (True, 1), (True, False)])
def test_enable_rejects_unconfirmed_or_invalid_sync(vault_bridge, enabled, confirmed):
    from youth_research.application.task_calendar_service import ValidationError

    vault = vault_bridge.service.life_vault
    with pytest.raises(ValidationError):
        vault.enable("test password", sync_enabled=enabled, sync_confirmed=confirmed)
    assert not vault.status()["enabled"]


def test_achievement_reward_preserves_research_ownership(vault_bridge):
    service = vault_bridge.service
    vault = service.life_vault
    vault.enable("test password")
    points = service.points
    reward = points.confirm_research_achievement_reward(
        user_id=service.user_id, achievement_type="software_copyright",
        title="Integration achievement", unique_identifier="integration-001",
        recognition_level=None, author_role="first", trigger_status="confirmed",
    )
    points.revoke_research_achievement_reward(
        user_id=service.user_id, reward_record_id=reward, reason="Integration reversal",
    )
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT status FROM research_achievements").fetchone()[0] == "revoked"
        assert conn.execute("SELECT COUNT(*) FROM achievement_reward_records").fetchone()[0] == 0
    assert vault.require_unlocked().execute(
        "SELECT status FROM main.achievement_reward_records"
    ).fetchone()[0] == "revoked"


def test_legacy_pre_restore_backup_keeps_full_scope(vault_bridge):
    service = vault_bridge.service
    backups = service.backups
    original = backups.create_backup(user_id=service.user_id)
    assert backups.validate_backup(original).manifest["domain_scope"] == "full_legacy"
    restored = backups.restore_backup(user_id=service.user_id, backup_path=original)
    safety = backups.validate_backup(restored.pre_restore_backup_path)
    assert safety.valid
    assert safety.manifest["domain_scope"] == "full_legacy"


def test_locked_research_endpoint_and_backup_matrix(vault_bridge):
    from zipfile import ZipFile

    service = vault_bridge.service
    public = service.create_project(name="Public project")
    private_tag = service.create_tag("life_private")
    markers = {
        "research_project": ("PrivateProjectR2", service.create_project(name="PrivateProjectR2")),
        "paper": ("PrivatePaperR2", service.create_paper(title="PrivatePaperR2")),
        "advisor_item": ("PrivateAdvisorR2", service.create_advisor_item(title="PrivateAdvisorR2")),
        "literature_item": ("PrivateLiteratureR2", service.create_literature(
            {"title": "PrivateLiteratureR2", "read_status": "queued", "priority": "medium"},
        )),
    }
    for kind, (_, identity) in markers.items():
        service.set_entity_tags(kind, identity, [private_tag])
    service.link_project_paper(public, markers["paper"][1])
    service.link_literature_project(markers["literature_item"][1], public)
    service.life_vault.enable("test password", lock_after_enable=True)
    results = [
        service.list_projects(), service.list_papers(), service.list_advisor_items(),
        service.list_literature(), vault_bridge.dispatch("project_detail", {"project_id": public}),
        vault_bridge.dispatch("home_snapshot", {}),
    ]
    with ZipFile(service.backups.create_backup(user_id=service.user_id)) as backup:
        database = backup.read("database/youth_research.sqlite3")
    for marker, _ in markers.values():
        assert marker not in repr(results)
        assert marker.encode() not in database


def test_private_reminders_merge_when_unlocked(vault_bridge):
    from pathlib import Path

    service = vault_bridge.service
    private_task = service.create_task(title="Private reminder task", domain_scope="life_private")
    public_task = service.create_task(title="Public reminder task")
    service.replace_reminders(
        entity_type="task", entity_id=private_task, title="ReminderCipherMarkerR2",
        remind_times=["2030-01-01T08:00:00Z"],
    )
    service.replace_reminders(
        entity_type="task", entity_id=public_task, title="Public reminder R2",
        remind_times=["2030-01-01T09:00:00Z"],
    )
    vault = service.life_vault
    vault.enable("test password")
    items = service.list_in_app_notifications()["items"]
    assert [row["title"] for row in items] == ["ReminderCipherMarkerR2", "Public reminder R2"]
    vault.lock()
    items = service.list_in_app_notifications()["items"]
    assert [row["title"] for row in items] == ["Public reminder R2"]
    database = Path(service.connection_manager.path_string)
    assert b"ReminderCipherMarkerR2" not in database.read_bytes()
    wal = database.with_name(database.name + "-wal")
    if wal.exists():
        assert b"ReminderCipherMarkerR2" not in wal.read_bytes()


def test_attachment_source_guard_allows_external_private_directory(vault_bridge, tmp_path):
    external = tmp_path / "unrelated" / "private" / "paper.txt"
    external.parent.mkdir(parents=True)
    external.write_text("reference", encoding="utf8")
    assert vault_bridge.service.add_attachment(external)


def test_private_content_has_no_plaintext_at_rest(vault_bridge, tmp_path):
    from pathlib import Path
    from zipfile import ZipFile

    from youth_research.application.personal_reader import PersonalReader
    from youth_research.application.workflow_service import CATALOG

    bridge = vault_bridge
    service = bridge.service
    vault = service.life_vault
    task_text, event_text, attachment_text, note_text, reminder_text = markers = (
        "VaultTaskSecret801", "VaultEventSecret802", "VaultAttachPlaintext803",
        "VaultNoteSecret804", "VaultReminder805",
    )
    task = service.create_task(title=task_text, domain_scope="life_private")
    event = service.create_event(title=event_text, start_at="2030-01-01T10:00:00Z")
    tag = next(row["id"] for row in service.list_tags() if row["name"] == "life_private")
    service.set_entity_tags("calendar_event", event, [tag])
    service.replace_reminders(entity_type="calendar_event", entity_id=event, title=reminder_text,
                              remind_times=["2029-12-30T08:00:00Z"])
    with service.connection_manager.transaction() as conn:
        reminder = conn.execute("SELECT id,remind_at FROM reminders WHERE entity_id=?", (event,)).fetchone()
        conn.execute(
            "INSERT INTO reminder_logs(id,reminder_id,scheduled_at,status,notification_key,error_message,created_at) "
            "VALUES('test-log',?,?,'failed','test-notification',?,?)",
            (reminder["id"], reminder["remind_at"], reminder_text, reminder["remind_at"]),
        )
    source = tmp_path / "private-document.txt"
    source.write_bytes(attachment_text.encode())
    attachment = service.add_attachment(source, managed_copy=True, domain_scope="life_private")
    managed = Path(next(row["managed_path"] for row in service.list_attachments()
                        if row["id"] == attachment))
    assert managed.is_relative_to(vault.base_dir / "attachments")
    literature = service.create_literature({"title": "Public reference", "read_status": "queued",
                                           "priority": "medium"})
    note = service.save_literature_note(literature_id=literature, title=note_text,
                                        markdown_text=note_text, domain_scope="life_private",
                                        fields=[{"field_key": "summary", "field_label": "Summary",
                                                 "value_markdown": note_text}])
    service.common.rebuild_search_index(user_id=service.user_id)
    vault.enable("test password")
    vault.lock()

    database = Path(service.connection_manager.path_string)

    def assert_absent_from_database(values):
        for suffix in ("", "-wal", "-shm"):
            path = database.with_name(database.name + suffix)
            if path.exists():
                contents = path.read_bytes()
                assert all(value.encode() not in contents for value in values), path

    assert_absent_from_database(markers)
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reminder_logs WHERE id='test-log'").fetchone()[0] == 0
        for marker in markers:
            assert conn.execute("SELECT COUNT(*) FROM global_search_fts WHERE global_search_fts MATCH ?",
                                (marker,)).fetchone()[0] == 0
    assert not managed.exists()
    for path in (vault.base_dir / "attachments").rglob("*"):
        if path.is_file():
            assert attachment_text.encode() not in path.read_bytes()
    encrypted = vault.life_dir / "private_files" / f"{attachment}.enc"
    assert attachment_text.encode() not in encrypted.read_bytes()
    locked = [service.list_tasks(), service.list_calendar_events(), service.list_attachments(),
              service.upcoming_countdowns(), bridge.dispatch("notifications/list", {})]
    locked.extend(bridge.dispatch("workflow_snapshot", {"section": section["key"]}) for section in CATALOG)
    assert all(marker not in repr(locked) and not service.search(marker) for marker in markers)
    with ZipFile(service.create_backup()) as backup:
        for name in backup.namelist():
            assert all(marker not in name and marker.encode() not in backup.read(name) for marker in markers)

    vault.unlock(passphrase="test password")
    assert task in {row["id"] for row in service.list_tasks()}
    assert event in {row["id"] for row in service.list_calendar_events()}
    assert attachment in {row["id"] for row in service.list_attachments()}
    assert note in {row["id"] for row in PersonalReader(service).list_notes()}
    restored_note = next(row for row in service.list_literature_notes(literature_id=literature)
                         if row["id"] == note)
    assert restored_note["fields"][0]["value_markdown"] == note_text
    assert vault.read_private_attachment_bytes(attachment) == attachment_text.encode()
    assert all(service.search(marker) for marker in markers)
    with vault.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT error_message FROM main.reminder_logs WHERE id='test-log'").fetchone()[0] == reminder_text

    backup = vault.create_life_backup()["path"]
    vault.lock()
    encrypted.unlink()
    vault.vault_path.unlink()
    vault.restore_life_backup(backup, "test password")
    assert encrypted.is_file() and vault.vault_path.is_file()
    vault.unlock(passphrase="test password")
    assert vault.read_private_attachment_bytes(attachment) == attachment_text.encode()

    public = service.create_task(title="VaultLiveTag806")
    assert service.search("VaultLiveTag806")
    vault.lock()
    from youth_research.application.life_vault_service import LifeVaultLockedError
    with pytest.raises(LifeVaultLockedError):
        service.common.tag_entity(tag_id=tag, entity_type="task", entity_id=public)
    vault.unlock(passphrase="test password")
    service.common.tag_entity(tag_id=tag, entity_type="task", entity_id=public)
    live_file = tmp_path / "live.txt"
    live_file.write_bytes(b"VaultLiveAttachment809")
    live_attachment = service.add_attachment(live_file, managed_copy=True)
    managed = next(row["managed_path"] for row in service.list_attachments() if row["id"] == live_attachment)
    service.common.tag_entity(tag_id=tag, entity_type="attachment", entity_id=live_attachment)
    assert not Path(managed).exists()
    assert live_file.read_bytes() == b"VaultLiveAttachment809"
    assert vault.read_private_attachment_bytes(live_attachment) == b"VaultLiveAttachment809"
    goal = service.add_growth_goal(title="VaultGrowthTitle807", dimension="health", horizon="semester")
    service.update_growth_goal(goal, {"next_action": "VaultGrowthAction808", "target_date": "2030-01-01"})
    growth_task = service.create_task_from_growth_goal(goal)
    assert {public, growth_task} <= {row["id"] for row in service.list_tasks()}
    service.replace_reminders(entity_type="task", entity_id=public, title="VaultLiveReminder810",
                              remind_times=["2030-01-01T08:00:00Z"])
    assert service.search("VaultLiveReminder810")
    extra_tag = service.create_tag("extra")
    service.common.tag_entity(tag_id=extra_tag, entity_type="task", entity_id=public)
    assert extra_tag in {row["id"] for row in service.tags_for_entity("task", public)}
    with service.connection_manager.read_connection() as conn:
        assert not conn.execute("SELECT 1 FROM tag_relations WHERE entity_id=?", (public,)).fetchone()
    assert_absent_from_database(("VaultLiveTag806", "VaultGrowthTitle807", "VaultGrowthAction808",
                                 "VaultLiveAttachment809", "VaultLiveReminder810"))


def test_r3_private_pdf_reads_and_backup(vault_bridge, tmp_path):
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    from youth_research.application.personal_reader import PersonalReader

    service = vault_bridge.service
    project = service.create_project(name="PrivateReaderProject")
    direct = service.create_literature({"title": "Direct private literature", "read_status": "queued", "priority": "medium"})
    linked = service.create_literature({"title": "Project private literature", "read_status": "queued", "priority": "medium"})
    service.link_literature_project(linked, project)
    marker = "PrivatePdfPageText774"
    for literature in (direct, linked):
        with service.connection_manager.transaction() as conn:
            file_id = literature + "-file"
            page_id = literature + "-page"
            conn.execute(
                "INSERT INTO literature_files(id,literature_id,storage_mode,index_status,created_at,updated_at) "
                "VALUES(?,?,'reference','indexed','now','now')", (file_id, literature),
            )
            conn.execute(
                "INSERT INTO literature_page_text(id,literature_file_id,page_index,plain_text,indexed_at) "
                "VALUES(?,?,0,?,'now')", (page_id, file_id, marker),
            )
            conn.execute(
                "INSERT INTO research_search_fts(entity_type,entity_id,parent_id,page_index,title,body) "
                "VALUES('pdf_page',?,?,0,'',?)", (page_id, literature, marker),
            )
        service.create_literature_annotation(literature_id=literature, page_index=0,
                                             annotation_type="text_box", comment_text=marker)
        service.save_literature_note(literature_id=literature, title=marker, markdown_text=marker)
    reader = PersonalReader(service)
    assert {hit["kind"] for hit in reader.search(query=marker)["items"]} == {"pdf", "note", "annotation"}

    tag = service.create_tag("life_private")
    service.set_entity_tags("literature_item", direct, [tag])
    service.set_entity_tags("research_project", project, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)
    for literature in (direct, linked):
        assert service.list_literature_notes(literature_id=literature) == []
        assert service.list_literature_annotations(literature_id=literature) == []
    assert reader.list_notes(query=marker) == []
    assert reader.search(query=marker) == {"items": [], "total": 0}

    with ZipFile(service.backups.create_backup(user_id=service.user_id)) as backup:
        database = backup.read("database/youth_research.sqlite3")
    assert marker.encode() not in database
    extracted = tmp_path / "research.sqlite3"
    extracted.write_bytes(database)
    with closing(sqlite3.connect(extracted)) as conn:
        tables = conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'research_search_fts%'")
        for (table,) in tables:
            assert marker.encode() not in repr(conn.execute(f'SELECT * FROM "{table}"').fetchall()).encode()


def test_r3_post_commit_cleanup_preserves_recovery(vault_bridge, tmp_path, monkeypatch):
    import sqlite3
    from pathlib import Path

    from youth_research.application import life_vault_service

    service = vault_bridge.service
    service.create_task(title="Private cleanup task", domain_scope="life_private")
    source = tmp_path / "private.txt"
    source.write_text("Private cleanup attachment", encoding="utf-8")
    identity = service.add_attachment(source, managed_copy=True, domain_scope="life_private")
    managed = Path(next(row["managed_path"] for row in service.list_attachments() if row["id"] == identity))
    unlink = Path.unlink
    unlinks, purges = [], []

    def fail_unlink(path, *args, **kwargs):
        if path == managed:
            unlinks.append(path)
            raise OSError("injected plaintext unlink failure")
        return unlink(path, *args, **kwargs)

    def fail_purge(conn):
        purges.append(conn)
        raise sqlite3.OperationalError("injected page purge failure")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_unlink)
        patch.setattr(life_vault_service, "_purge_database_pages", fail_purge)
        result = vault_bridge.dispatch("life_vault/enable", {
            "passphrase": "test password", "lock_after_enable": True,
        })
    assert unlinks == [managed]
    assert len(purges) == 3
    vault = service.life_vault
    assert result["cleanup_pending"] is True
    assert vault.status()["cleanup_pending"] is True
    assert set(result["cleanup_warnings"]) == {"plaintext_unlink_failed", "database_purge_failed"}
    assert managed.exists()
    assert vault.cleanup_path.exists()
    from youth_research.flutter_bridge import Bridge

    restarted = Bridge()
    assert restarted.service.life_vault.status()["cleanup_pending"] is True
    from zipfile import ZipFile

    with ZipFile(restarted.service.create_backup(scope="research")) as archive:
        assert all(b"Private cleanup attachment" not in archive.read(entry)
                   for entry in archive.namelist())
    assert restarted.dispatch("life_vault/retry_cleanup", {})["cleanup_pending"] is False
    assert not managed.exists()
    assert not any(path.is_file() for path in managed.parent.parent.rglob("*"))
    assert not vault.cleanup_path.exists()
    database = Path(service.connection_manager.path_string)
    for path in (database, *(database.with_name(database.name + suffix) for suffix in ("-wal", "-shm"))):
        if path.exists():
            assert b"Private cleanup task" not in path.read_bytes()
            assert b"Private cleanup attachment" not in path.read_bytes()
    assert result["enabled"] and result["locked"]
    assert service.life_vault.unlock(recovery_code=result["recovery_code"])["unlocked"]


def test_r3_vault_attachment_operations(vault_bridge, tmp_path):
    from youth_research.application.task_calendar_service import ValidationError

    from youth_research.application.workflow_service import WorkflowService

    service = vault_bridge.service
    project = service.create_project(name="Attachment project")
    source = tmp_path / "attachment.txt"
    source.write_text("Private attachment body", encoding="utf-8")
    before = service.add_attachment(source, managed_copy=True, domain_scope="life_private")
    service.common.link_attachment(attachment_id=before, entity_type="research_project", entity_id=project)
    vault = service.life_vault
    vault.enable("test password", lock_after_enable=True)
    vault.unlock(passphrase="test password")
    after = service.add_attachment(source, managed_copy=True, domain_scope="life_private")
    for identity in (before, after):
        assert identity in {row["id"] for row in service.list_attachments()}
        assert service.preview_attachment(identity)["text"] == "Private attachment body"
        assert service.verify_attachment(identity) == "normal"
        service.update_attachment_category(identity, "private category")
        service.common.link_attachment(attachment_id=identity, entity_type="research_project", entity_id=project)
    assert {row["id"]: row["category"] for row in service.list_entity_attachments("research_project", project)} == {
        before: "private category", after: "private category",
    }
    assert WorkflowService(service).execute("open_attachment", {"attachment_id": after})["text"] == (
        "Private attachment body"
    )
    service.soft_delete_attachment(before)
    assert [row["id"] for row in service.list_entity_attachments("research_project", project)] == [after]
    vault.lock()
    assert service.list_attachments() == []
    assert service.list_entity_attachments("research_project", project) == []
    for operation in (service.preview_attachment, service.verify_attachment,
                      lambda identity: service.update_attachment_category(identity, "denied"),
                      service.soft_delete_attachment):
        with pytest.raises((ValidationError, ValueError)):
            operation(after)


def test_r3_locked_research_progress_and_links(vault_bridge, tmp_path):
    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    project = service.create_project(name="Public project")
    private_project = service.create_project(name="HiddenProject774")
    service.create_experiment(project_id=private_project, name="HiddenExperiment774")
    public_paper = service.create_paper(title="Public paper")
    paper = service.create_paper(title="HiddenPaper774")
    advisor = service.create_advisor_item(title="HiddenAdvisor774")
    task = service.create_task(title="HiddenTask774", domain_scope="life_private")
    metadata = dict(source="Fixture", version="1", license="CC0",
                    fetched_at="2026-01-01", snapshot_note="Test fixture")
    public_asset = service.create_research_asset(
        project_id=project, name="Public asset", asset_type="external_resource",
        external_url="https://example.com/public", type_metadata=metadata,
    )
    asset = service.create_research_asset(
        project_id=project, name="HiddenAsset774", asset_type="external_resource",
        external_url="https://example.com/private", type_metadata=metadata,
    )
    source = tmp_path / "snapshot.txt"
    source.write_text("Hidden version content", encoding="utf-8")
    service.research.create_asset_version(user_id=service.user_id, asset_id=asset,
                                          version_label="HiddenAssetVersion", source_path=source)
    assert service.list_asset_versions(asset)
    service.add_asset_dependency(public_asset, asset)
    service.link_project_paper(private_project, public_paper)
    service.link_project_paper(project, paper)
    service.link_project_task(project, task)
    service.link_paper_task(public_paper, task)
    service.link_paper_advisor(public_paper, advisor)
    tag = next(row["id"] for row in service.list_tags() if row["name"] == "life_private")
    for kind, identity in (("research_project", private_project), ("paper", paper),
                           ("advisor_item", advisor), ("research_asset", asset)):
        service.set_entity_tags(kind, identity, [tag])

    service.life_vault.enable("test password", lock_after_enable=True)
    snapshot = service.research_progress_snapshot()
    assert "Hidden" not in repr(snapshot)
    public, = service.list_projects()
    assert (public["asset_count"], public["paper_count"], public["pending_task_count"]) == (1, 0, 0)
    public_row, = service.list_project_assets(project)
    assert public_row["id"] == public_asset and public_row["dependency_names"] == ""
    assert service.paper_links(public_paper) == {"projects": [], "tasks": [], "advisor": []}
    assert not any(vault_bridge.dispatch("home_snapshot", {})["dashboard"].advisor_summary.values())
    assert service.list_asset_versions(asset) == []
    for operation in (service.paper_links, service.list_paper_deadlines, service.list_paper_submission_rounds,
                      lambda identity: vault_bridge.dispatch("paper_detail", {"paper_id": identity})):
        with pytest.raises(ValidationError):
            operation(paper)

def test_r4_locked_research_and_export_closure(vault_bridge, tmp_path):
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    call = vault_bridge.dispatch
    marker = "VaultR4Secret774"
    project = service.create_project(name=marker)
    experiment = service.create_experiment(project_id=project, name=marker)
    advisor = service.create_advisor_item(title=marker)
    service.add_advisor_communication(advisor_item_id=advisor, direction="outgoing", content=marker)
    literature = service.create_literature({"title": marker, "doi": "10.1234/r4",
                                           "read_status": "queued", "priority": "medium"})
    public = service.create_literature({"title": "Public paper", "read_status": "queued",
                                        "priority": "medium"})
    service.link_literature_project(literature, project)
    with service.connection_manager.transaction() as conn:
        conn.execute("INSERT INTO literature_files(id,literature_id,storage_mode,index_status,created_at,updated_at) "
                     "VALUES ('r4-public-file',?,'reference','indexed','now','now')", (public,))
    annotation = service.create_literature_annotation(literature_id=public, project_id=project, scope="project",
                                         page_index=0, annotation_type="text_box", comment_text=marker)
    note = service.save_literature_note(literature_id=public, title=marker, markdown_text=marker)
    source = tmp_path / f"{marker}.txt"
    source.write_text(marker, encoding="utf-8")
    asset = service.create_research_asset(project_id=project, name=marker, asset_type="data",
                                          source_path=str(source), type_metadata={
                                              "schema_doc": "schema", "primary_key": "id",
                                              "record_count": 1, "quality_report": "checked",
                                          })
    with service.connection_manager.transaction() as conn:
        conn.execute("UPDATE pdf_annotations SET project_id=?,scope='project',visibility_level='L2' WHERE id=?",
                     (project, annotation))
        conn.execute("INSERT INTO global_search_fts(user_id,entity_type,entity_id,title,body) "
                     "VALUES (?,'experiment',?,?,?)", (service.user_id, experiment, marker, marker))
        conn.execute("INSERT INTO evidence_questions VALUES ('r4-q',?,?,?,'now')",
                     (service.user_id, project, marker))
        conn.execute("INSERT INTO question_notes VALUES ('r4-q',?)", (note,))
        conn.execute("INSERT INTO project_stage_states VALUES (?, 'idea', 'in_progress', ?, 'now')",
                     (project, marker))
        conn.execute("INSERT INTO literature_files(id,literature_id,original_path,storage_mode,"
                     "index_status,created_at,updated_at) VALUES ('r4-file',?,?,'reference','indexed','now','now')",
                     (literature, marker))
        conn.execute("INSERT INTO pre_submission_check_runs VALUES ('r4-run',?,?,NULL,'[]','passed',?,'now','now')",
                     (service.user_id, project, marker))
        conn.execute("INSERT INTO pre_submission_check_items VALUES "
                     "('r4-item','r4-run','r4',?,'passed',?,NULL,NULL,NULL,0,'now','now')", (marker, marker))
    tag = service.create_tag("life_private")
    service.set_entity_tags("research_project", project, [tag])
    service.set_entity_tags("advisor_item", advisor, [tag])
    public_advisor = service.create_advisor_item(title="Public advisor")
    service.link_advisor_project(public_advisor, project)
    service.life_vault.enable("test password", lock_after_enable=True)

    assert call("advisor_detail", {"advisor_item_id": advisor}) == {
        "communications": [], "links": {"tasks": [], "papers": [], "projects": []}}
    assert call("advisor_detail", {"advisor_item_id": public_advisor})["links"]["projects"] == []
    assert call("workbench/assets/list", {}) == {"items": [], "total": 0}
    assert call("workbench/assets/list", {"project_id": project}) == {"items": [], "total": 0}
    assert call("workbench/reader/questions", {})["items"] == []
    assert call("workbench/reader/lookup_identifier", {"identifier": "10.1234/r4"})["duplicate_candidates"] == []
    health = call("workbench/data/health_check", {})
    assert health["assets"]["total"] == 0 and health["literature_files"]["total"] == 1
    assert marker not in repr(health)
    for method, params in [
        ("assets/detail", {"asset_id": asset}),
        ("assets/preview", {"asset_id": asset}),
        ("research/stages", {"project_id": project}),
        ("research/experiment_detail", {"experiment_id": experiment}),
        ("reader/questions", {"project_id": project}),
        ("reader/export_notes", {"question_id": "r4-q", "as_text": True}),
    ]:
        with pytest.raises(ValidationError, match="Record unavailable"):
            call("workbench/" + method, params)

    portable = call("workbench/data/export_portable_bundle", {"output_path": str(tmp_path / "r4.zip")})
    paths = [service.backups.create_backup(user_id=service.user_id, scope="research"),
             service.create_backup(), portable["path"]]
    for index, path in enumerate(paths):
        with ZipFile(path) as bundle:
            for name in bundle.namelist():
                content = bundle.read(name)
                assert marker.encode() not in content, name
                if name == "database/youth_research.sqlite3":
                    snapshot = tmp_path / f"snapshot-{index}.sqlite3"
                    snapshot.write_bytes(content)
                    with closing(sqlite3.connect(snapshot)) as conn:
                        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
                        tables = conn.execute("SELECT name FROM sqlite_master WHERE name LIKE '%search_fts%'")
                        for (table,) in tables:
                            assert marker not in repr(conn.execute(f'SELECT * FROM "{table}"').fetchall())

def test_r4_attach_failure_retries_and_preserves_recovery(vault_bridge, monkeypatch):
    import sqlite3

    vault = vault_bridge.service.life_vault
    attempts = []

    def fail_attach(conn):
        attempts.append(conn)
        raise sqlite3.OperationalError("injected attach failure")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_attach_research", fail_attach)
        result = vault.enable("test password")

    assert len(attempts) == 2
    assert result["locked"] is True
    assert result["attach_warning"] == "生活域已启用并安全锁定，请手动解锁"
    assert vault.unlock(recovery_code=result["recovery_code"])["unlocked"] is True


def test_r4_guards_vault_in_parent_of_nonstandard_database_dir(tmp_path):
    from types import SimpleNamespace

    from youth_research.application.asset_lifecycle import AssetLifecycle
    from youth_research.application.task_calendar_service import ValidationError

    lifecycle = AssetLifecycle()
    lifecycle.connection_manager = SimpleNamespace(path_string=str(tmp_path / "custom" / "workbench.db"))
    life = tmp_path / "life"
    life.mkdir()
    with pytest.raises(ValidationError):
        lifecycle._protect_vault_paths(life / "attachment.bin")
    lifecycle._protect_vault_paths(tmp_path / "research" / "attachment.bin")


def test_r5_locked_inherited_search_attachments_and_literature(vault_bridge, tmp_path):
    from youth_research.application.personal_research import DENIED
    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    call = vault_bridge.dispatch
    project = service.create_project(name="R5 project")
    title, attachment_name = "R5LitMarker778", "R5AttachmentMarker778"
    literature = service.create_literature({"title": title, "read_status": "queued", "priority": "medium"})
    service.link_literature_project(literature, project)
    source = tmp_path / f"{attachment_name}.txt"
    source.write_text(attachment_name, encoding="utf-8")
    attachment = service.add_attachment(source, managed_copy=True)
    service.common.link_attachment(attachment_id=attachment, entity_type="research_project", entity_id=project)
    tag = service.create_tag(name="life_private")
    service.common.rebuild_search_index(user_id=service.user_id)
    service.set_entity_tags("research_project", project, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)

    def check_index():
        with service.connection_manager.read_connection() as conn:
            tables = conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'global_search_fts%'")
            for (table,) in tables:
                rows = repr([tuple(row) for row in conn.execute(f'SELECT * FROM "{table}"')])
                assert title not in rows and attachment_name not in rows
                assert title.lower() not in rows and attachment_name.lower() not in rows

    check_index()
    for marker in (title, attachment_name):
        assert call("search", {"query": marker}) == []
    check_index()
    assert attachment not in {row["id"] for row in service.list_attachments()}
    assert attachment not in repr(call("workflow_snapshot", {"section": "data"}))
    for action in (service.preview_attachment, service.verify_attachment):
        with pytest.raises(ValidationError):
            action(attachment)
    with pytest.raises(ValidationError):
        call("workflow_execute", {"action": "open_attachment", "values": {"attachment_id": attachment}})
    for action in (
        lambda: call("workflow_execute", {"action": "create_literature_task", "values": {"literature_id": literature}}),
        lambda: call("workbench/reader/metadata", {"literature_id": literature, "values": {"publication_year": "invalid"}}),
        lambda: service.update_literature(literature, {"title": "changed"}),
        lambda: service.soft_delete_literature(literature),
        lambda: service.save_literature_note(literature_id=literature, title="note", markdown_text="body"),
        lambda: service.create_literature_annotation(literature_id=literature, page_index=0, annotation_type="text_box"),
    ):
        with pytest.raises(ValidationError, match=DENIED):
            action()
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM reading_notes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM pdf_annotations").fetchone()[0] == 0
        assert tuple(conn.execute("SELECT title,is_deleted FROM literature_items WHERE id=?", (literature,)).fetchone()) == (title, 0)


def test_r5_research_backup_excludes_private_paper_asset_uses(vault_bridge, tmp_path):
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    service = vault_bridge.service
    marker = "R5PrivatePaperMarker778"
    project = service.create_project(name="Public project")
    paper = service.create_paper(title=marker)
    asset = service.create_research_asset(
        project_id=project, name="Public asset", asset_type="external_resource",
        external_url="https://example.com/public",
        type_metadata=dict(source="Fixture", version="1", license="CC0",
                           fetched_at="2026-01-01", snapshot_note="Test fixture"),
    )
    source = tmp_path / "public.txt"
    source.write_text("Public contents", encoding="utf-8")
    service.research.create_asset_version(user_id=service.user_id, asset_id=asset,
                                          version_label="Public version", source_path=source)
    with service.connection_manager.transaction() as conn:
        version = conn.execute("SELECT id FROM asset_versions WHERE asset_id=?", (asset,)).fetchone()[0]
        conn.execute("INSERT INTO asset_paper_uses VALUES (?,?,?,?,?,?)",
                     ("r5-use", asset, version, paper, marker, "now"))
    service.common.rebuild_search_index(user_id=service.user_id)
    tag = service.create_tag(name="life_private")
    service.set_entity_tags("paper", paper, [tag])
    backup = service.backups.create_backup(user_id=service.user_id, scope="research")
    with ZipFile(backup) as archive:
        for name in archive.namelist():
            assert marker.encode() not in archive.read(name), name
        snapshot = tmp_path / "research.sqlite3"
        snapshot.write_bytes(archive.read("database/youth_research.sqlite3"))
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM asset_paper_uses").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM asset_versions WHERE id=?", (version,)).fetchone()[0] == 1
        tables = conn.execute("SELECT name FROM sqlite_master WHERE name LIKE '%search_fts%'")
        for (table,) in tables:
            assert marker.lower() not in repr(conn.execute(f'SELECT * FROM "{table}"').fetchall()).lower()


def test_r6_attachments_follow_vault_and_research_parents(vault_bridge, tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    from zipfile import ZipFile

    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    project = service.create_project(name="R6 Project")
    experiment = service.create_experiment(project_id=project, name="R6 Experiment")
    paper = service.create_paper(title="R6 Paper")
    module = service.list_paper_modules(paper)[0]["id"]
    advisor = service.create_advisor_item(title="R6 Advisor")
    communication = service.add_advisor_communication(
        advisor_item_id=advisor, direction="outgoing", content="R6 Communication",
    )
    task = service.create_task(title="R6 Task")
    literature = service.create_literature({
        "title": "R6 note source", "read_status": "queued", "priority": "medium",
    })
    note = service.save_literature_note(literature_id=literature, title="R6 Note", markdown_text="note")
    tag = service.create_tag(name="life_private")
    for kind, parent in (("task", task), ("reading_note", note), ("research_project", project),
                         ("paper", paper), ("advisor_item", advisor)):
        service.set_entity_tags(kind, parent, [tag])

    def attach(kind, parent, marker):
        path = tmp_path / f"{marker}.txt"
        path.write_text(marker, encoding="utf-8")
        identity = service.add_attachment(path, managed_copy=True)
        managed = Path(next(row["managed_path"] for row in service.list_attachments()
                            if row["id"] == identity))
        service.common.link_attachment(attachment_id=identity, entity_type=kind, entity_id=parent)
        return kind, parent, identity, marker, managed

    records = [attach("task", task, "R6BeforeEnable"), attach("reading_note", note, "R6NoteBeforeEnable")]
    service.life_vault.enable("test password")
    records.append(attach("task", task, "R6AfterEnable"))
    records.append(attach("reading_note", note, "R6NoteAfterEnable"))
    for _, _, identity, _, managed in records:
        assert not managed.exists()
        assert service.life_vault._attachment_path(identity).is_file()
        with service.connection_manager.read_connection() as conn:
            assert conn.execute("SELECT 1 FROM attachments WHERE id=?", (identity,)).fetchone() is None
    for kind, parent in (("experiment", experiment), ("paper_module", module),
                         ("advisor_communication", communication)):
        records.append(attach(kind, parent, f"R6Marker{kind.replace('_', '')}"))

    direct_marker = "R6DirectVaultAttachment"
    source = tmp_path / f"{direct_marker}.txt"
    source.write_text(direct_marker, encoding="utf-8")
    direct = service.add_entity_attachment(entity_type="task", entity_id=task, source_path=str(source))
    assert service.life_vault._attachment_path(direct).is_file()
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT 1 FROM attachments WHERE id=?", (direct,)).fetchone() is None

    service.life_vault.lock()
    with pytest.raises(ValidationError):
        service.add_entity_attachment(entity_type="task", entity_id=task, source_path=str(source))
    assert not list(service.paths.attachments_dir.rglob(source.name))
    snapshot = repr(vault_bridge.dispatch("workflow_snapshot", {"section": "data"}))
    attachments = {row["id"] for row in service.list_attachments()}
    blocked_paths = {record[-1] for record in records}
    original_open = Path.open

    def guarded_open(path, *args, **kwargs):
        assert path not in blocked_paths, "Locked attachment access attempted to open the managed file"
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", guarded_open)
        for kind, parent, identity, marker, _ in records:
            assert identity not in attachments and marker not in snapshot
            assert service.list_entity_attachments(kind, parent) == []
            assert vault_bridge.dispatch("search", {"query": marker}) == []
            for operation in (service.preview_attachment, service.verify_attachment):
                with pytest.raises(ValidationError):
                    operation(identity)
            with pytest.raises(ValidationError):
                vault_bridge.dispatch("workflow_execute", {
                    "action": "open_attachment", "values": {"attachment_id": identity},
                })

    with ZipFile(service.create_backup(scope="research")) as archive:
        for entry in archive.namelist():
            for _, _, _, marker, _ in records:
                assert marker not in entry
                assert marker.encode() not in archive.read(entry)
        snapshot_path = archive.extract(next(name for name in archive.namelist()
                                             if name.endswith(".sqlite3")), tmp_path)
    with closing(sqlite3.connect(snapshot_path)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT * FROM attachment_links").fetchall() == []


def test_r6_locked_reader_writes_preserve_rows(vault_bridge):
    from youth_research.application.personal_research import DENIED
    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    project = service.create_project(name="R6 reader project")
    literature = service.create_literature({"title": "R6 reader", "read_status": "queued", "priority": "medium"})
    service.link_literature_project(literature, project)
    state = dict(literature_id=literature, page_index=0, zoom_factor=1, reading_mode="single")
    session = service.save_literature_reader_state(**state)
    with service.connection_manager.transaction() as conn:
        conn.execute(
            "INSERT INTO literature_files(id,literature_id,storage_mode,index_status,created_at,updated_at) "
            "VALUES ('r6-file',?,'reference','indexed','now','now')", (literature,),
        )
    annotation = service.create_literature_annotation(
        literature_id=literature, project_id=project, scope="project", page_index=0, annotation_type="text_box",
    )
    tag = service.create_tag(name="life_private")
    service.set_entity_tags("research_project", project, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)

    def rows():
        with service.connection_manager.read_connection() as conn:
            return [tuple(map(tuple, conn.execute(f"SELECT * FROM {table}")))
                    for table in ("reading_sessions", "literature_items", "pdf_annotations")]

    before = rows()
    with pytest.raises(ValidationError, match=DENIED):
        service.save_literature_reader_state(**{**state, "page_index": 2}, session_id=session)
    with pytest.raises(ValidationError, match=DENIED):
        service.delete_literature_annotation(annotation)
    assert rows() == before


def test_r6_private_paper_deadline_countdowns_and_notifications(vault_bridge):
    from youth_research.application.task_calendar_service import ValidationError

    service = vault_bridge.service
    paper = service.create_paper(title="R6 paper")
    tag = service.create_tag(name="life_private")
    service.set_entity_tags("paper", paper, [tag])
    service.life_vault.enable("test password")
    for children in (False, True):
        marker = f"R6Deadline{children}"
        created = service.add_paper_deadline(
            paper_id=paper, title=marker, deadline_type="submission",
            due_at="2099-01-01T03:00:00Z", create_task_and_event=children,
        )
        service.replace_reminders(
            entity_type="paper_deadline", entity_id=created["deadline_id"], title=marker,
            remind_times=["2098-12-31T03:00:00Z"],
        )
        if children:
            assert service.life_vault.stores_private_content("task", created["task_id"])
            assert service.life_vault.stores_private_content("calendar_event", created["event_id"])
    service.life_vault.lock()
    with pytest.raises(ValidationError):
        service.add_paper_deadline(
            paper_id=paper, title="R6DeadlineRejected", deadline_type="submission",
            due_at="2099-01-01T03:00:00Z",
        )
    call = vault_bridge.dispatch
    outputs = [service.dashboard(), service.upcoming_countdowns(), call("notifications/list", {}),
               call("workflow_snapshot", {"section": "data"})]
    assert "R6Deadline" not in repr(outputs)
    assert call("search", {"query": "R6Deadline"}) == []
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM paper_deadlines WHERE paper_id=?", (paper,)).fetchone()[0] == 2


def test_r7_locked_research_tags_and_writes(vault_bridge, tmp_path):
    from zipfile import ZipFile

    from youth_research.application.life_vault_service import LifeVaultLockedError

    service = vault_bridge.service
    call = vault_bridge.dispatch
    marker = "R7LockedResearch"
    project = service.create_project(name=marker)
    paper = service.create_paper(title=marker)
    module = service.list_paper_modules(paper)[0]["module_type"]
    deadline = service.add_paper_deadline(
        paper_id=paper, title=marker, deadline_type="submission",
        due_at="2099-01-01T03:00:00Z", create_task_and_event=False,
    )["deadline_id"]
    experiment = service.create_experiment(project_id=project, name=marker)
    source = tmp_path / "attachment.txt"
    source.write_text("attachment payload", encoding="utf-8")
    asset = service.create_research_asset(
        project_id=project, name=marker, asset_type="external_resource",
        external_url="https://example.com/r7",
        type_metadata=dict(source="Fixture", version="1", license="CC0",
                           fetched_at="2026-01-01", snapshot_note="Fixture"),
    )
    literature = service.create_literature({"title": marker, "read_status": "queued", "priority": "medium"})
    advisor = service.create_advisor_item(title=marker)
    private = service.create_tag(name="life_private")
    public = service.create_tag(name="public")
    standalone = service.add_attachment(source, managed_copy=True)
    entities = dict(research_project=project, paper=paper, research_asset=asset,
                    literature_item=literature, advisor_item=advisor)
    for kind, identity in entities.items():
        service.set_entity_tags(kind, identity, [private])
    service.life_vault.enable("test password", lock_after_enable=True)

    def snapshot():
        with service.connection_manager.read_connection() as conn:
            return tuple(conn.iterdump())

    before = snapshot()
    files = {p: p.read_bytes() for p in service.paths.attachments_dir.rglob("*") if p.is_file()}
    for kind, identity in entities.items():
        for tags in ([], [public], [private]):
            with pytest.raises(LifeVaultLockedError):
                call("workflow_execute", {"action": "set_entity_tags",
                     "values": {"entity": f"{kind}:{identity}", "tag_ids": tags}})
    for method, params in (
        ("update_project", {"project_id": project, "changes": {"name": "changed"}}),
        ("update_paper", {"paper_id": paper, "changes": {"title": "changed"}}),
        ("update_paper_module", {"paper_id": paper, "module_type": module, "status": "done"}),
        ("complete_paper_deadline", {"deadline_id": deadline}),
        ("update_experiment", {"experiment_id": experiment, "changes": {"name": "changed"}}),
        ("workflow_execute", {"action": "add_entity_attachment",
         "values": {"entity": f"paper:{paper}", "source_path": str(source), "managed_copy": True}}),
    ):
        with pytest.raises(LifeVaultLockedError):
            call(method, params)
    with pytest.raises(LifeVaultLockedError):
        service.common.link_attachment(attachment_id=standalone, entity_type="paper", entity_id=paper)
    assert snapshot() == before
    assert {p: p.read_bytes() for p in service.paths.attachments_dir.rglob("*") if p.is_file()} == files
    assert call("search", {"query": marker}) == []
    with ZipFile(service.create_backup(scope="research")) as archive:
        assert all(marker.encode() not in archive.read(name) for name in archive.namelist())


@pytest.mark.parametrize("enabled", [False, True])
def test_r7_soft_deleted_public_attachments(vault_bridge, tmp_path, enabled):
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    service = vault_bridge.service
    account = service.create_account(name="R9 attachment wallet", account_type="cash")
    parents = [
        ("calendar_event", "calendar_events", service.create_event(
            title="public event", start_at="2099-01-01T00:00:00Z")),
        ("transaction", "transactions", service.record_income(account_id=account, amount_cents=123)),
        ("review_record", "review_records", service.create_or_complete_today_review()),
        ("task", "tasks", service.create_task(title="public task")),
        ("paper", "papers", service.create_paper(title="public paper")),
        ("research_project", "research_projects", service.create_project(name="public project")),
        ("literature_item", "literature_items", service.create_literature(
            {"title": "public literature", "read_status": "queued", "priority": "medium"})),
    ]
    records = []
    for i, (kind, table, parent) in enumerate(parents):
        marker = f"PublicAttachmentR7Marker{i}"
        source = tmp_path / f"{marker}.txt"
        source.write_text(marker, encoding="utf-8")
        identity = service.add_entity_attachment(entity_type=kind, entity_id=parent, source_path=str(source))
        with service.connection_manager.transaction() as conn:
            conn.execute(f"UPDATE {table} SET is_deleted=1 WHERE id=?", (parent,))
        records.append((kind, parent, identity, marker))
    life_kinds = {"transaction", "review_record"}
    if enabled:
        service.life_vault.enable("test password", lock_after_enable=True)
        database = service.paths.database_path
        for suffix in ("", "-wal", "-shm"):
            path = database.with_name(database.name + suffix)
            if path.exists():
                data = path.read_bytes()
                for kind, _, _, marker in records:
                    if kind in life_kinds:
                        assert marker.encode() not in data
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    ids = {row["id"] for row in service.list_attachments()}
    for kind, _, identity, marker in records:
        visible = not enabled or kind not in life_kinds
        assert (identity in ids) == visible
        assert (identity in repr(vault_bridge.dispatch("search", {"query": marker}))) == visible

    portable = vault_bridge.dispatch("workbench/data/export_portable_bundle",
                                     {"output_path": str(tmp_path / "portable.zip")})
    import json

    snapshot = tmp_path / "public.sqlite3"
    with ZipFile(service.create_backup(scope="research")) as archive:
        snapshot.write_bytes(archive.read("database/youth_research.sqlite3"))
        with closing(sqlite3.connect(snapshot)) as conn:
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            for kind, parent, identity, marker in records:
                if kind in life_kinds:
                    assert conn.execute("SELECT 1 FROM attachments WHERE id=?", (identity,)).fetchone() is None
                    assert all(marker not in name for name in archive.namelist())
                    continue
                assert conn.execute("SELECT 1 FROM attachments WHERE id=?", (identity,)).fetchone()
                assert conn.execute(
                    "SELECT 1 FROM attachment_links WHERE attachment_id=? AND entity_type=? AND entity_id=?",
                    (identity, kind, parent),
                ).fetchone()
                entries = [name for name in archive.namelist() if name.endswith(f"{marker}.txt")]
                assert len(entries) == 1
                assert archive.read(entries[0]) == marker.encode()
    with ZipFile(portable["path"]) as archive:
        manifest = {row["id"]: row for row in json.loads(archive.read("attachments/manifest.json"))}
        for kind, parent, identity, marker in records:
            if kind in life_kinds:
                assert identity not in manifest
                assert all(marker not in name for name in archive.namelist())
                continue
            item = manifest[identity]
            assert [(link["entity_type"], link["entity_id"]) for link in item["links"]] == [(kind, parent)]
            assert archive.read(item["path"]) == marker.encode()



def test_r7_private_deadline_reminders_migrate_and_stay_encrypted(vault_bridge):
    from pathlib import Path
    from types import SimpleNamespace

    from youth_research.reminder_service.service import ReminderService

    service = vault_bridge.service
    paper = service.create_paper(title="Private paper")
    deadline = service.add_paper_deadline(
        paper_id=paper, title="Deadline", deadline_type="submission",
        due_at="2099-01-01T03:00:00Z", create_task_and_event=False,
    )["deadline_id"]
    due = "2098-12-31T03:00:00Z"
    markers = ("LegacyPrivateReminderR7", "EncryptedPrivateReminderR7")
    sent = []
    reminders = ReminderService(service.connection_manager, SimpleNamespace(send=sent.append))
    tag = service.create_tag(name="life_private")
    service.set_entity_tags("paper", paper, [tag])
    for i, marker in enumerate(markers):
        service.replace_reminders(entity_type="paper_deadline", entity_id=deadline,
                                  title=marker, remind_times=[due])
        if i == 0:
            reminders.scan_once(now=due)
            sent.clear()
            service.life_vault.enable("test password")
            session = service.life_vault.require_unlocked()
            assert session.execute("SELECT 1 FROM reminders WHERE title_template=?", (marker,)).fetchone()
            assert session.execute("SELECT 1 FROM reminder_logs").fetchone()

    service.life_vault.lock()
    reminders.scan_once(now=due)
    assert sent == []
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT 1 FROM reminders WHERE entity_id=?", (deadline,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM reminder_logs").fetchone() is None
    db = service.connection_manager.path_string
    for suffix in ("", "-wal", "-shm"):
        path = Path(db + suffix)
        if path.exists():
            assert all(marker.encode() not in path.read_bytes() for marker in markers)

    # A stale base reminder from an older writer must still be skipped by the scanner.
    reminders.create_reminder(
        user_id=service.user_id, entity_type="paper_deadline", entity_id=deadline,
        title_template="Stale reminder", remind_at=due,
    )
    assert reminders._due_reminders(due, 100) == []
    reminders.scan_once(now=due)
    assert sent == []


@pytest.mark.parametrize("create_before_enable", [True, False])
def test_locked_tag_undo_and_write_guards(vault_bridge, create_before_enable):
    from youth_research.application.life_vault_service import LifeVaultLockedError

    service = vault_bridge.service
    vault = service.life_vault
    if not create_before_enable:
        vault.enable("test password")
    tag_id = service.create_tag(name="life_private")
    operation_id = service.list_operation_logs()[0]["id"]
    if create_before_enable:
        vault.enable("test password")
    vault.lock()
    with pytest.raises(LifeVaultLockedError):
        vault_bridge.dispatch("workflow_execute", {"action": "undo_last_operation", "values": {}, "confirmed": True})
    with pytest.raises(LifeVaultLockedError):
        service.common.undo_operation(operation_id=operation_id)
    for action, values in (("rename_tag", {"name": "renamed"}), ("delete_tag", {})):
        with pytest.raises(LifeVaultLockedError):
            getattr(service.common, action)(user_id=service.user_id, tag_id=tag_id, **values)
        with pytest.raises(LifeVaultLockedError):
            vault_bridge.dispatch(action, {"tag_id": tag_id, **values})
    assert next(tag for tag in service.list_tags() if tag["id"] == tag_id)["is_deleted"] == 0

    public = service.create_tag(name="public")
    assert vault_bridge.dispatch("undo_last_operation", {})
    assert public not in {tag["id"] for tag in service.list_tags()}


def test_locked_research_mutation_entry_points(vault_bridge, tmp_path):
    from youth_research.application.life_vault_service import LifeVaultLockedError

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="Public project")
    private_project = service.create_project(name="Private project")
    paper = service.create_paper(title="Private paper")
    advisor = service.create_advisor_item(title="Private advisor item")
    experiment = service.create_experiment(project_id=private_project, name="Private experiment")
    literature = service.create_literature({"title": "Private literature", "read_status": "queued", "priority": "medium"})
    asset = service.create_research_asset(
        project_id=private_project, name="Private asset", asset_type="external_resource",
        external_url="https://example.com/asset",
        type_metadata=dict(source="Fixture", version="1", license="CC0",
                           fetched_at="2026-01-01", snapshot_note="Fixture"),
    )
    public_paper = service.create_paper(title="Public paper")
    assert service.link_project_paper(project, public_paper)
    tag = service.create_tag("life_private")
    for kind, identity in (("paper", paper), ("advisor_item", advisor),
                           ("research_project", private_project), ("literature_item", literature)):
        service.set_entity_tags(kind, identity, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)

    def snapshot():
        with service.connection_manager.read_connection() as conn:
            return tuple(conn.iterdump())

    before = snapshot()
    status = dict(paper_id=paper, new_status="submitted")
    communication = dict(advisor_item_id=advisor, direction="note", content="changed")
    submission = dict(paper_id=paper, round_number=1, journal_name="Journal")
    reproduction = dict(experiment_id=experiment, success=True, result_summary="changed")
    for method, values in (
        ("update_advisor_item", dict(advisor_item_id=advisor, changes={"title": "changed"})),
        ("add_advisor_communication", communication),
        ("change_paper_status", status),
        ("link_literature_project", dict(literature_id=literature, project_id=project)),
        ("workbench/reader/metadata", dict(literature_id=literature, values={"title": "changed"})),
        ("workbench/reader/import_pdfs", dict(paths=[], project_id=private_project)),
        ("literature/batch_update", dict(literature_ids=[literature], read_status="read")),
        ("workbench/research/pre_submission_check", dict(project_id=project, paper_id=paper)),
    ):
        with pytest.raises(LifeVaultLockedError):
            bridge.dispatch(method, values)
    for action, values in (
        ("record_submission_round", submission),
        ("record_experiment_reproduction", reproduction),
        ("link_project_paper", dict(project_id=project, paper_id=paper)),
        ("link_advisor_project", dict(item_id=advisor, project_id=project)),
        ("link_paper_advisor", dict(paper_id=public_paper, advisor_item_id=advisor)),
    ):
        with pytest.raises(LifeVaultLockedError):
            bridge.dispatch("workflow_execute", {"action": action, "values": values})
    with pytest.raises(LifeVaultLockedError):
        service.research.change_paper_status(user_id=service.user_id, **status)
    with pytest.raises(LifeVaultLockedError):
        service.research.record_submission_round(**submission)
    with pytest.raises(LifeVaultLockedError):
        service.advisor.add_communication(user_id=service.user_id,
                                          occurred_at="2026-01-01T00:00:00Z", **communication)
    for action, values in (
        ("version", dict(version_label="new")),
        ("restore", dict(version_id="missing")),
        ("relocate", dict(path=str(tmp_path / "asset.txt"))),
    ):
        with pytest.raises(LifeVaultLockedError):
            bridge.dispatch(f"workbench/assets/{action}", dict(asset_id=asset, **values))
        with pytest.raises(LifeVaultLockedError):
            getattr(bridge.personal.research, f"asset_{action}")(asset_id=asset, **values)
    with pytest.raises(LifeVaultLockedError):
        bridge.personal.reader.metadata(literature_id=literature, values={"title": "changed"})
    assert snapshot() == before

    service.life_vault.unlock(passphrase="test password")
    assert service.record_submission_round(**submission)
    bridge.dispatch("workbench/research/pre_submission_check", dict(project_id=project, paper_id=paper))
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM pre_submission_check_runs WHERE paper_id=?",
                            (paper,)).fetchone()[0] == 1


def test_life_backup_restores_calendar_finance_and_review_rows(vault_bridge, tmp_path):
    from pathlib import Path

    service = vault_bridge.service
    vault = service.life_vault
    event = service.create_event(title="Private calendar", start_at="2030-01-01T10:00:00Z")
    service.set_entity_tags("calendar_event", event, [service.create_tag("life_private")])
    account = service.create_account(name="Wallet", account_type="cash")
    service.record_income(account_id=account, amount_cents=123, description="Backup fixture")
    service.create_or_complete_today_review(completed=True, note="Backup review")
    vault.enable("test password")

    def snapshot():
        conn = vault.require_unlocked()
        return {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
                for table in ("calendar_events", "transactions", "review_records")}

    before = snapshot()
    assert all(before.values())
    backup = Path(vault.create_life_backup(tmp_path / "life.zip")["path"])
    service.record_income(account_id=account, amount_cents=456)
    assert snapshot() != before
    vault.lock()
    assert vault.restore_life_backup(backup, "test password")["locked"]
    vault.unlock(passphrase="test password")
    assert snapshot() == before


def test_reminder_scan_and_in_app_notifications_across_lock(vault_bridge):
    from types import SimpleNamespace

    from youth_research.reminder_service.service import ReminderService

    service = vault_bridge.service
    private_paper = service.create_paper(title="Private paper")
    deadline = service.add_paper_deadline(
        paper_id=private_paper, title="Deadline", deadline_type="submission",
        due_at="2099-01-02T00:00:00Z", create_task_and_event=False,
    )["deadline_id"]
    advisor = service.create_advisor_item(title="Advisor follow-up")
    task = service.create_task(title="Public task")
    event = service.create_event(title="Private event", start_at="2099-01-02T00:00:00Z")
    private_task = service.create_task(title="R9MigratedTaskTitle")
    tag = service.create_tag("life_private")
    service.set_entity_tags("paper", private_paper, [tag])
    service.set_entity_tags("calendar_event", event, [tag])
    service.set_entity_tags("task", private_task, [tag])
    due = "2099-01-01T00:00:00Z"
    later = "2099-01-01T01:00:00Z"

    for kind, identity, title in (
        ("paper_deadline", deadline, "Private deadline"),
        ("calendar_event", event, "Migrated event"),
        ("advisor_item", advisor, "Advisor follow-up"),
        ("task", task, "Public task"),
        ("task", private_task, "R9MigratedReminderTitle"),
    ):
        service.replace_reminders(entity_type=kind, entity_id=identity, title=title,
                                  remind_times=[due, later])

    sent = []
    scanner = ReminderService(service.connection_manager, SimpleNamespace(send=sent.append))
    service.life_vault.enable("test password", lock_after_enable=True)
    with service.connection_manager.read_connection() as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT 1 FROM tasks WHERE id=?", (private_task,)).fetchone() is None
        with service.connection_manager.transaction() as conn:
            conn.execute(
                """INSERT INTO reminders(id, user_id, entity_type, entity_id, remind_at, created_at, updated_at)
                   VALUES ('r9-stale-reminder', ?, 'task', ?, ?, ?, ?)""",
                (service.user_id, private_task, due, due, due),
            )
        assert scanner.scan_once(now=due).sent == 2
        database = service.paths.database_path
        for suffix in ("", "-wal", "-shm"):
            path = database.with_name(database.name + suffix)
            if path.exists():
                data = path.read_bytes()
                assert b"R9MigratedTaskTitle" not in data
                assert b"R9MigratedReminderTitle" not in data
        reader.rollback()
    with service.connection_manager.read_connection() as conn:
        assert conn.execute(
            "SELECT 1 FROM reminder_logs WHERE reminder_id='r9-stale-reminder'"
        ).fetchone() is None
    assert {message.title for message in sent} == {"Advisor follow-up", "Public task"}
    assert {row["entity_id"] for row in service.list_in_app_notifications()["items"]} == {task, advisor}

    sent.clear()
    service.life_vault.unlock(passphrase="test password")
    assert scanner.scan_once(now=later).sent == 2
    assert {message.title for message in sent} == {"Advisor follow-up", "Public task"}
    assert {row["entity_id"] for row in service.list_in_app_notifications()["items"]} == {
        task, advisor, event, deadline, private_task,
    }


def test_attachment_undo_rejects_excluded_parents(vault_bridge, tmp_path):
    from youth_research.application.life_vault_service import LifeVaultLockedError

    service = vault_bridge.service
    source = tmp_path / "attachment.txt"
    source.write_text("fixture", encoding="utf-8")
    paper = service.create_paper(title="Private attachment parent")
    tag = service.create_tag("life_private")
    service.set_entity_tags("paper", paper, [tag])
    attachment = service.add_attachment(source)
    service.common.link_attachment(attachment_id=attachment, entity_type="paper", entity_id=paper)

    def record_undo():
        return service.common.record_operation(
            user_id=service.user_id, module_name="common", action_type="create",
            entity_type="attachment", entity_id=attachment, is_undoable=True,
            after={"_table": "attachments", "id": attachment},
        )

    legacy = record_undo()
    service.life_vault.enable("test password")
    with service.connection_manager.read_connection() as conn:
        row = conn.execute("SELECT is_undoable FROM operation_logs WHERE id=?", (legacy,)).fetchone()
        assert row is None or row[0] == 0

    current = record_undo()
    service.life_vault.lock()
    with pytest.raises(LifeVaultLockedError):
        service.common.undo_operation(operation_id=current)
    with pytest.raises(LifeVaultLockedError):
        vault_bridge.dispatch("undo_last_operation", {})
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT is_deleted FROM attachments WHERE id=?", (attachment,)).fetchone()[0] == 0
        assert conn.execute("SELECT is_undone FROM operation_logs WHERE id=?", (current,)).fetchone()[0] == 0


def test_r9_propagated_exports_and_advisor_detail(vault_bridge, tmp_path):
    from zipfile import ZipFile

    service = vault_bridge.service
    project = service.create_project(name="R9 private project")
    paper = service.create_paper(title="R9HiddenPaper")
    literature = service.create_literature(
        {"title": "R9HiddenLiterature", "read_status": "queued", "priority": "medium"},
    )
    advisor = service.create_advisor_item(title="R9HiddenAdvisor")
    direct = service.create_advisor_item(title="R9 direct advisor")
    public = service.create_advisor_item(title="R9 public advisor")
    task = service.create_task(title="R9 hidden task")
    service.link_project_paper(project, paper)
    service.link_literature_project(literature, project)
    service.link_advisor_project(advisor, project)
    for item in (advisor, direct, public):
        service.link_advisor_paper(item, paper)
        with service.connection_manager.transaction() as conn:
            conn.execute(
                "INSERT INTO task_advisor_links(id, task_id, advisor_item_id, created_at) VALUES (?, ?, ?, ?)",
                (item, task, item, "2026-01-01T00:00:00Z"),
            )
        if item != public:
            service.add_advisor_communication(
                advisor_item_id=item, direction="note", content="R9HiddenCommunication",
            )

    tag = service.create_tag("life_private")
    for kind, identity in (("research_project", project), ("advisor_item", direct), ("task", task)):
        service.set_entity_tags(kind, identity, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)
    for module, identity, rows, marker in (
        ("papers", paper, service.list_papers(), "R9HiddenPaper"),
        ("literature", literature, service.list_literature(), "R9HiddenLiterature"),
        ("advisor", advisor, service.list_advisor_items(), "R9HiddenAdvisor"),
    ):
        assert identity not in {row["id"] for row in rows}
        for suffix in ("csv", "xlsx"):
            output = tmp_path / f"{module}.{suffix}"
            vault_bridge.dispatch("workflow_execute", {
                "action": "export_module", "values": {"module": module, "output_path": str(output)},
            })
            if suffix == "xlsx":
                with ZipFile(output) as archive:
                    content = archive.read("xl/worksheets/sheet1.xml")
            else:
                content = output.read_bytes()
            assert marker.encode() not in content
            assert identity.encode() not in content

    for item in (advisor, direct, public):
        assert vault_bridge.dispatch("advisor_detail", {"advisor_item_id": item}) == {
            "communications": [], "links": {"tasks": [], "papers": [], "projects": []},
        }


def test_r9_locked_child_writes_preserve_database_and_files(vault_bridge, tmp_path):
    from youth_research.application.common_service import CONFIRM_TEXT
    from youth_research.application.life_vault_service import LifeVaultLockedError

    service = vault_bridge.service
    project = service.create_project(name="R9 private project")
    public = service.create_project(name="R9 public project")
    paper = service.create_paper(title="R9 private paper")
    task = service.create_task(title="R9 private task")
    public_task = service.create_task(title="R9 public task")
    advisor = service.create_advisor_item(title="R9 private advisor")
    service.link_advisor_project(advisor, project)
    source = tmp_path / "asset.txt"
    source.write_text("R9 asset content", encoding="utf-8")

    def make_asset(name, owner):
        return service.research.add_asset(
            user_id=service.user_id, project_id=owner, name=name, asset_type="data",
            source_path=source, storage_mode="managed_copy", legacy_compat=True,
        )

    asset = make_asset("private", project)
    first, second = (make_asset(name, public) for name in ("first", "second"))
    service.link_project_paper(project, paper)
    tag = service.create_tag("life_private")
    for kind, identity in (
        ("research_project", project), ("task", task), ("research_asset", second),
    ):
        service.set_entity_tags(kind, identity, [tag])
    bin_item = service.common.move_to_recycle_bin(
        user_id=service.user_id, entity_type="paper", entity_id=paper, confirm_text=CONFIRM_TEXT,
    )
    with service.connection_manager.read_connection() as conn:
        stale_item = conn.execute("SELECT * FROM recycle_bin_items WHERE id=?", (bin_item,)).fetchone()
    service.life_vault.enable("test password", lock_after_enable=True)
    with service.connection_manager.transaction() as conn:
        assert conn.execute("SELECT 1 FROM recycle_bin_items WHERE id=?", (bin_item,)).fetchone() is None
        # Exercise the write guards even if an older writer leaves a stale entry.
        placeholders = ",".join("?" for _ in stale_item)
        conn.execute(f"INSERT INTO recycle_bin_items VALUES ({placeholders})", tuple(stale_item))

    def snapshot():
        with service.connection_manager.read_connection() as conn:
            database = tuple(conn.iterdump())
        files = {path: path.read_bytes() for path in service.research.managed_root.rglob("*") if path.is_file()}
        return database, files

    before = snapshot()
    for values in (
        {"project_id": project}, {"project_id": public, "paper_id": paper},
        {"project_id": public, "task_id": task},
    ):
        with pytest.raises(LifeVaultLockedError):
            vault_bridge.dispatch("create_experiment", {"name": "blocked", **values})
    for action, values in (
        ("advisor_to_task", {"advisor_item_id": advisor}),
        ("task_to_event", {"task_id": task}),
        ("add_task_dependency", {"predecessor_task_id": public_task, "successor_task_id": task}),
        ("create_asset_version", {"asset_id": asset, "version_label": "blocked"}),
        ("add_asset_dependency", {"source_asset_id": first, "target_asset_id": second}),
        ("add_asset_dependency", {"source_asset_id": second, "target_asset_id": first}),
        ("restore_deleted_item", {"item_key": f"direct:paper:{paper}"}),
        ("permanently_delete_item", {"item_key": f"direct:paper:{paper}", "confirm_text": "\u6c38\u4e45\u5220\u9664"}),
    ):
        with pytest.raises(LifeVaultLockedError):
            vault_bridge.dispatch("workflow_execute", {"action": action, "values": values, "confirmed": True})
    for method, values in (
        ("create_research_asset", {"name": "blocked", "source_path": str(source), "managed_copy": True}),
        ("workbench/assets/create", {"name": "blocked", "source_path": str(source), "managed_copy": True}),
        ("workbench/assets/import", {"paths": [str(source)]}),
    ):
        with pytest.raises(LifeVaultLockedError):
            vault_bridge.dispatch(method, {"project_id": project, "asset_type": "data", **values})
    with pytest.raises(LifeVaultLockedError):
        service.research.add_asset_dependency(source_asset_id=first, target_asset_id=second)
    with pytest.raises(LifeVaultLockedError):
        service.research.create_asset_version(user_id=service.user_id, asset_id=asset, version_label="blocked")
    with pytest.raises(LifeVaultLockedError):
        service.common.restore_from_recycle_bin(bin_item_id=bin_item)
    with pytest.raises(LifeVaultLockedError):
        service.common.permanently_delete_from_recycle_bin(bin_item_id=bin_item, confirm_text=CONFIRM_TEXT)
    with pytest.raises(LifeVaultLockedError):
        vault_bridge.dispatch("workbench/jobs/start", {
            "kind": "assets/import", "params": {"project_id": project, "paths": [str(source)]},
        })
    with pytest.raises(LifeVaultLockedError):
        service.create_task(title="blocked", parent_task_id=task, recurrence_frequency="daily")
    with pytest.raises(LifeVaultLockedError):
        service.research_workspace.create_progress_log(
            user_id=service.user_id, project_id=project, log_date="2026-01-01", summary_markdown="blocked",
        )
    assert snapshot() == before


def _r10_asset(bridge, tmp_path, project, name):
    source = tmp_path / f"{name}.txt"
    source.write_text(name, encoding="utf-8")
    service = bridge.service
    asset = service.research.add_asset(
        user_id=service.user_id, project_id=project, name=name, asset_type="data",
        source_path=source, storage_mode="managed_copy", legacy_compat=True,
    )
    version = bridge.dispatch("workbench/assets/version", {
        "asset_id": asset, "version_label": f"{name}-version",
    })["version_id"]
    detail = bridge.dispatch("workbench/assets/detail", {"asset_id": asset})
    return asset, next(row for row in detail["versions"] if row["id"] == version)


def test_r10_locked_public_details_filter_private_children(vault_bridge, tmp_path):
    import json

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="PublicProjectR10")
    asset, version = _r10_asset(bridge, tmp_path, project, "PublicAssetR10")
    upstream, _ = _r10_asset(bridge, tmp_path, project, "PublicUpstreamR10")
    private_asset, private_version = _r10_asset(bridge, tmp_path, project, "HiddenAssetR10")
    paper = service.create_paper(title="PublicPaperR10")
    private_paper = service.create_paper(title="HiddenPaperR10")
    experiment = service.create_experiment(project_id=project, name="PublicExperimentR10")
    private_project = service.create_project(name="HiddenProjectR10")
    hidden_run = service.create_experiment(project_id=private_project, name="HiddenRunR10")
    service.link_project_paper(project, paper)
    service.link_project_paper(project, private_paper)
    public_task = service.create_task(title="PublicTaskR10")
    private_task = service.create_task(title="HiddenTaskR10")
    for task in (public_task, private_task):
        service.link_project_task(project, task)
        service.link_paper_task(paper, task)
    for target in (upstream, private_asset):
        service.add_asset_dependency(asset, target)
    bridge.dispatch("workbench/research/experiment_bind", {
        "experiment_id": experiment,
        "bindings": [
            {"role": "data", "version_id": version["id"]},
            {"role": "config", "version_id": private_version["id"]},
        ],
    })
    # Seed a legacy cross-project binding that the current bind API rejects.
    with service.connection_manager.transaction() as conn:
        conn.execute("INSERT INTO experiment_asset_versions VALUES (?, ?, 'data')", (hidden_run, version["id"]))
    for owner, row, target in (
        (asset, version, paper), (asset, version, private_paper),
        (private_asset, private_version, paper),
    ):
        bridge.dispatch("workbench/research/paper_use", {
            "asset_id": owner, "version_id": row["id"], "paper_id": target, "location": "Methods",
        })
    literature = service.create_literature({"title": "PublicLiteratureR10", "read_status": "queued", "priority": "medium"})
    public_note = service.save_literature_note(literature_id=literature, title="PublicNoteR10", markdown_text="public")
    hidden_note = service.save_literature_note(literature_id=literature, title="HiddenNoteR10", markdown_text="private")
    tag = service.create_tag("life_private")
    for kind, identity in (
        ("paper", private_paper), ("research_asset", private_asset), ("reading_note", hidden_note),
        ("research_project", private_project), ("task", private_task),
    ):
        service.set_entity_tags(kind, identity, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)

    asset_detail = bridge.dispatch("workbench/assets/detail", {"asset_id": asset})
    run_detail = bridge.dispatch("workbench/research/experiment_detail", {"experiment_id": experiment})
    project_detail = bridge.dispatch("project_detail", {"project_id": project})
    paper_detail = bridge.dispatch("paper_detail", {"paper_id": paper})
    notes = bridge.dispatch("list_literature_notes", {"literature_id": literature})
    for result in (asset_detail, run_detail, project_detail, paper_detail, notes):
        payload = json.dumps(result)
        for marker in (
            "Hidden", private_asset, private_paper, hidden_run, hidden_note, private_task,
            *(private_version[key] for key in ("id", "version_label", "checksum_sha256", "snapshot_path")),
        ):
            assert json.dumps(marker)[1:-1] not in payload
    assert [row["target_asset_id"] for row in asset_detail["dependencies"]] == [upstream]
    assert [row["id"] for row in asset_detail["experiments"]] == [experiment]
    assert [row["paper_id"] for row in asset_detail["paper_uses"]] == [paper]
    assert [row["version_id"] for row in run_detail["bindings"]] == [version["id"]]
    assert "config" not in run_detail["missing_roles"]
    assert [row["paper_id"] for row in run_detail["paper_uses"]] == [paper]
    assert [row["id"] for row in project_detail["links"]["tasks"]] == [public_task]
    assert [row["id"] for row in paper_detail["links"]["tasks"]] == [public_task]
    assert [row["id"] for row in notes] == [public_note]


def test_r10_locked_bind_rejects_new_and_existing_private_assets(vault_bridge, tmp_path):
    from youth_research.application.life_vault_service import LifeVaultLockedError

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="PublicProjectR10")
    public_asset, public = _r10_asset(bridge, tmp_path, project, "PublicAssetR10")
    asset, private = _r10_asset(bridge, tmp_path, project, "HiddenAssetR10")
    assert private["recoverable"]
    empty = service.create_experiment(project_id=project, name="Unbound")
    bound = service.create_experiment(project_id=project, name="Already bound")
    public_binding = {"role": "data", "version_id": public["id"]}
    private_binding = {"role": "data", "version_id": private["id"]}
    bridge.dispatch("workbench/research/experiment_bind", {
        "experiment_id": bound, "bindings": [private_binding],
    })
    public_paper = service.create_paper(title="PublicPaperR10")
    private_paper = service.create_paper(title="HiddenPaperR10")
    tag = service.create_tag("life_private")
    service.set_entity_tags("research_asset", asset, [tag])
    service.set_entity_tags("paper", private_paper, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)

    def snapshot():
        with service.connection_manager.read_connection() as conn:
            database = tuple(conn.iterdump())
        files = {path: path.read_bytes() for path in service.research.managed_root.rglob("*") if path.is_file()}
        return database, files

    before = snapshot()
    for run, bindings in (
        (empty, [private_binding]), (bound, []), (bound, [public_binding]), (bound, [private_binding]),
    ):
        with pytest.raises(LifeVaultLockedError):
            bridge.dispatch("workbench/research/experiment_bind", {"experiment_id": run, "bindings": bindings})
        assert snapshot() == before
    for owner, version, paper in (
        (asset, private, public_paper), (public_asset, public, private_paper),
    ):
        with pytest.raises(LifeVaultLockedError):
            bridge.dispatch("workbench/research/paper_use", {
                "asset_id": owner, "version_id": version["id"], "paper_id": paper, "location": "Methods",
            })
        assert snapshot() == before


@pytest.mark.parametrize("inherited", [False, True], ids=["direct", "project-inherited"])
def test_r11_private_paper_use_blocks_submission_and_exports(vault_bridge, tmp_path, monkeypatch, inherited):
    import json
    from zipfile import ZipFile

    from youth_research.application import pre_submission_check_service
    from youth_research.application.life_vault_service import LifeVaultLockedError
    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="Public project")
    asset, version = _r10_asset(bridge, tmp_path, project, "PublicAssetR11")
    public_paper = service.create_paper(title="Public paper")
    private_paper = service.create_paper(title="Private paper")
    for paper, location in ((public_paper, "PublicUseMarker"), (private_paper, "PrivateUseMarker")):
        bridge.dispatch("workbench/research/paper_use", dict(
            paper_id=paper, asset_id=asset, version_id=version["id"], location=location,
        ))
    tag = service.create_tag("life_private")
    if inherited:
        private_project = service.create_project(name="Private project")
        service.link_project_paper(private_project, private_paper)
        service.set_entity_tags("research_project", private_project, [tag])
    else:
        service.set_entity_tags("paper", private_paper, [tag])
    service.life_vault.enable("test password", lock_after_enable=True)

    result = bridge.dispatch("workbench/research/pre_submission_check", {"project_id": project})
    rule = next(item for item in result["items"] if item["rule_code"] == "R4_secrets_privacy_scan")
    assert rule["status"] == "failed"
    assert "F30:" in rule["detail_text"]
    assert "PrivateUseMarker" not in repr(result)
    assert private_paper not in repr(result)

    output = tmp_path / "blocked.zip"
    with pytest.raises(ValidationError, match="F30"):
        bridge.dispatch("workbench/research/export_package", dict(project_id=project, output_path=str(output)))
    with pytest.raises(LifeVaultLockedError):
        bridge.dispatch("workbench/research/export_package", dict(paper_id=private_paper, output_path=str(output)))

    # Run the real job worker inline so terminal status is deterministic.
    monkeypatch.setattr(bridge._personal.executor, "submit", lambda run, *args: run(*args))
    started = bridge.dispatch("workbench/jobs/start", {
        "kind": "research/export_package",
        "params": dict(project_id=project, output_path=str(output)),
    })
    job, = bridge.dispatch("workbench/jobs/list", {"job_id": started["job_id"]})["items"]
    assert job["status"] == "failed"
    assert "F30:" in job["message"]
    assert not list(tmp_path.glob("blocked.zip*"))

    # Exercise serialization independently of the F30 rejection.
    with monkeypatch.context() as patch:
        patch.setattr(pre_submission_check_service, "private_submission_scope", lambda *args, **kwargs: False)
        filtered = bridge.dispatch("workbench/research/export_package", dict(
            project_id=project, output_path=str(tmp_path / "filtered.zip"),
        ))
    public = bridge.dispatch("workbench/research/export_package", dict(
        paper_id=public_paper, output_path=str(tmp_path / "public.zip"),
    ))
    for export in (filtered, public):
        with ZipFile(export["path"]) as archive:
            for member in archive.namelist():
                payload = archive.read(member)
                assert private_paper.encode() not in payload
                assert b"PrivateUseMarker" not in payload
            uses = json.loads(archive.read("manifest.json"))["paper_uses"]
            assert [(row["paper_id"], row["location"]) for row in uses] == [(public_paper, "PublicUseMarker")]


def test_r11_reproductions_require_ownership_and_respect_lock(vault_bridge, monkeypatch):
    service = vault_bridge.service
    project = service.create_project(name="Study")
    private_project = service.create_project(name="Private study")
    public = service.create_experiment(project_id=project, name="Public experiment")
    private = service.create_experiment(project_id=private_project, name="Private experiment")
    for experiment in (public, private):
        service.record_experiment_reproduction(experiment_id=experiment, success=True, result_summary="Reproduced")
        assert len(service.list_experiment_reproductions(experiment)) == 1
    service.set_entity_tags("research_project", private_project, [service.create_tag("life_private")])
    service.life_vault.enable("test password", lock_after_enable=True)

    assert service.list_experiment_reproductions(private) == []
    assert len(service.list_experiment_reproductions(public)) == 1
    monkeypatch.setattr(service, "user_id", "different-user")
    assert service.list_experiment_reproductions(public) == []


def test_r12_f30_backup(vault_bridge, tmp_path):
    import json
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="R12 public project")
    public, public_version = _r10_asset(bridge, tmp_path, project, "PublicAssetMarker")
    private, private_version = _r10_asset(bridge, tmp_path, project, "PrivAssetMarkerName")
    experiment = service.create_experiment(project_id=project, name="R12 public experiment")
    with service.connection_manager.transaction() as conn:
        conn.execute("UPDATE research_assets SET type_metadata_json=? WHERE id=?",
                     (json.dumps({"schema_doc": "PrivMetaMarker"}), private))
    bridge.dispatch("workbench/research/experiment_bind", {
        "experiment_id": experiment,
        "bindings": [{"role": "data", "version_id": public_version["id"]},
                     {"role": "config", "version_id": private_version["id"]}],
    })
    old = bridge._personal.pre_submission.run_check(project_id=project)
    assert set(json.loads(old["asset_ids_json"])) == {public, private}
    assert "PrivMetaMarker" in old["summary_json"]

    service.set_entity_tags("research_asset", private, [service.create_tag("life_private")])
    service.life_vault.enable("test password", lock_after_enable=True)
    result = bridge.dispatch("workbench/research/pre_submission_check", {"project_id": project})
    rule = next(item for item in result["items"] if item["rule_code"] == "R4_secrets_privacy_scan")
    assert rule["status"] == "failed"
    assert "F30: Submission scope contains private data" in rule["detail_text"]
    assert json.loads(result["asset_ids_json"]) == [public]
    assert result["summary"]["experiment_ids"] == [experiment]
    assert [row["version_id"] for row in result["summary"]["bindings"]] == [public_version["id"]]
    markers = (private, private_version["id"], "PrivAssetMarkerName", "PrivMetaMarker")
    assert all(marker not in repr(result) for marker in markers)

    snapshot = tmp_path / "r12.sqlite3"
    with ZipFile(service.create_backup(scope="research")) as archive:
        for name in archive.namelist():
            payload = archive.read(name)
            for marker in markers:
                assert marker not in name
                assert marker.encode() not in payload, (name, marker)
        snapshot.write_bytes(archive.read("database/youth_research.sqlite3"))
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        run, = conn.execute("SELECT id, summary_json FROM pre_submission_check_runs").fetchall()
        assert run[0] == result["run_id"]
        assert "PublicAssetMarker" in run[1]
        items = conn.execute("SELECT * FROM pre_submission_check_items").fetchall()
        assert len(items) == len(result["items"])
        assert old["run_id"] not in repr(items)
        assert all(marker not in repr((run, items)) for marker in markers)


@pytest.mark.parametrize("inherited", [False, True])
def test_r12_private_question_and_note_exports(vault_bridge, tmp_path, inherited):
    from zipfile import ZipFile

    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="R12 public project")
    literature = service.create_literature(
        {"title": "R12 public reference", "read_status": "queued", "priority": "medium"},
    )
    tag = service.create_tag("life_private")
    private_project = service.create_project(name="R14 private project") if inherited else project
    with service.connection_manager.transaction() as conn:
        conn.execute(
            "INSERT INTO literature_files(id,literature_id,storage_mode,index_status,created_at,updated_at) "
            "VALUES('r14-pdf',?,'reference','indexed','now','now')", (literature,),
        )
    annotation = service.create_literature_annotation(
        literature_id=literature, page_index=0, annotation_type="text_box",
        comment_text="PrivateNoteMarker",
    )
    with service.connection_manager.transaction() as conn:
        conn.executemany("INSERT INTO evidence_questions VALUES (?,?,?,?,'now')", [
            ("r12-private", service.user_id, private_project, "PrivateQuestionMarker"),
            ("r12-public", service.user_id, project, "PublicQuestionMarker"),
        ])
    for question, marker in (("r12-private", "PrivateNoteMarker"), ("r12-public", "PublicNoteMarker")):
        note = service.save_literature_note(literature_id=literature, title=marker, markdown_text=marker)
        with service.connection_manager.transaction() as conn:
            conn.execute("INSERT INTO question_notes VALUES (?,?)", (question, note))
            assert conn.execute("SELECT project_id FROM reading_notes WHERE id=?", (note,)).fetchone()[0] is None
    service.life_vault.enable("test password")
    with service.connection_manager.transaction() as conn:
        # Simulate legacy relations that have not been processed by the vault's write path.
        conn.execute("PRAGMA ignore_check_constraints=ON")
        try:
            conn.executemany("INSERT INTO tag_relations (id,tag_id,entity_type,entity_id,created_at) VALUES "
                             "(?,?,?,?,'now')", [
                ("r12-question-tag", tag, "research_project" if inherited else "evidence_question",
                 private_project if inherited else "r12-private"),
                ("r14-annotation-tag", tag, "pdf_annotation", annotation),
            ])
        finally:
            conn.execute("PRAGMA ignore_check_constraints=OFF")
    assert bridge.dispatch("workbench/reader/search", {"query": "PrivateNoteMarker"})["total"] == 2
    service.life_vault.lock()

    for marker in ("PrivateNoteMarker", "PrivateQuestionMarker"):
        assert bridge.dispatch("workbench/reader/search", {"query": marker}) == {"items": [], "total": 0}
        assert bridge.dispatch("workbench/reader/all_notes", {"query": marker}) == {"items": []}
    assert bridge.dispatch("list_literature_annotations", {"literature_id": literature}) == []
    notes = bridge.dispatch("list_literature_notes", {"literature_id": literature})
    assert [row["title"] for row in notes] == ["PublicNoteMarker"]
    exported = bridge.dispatch("workbench/reader/export_notes", {"literature_ids": [literature], "as_text": True})
    assert exported["count"] == 1
    assert "PublicNoteMarker" in exported["content"]
    assert "PrivateNoteMarker" not in exported["content"]
    assert "PrivateQuestionMarker" not in exported["content"]
    questions = bridge.dispatch("workbench/reader/questions", {})["items"]
    assert [question["title"] for question in questions] == ["PublicQuestionMarker"]
    with pytest.raises(ValidationError):
        bridge.dispatch("workbench/reader/questions", {"question_id": "r12-private", "note_ids": [note]})
    with pytest.raises(ValidationError):
        bridge.dispatch("workbench/reader/export_notes", {"question_id": "r12-private", "as_text": True})
    public = bridge.dispatch("workbench/reader/export_notes", {"question_id": "r12-public", "as_text": True})
    assert "PublicNoteMarker" in public["content"]
    export = bridge.dispatch("workbench/data/export_portable_bundle",
                             {"output_path": str(tmp_path / "r12-portable.zip")})
    with ZipFile(export["path"]) as archive:
        content = b"\n".join(archive.read(name) for name in archive.namelist())
        assert b"PrivateQuestionMarker" not in content
        assert b"PrivateNoteMarker" not in content
        assert b"PublicQuestionMarker" in content
        assert b"PublicNoteMarker" in content


def test_r14_reserved_tag_renames(vault_bridge, tmp_path):
    from youth_research.application.life_vault_service import LifeVaultLockedError
    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    project = service.create_project(name="Public project")
    literature = service.create_literature(
        {"title": "Public reference", "read_status": "queued", "priority": "medium"},
    )
    source = tmp_path / "public.txt"
    source.write_text("Public attachment", encoding="utf-8")
    asset, _ = _r10_asset(bridge, tmp_path, project, "Public asset")
    entities = {
        "task": service.create_task(title="Public task"),
        "calendar_event": service.create_event(title="Public event", start_at="2030-01-01T10:00:00Z"),
        "reading_note": service.save_literature_note(literature_id=literature, title="Public note", markdown_text="Public"),
        "attachment": service.add_attachment(source, managed_copy=True),
        "research_asset": asset,
    }
    personal = service.create_tag("personal")
    for kind, identity in entities.items():
        service.set_entity_tags(kind, identity, [personal])
    service.life_vault.enable("test password")
    for method in ("update_tag", "rename_tag"):
        for name in ("life_private", "LIFE_PRIVATE"):
            values = {"changes": {"name": name}} if method == "update_tag" else {"name": name}
            with pytest.raises(ValidationError, match="life_private"):
                bridge.dispatch(f"workbench/{method}", {"tag_id": personal, **values})
    reserved = service.create_tag("life_private")
    for locked, error in ((False, ValidationError), (True, LifeVaultLockedError)):
        if locked:
            service.life_vault.lock()
        for method in ("update_tag", "rename_tag"):
            for tag, name in ((personal, "LIFE_PRIVATE"), (reserved, "other")):
                values = {"changes": {"name": name}} if method == "update_tag" else {"name": name}
                with pytest.raises(error):
                    bridge.dispatch(f"workbench/{method}", {"tag_id": tag, **values})

    assert {row["id"]: row["name"] for row in service.list_tags()} == {
        personal: "personal", reserved: "life_private",
    }
    for kind, rows in {
        "task": service.list_tasks(),
        "calendar_event": service.list_calendar_events(),
        "reading_note": service.list_literature_notes(literature_id=literature),
        "attachment": service.list_attachments(),
        "research_asset": service.list_research_assets(),
    }.items():
        assert entities[kind] in {row["id"] for row in rows}
    with service.connection_manager.read_connection() as conn:
        assert not conn.execute("SELECT 1 FROM tag_relations WHERE tag_id=?", (reserved,)).fetchone()


@pytest.mark.parametrize("tagger", ["before_enable", "mark_life_private", "tag_entity", "set_entity_tags", "shared_filename"])
def test_r13_private_operational_records(vault_bridge, tmp_path, monkeypatch, tagger):
    import json
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    bridge = vault_bridge
    service = bridge.service
    vault = service.life_vault
    project = service.create_project(name="Operational records")
    filename = {
        "before_enable": "PrivateJobMarkerFile.txt",
        "mark_life_private": "ManifestSecretMarker.txt",
        "shared_filename": "data.csv",
    }.get(tagger, "PostEnableOpLogMarker.txt")
    source = tmp_path / "private" / filename
    source.parent.mkdir()
    source.write_text("Private asset content", encoding="utf-8")
    bridge.dispatch("workbench/jobs/list", {})
    # Run the real import worker synchronously for deterministic completion.
    monkeypatch.setattr(bridge._personal.executor, "submit", lambda run, *args: run(*args))
    started = bridge.dispatch("workbench/jobs/start", {
        "kind": "assets/import", "params": {
            "project_id": project, "paths": [str(source)], "asset_type": "document",
            "type_metadata": {"author": "Researcher", "version": 1, "confidentiality": "internal", "status": "draft"},
        },
    })
    job, = bridge.dispatch("workbench/jobs/list", {"job_id": started["job_id"]})["items"]
    assert job["status"] == "completed"
    imported, = json.loads(job["result_json"])["items"]
    assert imported["status"] == "imported", imported
    asset = imported["asset_id"]
    markers = (asset, str(source))
    public_entry = None
    if tagger == "shared_filename":
        public_source = tmp_path / "public" / filename
        public_source.parent.mkdir()
        public_source.write_text("Public asset content", encoding="utf-8")
        public_asset = service.research.add_asset(
            user_id=service.user_id, project_id=project, name="Public asset",
            asset_type="data", source_path=public_source, storage_mode="managed_copy", legacy_compat=True,
        )
        public_entry = {"path": f"files/projects/{project}/{public_asset}/{filename}"}
        with service.connection_manager.transaction() as conn:
            conn.execute(
                "INSERT INTO background_jobs(id,user_id,kind,status,message,result_json,created_at,updated_at) "
                "VALUES ('r14-public-job',?,'assets/import','completed',?,?,'now','now')",
                (service.user_id, filename, json.dumps({"path": str(public_source), "asset_id": public_asset})),
            )
            conn.execute("UPDATE operation_logs SET reason=? WHERE entity_id=?",
                         (str(public_source), public_asset))
    if tagger != "before_enable":
        vault.enable("test password")
    with service.connection_manager.transaction() as conn:
        updated = conn.execute("UPDATE operation_logs SET reason=? WHERE entity_id=?",
                               (str(source), asset))
        assert updated.rowcount > 0
    old_backup = service.create_backup(scope="research")
    if tagger == "before_enable":
        service.create_backup(scope="full_legacy")
    assert source.name in repr(service.list_backups())
    assert source.name in repr(service.list_operation_logs())

    tag = service.create_tag("life_private")
    if tagger == "mark_life_private":
        service.common.mark_life_private(user_id=service.user_id, entity_type="research_asset", entity_id=asset)
    elif tagger == "tag_entity":
        service.common.tag_entity(tag_id=tag, entity_type="research_asset", entity_id=asset)
    else:
        service.set_entity_tags("research_asset", asset, [tag])
    if tagger == "before_enable":
        vault.enable("test password")
    assert bridge.dispatch("workbench/jobs/list", {"job_id": job["id"]})["items"] == []
    assert asset not in repr(service.list_operation_logs())
    assert asset not in repr(service.list_backups())
    assert any(row["backup_path"] == str(old_backup) for row in service.list_backups())

    # Simulate stale records from an older writer after the normal scrub.
    with service.connection_manager.transaction() as conn:
        conn.execute(
            "INSERT INTO background_jobs(id,user_id,kind,status,message,created_at,updated_at) "
            "VALUES ('r13-job',?,'assets/import','completed',?,'now','now')",
            (service.user_id, f"Imported {source}"),
        )
        entries = [{"path": f"files/projects/{project}/{asset}/{source.name}"},
                   {"path": "database/youth_research.sqlite3"}]
        if public_entry:
            entries.append(public_entry)
        conn.execute("UPDATE backup_records SET manifest_json=? WHERE backup_path=?",
                     (json.dumps({"entries": entries}), str(old_backup)))
        conn.execute("UPDATE operation_logs SET reason=? WHERE entity_id=?", (str(source), project))
        conn.execute("INSERT INTO global_search_fts(user_id,entity_type,entity_id,title,body) VALUES (?,?,?,?,?)",
                     (service.user_id, "research_project", project, "Stale index", str(source)))
        conn.execute("INSERT INTO research_search_fts(entity_type,entity_id,title,body) VALUES (?,?,?,?)",
                     ("note", project, "Stale index", str(source)))

    vault.lock()
    replies = [bridge.dispatch("workbench/jobs/list", {}),
               bridge.dispatch("workflow_snapshot", {"section": "data"}),
               service.list_backups(), service.list_operation_logs()]
    assert all(marker not in repr(replies) for marker in markers)
    assert "database/youth_research.sqlite3" in repr(service.list_backups())
    if public_entry:
        assert bridge.dispatch("workbench/jobs/list", {"job_id": "r14-public-job"})["items"]
        assert str(public_source) in {row["reason"] for row in service.list_operation_logs()}
        assert public_entry["path"] in repr(service.list_backups())

    database = tmp_path / "r13.sqlite3"
    with ZipFile(service.create_backup(scope="research")) as archive:
        for name in archive.namelist():
            data = archive.read(name)
            for marker in markers:
                assert marker not in name
                assert marker.encode() not in data, (name, marker)
        database.write_bytes(archive.read("database/youth_research.sqlite3"))
    with closing(sqlite3.connect(database)) as conn:
        for table in ("backup_records", "operation_logs", "background_jobs",
                      "global_search_fts", "research_search_fts"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            assert all(marker not in repr(rows) for marker in markers), table
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        if public_entry:
            assert conn.execute("SELECT message FROM background_jobs WHERE id='r14-public-job'").fetchone() == ("data.csv",)
            assert conn.execute("SELECT 1 FROM operation_logs WHERE reason=?", (str(public_source),)).fetchone()
            assert any(public_entry in json.loads(raw)["entries"] for (raw,) in conn.execute(
                "SELECT manifest_json FROM backup_records WHERE manifest_json IS NOT NULL"
            ))

@pytest.mark.parametrize("classified", ["reading_note", "literature_item"])
@pytest.mark.parametrize("enable_first", [False, True])
def test_r15_private_draft_isolation(vault_bridge, tmp_path, classified, enable_first):
    import json
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    from zipfile import ZipFile

    from youth_research.application.life_vault_service import LifeVaultLockedError

    bridge = vault_bridge
    service = bridge.service
    vault = service.life_vault
    literature = service.create_literature({"title": "Reader draft source", "read_status": "queued", "priority": "medium"})
    note = service.save_literature_note(literature_id=literature, title="Note", markdown_text="Saved")
    identity = note if classified == "reading_note" else literature
    if enable_first:
        vault.enable("test password")
    marker = "PrivateDraftSecretMarker"
    params = {"literature_id": literature, "note_id": note, "payload": {"text": marker}}
    assert bridge.dispatch("workbench/reader/draft", params)["revision"] == 1
    drafts = vault.base_dir / "settings" / "reader-drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    journal = drafts / "pending.json.next"
    journal.write_text(json.dumps({"literature_id": literature, "payload": {"note_id": note, "text": marker}}))
    service.set_entity_tags(classified, identity, [service.create_tag("life_private")])
    if not enable_first:
        with ZipFile(service.create_backup(scope="research")) as archive:
            assert all(marker.encode() not in archive.read(name) for name in archive.namelist())
        vault.enable("test password")
    assert not journal.exists()
    assert bridge.dispatch("workbench/reader/draft", params)["persisted"] is False
    journal.write_text(marker)
    vault.lock()
    assert not list(drafts.iterdir())
    with pytest.raises(LifeVaultLockedError):
        bridge.dispatch("workbench/reader/draft", params)
    database = Path(service.connection_manager.database_path)
    assert marker.encode() not in database.read_bytes()
    for suffix in ("-wal", "-shm"):
        sidecar = database.with_name(database.name + suffix)
        if sidecar.exists():
            assert marker.encode() not in sidecar.read_bytes()
    with ZipFile(service.create_backup(scope="research")) as archive:
        assert all("reader-drafts" not in name for name in archive.namelist())
        assert all(marker.encode() not in archive.read(name) for name in archive.namelist())
        snapshot = tmp_path / "r15-research.sqlite3"
        snapshot.write_bytes(archive.read("database/youth_research.sqlite3"))
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("SELECT * FROM reader_drafts WHERE note_key=?", (note,)).fetchall() == []
        assert all(marker not in sql for sql in conn.iterdump())


def test_r15_attachment_manifest_uses_archive_relative_paths(vault_bridge, tmp_path):
    from pathlib import Path
    from zipfile import ZipFile

    service = vault_bridge.service
    vault = service.life_vault
    private_source = tmp_path / "salary-2026.txt"
    public_source = tmp_path / "data.csv"
    private_source.write_text("Private salary")
    public_source.write_text("Public data")
    attachment = service.add_attachment(private_source, managed_copy=True)
    service.add_attachment(public_source, managed_copy=True)
    managed = next(row["managed_path"] for row in service.list_attachments() if row["id"] == attachment)
    private_entry = "files/" + Path(managed).relative_to(vault.base_dir).as_posix()
    vault.enable("test password")
    with ZipFile(service.create_backup(scope="research")) as archive:
        assert private_entry in archive.namelist()
    service.set_entity_tags("attachment", attachment, [service.create_tag("life_private")])
    with service.connection_manager.read_connection() as conn:
        manifests = [row[0] for row in conn.execute("SELECT manifest_json FROM backup_records")]
        manifests = repr(manifests)
        assert private_entry not in manifests
        assert "data.csv" in manifests
    vault.lock()
    with ZipFile(service.create_backup(scope="research")) as archive:
        assert any(name.endswith("data.csv") for name in archive.namelist())
        for name in archive.namelist():
            assert private_entry != name
            assert private_entry.encode() not in archive.read(name)


def test_r15_locked_bibliography_and_backup_scope(vault_bridge):
    from pathlib import Path

    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    doi = "10.1234/r15-private"
    private = service.create_literature({"title": "Private article", "doi": doi, "read_status": "queued", "priority": "medium"})
    service.set_entity_tags("literature_item", private, [service.create_tag("life_private")])
    service.life_vault.enable("test password", lock_after_enable=True)
    result = bridge.dispatch("workbench/reader/bibliography", {
        "format": "bibtex", "content": f"@article{{r15, title={{Imported article}}, doi={{{doi}}}}}",
    })
    assert private not in result["duplicates"]
    assert result == {"duplicates": [], "imported": []}
    assert Path(bridge.dispatch("profiles/backup", {"confirmed": True, "_operation_id": "op-default"})["path"]).is_file()
    assert Path(bridge.dispatch("profiles/backup", {"confirmed": True, "scope": "research"})["path"]).is_file()
    with pytest.raises(ValidationError, match="^Invalid backup scope$"):
        bridge.dispatch("profiles/backup", {"confirmed": True, "scope": "invalid"})
    for params in ({"confirmed": True, "extra": True},
                   {"confirmed": True, "unexpected": 1},
                   {"confirmed": 1, "scope": "research"}):
        with pytest.raises(ValueError):
            bridge.dispatch("profiles/backup", params)


def test_r16_startup_purges_draft_journals(vault_bridge):
    from youth_research.application.life_vault_service import LifeVaultService

    vault = vault_bridge.service.life_vault
    vault.enable("test password", lock_after_enable=True)
    drafts = vault.base_dir / "settings" / "reader-drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    (drafts / "draft.json").write_text(
        '{"literature_id":"lit","payload":{"note_id":"note","text":"STARTUPMARKER"}}',
        encoding="utf-8",
    )
    (drafts / "draft.json.next").write_text('{"text":"STARTUPMARKER', encoding="utf-8")
    reopened = LifeVaultService(vault.base_connection_manager, vault.user_id)
    assert reopened.status()["locked"]
    assert list(drafts.iterdir()) == []


def test_r16_locked_identifier_import(vault_bridge):
    from youth_research.application.task_calendar_service import ValidationError

    bridge = vault_bridge
    service = bridge.service
    private_doi = "10.1234/r16-private"
    public_doi = "10.1234/r16-public"
    metadata = {"read_status": "queued", "priority": "medium"}
    private = service.create_literature(dict(
        metadata, title="Private", doi=private_doi, url="https://arxiv.org/abs/2601.12345v1",
    ))
    public = service.create_literature(dict(metadata, title="Public", doi=public_doi))
    service.set_entity_tags("literature_item", private, [service.create_tag("life_private")])
    service.life_vault.enable("test password", lock_after_enable=True)

    def import_item(identifier, action):
        return bridge.dispatch("workbench/reader/import_identifier", {
            "identifier": identifier, "values": {"title": "Imported"}, "duplicate_action": action,
        })

    for identifier in (private_doi, "arXiv:2601.12345v2"):
        for action in ("reuse", "reject", "create"):
            with pytest.raises(ValidationError, match="^该文献标识符不可用或受当前访问域限制，无法导入$") as error:
                import_item(identifier, action)
            assert private not in str(error.value)
        lookup = bridge.dispatch("workbench/reader/lookup_identifier", {"identifier": identifier})
        assert lookup["duplicate_candidates"] == []
        assert private not in repr(lookup)
    assert import_item(public_doi, "reuse") == {"literature_id": public, "reused": True}
    with pytest.raises(ValidationError, match="已存在"):
        import_item(public_doi, "reject")
    created = import_item(public_doi, "create")
    assert not created["reused"]
    assert created["literature_id"] not in {private, public}


def test_r16_bridge_rejects_life_profile_backup(vault_bridge, monkeypatch):
    from youth_research.application.task_calendar_service import ValidationError

    def unexpected_backup(**kwargs):
        pytest.fail("Invalid scope reached the backup service")

    monkeypatch.setattr(vault_bridge.service, "create_backup", unexpected_backup)
    with pytest.raises(ValidationError, match="^Invalid backup scope$"):
        vault_bridge.dispatch("profiles/backup", {"confirmed": True, "scope": "life"})


def test_r16_reader_search_paginates_vault_notes(vault_bridge):
    bridge = vault_bridge
    service = bridge.service
    vault = service.life_vault
    literature = service.create_literature({
        "title": "Search source", "read_status": "queued", "priority": "medium",
    })
    marker = "ReaderSearchR16"
    public = service.save_literature_note(literature_id=literature, title="Public", markdown_text=marker)
    private = service.save_literature_note(literature_id=literature, title="Private", markdown_text=marker)
    service.set_entity_tags("reading_note", private, [service.create_tag("life_private")])
    assert vault.enable("test password")["unlocked"]
    with vault.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT 1 FROM main.reading_notes WHERE id=?", (private,)).fetchone()

    def search(offset=0):
        return bridge.dispatch("workbench/reader/search", {"query": marker, "limit": 1, "offset": offset})

    first, second = search(), search(1)
    assert first["total"] == second["total"] == 2
    assert {first["items"][0]["entity_id"], second["items"][0]["entity_id"]} == {public, private}
    assert search(2)["items"] == []
    vault.lock()
    locked = search()
    assert locked["total"] == 1
    assert locked["items"][0]["entity_id"] == public


def test_r17_real_bridge_envelope_and_resilient_status_cleanup(vault_bridge, tmp_path, monkeypatch):
    import io
    import json
    from pathlib import Path
    from youth_research import flutter_bridge

    bridge = vault_bridge
    token = bridge.session_token
    tag_id = bridge.service.create_tag("r17-tag")
    assert bridge.dispatch("workbench/rename_tag", {
        "tag_id": tag_id, "name": "r17-renamed", "_operation_id": "op-rename", "_archive_token": token,
    })["name"] == "r17-renamed"
    assert bridge.dispatch("workbench/update_tag", {
        "tag_id": tag_id, "changes": {"name": "r17-updated"}, "_operation_id": "op-update", "_archive_token": token,
    }) is None
    assert any(row["id"] == tag_id and row["name"] == "r17-updated" for row in bridge.service.list_tags())

    status0 = bridge.dispatch("life_vault/status", {"_operation_id": "op-status-0", "_archive_token": token})
    assert status0["enabled"] is False
    enabled = bridge.dispatch("life_vault/enable", {
        "passphrase": "test password", "auto_lock_minutes": 15, "sync_enabled": False,
        "_operation_id": "op-enable", "_archive_token": token,
    })
    assert enabled["unlocked"] is True and enabled["recovery_code"]
    assert bridge.dispatch("life_vault/settings", {
        "auto_lock_minutes": 20, "sync_enabled": True, "sync_confirmed": True,
        "_operation_id": "op-settings", "_archive_token": token,
    })["auto_lock_minutes"] == 20
    locked = bridge.dispatch("life_vault/lock", {"_operation_id": "op-lock", "_archive_token": token})
    assert locked["locked"] is True
    unlocked = bridge.dispatch("life_vault/unlock", {
        "passphrase": "test password", "_operation_id": "op-unlock", "_archive_token": token,
    })
    assert unlocked["unlocked"] is True
    changed = bridge.dispatch("life_vault/change_passphrase", {
        "credential": "test password", "new_passphrase": "next password",
        "_operation_id": "op-chpass", "_archive_token": token,
    })
    assert changed["unlocked"] is True
    backup_path = tmp_path / "r17-life-backup.zip"
    backup_res = bridge.dispatch("life_vault/backup", {
        "confirmed": True, "output_path": str(backup_path),
        "_operation_id": "op-life-backup", "_archive_token": token,
    })
    assert Path(backup_res["path"]).is_file()
    restore_res = bridge.dispatch("life_vault/restore", {
        "confirmed": True, "backup_path": str(backup_path), "credential": "next password",
        "_operation_id": "op-life-restore", "_archive_token": token,
    })
    assert restore_res["locked"] is True
    assert bridge.dispatch("life_vault/unlock", {
        "passphrase": "next password", "_operation_id": "op-unlock-after-restore", "_archive_token": token,
    })["unlocked"] is True

    # Preserve _operation_id idempotency on workbench creation routes.
    p1 = bridge.dispatch("create_project", {
        "name": "Idem Project", "_operation_id": "op-idem-proj", "_archive_token": token,
    })
    p2 = bridge.dispatch("create_project", {
        "name": "Idem Project", "_operation_id": "op-idem-proj", "_archive_token": token,
    })
    assert p1["project_id"] == p2["project_id"]
    wb_src = tmp_path / "wb-idem.txt"
    wb_src.write_text("idem", encoding="utf-8")
    wb1 = bridge.dispatch("workbench/assets/create", {
        "project_id": p1["project_id"], "name": "wb-idem-asset", "asset_type": "other",
        "classification_reason": "r17 idempotency test", "source_path": str(wb_src), "managed_copy": True,
        "_operation_id": "op-wb-idem", "_archive_token": token,
    })
    wb2 = bridge.dispatch("workbench/assets/create", {
        "project_id": p1["project_id"], "name": "wb-idem-asset", "asset_type": "other",
        "classification_reason": "r17 idempotency test", "source_path": str(wb_src), "managed_copy": True,
        "_operation_id": "op-wb-idem", "_archive_token": token,
    })
    assert wb1["asset_id"] == wb2["asset_id"]

    # Resilient journal cleanup in status(): ignore directories and track PermissionError files for retry.
    drafts = bridge.service.life_vault.base_dir / "settings" / "reader-drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    sub_dir = drafts / "locked.json"
    sub_dir.mkdir(exist_ok=True)
    stuck = drafts / "stuck.json"
    stuck.write_text('{"text":"STUCKMARKER"}', encoding="utf-8")
    real_unlink = Path.unlink

    def selective_unlink(self_path, missing_ok=False):
        if Path(self_path).name == "stuck.json":
            raise PermissionError("locked in use")
        return real_unlink(self_path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", selective_unlink)
    resilient = bridge.dispatch("life_vault/status", {"_operation_id": "op-resilient", "_archive_token": token})
    assert resilient["enabled"] is True
    assert resilient["cleanup_pending"] is True
    assert "plaintext_unlink_failed" in resilient["cleanup_warnings"]
    assert stuck.resolve() in bridge.service.life_vault.pending_plaintext_paths()
    assert sub_dir.is_dir()

    monkeypatch.undo()
    retried = bridge.dispatch("life_vault/retry_cleanup", {"_operation_id": "op-retry", "_archive_token": token})
    assert retried["cleanup_pending"] is False
    assert not stuck.exists()

    # Exercise stdio JSON-RPC line loop with real request envelope keys.
    requests = "\n".join([
        json.dumps({"id": 1, "method": "life_vault/status", "params": {"_operation_id": "op-rpc-1", "_archive_token": token}}),
        json.dumps({"id": 2, "method": "profiles/backup", "params": {"confirmed": True, "_operation_id": "op-rpc-2", "_archive_token": token}}),
    ]) + "\n"
    out_buf = io.StringIO()
    monkeypatch.setattr(flutter_bridge, "Bridge", lambda: bridge)
    monkeypatch.setattr(flutter_bridge.sys, "stdin", io.StringIO(requests))
    monkeypatch.setattr(flutter_bridge.sys, "stdout", out_buf)
    bridge.service.life_vault.unlock("next password")
    assert flutter_bridge.main() == 0
    responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
    assert len(responses) == 2
    assert responses[0]["ok"] is True and responses[0]["result"]["enabled"] is True
    assert responses[1]["ok"] is True and Path(responses[1]["result"]["path"]).is_file()
