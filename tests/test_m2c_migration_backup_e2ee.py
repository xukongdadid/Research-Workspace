from contextlib import closing
import sqlite3

import pytest

from test_m2a_security_org_rbac import add_user, authenticated_pair, security
from test_m1c_life_vault import vault_bridge
from youth_research.infrastructure.database.migration_runner import MigrationRunner


def test_migration_and_local_backup_use_authenticated_bridge(authenticated_pair, tmp_path):
    from youth_research.application.auth_security_service import AuthorizationError

    bridge, _, _, (alice, bob) = authenticated_pair
    target = bridge.dispatch("create_project", {**alice, "name": "Migration target"})["project_id"]
    preview = bridge.dispatch("migration/preview", {**alice, "target_project_id": target})
    assert preview["items"] == []
    with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
        bridge.dispatch("migration/preview", {**bob, "target_project_id": target})
    with bridge.service.connection_manager.transaction() as conn:
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,managed_path,created_at,updated_at)
            SELECT 'remote-asset',user_id,id,'Remote blob','document','server_storage/remote.bin',
                   created_at,updated_at FROM research_projects WHERE id=?""", (target,))
    options = {"domain": "research_local", "passphrase": "local backup test"}
    backup_id = bridge.dispatch("ops/backup_create", {**alice, **options})["backup_id"]
    with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
        bridge.dispatch("ops/recovery_drill", {**bob, **options, "backup_id": backup_id})
    assert bridge.dispatch("ops/recovery_drill", {**alice, **options, "backup_id": backup_id})["status"] == "passed"

    from hashlib import sha256
    from io import BytesIO
    from pathlib import Path
    from zipfile import ZipFile
    from youth_research.application import research_backup
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm

    db = bridge.service.connection_manager
    with db.read_connection() as conn:
        path = Path(conn.execute("SELECT backup_path FROM backup_records WHERE id=?", (backup_id,)).fetchone()[0])
        other_user = tuple(conn.execute(
            "SELECT u.* FROM users u WHERE NOT EXISTS "
            "(SELECT 1 FROM research_projects p WHERE p.id=? AND p.user_id=u.id)", (target,)
        ).fetchone())
    raw = path.read_bytes()
    archive_key = research_backup._key(options["passphrase"], raw[:16])
    with ZipFile(BytesIO(decrypt_aes_gcm(archive_key, raw[16:], b"research_local"))) as archive:
        assert set(archive.namelist()) == {"manifest.json", "research.sqlite3"}
        snapshot = tmp_path / "local.sqlite3"
        snapshot.write_bytes(archive.read("research.sqlite3"))
    with closing(sqlite3.connect(snapshot)) as restored:
        assert restored.execute("SELECT id FROM research_projects").fetchall() == [(target,)]
        assert restored.execute("SELECT count(*) FROM users").fetchone()[0] == 1
        assert not restored.execute("SELECT id FROM research_assets WHERE id='remote-asset'").fetchone()
        assert not restored.execute("SELECT 1 FROM sqlite_master WHERE name='accounts'").fetchone()
        restored.execute("INSERT INTO users VALUES (" + ",".join("?" for _ in other_user) + ")", other_user)
        restored.execute("""INSERT INTO papers(id,user_id,title,created_at,updated_at)
            VALUES ('foreign-paper',?,'Other user paper','2026','2026')""", (other_user[0],))
        restored.commit()
    tampered = research_backup._pack({"research.sqlite3": snapshot.read_bytes()},
                                    "research_local", "1.20.0", options["passphrase"])
    path.write_bytes(tampered)
    with db.transaction() as conn:
        conn.execute("UPDATE backup_records SET checksum_sha256=? WHERE id=?",
                     (sha256(tampered).hexdigest(), backup_id))
    failed = bridge.dispatch("ops/recovery_drill", {**alice, **options, "backup_id": backup_id})
    assert failed["status"] == "failed" and failed["archive_checksum_ok"]
    assert failed["rbac_smoke_ok"] is False



def test_research_backup_drill_and_wrong_passphrase(security, tmp_path, monkeypatch):
    from base64 import b32decode
    from hashlib import sha256
    from io import BytesIO
    import json
    from pathlib import Path
    from zipfile import ZipFile

    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application import research_backup
    from youth_research.application.auth_security_service import AuthorizationError, totp
    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm, encrypt_aes_gcm

    db, auth, clock = security
    admin = add_user(db, auth, "backup-admin", "admin")
    student = add_user(db, auth, "backup-student", "student")
    advisor = add_user(db, auth, "backup-advisor", "advisor", scope_type="project", scope_id="advisor-project")
    service = MigrationBackupE2eeService(auth)
    tokens = {}
    for actor, name in ((admin, "backup-admin"), (student, "backup-student")):
        auth.provision(actor, PASSWORD, force_change=False)
        tokens[actor] = auth.login(name, PASSWORD)["auth_token"]
    secret = b32decode(auth.mfa_setup(tokens[admin])["manual_key"])
    auth.mfa_verify(tokens[admin], totp(secret, int(clock[0].timestamp()) // 30))
    blob = tmp_path / "research.pdf"
    blob.write_bytes(b"synthetic research blob")
    key = tmp_path / "private" / "secret.dpapi"
    key.parent.mkdir(exist_ok=True)
    key.write_bytes(b"synthetic credential")
    external = tmp_path.parent / f"{tmp_path.name}-external.pdf"
    external.write_bytes(b"outside archive reference fixture")
    with db.transaction() as conn:
        stamp = auth.stamp()
        conn.execute("""INSERT INTO org_units(id,name,tier_level,created_at,updated_at)
            VALUES ('backup-unit','Research unit',1,?,?)""", (stamp, stamp))
        conn.execute("""INSERT INTO research_projects(id,user_id,name,created_at,updated_at)
            VALUES ('advisor-project',?,'Advised research',?,?)""", (student, stamp, stamp))
        conn.execute("""INSERT INTO guidance_relations
            (id,org_unit_id,mentor_id,student_id,relation_role,project_id,valid_from,created_by)
            VALUES ('backup-guidance','backup-unit',?,?,'primary_advisor','advisor-project',?,?)""",
                     (advisor, student, stamp, advisor))
        conn.execute("""INSERT INTO research_assets(id,user_id,project_id,name,asset_type,created_at,updated_at)
            VALUES ('private-research-asset',?,'advisor-project','Private research asset','document',?,?)""", (student, stamp, stamp))
        conn.execute("""INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
            VALUES ('private-research-version','private-research-asset','v1',?,?)""", (stamp, student))
        conn.execute("""INSERT INTO literature_items(id,user_id,title,local_path,created_at,updated_at)
            VALUES ('l1',?,'Private research',?,?,?)""", (student, blob.name, auth.stamp(), auth.stamp()))
        conn.execute("""INSERT INTO literature_items(id,user_id,title,local_path,created_at,updated_at)
            VALUES ('outside',?,'External paper',?,?,?)""", (student, str(external), stamp, stamp))
        conn.execute("""INSERT INTO literature_files
            (id,literature_id,storage_mode,original_path,created_at,updated_at)
            VALUES ('outside-file','outside','reference',?,?,?)""", (str(external), stamp, stamp))
        conn.execute("""INSERT INTO accounts
            (id,user_id,name,account_type,balance_cents,is_cash_account,is_credit_account,created_at,updated_at)
            VALUES ('a',?,'Synthetic life account','cash',471993,1,0,?,?)""",
                     (student, auth.stamp(), auth.stamp()))

    def call(action, actor=admin, **params):
        return service.dispatch("ops/" + action, tokens[actor], actor,
                                dict(domain="research_server", **params), "backup-test")

    with pytest.raises(AuthorizationError):
        call("backup_create", actor=student, passphrase=PASSWORD)
    backup = call("backup_create", passphrase=PASSWORD)
    report = call("recovery_drill", backup_id=backup["backup_id"], passphrase=PASSWORD)
    assert report["status"] == "passed"
    assert report["db_integrity_ok"] and report["foreign_key_ok"] and report["rbac_smoke_ok"]
    assert report["files_checked"] == 2 and report["files_mismatch"] == 0
    assert report["schema_version"] == "1.20.0"
    with monkeypatch.context() as patch:
        patch.setattr(research_backup.AuthorizationPolicy, "require_content", lambda *args, **kwargs: None)
        permissive = call("recovery_drill", backup_id=backup["backup_id"], passphrase=PASSWORD)
        assert permissive["status"] == "failed"
        assert permissive["rbac_smoke_ok"] is False
    real_scope = research_backup.AuthorizationPolicy.literature_scope

    def faulty_visibility(policy, conn, actor, owner, project):
        scope, args = real_scope(policy, conn, actor, owner, project)
        return scope.replace(" AND li.visibility_level='L2'", ""), args

    with monkeypatch.context() as patch:
        patch.setattr(research_backup.AuthorizationPolicy, "literature_scope", faulty_visibility)
        permissive = call("recovery_drill", backup_id=backup["backup_id"], passphrase=PASSWORD)
        assert permissive["status"] == "failed" and permissive["rbac_smoke_ok"] is False
    failed = call("recovery_drill", backup_id=backup["backup_id"], passphrase="wrong")
    assert failed["status"] == "failed"
    assert call("drill_reports")["reports"][0] == failed
    with db.read_connection() as conn:
        path = Path(conn.execute("SELECT backup_path FROM backup_records WHERE id=?",
                                 (backup["backup_id"],)).fetchone()[0])
    encrypted = path.read_bytes()
    salt = encrypted[:16]
    domain = b"research_server"
    encryption_key = research_backup._key(PASSWORD, salt)
    archive_bytes = decrypt_aes_gcm(encryption_key, encrypted[16:], domain)
    with ZipFile(BytesIO(archive_bytes)) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    snapshot = tmp_path / "server.sqlite3"
    snapshot.write_bytes(entries["research.sqlite3"])
    with closing(sqlite3.connect(snapshot)) as restored:
        assert restored.execute("SELECT user_id FROM literature_items WHERE id='l1'").fetchone() == (student,)
        assert not restored.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN ('accounts','life_vault_configs','e2ee_life_envelopes')"
        ).fetchone()
    assert all(b"Synthetic life account" not in data and b"synthetic credential" not in data
               for data in entries.values())
    manifest = json.loads(entries["manifest.json"])
    blob_name = next(name for name in entries if name.startswith("blobs/"))
    for victim in (blob_name, "research.sqlite3"):
        damaged = dict(entries)
        damaged[victim] = b"corrupt payload"
        if victim == "research.sqlite3":
            manifest["files"][victim] = sha256(damaged[victim]).hexdigest()
            damaged["manifest.json"] = json.dumps(manifest).encode()
        output = BytesIO()
        with ZipFile(output, "w") as archive:
            for name, content in damaged.items():
                archive.writestr(name, content)
        tampered = salt + encrypt_aes_gcm(encryption_key, output.getvalue(), domain)
        path.write_bytes(tampered)
        with db.transaction() as conn:
            conn.execute("UPDATE backup_records SET checksum_sha256=? WHERE id=?",
                         (sha256(tampered).hexdigest(), backup["backup_id"]))
        failure = call("recovery_drill", backup_id=backup["backup_id"], passphrase=PASSWORD)
        assert failure["status"] == "failed" and failure["archive_checksum_ok"]
        if victim == blob_name:
            assert failure["files_mismatch"] == 1
        else:
            assert not failure["db_integrity_ok"]
    assert blob.read_bytes() == b"synthetic research blob"
    assert key.read_bytes() == b"synthetic credential"
    with db.read_connection() as conn:
        assert conn.execute("SELECT balance_cents FROM accounts WHERE id='a'").fetchone()[0] == 471993


@pytest.mark.parametrize(("decision", "action", "links"), [
    ("keep_local", "updated", 1),
    ("use_server", "skipped_conflict", 1),
    ("create_copy", "kept_copy", 2),
    ("skip", "skipped_conflict", 1),
])
def test_selective_migration_reconciles_and_replays(security, decision, action, links, tmp_path, monkeypatch):
    from hashlib import sha256
    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application.auth_security_service import AuthorizationError
    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService

    db, auth, _ = security
    actor = add_user(db, auth, "migration-owner", "student")
    auth.provision(actor, PASSWORD, force_change=False)
    token = auth.login("migration-owner", PASSWORD)["auth_token"]
    service = MigrationBackupE2eeService(auth, archive_root=tmp_path)
    managed = tmp_path / "managed.pdf"
    managed.write_bytes(b"synthetic managed PDF")
    digest = sha256(managed.read_bytes()).hexdigest()
    stamp = auth.stamp()
    other = add_user(db, auth, "other-migration-member")
    with db.transaction() as conn:
        conn.execute("INSERT INTO research_projects(id,user_id,name,created_at,updated_at) VALUES (?,?,?,?,?)",
                     ("target", actor, "Target", stamp, stamp))
        conn.execute("""INSERT INTO literature_items
            (id,user_id,title,abstract,visibility_level,created_at,updated_at) VALUES (?,?,?,?,'L2',?,?)""",
                     ("lit", actor, "Shared literature", "local notes", stamp, stamp))
        conn.execute("""INSERT INTO literature_items
            (id,user_id,title,abstract,visibility_level,created_at,updated_at) VALUES (?,?,?,?,'L2',?,?)""",
                     ("existing", actor, "Shared literature", "server notes", stamp, stamp))
        conn.execute("""INSERT INTO research_projects(id,user_id,name,created_at,updated_at)
            VALUES ('source',?,'Source',?,?)""", (actor, stamp, stamp))
        conn.execute("UPDATE literature_items SET last_read_project_id='source' WHERE id='lit'")
        conn.execute("""INSERT INTO literature_items
            (id,user_id,title,visibility_level,created_at,updated_at)
            VALUES ('other-lit',?,'Shared literature','L2',?,?)""", (other, stamp, stamp))
        conn.execute("""INSERT INTO literature_project_links(id,literature_id,project_id,created_at)
            VALUES ('other-link','other-lit','target',?)""", (stamp,))
        conn.execute("""INSERT INTO project_memberships
            (id,project_id,user_id,project_role,granted_by,valid_from,created_at)
            VALUES ('other-member','target',?,'student',?,?,?)""", (other, actor, stamp, stamp))
        conn.execute("""INSERT INTO literature_files
            (id,literature_id,storage_mode,managed_path,current_checksum_sha256,created_at,updated_at)
            VALUES ('managed','lit','managed_copy',?,?,?,?)""", (str(managed), digest, stamp, stamp))
        conn.execute("""INSERT INTO literature_project_links(id,literature_id,project_id,created_at)
            VALUES ('link','existing','target',?)""", (stamp,))
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,original_path,data_classification,created_at,updated_at)
            VALUES ('credential',?,'target','secret credential','document','private/key.dpapi',
                    'public_reference',?,?)""", (actor, stamp, stamp))
        conn.execute("""INSERT INTO accounts
            (id,user_id,name,account_type,balance_cents,is_cash_account,is_credit_account,created_at,updated_at)
            VALUES ('a',?,'Secret household cash','cash',471993,1,0,?,?)""",
                     (actor, stamp, stamp))

    def call(action, **params):
        return service.dispatch("migration/" + action, token, actor, params, "migration-test")

    def proof(action):
        return auth.verify_reauth(token, PASSWORD, action_scope="migration/" + action)["reauth_token"]

    preview = call("preview", target_project_id="target")
    assert preview["excluded_life_count"] >= 2
    secrets = ("secret credential", "key.dpapi", "Secret household cash", "471993")
    assert not any(value in str(preview) for value in secrets)
    conflict = next(item["conflict"] for item in preview["items"] if item["id"] == "lit")
    assert conflict == {"kind": "matching_target", "count": 1,
                        "items": [{"id": "existing", "label": "Shared literature", "version": 1}]}
    args = dict(target_project_id="target", operation_id="op", selected_items=["literature_item:lit"],
                confirm_shareable=True, decisions={"literature_item:lit": decision})
    if decision == "create_copy":
        blob = tmp_path / "server_storage" / "blobs" / digest[:2] / digest
        reauth_token = proof("execute")

        def fail_audit(*_args, **_kwargs):
            assert blob.read_bytes() == managed.read_bytes()
            raise RuntimeError("simulated post-write audit failure")

        with monkeypatch.context() as patch:
            patch.setattr(auth, "_audit", fail_audit)
            with pytest.raises(RuntimeError, match="simulated post-write audit failure"):
                call("execute", **args, reauth_token=reauth_token)
        assert not blob.exists()
        with db.read_connection() as conn:
            assert not conn.execute("SELECT 1 FROM server_storage_objects WHERE sha256=?", (digest,)).fetchone()
            assert not conn.execute("SELECT 1 FROM migration_batches WHERE operation_id='op'").fetchone()

    with pytest.raises(AuthorizationError):
        call("execute", **args)
    if decision == "use_server":
        managed.unlink()
        assert all(item["id"] != "lit" for item in call("preview", target_project_id="target")["items"])
    elif decision == "skip":
        managed.write_bytes(b"corrupted fixture")
    report = call("execute", reauth_token=proof("execute"), **args)
    assert report["checksum_verified_count"] == (0 if decision in {"use_server", "skip"} else 1)
    assert report["items"][0]["sha256"] == (digest if report["checksum_verified_count"] else "")
    assert report["items"][0]["action_taken"] == action
    assert report["items"][-1]["action_taken"] == "excluded_life_private"
    assert call("execute", reauth_token=proof("execute"), **args) == report
    assert call("report", operation_id="op", confirm_shareable=True, reauth_token=proof("report")) == report
    with db.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM migration_batches").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM literature_project_links").fetchone()[0] == links + 1
        if action != "skipped_conflict":
            assert conn.execute("SELECT last_read_project_id FROM literature_items WHERE id=?",
                                (report["items"][0]["target_entity_id"],)).fetchone()[0] is None
        assert conn.execute("SELECT abstract FROM literature_items WHERE id='existing'").fetchone()[0] == (
            "local notes" if decision == "keep_local" else "server notes"
        )
        assert not any(value in str(tuple(row)) for row in conn.execute("SELECT * FROM security_audit_logs")
                       for value in secrets)


@pytest.mark.parametrize("damage", ["missing", "modified", "schema", "research_table", "missing_life_table"])
def test_life_backup_drill_checks_database_and_payload(vault_bridge, tmp_path, damage):
    from pathlib import Path
    from zipfile import ZipFile

    from youth_research.application.life_vault_service import BACKUP_FILES, _checksum_lines

    vault = vault_bridge.service.life_vault
    passphrase = "test backup passphrase"
    vault.enable(passphrase)
    path = Path(vault.create_life_backup(tmp_path / "life.zip", passphrase=passphrase)["path"])
    before = vault.vault_path.read_bytes()
    clean = vault.verify_life_backup(path, passphrase)
    assert clean["status"] == "passed"
    assert clean["db_integrity_ok"] and clean["foreign_key_ok"]
    assert clean["files_mismatch"] == 0

    with ZipFile(path) as source:
        entries = {name: source.read(name) for name in source.namelist()}
    assert set(entries) == {*BACKUP_FILES, "manifest.json", "checksums.sha256"}
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm, encrypt_aes_gcm, unwrap_key_store
    import json
    from hashlib import sha256

    manifest = json.loads(entries["manifest.json"])
    aad = vault._aad(manifest["key_fingerprint"])
    key = unwrap_key_store(entries[BACKUP_FILES[1]], passphrase, aad=aad)
    with closing(sqlite3.connect(":memory:")) as restored:
        restored.deserialize(decrypt_aes_gcm(key, entries[BACKUP_FILES[0]], aad))
        assert restored.execute("SELECT id FROM users").fetchall() == [(vault.user_id,)]
        assert not restored.execute("SELECT 1 FROM sqlite_master WHERE name='server_storage_objects'").fetchone()
        assert not restored.execute("SELECT 1 FROM sqlite_master WHERE name='research_projects'").fetchone()
        if damage in {"research_table", "missing_life_table"}:
            if damage == "research_table":
                restored.execute("CREATE TABLE research_projects(id TEXT PRIMARY KEY)")
            else:
                restored.execute("DROP TABLE archive_preferences")
            entries[BACKUP_FILES[0]] = encrypt_aes_gcm(key, restored.serialize(), aad)
            for entry in manifest["entries"]:
                entry["sha256"] = sha256(entries[entry["path"]]).hexdigest()
            entries["checksums.sha256"] = _checksum_lines(manifest["entries"]).encode()
            manifest["checksum_sha256"] = sha256(entries["checksums.sha256"]).hexdigest()
    victim = BACKUP_FILES[0]
    if damage == "missing":
        del entries[victim]
    elif damage == "modified":
        entries[victim] += b"modified"
    elif damage == "schema":
        manifest["schema_version"] = "1.18.0"
    entries["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(path, "w") as target:
        for name, content in entries.items():
            target.writestr(name, content)
    failed = vault.verify_life_backup(path, passphrase)
    assert failed["status"] == "failed"
    assert failed["files_mismatch"] == (1 if damage in {"missing", "modified"} else 0)
    if damage in {"research_table", "missing_life_table"}:
        assert failed["db_integrity_ok"] and failed["foreign_key_ok"] and not failed["rbac_smoke_ok"]
    if damage in {"schema", "missing_life_table"}:
        from youth_research.application.auth_security_service import AuthSecurityService
        from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService

        db = vault.base_connection_manager
        service = MigrationBackupE2eeService(AuthSecurityService(db), lambda _: vault)
        with db.transaction() as conn:
            backup_id = conn.execute("SELECT id FROM backup_records WHERE backup_path=?", (str(path),)).fetchone()[0]
            conn.execute("UPDATE backup_records SET checksum_sha256=? WHERE id=?",
                         (sha256(path.read_bytes()).hexdigest(), backup_id))
            report = service.recovery_drill(
                conn, {"id": "test", "user_id": vault.user_id}, "life_local", backup_id, passphrase
            )
        assert report["status"] == "failed" and report["archive_checksum_ok"]
    assert vault.vault_path.read_bytes() == before


def test_migration_019_round_trip_and_append_only_consent(security):
    db, auth, _ = security
    runner = MigrationRunner(db)
    assert runner.current_schema_version() == "1.20.0"
    runner.rollback("020")
    runner.rollback("019")
    assert runner.current_schema_version() == "1.18.0"
    owner = add_user(db, auth, "life-owner")
    assert runner.migrate() == ["019", "020"]
    with db.read_connection() as conn:
        assert conn.execute("SELECT username FROM users WHERE id=?", (owner,)).fetchone()[0] == "life-owner"

    with db.transaction() as conn:
        conn.execute("PRAGMA recursive_triggers=OFF")
        record = ("consent", owner, 1, 1, "a" * 64, auth.stamp())
        conn.execute("INSERT INTO life_sync_consent_records VALUES (?,?,?,?,?,?)", record)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE life_sync_consent_records SET consent_enabled=0")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM life_sync_consent_records")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("INSERT OR REPLACE INTO life_sync_consent_records VALUES (?,?,?,?,?,?)", record)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("INSERT INTO life_sync_consent_records VALUES (?,?,?,?,?,?) "
                         "ON CONFLICT(id) DO UPDATE SET consent_enabled=0", record)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE OR REPLACE life_sync_consent_records SET consent_enabled=0")
        assert conn.execute("SELECT consent_enabled FROM life_sync_consent_records").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

def test_life_sync_requires_consent_and_keeps_envelopes_owner_scoped(security):
    import base64
    import hashlib
    import secrets
    from types import SimpleNamespace

    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application.auth_security_service import AuthorizationError
    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService
    from youth_research.application.task_calendar_service import ValidationError
    from youth_research.infrastructure.crypto.life_vault_crypto import MAGIC, encrypt_aes_gcm

    db, auth, _ = security
    owner = add_user(db, auth, "owner", "student")
    auth.provision(owner, PASSWORD, force_change=False)
    login = auth.login("owner", PASSWORD)
    token = login["auth_token"]
    vault = SimpleNamespace(user_id=owner, require_unlocked=lambda: object())
    service = MigrationBackupE2eeService(
        auth, lambda session_id: vault if session_id == login["session_id"] else None,
    )

    def call(action, **params):
        return service.dispatch("life_sync/" + action, token, owner, params, "test")

    assert call("status")["consent_enabled"] is False
    with pytest.raises(AuthorizationError):
        call("pull_envelopes")
    key = secrets.token_bytes(32)
    consent = dict(consent_enabled=True, e2ee_key_fingerprint=hashlib.sha256(key).hexdigest())
    with pytest.raises(ValidationError):
        call("set_consent", **consent, reauth_token="")
    with pytest.raises(AuthorizationError):
        call("set_consent", **consent, unrecoverable_ack=True, reauth_token="")
    proof = auth.verify_reauth(token, PASSWORD, action_scope="life_sync/set_consent")["reauth_token"]
    vault.user_id = "wrong-owner"
    with pytest.raises(AuthorizationError):
        call("set_consent", **consent, unrecoverable_ack=True, reauth_token=proof)
    vault.user_id = owner
    assert call("set_consent", **consent, unrecoverable_ack=True, reauth_token=proof)["consent_enabled"]

    plaintext = b'{"amount":7654321,"title":"private ledger"}'
    encrypted = encrypt_aes_gcm(key, plaintext)[len(MAGIC):]
    nonce, tag, ciphertext = encrypted[:12], encrypted[12:28], encrypted[28:]

    def b64(data):
        return base64.b64encode(data).decode("ascii")

    envelope = dict(envelope_type="life_record", cipher_nonce_b64=b64(nonce),
                    cipher_blob_b64=b64(ciphertext), auth_tag_b64=b64(tag))
    pushed = call("push_envelope", **envelope)
    with pytest.raises(ValidationError, match="Duplicate AES-GCM nonce"):
        call("push_envelope", **envelope)
    secondary = add_user(db, auth, "secondary", "student")
    auth.provision(secondary, PASSWORD, force_change=False)
    secondary_token = auth.login("secondary", PASSWORD)["auth_token"]
    with pytest.raises(AuthorizationError):
        service.dispatch("life_sync/push_envelope", secondary_token, secondary,
                         {**envelope, "owner_id": owner, "id": pushed["id"]}, "overwrite")
    pulled, = call("pull_envelopes")
    assert pulled["id"] == pushed["id"]
    assert all(pulled[key] == value for key, value in envelope.items())
    with db.read_connection() as conn:
        assert "private ledger" not in "\n".join(conn.iterdump())
    for i, clear in enumerate((
        b" \t" + plaintext + b" \r\n", plaintext, plaintext + b"\x00", plaintext.decode().encode("utf-16-le"),
        plaintext.decode().encode("utf-16-be"), b"p4ss\x1b", b"hello\x0bworld\r\n\t",
        b"\x00" * 16, bytes(range(16)), b"\xff" * 16,
    )):
        with pytest.raises(ValidationError, match="Plaintext is forbidden|Invalid ciphertext field"):
            call("push_envelope", **{**envelope, "cipher_nonce_b64": b64((i + 500).to_bytes(12, "big")),
                                    "cipher_blob_b64": b64(clear)})

    from random import Random

    random = Random(20261220)
    with db.transaction() as conn:
        for i in range(500):
            call_args = {**envelope, "cipher_nonce_b64": b64(i.to_bytes(12, "big")),
                         "cipher_blob_b64": b64(random.randbytes((16, 32, 64, 256)[i % 4]))}
            service.push_envelope(conn, {"user_id": owner}, **call_args)
        for seed in (11, 29, 83):
            service.push_envelope(conn, {"user_id": owner}, **{
                **envelope, "cipher_nonce_b64": b64((700 + seed).to_bytes(12, "big")),
                "cipher_blob_b64": b64(Random(seed).randbytes(16)),
            })
        # GBK is outside the server's documented text-screening scope.
        # Authentication of opaque envelope bytes belongs to the client AEAD.
        legacy_text = "这是一段用于测试的中文文本".encode("gbk")
        assert len(legacy_text) >= 16
        service.push_envelope(conn, {"user_id": owner}, **{
            **envelope, "cipher_nonce_b64": b64((799).to_bytes(12, "big")),
            "cipher_blob_b64": b64(legacy_text),
        })
        assert conn.execute("SELECT count(DISTINCT e2ee_key_fingerprint) "
                            "FROM e2ee_life_envelopes").fetchone()[0] == 1

    for role in ("advisor", "admin", "auditor"):
        other = add_user(db, auth, role, role)
        auth.provision(other, PASSWORD, force_change=False)
        other_token = auth.login(role, PASSWORD)["auth_token"]
        for route in service.ROUTES:
            with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
                service.dispatch(route, other_token, other, {"owner_id": owner}, "test")

@pytest.mark.parametrize("target_classification", ["public_reference", "confidential", "confidential_level"])
def test_migration_uses_parents_already_in_target(authenticated_pair, target_classification):
    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application.task_calendar_service import ValidationError

    bridge, auth, (owner, _), (alice, _) = authenticated_pair
    target = bridge.dispatch("create_project", {**alice, "name": "Target"})["project_id"]
    source = bridge.dispatch("create_project", {**alice, "name": "Source"})["project_id"]
    stamp = auth.stamp()
    with bridge.service.connection_manager.transaction() as conn:
        conn.execute("""INSERT INTO literature_items(id,user_id,title,visibility_level,created_at,updated_at)
            VALUES ('parent-lit',?,'Linked literature','L2',?,?)""", (owner, stamp, stamp))
        conn.execute("""INSERT INTO literature_project_links(id,literature_id,project_id,created_at)
            VALUES ('parent-link','parent-lit',?,?)""", (target, stamp))
        conn.execute("""INSERT INTO reading_notes(id,user_id,literature_id,project_id,note_type,title,created_at,updated_at)
            VALUES ('child-note',?,'parent-lit',?,'project','Project note',?,?)""", (owner, source, stamp, stamp))
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,ownership,visibility_level,data_classification,created_at,updated_at)
            VALUES ('parent-asset',?,?,'Target asset','document','project','L2',?,?,?)""",
                     (owner, target, "public_reference" if target_classification == "confidential_level"
                      else target_classification, stamp, stamp))
        conn.execute("""INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
            VALUES ('child-version','parent-asset',?,?,?)""",
                     ("v2" if target_classification != "public_reference" else "v1", stamp, owner))

        conn.execute("""INSERT INTO reading_notes(id,user_id,literature_id,project_id,note_type,title,created_at,updated_at)
            VALUES ('target-note',?,'parent-lit',?,'project','Existing note',?,?)""", (owner, target, stamp, stamp))
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,ownership,visibility_level,data_classification,created_at,updated_at)
            VALUES ('source-asset',?,?,'Target asset','document','project','L2','public_reference',?,?)""",
                     (owner, source, stamp, stamp))
        conn.execute("""INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
            VALUES ('source-version','source-asset','v2',?,?)""", (stamp, owner))

        other = conn.execute("SELECT id FROM users WHERE id<>? ORDER BY id LIMIT 1", (owner,)).fetchone()[0]
        conn.execute("""INSERT INTO project_memberships
            (id,project_id,user_id,project_role,granted_by,valid_from,created_at)
            VALUES ('second-member',?,?,'student',?,?,?)""", (target, other, owner, stamp, stamp))
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,ownership,visibility_level,data_classification,created_at,updated_at)
            VALUES ('other-asset',?,?,'Target asset','document','project','L2','public_reference',?,?)""",
                     (other, target, stamp, stamp))
        conn.execute("""INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
            VALUES ('other-version','other-asset','v2',?,?)""", (stamp, other))
        conn.execute("""INSERT INTO literature_items(id,user_id,title,visibility_level,created_at,updated_at)
            VALUES ('other-parent-lit',?,'Linked literature','L2',?,?)""", (other, stamp, stamp))
        conn.execute("""INSERT INTO literature_project_links(id,literature_id,project_id,created_at)
            VALUES ('other-parent-link','other-parent-lit',?,?)""", (target, stamp))
        conn.execute("""INSERT INTO reading_notes(id,user_id,literature_id,project_id,note_type,title,created_at,updated_at)
            VALUES ('other-note',?,'other-parent-lit',?,'project','Project note',?,?)""", (other, target, stamp, stamp))

        if target_classification == "confidential_level":
            conn.execute("UPDATE research_assets SET confidentiality_level='confidential' WHERE id='parent-asset'")

    selected = ["reading_note:child-note", "research_asset:source-asset", "asset_version:source-version"]
    preview = bridge.dispatch("migration/preview", {**alice, "target_project_id": target})
    keys = {item["key"] for item in preview["items"]}
    assert set(selected) <= keys
    assert not {"literature_item:parent-lit", "research_asset:parent-asset",
                "reading_note:target-note", "asset_version:child-version"} & keys
    assert all(item["conflict"] is None for item in preview["items"]
               if item["key"] in {selected[0], selected[2]})
    args = {**alice, "target_project_id": target, "operation_id": "existing-parents",
            "selected_items": selected, "confirm_shareable": True}

    def execute(decisions):
        proof = auth.verify_reauth(alice["auth_token"], PASSWORD, action_scope="migration/execute")
        return bridge.dispatch("migration/execute", {**args, **proof, "decisions": decisions})

    if target_classification != "public_reference":
        assert next(item for item in preview["items"] if item["key"] == selected[1])["conflict"] is None
        for key in selected[1:]:
            with pytest.raises(ValidationError, match="exactly one conflict"):
                execute({key: "use_server"})
        with bridge.service.connection_manager.read_connection() as conn:
            assert [row[0] for row in conn.execute(
                "SELECT id FROM asset_versions WHERE asset_id='parent-asset'"
            )] == ["child-version"]
        return

    for child in (selected[0], selected[2]):
        with pytest.raises(ValidationError, match="exactly one conflict"):
            execute({child: "use_server", "research_asset:source-asset": "use_server"})
    report = execute({"research_asset:source-asset": "use_server"})
    assert report["migrated_count"] == 2
    children = {item["entity_type"]: item["target_entity_id"] for item in report["items"]
                if item["action_taken"] == "created"}
    with bridge.service.connection_manager.read_connection() as conn:
        assert tuple(conn.execute("SELECT project_id,literature_id FROM reading_notes WHERE id=?",
                                  (children["reading_note"],)).fetchone()) == (target, "parent-lit")
        assert conn.execute("SELECT asset_id FROM asset_versions WHERE id=?",
                            (children["asset_version"],)).fetchone()[0] == "parent-asset"
        assert conn.execute("SELECT count(*) FROM reading_notes WHERE project_id=?", (target,)).fetchone()[0] == 3
        assert [tuple(row) for row in conn.execute(
            "SELECT id,version_label FROM asset_versions WHERE asset_id='parent-asset' ORDER BY version_label"
        )] == [("child-version", "v1"), (children["asset_version"], "v2")]


@pytest.mark.parametrize("decision,action", [
    (None, "created"), ("keep_local", "updated"), ("use_server", "skipped_conflict"),
    ("create_copy", "kept_copy"), ("skip", "skipped_conflict"),
])
def test_project_migration_conflicts(authenticated_pair, decision, action):
    from test_m2a_security_org_rbac import PASSWORD

    bridge, auth, (owner, _), (alice, _) = authenticated_pair
    target = bridge.dispatch("create_project", {**alice, "name": "Target"})["project_id"]
    source = bridge.dispatch("create_project", {**alice, "name": "Source"})["project_id"]
    stamp = auth.stamp()
    name = "target" if decision else "Source"
    columns = ("name", "background", "research_idea", "scientific_questions",
               "objectives", "technical_route", "current_stage", "updated_at")
    local = (name, "Local background", "Idea", "Questions", "Objectives", "Route", "Stage", "2026-01-01")
    query = f"SELECT {', '.join(columns)}, status FROM research_projects WHERE id=?"
    with auth.db.transaction() as conn:
        assignments = ", ".join(f"{column}=?" for column in columns)
        conn.execute(f"UPDATE research_projects SET {assignments} WHERE id=?", (*local, source))
        conn.execute("UPDATE research_projects SET background='Server background',status='paused' WHERE id=?", (target,))
        original = tuple(conn.execute(query, (target,)).fetchone())
        conn.execute("""INSERT INTO tags(id,user_id,name,created_at,updated_at)
            VALUES ('project-share',?,'research_shareable',?,?)""", (owner, stamp, stamp))
        conn.execute("""INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
            VALUES ('project-share-link','project-share','research_project',?,?)""", (source, stamp))

    key = f"research_project:{source}"
    preview = bridge.dispatch("migration/preview", {**alice, "target_project_id": target})
    conflict = next(item["conflict"] for item in preview["items"] if item["key"] == key)
    if decision:
        assert [item["id"] for item in conflict["items"]] == [target]
    else:
        assert conflict is None
    proof = auth.verify_reauth(alice["auth_token"], PASSWORD, action_scope="migration/execute")
    report = bridge.dispatch("migration/execute", {
        **alice, **proof, "target_project_id": target, "operation_id": "project-conflict",
        "selected_items": [key], "confirm_shareable": True, "decisions": {key: decision} if decision else {},
    })
    item = next(item for item in report["items"] if item["entity_id"] == source)
    assert item["action_taken"] == action
    result = item["target_entity_id"]
    with auth.db.read_connection() as conn:
        assert tuple(conn.execute(query, (target,)).fetchone()) == (
            (*local, "paused") if decision == "keep_local" else original
        )
        if action in {"created", "kept_copy"}:
            assert result not in {source, target}
            copied_name = f"{name} (copy {result[:8]})" if decision else name
            assert tuple(conn.execute(query, (result,)).fetchone()) == (copied_name, *local[1:], "planning")
        else:
            assert result == (None if decision == "skip" else target)


def test_external_references_and_confidential_migration(authenticated_pair, tmp_path):
    from hashlib import sha256
    from io import BytesIO
    from pathlib import Path
    from zipfile import ZipFile

    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application import research_backup
    from youth_research.application.auth_security_service import AuthorizationError
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm

    bridge, auth, (owner, _), (alice, bob) = authenticated_pair
    target = bridge.dispatch("create_project", {**alice, "name": "Target"})["project_id"]
    source = bridge.dispatch("create_project", {**alice, "name": "Source"})["project_id"]
    foreign = bridge.dispatch("create_project", {**bob, "name": "Foreign"})["project_id"]
    pdf, asset = tmp_path / "external.pdf", tmp_path / "external.bin"
    pdf.write_bytes(b"external PDF fixture")
    asset.write_bytes(b"external asset fixture")
    digest = sha256(pdf.read_bytes()).hexdigest()
    db, stamp = auth.db, auth.stamp()
    with db.transaction() as conn:
        conn.execute("""INSERT INTO literature_items
            (id,user_id,title,visibility_level,local_path,last_read_project_id,created_at,updated_at)
            VALUES ('external-lit',?,'External PDF','L2',?,?,?,?)""", (owner, str(pdf), foreign, stamp, stamp))
        conn.execute("""INSERT INTO literature_files
            (id,literature_id,storage_mode,original_path,imported_checksum_sha256,current_checksum_sha256,
             verification_status,last_verified_at,created_at,updated_at)
            VALUES ('external-file','external-lit','reference',?,? ,?,'changed',?,?,?)""",
            (str(pdf), "old", digest, stamp, stamp, stamp))
        conn.executemany("""INSERT INTO literature_items
            (id,user_id,title,local_path,created_at,updated_at) VALUES (?,?,'Stale',?,?,?)""",
            [(identity, owner, str(pdf), stamp, stamp) for identity in ("missing-file", "deleted-file")])
        conn.execute("""INSERT INTO literature_files
            (id,literature_id,storage_mode,original_path,is_deleted,created_at,updated_at)
            VALUES ('deleted-ref','deleted-file','reference',?,1,?,?)""", (str(pdf), stamp, stamp))
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,source_type,original_path,data_classification,created_at,updated_at)
            VALUES ('external-asset',?,?,'External asset','document','local_path',?,'public_reference',?,?)""",
            (owner, source, str(asset), stamp, stamp))
        conn.executemany("""INSERT INTO literature_items
            (id,user_id,title,visibility_level,confidentiality_level,created_at,updated_at)
            VALUES (?,?,'Sensitive PDF','L2',?,?,?)""",
            [(identity, owner, level, stamp, stamp) for identity, level in
             (("secret-lit", "confidential"), ("restricted-lit", "restricted"))])
        conn.execute("""INSERT INTO literature_items(id,user_id,title,local_path,created_at,updated_at)
            VALUES ('reserved-lit',?,'Reserved path',?,?,?)""",
            (owner, str(tmp_path / "private" / "reserved.pdf"), stamp, stamp))
        conn.execute("""INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,visibility_level,ownership,confidentiality_level,
             data_classification,created_at,updated_at)
            VALUES ('secret-asset',?,?,'Secret asset','document','L2','project','confidential',
                    'public_reference',?,?)""", (owner, source, stamp, stamp))
        conn.execute("""INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
            VALUES ('secret-version','secret-asset','v1',?,?)""", (stamp, owner))
        conn.execute("""INSERT INTO reading_notes
            (id,user_id,literature_id,project_id,title,note_type,created_at,updated_at)
            VALUES ('secret-note',?,'secret-lit',?,'Secret note','project',?,?),
                   ('foreign-note',?,'external-lit',?,'Preserved note','project',?,?)""",
            (owner, source, stamp, stamp, owner, foreign, stamp, stamp))

    params = {**alice, "domain": "research_local", "passphrase": PASSWORD}
    backup_id = bridge.dispatch("ops/backup_create", params)["backup_id"]
    with db.read_connection() as conn:
        path = Path(conn.execute("SELECT backup_path FROM backup_records WHERE id=?", (backup_id,)).fetchone()[0])
    raw = path.read_bytes()
    for domain, encrypted in (
        ("research_local", raw),
        ("research_server", research_backup.create(db, tmp_path / "archive", "research_server", owner, PASSWORD)),
    ):
        key = research_backup._key(PASSWORD, encrypted[:16])
        with ZipFile(BytesIO(decrypt_aes_gcm(key, encrypted[16:], domain.encode()))) as archive:
            assert set(archive.namelist()) == {"manifest.json", "research.sqlite3"}
            snapshot = archive.read("research.sqlite3")
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.deserialize(snapshot)
            assert restored.execute("SELECT original_path FROM literature_files").fetchall() == [(None,)]
            assert restored.execute("SELECT original_path FROM research_assets WHERE id='external-asset'").fetchall() == [(None,)]
            assert restored.execute("SELECT local_path FROM literature_items WHERE id IN "
                                    "('missing-file','deleted-file')").fetchall() == [(None,), (None,)]
            assert restored.execute("SELECT 1 FROM literature_items WHERE id='reserved-lit'").fetchone() is None
            if domain == "research_local":
                assert restored.execute("SELECT local_path,last_read_project_id FROM literature_items "
                                        "WHERE id='external-lit'").fetchall() == [(None, None)]
                assert restored.execute("SELECT project_id FROM reading_notes WHERE id='foreign-note'").fetchall() == [(None,)]

    target_params = {**alice, "target_project_id": target}
    selected = {"literature_item:external-lit", "research_asset:external-asset"}
    secrets = {"literature_item:secret-lit", "research_asset:secret-asset",
               "reading_note:secret-note", "asset_version:secret-version", "literature_item:restricted-lit"}
    preview = bridge.dispatch("migration/preview", target_params)
    keys = {item["key"] for item in preview["items"]}
    assert selected <= keys
    assert not secrets & keys

    def execute(keys, operation):
        proof = auth.verify_reauth(alice["auth_token"], PASSWORD, action_scope="migration/execute")
        return bridge.dispatch("migration/execute", {**target_params, **proof, "operation_id": operation,
                               "selected_items": sorted(keys), "confirm_shareable": True})

    for confidential in secrets:
        with pytest.raises(AuthorizationError):
            execute({confidential}, "confidential")
    report = execute(selected, "external")
    assert report["checksum_verified_count"] == 2
    assert {item["classification"] for item in report["items"] if item["status"] == "excluded"} == {
        "confidential", "restricted", "life_private",
    }
    with db.read_connection() as conn:
        assert {row[0] for row in conn.execute(
            "SELECT classification FROM migration_reconciliation_items WHERE batch_id=? AND status='excluded'",
            (report["batch_id"],),
        )} == {"confidential", "restricted", "life_private"}
        migrated = conn.execute("""SELECT managed_path,imported_checksum_sha256,current_checksum_sha256,
            verification_status,last_verified_at FROM literature_files WHERE storage_mode='managed_copy'""").fetchone()
        assert Path(migrated[0]).read_bytes() == pdf.read_bytes()
        assert tuple(migrated)[1:] == (digest, digest, "normal", None)
        managed_asset, = conn.execute("SELECT managed_path FROM research_assets WHERE project_id=?", (target,)).fetchone()
        assert Path(managed_asset).read_bytes() == asset.read_bytes()
    asset.unlink()
    assert "research_asset:external-asset" not in {
        item["key"] for item in bridge.dispatch("migration/preview", target_params)["items"]
    }

def test_live_life_backup_drill(authenticated_pair):
    import json
    from pathlib import Path
    from zipfile import ZipFile

    from youth_research.application.life_vault_service import PRIVATE_FILE_PREFIX

    bridge, auth, _, (alice, _) = authenticated_pair
    passphrase = "life archive regression passphrase"
    bridge.dispatch("life_vault/enable", {**alice, "passphrase": passphrase})
    vault = bridge._actor_bridge.service.life_vault
    vault.write_private_attachment("drill-attachment", b"test private attachment")
    args = {**alice, "domain": "life_local", "passphrase": passphrase}
    backup_id = bridge.dispatch("ops/backup_create", args)["backup_id"]
    args["backup_id"] = backup_id
    assert bridge.dispatch("ops/recovery_drill", args)["status"] == "passed"
    wrong = bridge.dispatch("ops/recovery_drill", {**args, "passphrase": "wrong passphrase"})
    assert wrong["status"] == "failed" and wrong["archive_checksum_ok"]
    with auth.db.read_connection() as conn:
        persisted = conn.execute("SELECT status,report_json FROM backup_drill_reports WHERE id=?",
                                 (wrong["id"],)).fetchone()
        path = Path(conn.execute("SELECT backup_path FROM backup_records WHERE id=?", (backup_id,)).fetchone()[0])
    assert persisted[0] == "failed" and json.loads(persisted[1]) == wrong
    with ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    attachment, = [name for name in entries if name.startswith(PRIVATE_FILE_PREFIX)]
    entries[attachment] += b"tampered"
    with ZipFile(path, "w") as archive:
        for name, raw in entries.items():
            archive.writestr(name, raw)
    tampered = bridge.dispatch("ops/recovery_drill", args)
    assert tampered["status"] == "failed" and tampered["files_mismatch"] >= 1


def test_research_backups_scrub_auxiliary_references(authenticated_pair, tmp_path):
    from base64 import b32decode
    import json
    from pathlib import Path
    from time import time
    from io import BytesIO
    from zipfile import ZipFile

    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application import research_backup
    from youth_research.application.auth_security_service import AuthSecurityService, totp
    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm

    bridge, auth, (owner, _), (alice, _) = authenticated_pair
    project = bridge.dispatch("create_project", {**alice, "name": "Research"})["project_id"]
    marker = "private-marker-7e879a0bde9a"
    private_project = "private-project-81efc628"
    paper = "private-paper-c42af6e2"
    asset = "private-asset-82c9dd09"
    version = "private-version-b7ea697d"
    path = "files/private-data-marker-73a416f1.bin"
    payloads = {name: json.dumps([asset, path, name]) for name in (
        "map-marker-3fb53b", "experiment-marker-a14398", "package-marker-a804e5", "archive-marker-c5a833",
    )}
    stamp = auth.stamp()
    db = auth.db
    archive_root = tmp_path / "archive"
    (archive_root / "attachment.txt").write_bytes(b"research attachment fixture")
    with db.transaction() as conn:
        conn.execute("""INSERT INTO literature_items(id,user_id,title,created_at,updated_at)
            VALUES (?,?,'Private item',?,?)""", (marker, owner, stamp, stamp))
        conn.execute("""INSERT INTO tags(id,user_id,name,created_at,updated_at)
            VALUES ('test-tag',?,'life_private',?,?)""", (owner, stamp, stamp))
        conn.execute("""INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
            VALUES ('test-tag-link','test-tag','literature_item',?,?)""", (marker, stamp))
        conn.execute("""INSERT INTO tags(id,user_id,name,created_at,updated_at)
            VALUES ('research-tag',?,'research_shareable',?,?)""", (owner, stamp, stamp))
        for identity, tag in (("research-attachment", "research-tag"), ("life-attachment", "test-tag")):
            conn.execute("""INSERT INTO attachments
                (id,user_id,display_name,storage_mode,managed_path,created_at,updated_at)
                VALUES (?,?,'Attachment','managed_copy',?,?,?)""",
                (identity, owner, "attachment.txt" if tag == "research-tag" else "life/hidden.txt", stamp, stamp))
            conn.execute("""INSERT INTO attachment_links(id,attachment_id,entity_type,entity_id,created_at)
                VALUES (?,?,'research_project',?,?)""", (identity + "-link", identity, project, stamp))
        conn.execute("""INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
            VALUES ('research-relation','research-tag','research_project',?,?),
                   ('life-relation','test-tag','attachment','life-attachment',?)""", (project, stamp, stamp))
        conn.execute("""INSERT INTO whiteboards(id,user_id,project_id,name,scene_json,created_at,updated_at)
            VALUES ('board',?,?,'Board',?,?,?)""", (owner, project, json.dumps({"refs": [marker]}), stamp, stamp))
        conn.execute("""INSERT INTO knowledge_relations
            (id,user_id,project_id,source_type,source_id,target_type,target_id,relation_type,description,created_at,updated_at)
            VALUES ('relation',?,?,'literature_item',?,'project',?,'related',?,?,?)""",
            (owner, project, marker, project, marker, stamp, stamp))
        conn.execute("""INSERT INTO research_maps(id,user_id,project_id,name,created_at,updated_at)
            VALUES ('map',?,?,'Map',?,?)""", (owner, project, stamp, stamp))
        conn.execute("""INSERT INTO research_nodes
            (id,map_id,node_type,title,body_markdown,linked_entity_id,created_at,updated_at)
            VALUES ('node','map','note','Node',?,?,?,?), ('safe-node','map','note','Safe',NULL,NULL,?,?)""",
            (marker, marker, stamp, stamp, stamp, stamp))
        conn.execute("""INSERT INTO research_edges
            (id,map_id,source_node_id,target_node_id,relation_type,label,created_at,updated_at)
            VALUES ('edge','map','node','safe-node','related',?,?,?)""", (marker, stamp, stamp))
        conn.execute("""INSERT INTO project_shared_notes
            (id,project_id,author_id,title,content_markdown,source_ref_id,created_at,updated_at)
            VALUES ('shared',?,?,'Shared',?,?,?,?)""", (project, owner, marker, marker, stamp, stamp))
        conn.execute("""INSERT INTO project_comments(id,project_id,target_type,target_id,author_id,body_text,created_at)
            VALUES ('comment',?,'shared_note','shared',?,?,?)""", (project, owner, marker, stamp))

        conn.execute('''INSERT INTO research_projects
            (id,user_id,name,created_at,updated_at) VALUES (?,?,'Hidden',?,?)''',
            (private_project, owner, stamp, stamp))
        conn.execute("INSERT INTO papers(id,user_id,title,created_at,updated_at) VALUES (?,?,'Hidden',?,?)",
                     (paper, owner, stamp, stamp))
        conn.execute('''INSERT INTO research_assets
            (id,user_id,project_id,name,asset_type,managed_path,created_at,updated_at)
            VALUES (?,?,?,'Hidden','document',?,?,?)''', (asset, owner, project, path, stamp, stamp))
        conn.execute('''INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
            VALUES (?,?,'v1',?,?)''', (version, asset, stamp, owner))
        conn.executemany('''INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
            VALUES (?,'test-tag',?,?,?)''',
            [(identity + "-tag", kind, identity, stamp) for kind, identity in
             (("research_project", private_project), ("paper", paper), ("research_asset", asset))])
        conn.execute('''INSERT INTO project_memberships
            (id,project_id,user_id,project_role,granted_by,valid_from,created_at)
            VALUES ('membership',?,?,'owner',?,?,?)''', (private_project, owner, owner, stamp, stamp))
        conn.execute("INSERT INTO project_stage_gates VALUES ('gate',?,'from','to',?,'',?)",
                     (private_project, owner, stamp))
        conn.execute("""INSERT INTO org_units(id,name,tier_level,created_at,updated_at)
            VALUES ('snapshot-unit','Research',1,?,?)""", (stamp, stamp))
        conn.execute("""INSERT INTO guidance_relations
            (id,org_unit_id,mentor_id,student_id,relation_role,project_id,valid_from,created_by)
            VALUES ('private-guidance','snapshot-unit',?,?,'primary_advisor',?,?,?)""",
            (owner, owner, private_project, stamp, owner))

        conn.executemany('''INSERT INTO upload_sessions
            (id,user_id,project_id,asset_id,asset_version_id,file_name,expected_size,expected_sha256,
             chunk_size,total_chunks,status,staging_rel_path,created_at,updated_at)
            VALUES (?,?,?,?,?,'fixture',0,'digest',1,1,'in_progress','fixture',?,?)''',
            [(identity, owner, parent, a, v, stamp, stamp) for identity, parent, a, v in
             (("project-upload", private_project, None, None), ("asset-upload", project, asset, version))])
        conn.executemany('''INSERT INTO submission_packages
            (id,project_id,paper_id,submitter_id,round_number,title,change_summary,manifest_json,
             manifest_sha256,status,created_at,updated_at)
            VALUES (?,?,?,?,1,'Package','',?,'digest','frozen',?,?)''',
            [(identity, parent, related_paper, owner, manifest, stamp, stamp)
             for identity, parent, related_paper, manifest in (
                 ("project-package", private_project, None, "{}"), ("paper-package", project, paper, "{}"),
                 ("asset-package", project, None, "{}"), ("manifest-package", project, None, payloads["package-marker-a804e5"]),
                 ("archive-package", project, None, "{}"),
             )])
        conn.execute('''INSERT INTO server_storage_objects
            (id,sha256,size_bytes,storage_rel_path,created_by,created_at)
            VALUES ('private-object','digest',0,'blobs/private-object',?,?)''', (owner, stamp))
        conn.execute('''INSERT INTO submission_package_items
            (id,submission_id,asset_id,asset_version_id,storage_object_id,relative_path,canonical_asset_type,sha256,size_bytes)
            VALUES ('asset-item','asset-package',?,?,'private-object','fixture','document','digest',0)''', (asset, version))
        conn.execute('''INSERT INTO submission_reviews
            (id,submission_id,reviewer_id,reviewer_role,decision,comment_text,created_at)
            VALUES ('paper-review','paper-package',?,'advisor','comment','fixture',?)''', (owner, stamp))
        conn.executemany('''INSERT INTO archive_records
            (id,archive_no,project_id,submission_id,approved_by,archive_dir_path,manifest_json,
             manifest_sha256,archived_at,created_by) VALUES (?,?,?,?,?,'fixture',?,'digest',?,?)''',
            [(identity, identity, parent, package, owner, manifest, stamp, owner)
             for identity, parent, package, manifest in (
                 ("private-archive", private_project, "project-package", "{}"),
                 ("manifest-archive", project, "archive-package", payloads["archive-marker-c5a833"]),
             )])
        conn.execute('''INSERT INTO archive_download_tokens
            (token_hash,archive_id,user_id,expires_at,created_at) VALUES ('fixture','private-archive',?,?,?)''',
            (owner, stamp, stamp))
        conn.execute('''INSERT INTO collaboration_notifications
            (id,recipient_id,project_id,target_type,target_id,title,deep_link,created_at)
            VALUES ('private-notification',?,?,'submission','project-package','fixture','fixture',?)''',
            (owner, private_project, stamp))
        conn.execute("UPDATE research_maps SET official_payload_json=? WHERE id='map'", (payloads["map-marker-3fb53b"],))
        conn.execute('''INSERT INTO experiment_records
            (id,user_id,project_id,name,input_assets_json,output_assets_json,created_at,updated_at)
            VALUES ('experiment',?,?,'Experiment',?,?,?,?)''',
            (owner, project, payloads["experiment-marker-a14398"], payloads["experiment-marker-a14398"], stamp, stamp))

    auth = AuthSecurityService(db, key=bytes(range(32)))
    admin = add_user(db, auth, "snapshot-admin", "admin")
    auth.provision(admin, PASSWORD, force_change=False)
    token = auth.login("snapshot-admin", PASSWORD)["auth_token"]
    secret = b32decode(auth.mfa_setup(token)["manual_key"])
    auth.mfa_verify(token, totp(secret, int(time()) // 30))
    student_token = auth.login("alpha", PASSWORD)["auth_token"]
    service = MigrationBackupE2eeService(auth, archive_root=tmp_path / "archive")
    markers = [value.encode() for value in (marker, private_project, paper, asset, version, path, *payloads)]
    for domain in ("research_local", "research_server"):
        credentials = (token, admin) if domain == "research_server" else (student_token, owner)
        backup = service.dispatch("ops/backup_create", *credentials,
                                  {"domain": domain, "passphrase": PASSWORD}, "privacy-test")
        with db.read_connection() as conn:
            backup_path, = conn.execute("SELECT backup_path FROM backup_records WHERE id=?",
                                        (backup["backup_id"],)).fetchone()
        raw = Path(backup_path).read_bytes()
        key = research_backup._key(PASSWORD, raw[:16])
        with ZipFile(BytesIO(decrypt_aes_gcm(key, raw[16:], domain.encode()))) as archive:
            for name in archive.namelist():
                assert all(secret not in name.encode() and secret not in archive.read(name) for secret in markers)
            with closing(sqlite3.connect(":memory:")) as restored:
                restored.deserialize(archive.read("research.sqlite3"))
                for table, in restored.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                    for row in restored.execute(f'SELECT * FROM "{table}"'):
                        assert all(secret not in (value if isinstance(value, bytes) else str(value).encode())
                                   for value in row for secret in markers)
                assert restored.execute('PRAGMA foreign_key_check').fetchall() == []
                for table, identity in (("attachments", "research-attachment"),
                                        ("attachment_links", "research-attachment-link"),
                                        ("tags", "research-tag"), ("tag_relations", "research-relation")):
                    assert restored.execute(f"SELECT id FROM {table}").fetchall() == [(identity,)]
                blob, = restored.execute("SELECT managed_path FROM attachments").fetchone()
                assert archive.read(blob) == b"research attachment fixture"
                if domain == "research_server":
                    assert restored.execute("SELECT id FROM submission_packages").fetchall() == [("archive-package",)]
                    assert restored.execute("SELECT id FROM archive_records").fetchall() == []
                    assert restored.execute("SELECT id FROM research_nodes").fetchall() == [("safe-node",)]
                    assert restored.execute("SELECT id FROM research_edges").fetchall() == []


def test_applied_019_repairs_legacy_envelope_nonce_index(security):
    from base64 import b64encode
    from random import Random

    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService
    from youth_research.application.task_calendar_service import ValidationError

    nonce = b64encode(bytes(12)).decode()
    ciphertext = b64encode(Random(29).randbytes(16)).decode()
    tag = b64encode(bytes(16)).decode()
    db, auth, _ = security
    owner = add_user(db, auth, "legacy-envelope-owner")
    with db.transaction() as conn:
        conn.execute("ALTER TABLE life_vault_configs DROP COLUMN vault_schema_version")
        conn.execute("INSERT INTO life_vault_configs(user_id,created_at,updated_at) VALUES (?,?,?)",
                     (owner, auth.stamp(), auth.stamp()))
        conn.execute("DROP INDEX e2ee_life_envelope_nonce")
        conn.execute("ALTER TABLE e2ee_life_envelopes DROP COLUMN e2ee_key_fingerprint")
        conn.executemany("""INSERT INTO e2ee_life_envelopes
            (id,user_id,envelope_type,cipher_nonce_b64,cipher_blob_b64,auth_tag_b64,updated_at)
            VALUES (?,?,'life_record',?,?,?,?)""",
            [(identity, owner, nonce, ciphertext, tag, auth.stamp()) for identity in ("first", "second")])
    assert MigrationRunner(db).migrate() == []
    assert MigrationRunner(db).migrate() == []
    with db.transaction() as conn:
        assert conn.execute("SELECT vault_schema_version FROM life_vault_configs WHERE user_id=?",
                            (owner,)).fetchone()[0] == ""
        first, second = conn.execute(
            "SELECT id,e2ee_key_fingerprint FROM e2ee_life_envelopes ORDER BY rowid"
        ).fetchall()
        assert tuple(first) == ("first", "")
        assert second[0] == "second" and second[1].startswith("legacy:")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("""INSERT INTO e2ee_life_envelopes
                (id,user_id,envelope_type,cipher_nonce_b64,cipher_blob_b64,auth_tag_b64,updated_at)
                SELECT 'duplicate',user_id,envelope_type,cipher_nonce_b64,cipher_blob_b64,auth_tag_b64,updated_at
                FROM e2ee_life_envelopes WHERE id='first'""")

        conn.execute("INSERT INTO life_sync_consent_records VALUES ('legacy-test',?,1,1,?,?)",
                     (owner, "a" * 64, auth.stamp()))
        with pytest.raises(ValidationError, match="Duplicate AES-GCM nonce"):
            MigrationBackupE2eeService(auth).push_envelope(
                conn, {"user_id": owner}, "life_record", nonce, ciphertext, tag,
            )


@pytest.mark.parametrize("restore_legacy", [False, True])
def test_upgraded_vault_backup_passes_recovery_drill(authenticated_pair, restore_legacy):
    from youth_research.application.finance_service import FinanceService
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm, unwrap_key_store

    bridge, auth, (alice_id, _), (alice, _) = authenticated_pair
    runner = MigrationRunner(auth.db)
    finance = FinanceService(auth.db)
    account = finance.create_account(user_id=alice_id, name="Legacy wallet", account_type="wechat",
                                     opening_balance_cents=900)
    transaction = finance.record_income(user_id=alice_id, account_id=account, amount_cents=100,
                                        occurred_at="2026-12-01T08:00:00+08:00")
    runner.rollback("020")
    assert runner.current_schema_version() == "1.19.0"
    passphrase = "vault schema upgrade fixture"
    bridge.dispatch("life_vault/enable", {**alice, "passphrase": passphrase})
    vault = bridge._actor_bridge.service.life_vault
    query = "SELECT value FROM main.schema_meta WHERE key='schema_version'"
    assert vault._mem_conn.execute(query).fetchone()[0] == "1.19.0"
    vault.lock()

    if restore_legacy:
        legacy = vault.create_life_backup(passphrase=passphrase)["path"]
    assert runner.migrate() == ["020"]
    from youth_research.application.task_calendar_service import ValidationError

    assert vault._config()["vault_schema_version"] == "1.19.0"
    with pytest.raises(ValidationError, match="生活域架构已升级"):
        vault.create_life_backup()
    if restore_legacy:
        vault.restore_life_backup(legacy, passphrase)
        assert vault._config()["vault_schema_version"] == "1.20.0"

    def assert_live_schema():
        aad = vault._aad(vault._config()["key_fingerprint"])
        key = unwrap_key_store(vault.key_path.read_bytes(), passphrase, aad=aad)
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.deserialize(decrypt_aes_gcm(key, vault.vault_path.read_bytes(), aad))
            assert restored.execute(query).fetchone()[0] == "1.20.0"
            assert restored.execute("SELECT platform,pre_migration_platform FROM accounts WHERE id=?",
                                    (account,)).fetchone() == ("wechat", "wechat")
            assert restored.execute("SELECT platform FROM transactions WHERE id=?",
                                    (transaction,)).fetchone() == ("wechat",)
            assert restored.execute("SELECT new_personal_cash_cents FROM finance_migration_snapshots "
                                    "WHERE user_id=?", (alice_id,)).fetchone() == (1000,)
    args = {**alice, "domain": "life_local", "passphrase": passphrase}
    backup_id = bridge.dispatch("ops/backup_create", args)["backup_id"]
    assert vault._mem_conn is None
    assert_live_schema()
    assert vault._config()["vault_schema_version"] == "1.20.0"
    drill = bridge.dispatch("ops/recovery_drill", {**args, "backup_id": backup_id})
    # Passing the drill requires agreement between the manifest and decrypted database.
    assert drill["status"] == "passed"
    assert drill["schema_version"] == "1.20.0"

    locked_backup = bridge.dispatch("life_vault/backup", {**alice, "confirmed": True})
    with auth.db.read_connection() as conn:
        locked_id = conn.execute("SELECT id FROM backup_records WHERE backup_path=?",
                                 (locked_backup["path"],)).fetchone()[0]
    locked_drill = bridge.dispatch("ops/recovery_drill", {**args, "backup_id": locked_id})
    assert locked_drill["status"] == "passed"
    assert locked_drill["schema_version"] == "1.20.0"


def test_profile_research_backup_omits_life_sync_rows(vault_bridge):
    from zipfile import ZipFile

    service = vault_bridge.service
    with service.connection_manager.transaction() as conn:
        conn.execute("""INSERT INTO life_sync_consent_records
            (id,user_id,consent_enabled,unrecoverable_ack,created_at)
            VALUES ('consent',?,1,1,'2026-01-01')""", (service.user_id,))
        conn.execute("""INSERT INTO e2ee_life_envelopes
            (id,user_id,envelope_type,cipher_nonce_b64,cipher_blob_b64,auth_tag_b64,updated_at)
            VALUES ('envelope',?,'fixture','nonce','blob','tag','2026-01-01')""", (service.user_id,))
    result = vault_bridge.dispatch("profiles/backup", {"confirmed": True, "scope": "research"})
    with ZipFile(result["path"]) as archive, closing(sqlite3.connect(":memory:")) as restored:
        restored.deserialize(archive.read("database/youth_research.sqlite3"))
        for table in ("life_sync_consent_records", "e2ee_life_envelopes"):
            assert restored.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    with service.connection_manager.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM life_sync_consent_records").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM e2ee_life_envelopes").fetchone()[0] == 1



@pytest.fixture
def migration_project_graph(authenticated_pair):
    bridge, auth, (owner, _), (alice, _) = authenticated_pair

    def create(target_name, source_name):
        target = bridge.dispatch("create_project", {**alice, "name": target_name})["project_id"]
        source = bridge.dispatch("create_project", {**alice, "name": source_name})["project_id"]
        stamp = auth.stamp()
        with auth.db.transaction() as conn:
            conn.execute("INSERT INTO tags(id,user_id,name,created_at,updated_at) VALUES (?,?,?,?,?)",
                         ("shared", owner, "research_shareable", stamp, stamp))
            conn.execute("""INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
                VALUES ('share','shared','research_project',?,?)""", (source, stamp))
            conn.execute("""INSERT INTO research_assets
                (id,user_id,project_id,name,asset_type,data_classification,created_at,updated_at)
                VALUES ('asset',?,?,'Asset','document','public_reference',?,?)""", (owner, source, stamp, stamp))
            conn.execute("""INSERT INTO asset_versions(id,asset_id,version_label,created_at,created_by_user_id)
                VALUES ('version','asset','v1',?,?)""", (stamp, owner))
            conn.execute("""INSERT INTO literature_items(id,user_id,title,visibility_level,created_at,updated_at)
                VALUES ('lit',?,'Literature','L2',?,?)""", (owner, stamp, stamp))
            conn.execute("""INSERT INTO literature_project_links(id,literature_id,project_id,created_at)
                VALUES ('lit-link','lit',?,?)""", (source, stamp))
            conn.execute("""INSERT INTO reading_notes(id,user_id,literature_id,project_id,note_type,title,created_at,updated_at)
                VALUES ('note',?,'lit',?,'project','Note',?,?)""", (owner, source, stamp, stamp))

        selected = ["reading_note:note", "asset_version:version", "research_asset:asset",
                    "literature_item:lit", f"research_project:{source}"]
        return bridge, auth, alice, target, source, selected

    return create


@pytest.mark.parametrize("level", ["restricted", "confidential"])
def test_project_default_confidentiality_blocks_migration(migration_project_graph, level):
    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application.auth_security_service import AuthorizationError

    bridge, auth, alice, target, source, selected = migration_project_graph("Target", "Source")
    params = {**alice, "target_project_id": target}

    def preview():
        return {item["key"] for item in bridge.dispatch("migration/preview", params)["items"]}

    def execute(keys):
        proof = auth.verify_reauth(alice["auth_token"], PASSWORD, action_scope="migration/execute")
        return bridge.dispatch("migration/execute", {
            **params, **proof, "operation_id": "private-project", "selected_items": keys,
            "confirm_shareable": True, "decisions": {},
        })

    assert set(selected) <= preview()
    with auth.db.transaction() as conn:
        conn.execute("UPDATE research_projects SET default_confidentiality_level=? WHERE id=?", (level, source))
    assert set(selected).isdisjoint(preview())
    for key in selected:
        with pytest.raises(AuthorizationError):
            execute([key])

    with auth.db.transaction() as conn:
        conn.execute("UPDATE research_projects SET default_confidentiality_level='internal' WHERE id=?", (source,))
        conn.execute("UPDATE research_projects SET default_confidentiality_level=? WHERE id=?", (level, target))
    with pytest.raises(AuthorizationError):
        preview()
    with pytest.raises(AuthorizationError):
        execute(selected)
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM migration_batches").fetchone()[0] == 0


@pytest.mark.parametrize("project_conflict,copy_project", [(False, False), (True, True), (False, True)])
def test_created_project_receives_selected_children(migration_project_graph, project_conflict, copy_project):
    from test_m2a_security_org_rbac import PASSWORD

    names = ("Project", "project") if project_conflict else ("Target", "Source")
    bridge, auth, alice, target, source, selected = migration_project_graph(*names)
    key = f"research_project:{source}"
    params = {**alice, "target_project_id": target}
    with auth.db.transaction() as conn:
        owner = conn.execute("SELECT user_id FROM research_projects WHERE id=?", (source,)).fetchone()[0]
        stamp = auth.stamp()
        conn.execute("""INSERT INTO papers(id,user_id,title,created_at,updated_at)
            VALUES ('source-paper',?,'Source paper',?,?)""", (owner, stamp, stamp))
        conn.execute("""INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
            VALUES ('share-paper','shared','paper','source-paper',?)""", (stamp,))
        conn.execute("""INSERT INTO project_paper_links(id,project_id,paper_id,relation_note,created_at)
            VALUES ('source-paper-link',?,'source-paper','',?)""", (source, stamp))
    selected.append("paper:source-paper")
    preview = bridge.dispatch("migration/preview", params)["items"]
    assert {item["key"] for item in preview if item["conflict"]} == ({key} if project_conflict else set())
    assert set(selected) <= {item["key"] for item in preview}
    with auth.db.read_connection() as conn:
        target_before = tuple(conn.execute("SELECT * FROM research_projects WHERE id=?", (target,)).fetchone())
    proof = auth.verify_reauth(alice["auth_token"], PASSWORD, action_scope="migration/execute")
    report = bridge.dispatch("migration/execute", {
        **params, **proof, "operation_id": "new-project", "selected_items": selected,
        "confirm_shareable": True, "decisions": {key: "create_copy"} if copy_project else {},
    })
    ids = {item["entity_type"]: item["target_entity_id"] for item in report["items"]
           if item["status"] == "completed"}
    project_action = next(item["action_taken"] for item in report["items"] if item["entity_type"] == "research_project")
    assert project_action == ("kept_copy" if copy_project else "created")
    project = ids["research_project"]
    assert project not in {source, target}
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT project_id FROM research_assets WHERE id=?",
                            (ids["research_asset"],)).fetchone()[0] == project
        assert conn.execute("SELECT asset_id FROM asset_versions WHERE id=?",
                            (ids["asset_version"],)).fetchone()[0] == ids["research_asset"]
        assert tuple(conn.execute("SELECT project_id,literature_id FROM reading_notes WHERE id=?",
                                  (ids["reading_note"],)).fetchone()) == (project, ids["literature_item"])
        assert conn.execute("SELECT project_id FROM literature_project_links WHERE literature_id=?",
                            (ids["literature_item"],)).fetchone()[0] == project
        assert tuple(conn.execute("SELECT * FROM research_projects WHERE id=?", (target,)).fetchone()) == target_before
        assert [row[0] for row in conn.execute("SELECT project_id FROM project_paper_links WHERE paper_id=?",
                                               (ids["paper"],))] == [project]
        for table in ("research_assets", "reading_notes", "literature_project_links", "project_paper_links"):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE project_id=?", (target,)).fetchone()[0] == 0


def test_migration_outer_commit_failure_removes_rows_and_blobs(migration_project_graph, tmp_path):
    import sqlite3

    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService

    _, auth, alice, target, _, _ = migration_project_graph("Target", "Source")
    service = MigrationBackupE2eeService(auth, archive_root=tmp_path)
    files = {tmp_path / f"managed-{index}.pdf": f"synthetic PDF {index}".encode()
             for index in range(2)}
    for path, content in files.items():
        path.write_bytes(content)
    stamp = auth.stamp()
    with auth.db.transaction() as conn:
        conn.executemany("""INSERT INTO literature_files
            (id,literature_id,storage_mode,managed_path,created_at,updated_at)
            VALUES (?,'lit','managed_copy',?,?,?)""",
                         [(path.stem, str(path), stamp, stamp) for path in files])
        actor = conn.execute("SELECT user_id FROM literature_items WHERE id='lit'").fetchone()[0]

    tables = ("literature_items", "literature_files", "literature_project_links",
              "server_storage_objects", "migration_batches", "migration_reconciliation_items")
    with auth.db.read_connection() as conn:
        before = {table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() for table in tables}

    token = alice["auth_token"]
    proof = auth.verify_reauth(token, PASSWORD, action_scope="migration/execute")
    storage = tmp_path / "server_storage"
    storage.mkdir()
    existing = storage / "existing.bin"
    existing.write_bytes(b"pre-existing server blob")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        with auth.db.transaction() as conn:
            report = service.dispatch("migration/execute", token, actor, {
                **proof, "target_project_id": target, "operation_id": "commit-failure",
                "selected_items": ["literature_item:lit"], "confirm_shareable": True, "decisions": {},
            }, "migration-test")
            assert report["status"] == "completed"
            blobs = [path for path in storage.rglob("*") if path.is_file()]
            assert sorted(path.read_bytes() for path in blobs if path != existing) == sorted(files.values())
            assert existing.read_bytes() == b"pre-existing server blob"
            assert all(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > len(before[table])
                       for table in tables)
            # SQLite accepts this update and rejects the outer commit.
            conn.execute("PRAGMA defer_foreign_keys = ON")
            conn.execute("UPDATE migration_batches SET target_project_id='missing' WHERE id=?", (report["batch_id"],))

    with auth.db.read_connection() as conn:
        for table in tables:
            assert conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() == before[table]
    assert {path: path.read_bytes() for path in storage.rglob("*") if path.is_file()} == {
        existing: b"pre-existing server blob",
    }
    assert {path: path.read_bytes() for path in files} == files


@pytest.mark.parametrize("domain", ["research_local", "research_server", "life_local"])
def test_recovery_drill_persists_inner_deflate_failure(authenticated_pair, security, tmp_path, domain):
    from base64 import b32decode
    from hashlib import sha256
    from io import BytesIO
    import json
    from pathlib import Path
    from struct import unpack_from
    from zipfile import ZIP_DEFLATED, ZipFile
    import zlib

    from test_m2a_security_org_rbac import PASSWORD
    from youth_research.application import research_backup
    from youth_research.application.auth_security_service import totp
    from youth_research.application.life_vault_service import BACKUP_FILES
    from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService
    from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm, encrypt_aes_gcm

    bridge, auth, _, (alice, _) = authenticated_pair
    dispatch = bridge.dispatch
    passphrase = "synthetic backup regression passphrase"
    if domain == "research_server":
        _, auth, clock = security
        admin = add_user(auth.db, auth, "deflate-admin", "admin")
        auth.provision(admin, PASSWORD, force_change=False)
        token = auth.login("deflate-admin", PASSWORD)["auth_token"]
        secret = b32decode(auth.mfa_setup(token)["manual_key"])
        auth.mfa_verify(token, totp(secret, int(clock[0].timestamp()) // 30))
        service = MigrationBackupE2eeService(auth, archive_root=tmp_path)
        alice = {"auth_token": token}

        def dispatch(route, params):
            options = dict(params)
            return service.dispatch(route, options.pop("auth_token"), admin, options, "deflate-test")
    elif domain == "research_local":
        bridge.dispatch("create_project", {**alice, "name": "Backup fixture"})
    if domain == "life_local":
        bridge.dispatch("life_vault/enable", {**alice, "passphrase": passphrase})

    args = {**alice, "domain": domain, "passphrase": passphrase}
    args["backup_id"] = dispatch("ops/backup_create", args)["backup_id"]
    assert dispatch("ops/recovery_drill", args)["status"] == "passed"
    with auth.db.read_connection() as conn:
        path = Path(conn.execute("SELECT backup_path FROM backup_records WHERE id=?",
                                 (args["backup_id"],)).fetchone()[0])
    payload = path.read_bytes()
    if domain != "life_local":
        salt = payload[:16]
        aad = domain.encode()
        key = research_backup._key(passphrase, salt)
        payload = decrypt_aes_gcm(key, payload[16:], aad)
    victim = BACKUP_FILES[0] if domain == "life_local" else "research.sqlite3"
    output = BytesIO()
    with ZipFile(BytesIO(payload)) as original, ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name in original.namelist():
            archive.writestr(name, original.read(name))
        header = archive.getinfo(victim).header_offset
    damaged = bytearray(output.getvalue())
    name_length, extra_length = unpack_from("<HH", damaged, header + 26)
    offset = header + 30 + name_length + extra_length
    # DEFLATE block type 3 is reserved and guarantees a decompression error.
    damaged[offset] = 0x07
    with ZipFile(BytesIO(damaged)) as archive, pytest.raises(zlib.error):
        archive.read(victim)

    payload = bytes(damaged)
    if domain != "life_local":
        payload = salt + encrypt_aes_gcm(key, payload, aad)
    path.write_bytes(payload)
    with auth.db.transaction() as conn:
        conn.execute("UPDATE backup_records SET checksum_sha256=? WHERE id=?",
                     (sha256(payload).hexdigest(), args["backup_id"]))
    report = dispatch("ops/recovery_drill", args)
    assert report["status"] == "failed" and report["archive_checksum_ok"]
    with auth.db.read_connection() as conn:
        persisted = conn.execute("SELECT status,report_json FROM backup_drill_reports WHERE id=?",
                                 (report["id"],)).fetchone()
    assert persisted[0] == "failed" and json.loads(persisted[1]) == report
