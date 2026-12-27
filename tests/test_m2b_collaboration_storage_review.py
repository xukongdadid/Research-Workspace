import sqlite3

import pytest

from test_m2a_security_org_rbac import authenticated_pair

from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner


def test_migration_018_round_trip(tmp_path):
    path = tmp_path / "archive.sqlite"
    initialize_database(path)
    db = ConnectionManager(path)
    runner = MigrationRunner(db)
    assert runner.current_schema_version() == "1.20.0"
    with db.transaction() as conn:
        conn.execute("DROP TABLE collab_idempotency_records")
    assert runner.migrate() == []
    with db.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM collab_idempotency_records").fetchone()[0] == 0
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    assert runner.current_schema_version() == "1.17.0"
    with db.read_connection() as conn:
        assert "handover_status" not in {row["name"] for row in conn.execute("PRAGMA table_info(research_projects)")}
    assert runner.migrate() == ["018", "019", "020"]
    with db.read_connection() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_frozen_manifest_allows_workflow_updates_only(tmp_path):
    path = tmp_path / "archive.sqlite"
    initialize_database(path)
    with ConnectionManager(path).read_connection() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("""INSERT INTO submission_packages
            (id,project_id,submitter_id,round_number,title,change_summary,manifest_json,
             manifest_sha256,status,created_at,updated_at)
            VALUES ('package','project','student',1,'Candidate','','{}','digest','frozen','now','now')""")
        for column in ("manifest_json", "manifest_sha256", "project_id", "submitter_id",
                       "round_number", "parent_submission_id"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(f"UPDATE submission_packages SET {column}=2 WHERE id='package'")
        conn.execute("UPDATE submission_packages SET status='submitted', submitted_at='now' WHERE id='package'")
        assert conn.execute("SELECT status FROM submission_packages").fetchone()[0] == "submitted"


@pytest.mark.parametrize("table,columns,values,replacements", [
    (
        "submission_package_items",
        "id,submission_id,storage_object_id,relative_path,canonical_asset_type,sha256,size_bytes",
        ("item", "package", "blob", "files/test.txt", "other", "digest", 1),
        [("item", "package", "blob", "files/other.txt", "other", "digest", 1),
         ("other", "package", "blob", "files/test.txt", "other", "digest", 1)],
    ),
    (
        "submission_reviews",
        "id,submission_id,reviewer_id,reviewer_role,decision,comment_text,created_at",
        ("review", "submission", "advisor", "advisor", "approve", "", "now"),
        [("review", "submission", "advisor", "advisor", "comment", "", "now")],
    ),
    (
        "archive_records",
        "id,archive_no,project_id,submission_id,approved_by,archive_dir_path,"
        "manifest_json,manifest_sha256,archived_at,created_by",
        ("archive", "A-1", "project", "submission", "advisor", "dir", "{}", "digest", "now", "advisor"),
        [
            ("archive", "A-2", "project", "other", "advisor", "dir", "{}", "digest", "now", "advisor"),
            ("other", "A-1", "project", "other", "advisor", "dir", "{}", "digest", "now", "advisor"),
            ("other", "A-2", "project", "submission", "advisor", "dir", "{}", "digest", "now", "advisor"),
        ],
    ),
])
def test_immutable_records_with_recursive_triggers_disabled(tmp_path, table, columns, values, replacements):
    path = tmp_path / "archive.sqlite"
    initialize_database(path)
    db = ConnectionManager(path)
    # Isolate trigger behavior from foreign-key failures in this fixture.
    with db.read_connection() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA recursive_triggers=OFF")
        bindings = ",".join("?" for _ in values)
        conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({bindings})", values)
        for statement in (f"UPDATE {table} SET id='different'", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(statement)
        for replacement in replacements:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(f"INSERT OR REPLACE INTO {table} ({columns}) VALUES ({bindings})", replacement)
        assert tuple(conn.execute(f"SELECT {columns} FROM {table}").fetchone()) == values


def test_upload_resume_checksum_and_cross_user_visibility(authenticated_pair, monkeypatch):
    from base64 import b64encode
    from hashlib import sha256

    from youth_research.application.auth_security_service import AuthorizationError
    from youth_research.application.server_storage_service import ServerStorageService
    from youth_research.application.task_calendar_service import ValidationError

    bridge, auth, _, (alice, bob) = authenticated_pair
    monkeypatch.setattr(ServerStorageService, "CHUNK_SIZE", 3)
    project = bridge.dispatch("create_project", {**alice, "name": "Alice"})["project_id"]
    other_project = bridge.dispatch("create_project", {**bob, "name": "Bob"})["project_id"]
    payload = b"abcde"
    checksum = sha256(payload).hexdigest()

    def invoke(action, caller, **params):
        return bridge.dispatch(f"storage/upload_{action}", {**caller, **params})

    inputs = dict(project_id=project, file_name="run.py", expected_size=len(payload),
                  expected_sha256=checksum, operation_id="retry")
    first = invoke("init", alice, **inputs)
    assert invoke("init", alice, **inputs) == first
    upload_id = first["upload_id"]
    with pytest.raises(AuthorizationError):
        invoke("status", bob, upload_id=upload_id)
    for filename in ("../outside.py", "paper.pdf.EXE", "report.lnk", "setup.ps1"):
        with pytest.raises(ValidationError):
            invoke("init", alice, **{**inputs, "file_name": filename})

    def chunk(caller, identity, index, data):
        return invoke("chunk", caller, upload_id=identity, chunk_index=index,
                      data_base64=b64encode(data).decode())

    assert chunk(alice, upload_id, 1, b"de")["received_chunks"] == [1]
    assert invoke("status", alice, upload_id=upload_id)["uploaded_bytes"] == 2
    chunk(alice, upload_id, 0, b"xyz")
    with pytest.raises(ValidationError, match="checksum"):
        invoke("complete", alice, upload_id=upload_id)
    assert invoke("status", alice, upload_id=upload_id)["status"] == "in_progress"
    chunk(alice, upload_id, 0, b"abc")
    done = invoke("complete", alice, upload_id=upload_id)
    assert done["sha256_verified"]
    preview = invoke("preview", alice, upload_id=upload_id)
    assert preview["text"] == payload.decode() and preview["preview_available"]
    assert invoke("complete", alice, upload_id=upload_id) == done

    second = invoke("init", bob, **{**inputs, "file_name": "different.py", "project_id": other_project})
    second_id = second.pop("upload_id")
    assert second.pop("file_name") == "different.py"
    assert second == {key: value for key, value in first.items() if key not in {"upload_id", "file_name"}}
    chunk(bob, second_id, 0, b"abc")
    chunk(bob, second_id, 1, b"de")
    sealed = invoke("complete", bob, upload_id=second_id)
    assert sealed == {**done, "upload_id": second_id, "file_name": "different.py"}
    with auth.db.read_connection() as conn:
        assert tuple(conn.execute("SELECT sha256,ref_count FROM server_storage_objects").fetchone()) == (checksum, 2)


def test_l3_limits_fields_and_excludes_private_literature(authenticated_pair):
    from uuid import uuid4

    from youth_research.application.auth_security_service import AuthorizationError

    bridge, auth, (student_id, advisor_id), (student, advisor) = authenticated_pair
    project_id = bridge.dispatch("create_project", {**student, "name": "Reading"})["project_id"]
    public_id, private_id, l1_id, tag_id = (str(uuid4()) for _ in range(4))
    stamp = auth.stamp()
    membership = dict(project_id=project_id, user_id=advisor_id, project_role="advisor")
    bridge.dispatch("collab/project_member_upsert", {**student, **membership})
    with auth.db.transaction() as conn:
        for identity, title in [(public_id, "Visible paper"), (private_id, "Private paper"),
                                (l1_id, "Unshared paper")]:
            conn.execute("""INSERT INTO literature_items
                (id,user_id,title,local_path,abstract,created_at,updated_at)
                VALUES (?,?,?,'private-path','private-text',?,?)""", (identity, student_id, title, stamp, stamp))
            if identity != l1_id:
                conn.execute("UPDATE literature_items SET visibility_level='L2' WHERE id=?", (identity,))
            conn.execute("""INSERT INTO literature_project_links
                (id,literature_id,project_id,created_at) VALUES (?,?,?,?)""",
                (str(uuid4()), identity, project_id, stamp))
        conn.execute("INSERT INTO tags(id,user_id,name,created_at,updated_at) VALUES (?,?,?,?,?)",
                     (tag_id, student_id, "life_private", stamp, stamp))
        conn.execute("""INSERT INTO tag_relations(id,tag_id,entity_type,entity_id,created_at)
            VALUES (?,?,'literature_item',?,?)""", (str(uuid4()), tag_id, private_id, stamp))
    params = {**advisor, "project_id": project_id, "student_id": student_id}
    item, = bridge.dispatch("collab/student_reading_l3", params)["items"]
    assert item["literature_id"] == public_id
    assert bridge.dispatch("collab/search", {**advisor, "query": "Private paper"})["items"] == []
    found, = bridge.dispatch("collab/search", {**advisor, "query": "Visible paper"})["items"]
    assert found["id"] == public_id
    assert set(item) == {"literature_id", "title", "authors", "publication_year", "doi",
                         "read_status", "reading_state", "project_ids", "last_read_at"}
    assert [row["id"] for row in bridge.dispatch("collab/search", {**advisor, "query": "paper"})["items"]] == [public_id]
    assert {row["id"] for row in bridge.dispatch("collab/search", {**student, "query": "paper"})["items"]} == {public_id, l1_id}
    bridge.dispatch("collab/project_member_end", {**student, **membership})
    with pytest.raises(AuthorizationError):
        bridge.dispatch("collab/student_reading_l3", params)


def test_standalone_archive_checks_metadata_and_bytes_without_db(tmp_path):
    from hashlib import sha256
    import json
    import subprocess
    import sys

    from youth_research.application.standalone_archive import verify_standalone
    from youth_research.application.task_calendar_service import ValidationError

    files = tmp_path / "files"
    files.mkdir()
    payload = b"raise RuntimeError('this must stay inert')"
    (files / "script.py").write_bytes(payload)
    manifest = {"items": [{
        "relative_path": "files/script.py",
        "size_bytes": len(payload),
        "sha256": sha256(payload).hexdigest(),
    }]}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "README.md").write_text("# Test archive", encoding="utf-8")
    sums = "\n".join(f"{sha256((tmp_path / name).read_bytes()).hexdigest()}  {name}"
                     for name in ("README.md", "manifest.json", "files/script.py"))
    (tmp_path / "SHA256SUMS.txt").write_text(sums, encoding="utf-8")
    assert verify_standalone(tmp_path)["ok"]
    command = [
        sys.executable, "-c",
        "import runpy, sys; "
        "sys.addaudithook(lambda event, args: sys.exit(99) if event == 'sqlite3.connect' else None); "
        "runpy.run_module('youth_research.application.standalone_archive', run_name='__main__')",
        str(tmp_path),
    ]
    valid = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(valid.stdout)["ok"]
    (files / "script.py").write_bytes(b"0" * len(payload))
    with pytest.raises(ValidationError, match="checksum"):
        verify_standalone(tmp_path)
    invalid = subprocess.run(command, capture_output=True, text=True)
    assert invalid.returncode == 1
    assert "checksum" in invalid.stderr


def test_submission_rounds_lead_gate_and_archive_revision(authenticated_pair, tmp_path, monkeypatch, request):
    from base64 import b32decode, b64encode
    from hashlib import sha256
    from pathlib import Path

    from test_m2a_security_org_rbac import PASSWORD, add_user
    from youth_research.application.auth_security_service import AuthorizationError, totp
    from youth_research.application.standalone_archive import verify_standalone
    from youth_research.application.task_calendar_service import ValidationError

    bridge, auth, (owner_id, advisor_id), (owner, advisor) = authenticated_pair
    lead_id = add_user(auth.db, auth, "lead")
    auth.provision(lead_id, PASSWORD, force_change=False)
    lead = {"auth_token": auth.login("lead", PASSWORD)["auth_token"]}
    project = bridge.dispatch("create_project", {**owner, "name": "Review project"})["project_id"]
    service = bridge._actor_bridge.service
    text = b"plain research output"
    source = tmp_path / "output.txt"
    source.write_bytes(text)
    asset = service.research.add_asset(user_id=owner_id, project_id=project, name="Output",
                                      asset_type="other", source_path=source, storage_mode="managed_copy",
                                      classification_reason="Plain research output")

    def invoke(method, caller=owner, **params):
        return bridge.dispatch(method, {**caller, **params})

    with auth.db.read_connection() as conn:
        version = conn.execute("SELECT id FROM asset_versions WHERE asset_id=?", (asset,)).fetchone()["id"]
    invoke("collab/project_update_settings", project_id=project, require_lead_final=True)
    for user, role in [(advisor_id, "advisor"), (lead_id, "subject_lead"), (lead_id, "student"),
                       (lead_id, "reviewer")]:
        invoke("collab/project_member_upsert", project_id=project, user_id=user, project_role=role,
               can_approve=role == "advisor")
    precheck = invoke("workbench/research/pre_submission_check", project_id=project,
                      asset_ids=[asset], confirmed=True)["id"]

    upload = invoke("storage/upload_init", project_id=project, file_name="output.txt", expected_size=len(text),
                    expected_sha256=sha256(text).hexdigest(), asset_id=asset, asset_version_id=version)["upload_id"]
    args = dict(project_id=project, title="Candidate", upload_ids=[upload], precheck_run_id=precheck)
    with pytest.raises(ValidationError, match="incomplete upload"):
        invoke("submission/freeze", **args)
    invoke("storage/upload_chunk", upload_id=upload, chunk_index=0, data_base64=b64encode(text).decode())
    invoke("storage/upload_complete", upload_id=upload)
    for field in ("title", "change_summary"):
        with pytest.raises(ValidationError, match="Invalid submission fields"):
            invoke("submission/freeze", **{**args, field: "person@example.org"})
    first = invoke("submission/freeze", **args)["submission_id"]
    with pytest.raises(AuthorizationError):
        invoke("submission/detail", advisor, submission_id=first)
    frozen_path = f"files/{version}/output.txt"
    with pytest.raises(AuthorizationError):
        invoke("submission/preview", advisor, submission_id=first, item_path=frozen_path)
    invoke("submission/submit", submission_id=first, operation_id="submit-first")
    assert invoke("submission/preview", advisor, submission_id=first, item_path=frozen_path)["text"] == text.decode()
    with pytest.raises(AuthorizationError):
        invoke("submission/preview", advisor, submission_id=first, item_path="files/other.txt")
    assert invoke("submission/submit", submission_id=first, operation_id="submit-first")["status"] == "submitted"
    retries = [
        ("project/share_note", "project_shared_notes", owner,
         dict(project_id=project, title="Note", content_markdown="Shared output", confirmed=True)),
        ("project/add_comment", "project_comments", owner,
         dict(project_id=project, target_type="project", target_id=project, body_text="Project feedback")),
        ("project/update_stage", "project_stage_gates", owner,
         dict(project_id=project, to_stage="Review")),
        ("submission/review", "submission_reviews", advisor,
         dict(submission_id=first, decision="comment", comment_text="Review feedback")),
    ]
    for route, table, caller, params in retries:
        result = invoke(route, caller, _operation_id="lost-response", **params)
        assert invoke(route, caller, _operation_id="lost-response", **params) == result
        with auth.db.read_connection() as conn:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    with pytest.raises(ValidationError, match="Operation ID already used for another request"):
        invoke("project/update_stage", project_id=project, to_stage="Different", _operation_id="lost-response")

    with pytest.raises(ValidationError, match="comment"):
        invoke("submission/review", advisor, submission_id=first, decision="request_changes")
    invoke("submission/review", advisor, submission_id=first, decision="request_changes", comment_text="Clarify methods")
    for operation in ("submit-first", "submit-again"):
        with pytest.raises(ValidationError, match="cannot be submitted"):
            invoke("submission/submit", submission_id=first, operation_id=operation)
    invoke("collab/project_member_end", project_id=project, user_id=advisor_id, project_role="advisor")
    with pytest.raises(AuthorizationError):
        invoke("submission/review", advisor, submission_id=first, decision="comment",
               comment_text="Review feedback", _operation_id="lost-response")
    invoke("collab/project_member_upsert", project_id=project, user_id=advisor_id,
           project_role="advisor", can_approve=True)
    second = invoke("submission/freeze", **args, parent_submission_id=first)
    assert second["round_number"] == 2

    def approve(identity):
        invoke("submission/submit", submission_id=identity)
        invoke("submission/review", advisor, submission_id=identity, decision="approve")
        with pytest.raises(ValidationError, match="Final approval"):
            invoke("archive/finalize", submission_id=identity)
        with pytest.raises(AuthorizationError):
            invoke("submission/review", advisor, submission_id=identity, decision="lead_final_approve")
        final = invoke("submission/review", lead, submission_id=identity, decision="lead_final_approve")
        assert final["reviews"][-1]["reviewer_role"] == "subject_lead"

    def approve_and_archive(identity):
        approve(identity)
        return invoke("archive/finalize", submission_id=identity)

    other_root = invoke("submission/freeze", **{**args, "title": "Independent candidate"})["submission_id"]
    approve(other_root)

    from youth_research.application.collaboration_review_service import CollaborationReviewService

    finalize = CollaborationReviewService.archive_finalize
    def fail_publish(self, conn, actor, submission_id, *, published):
        real_mkdir = Path.mkdir

        def fail_mkdir(path, *args, **kwargs):
            if path.name.endswith(".pending"):
                real_mkdir(path, *args, **kwargs)
                raise OSError("injected archive write error")
            return real_mkdir(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "mkdir", fail_mkdir)
            return finalize(self, conn, actor, submission_id, published=published)

    with monkeypatch.context() as patch:
        patch.setattr(CollaborationReviewService, "archive_finalize", fail_publish)
        with pytest.raises(ValidationError, match="Archive files"):
            approve_and_archive(second["submission_id"])
    archive_dir = Path(service.paths.base_dir) / "server_storage" / "archives"
    assert list(archive_dir.iterdir()) == []
    original = invoke("archive/finalize", submission_id=second["submission_id"])
    with pytest.raises(ValidationError, match="latest archive"):
        invoke("archive/finalize", submission_id=other_root)

    with pytest.raises(ValidationError, match="latest archive"):
        invoke("submission/freeze", **args)
    revision = invoke("archive/new_revision", archive_id=original["id"], title="Revised",
                      upload_ids=[upload], precheck_run_id=precheck)
    updated = approve_and_archive(revision["submission_id"])
    assert updated["revision_number"] == 2
    assert updated["previous_archive_id"] == original["id"]
    assert [item["id"] for item in updated["timeline"]] == [original["id"], updated["id"]]
    with auth.db.read_connection() as conn:
        path = conn.execute("SELECT archive_dir_path FROM archive_records WHERE id=?", (original["id"],)).fetchone()[0]
    assert verify_standalone(Path(service.paths.base_dir) / "server_storage" / path)["ok"]
    from os import name as os_name
    from stat import S_IMODE
    from youth_research.application.collaboration_review_service import _remove_archive

    for directory in archive_dir.iterdir():
        request.addfinalizer(lambda directory=directory: _remove_archive(directory))
        for entry in [directory, *directory.rglob("*")]:
            if os_name != "nt":
                assert S_IMODE(entry.stat().st_mode) == (0o555 if entry.is_dir() else 0o444)
            elif entry.is_file():
                assert not entry.stat().st_mode & 0o222
    directory = archive_dir / original["archive_no"]
    assert invoke("archive/verify_standalone", archive_dir=str(directory))["ok"]
    with pytest.raises(ValidationError, match="Invalid archive directory"):
        invoke("archive/verify_standalone", archive_dir="../")
    archived_file = next((directory / "files").rglob("*.txt"))
    archived_file.chmod(0o644)
    try:
        archived_file.write_bytes(b"tampered")
        with pytest.raises(ValidationError):
            invoke("archive/verify_standalone", archive_id=original["id"])
    finally:
        archived_file.write_bytes(text)
        archived_file.chmod(0o444)

    rows = invoke("notifications/coop_list", advisor)["items"]
    notification_id = rows[0]["notification_id"]
    notification_args = dict(notification_id=notification_id, _operation_id="open-notification")
    opened = invoke("notifications/open_link", advisor, **notification_args)
    assert opened["target_type"] == "submission"
    assert invoke("collab/notification_open", advisor, **notification_args) == opened
    item_path = revision["manifest"]["items"][0]["relative_path"]
    first_token = invoke("storage/download_token", advisor, archive_id=updated["id"], item_path=item_path)
    assert invoke("storage/download_fetch", advisor, archive_id=updated["id"], item_path=item_path,
                  download_token=first_token["download_token"])["data_base64"] == b64encode(text).decode()
    with pytest.raises(AuthorizationError):
        invoke("storage/download_fetch", advisor, archive_id=updated["id"], item_path=item_path,
               download_token=first_token["download_token"])
    from datetime import UTC, datetime, timedelta

    clock = datetime.now(UTC)
    token_args = {"archive_id": updated["id"], "item_path": item_path}
    with monkeypatch.context() as patch:
        original_init = type(auth).__init__

        def initialize_clock(self, *args, **kwargs):
            original_init(self, *args, **{**kwargs, "clock": lambda: clock})

        patch.setattr(type(auth), "__init__", initialize_clock)
        expires = invoke("storage/download_token", advisor, **token_args)
        assert datetime.fromisoformat(expires["expires_at"]) - clock == timedelta(seconds=120)
        clock += timedelta(seconds=120)
        with pytest.raises(AuthorizationError):
            invoke("storage/download_fetch", advisor, **token_args, download_token=expires["download_token"])

    admin_id = add_user(auth.db, auth, "governance", "admin")
    auth.provision(admin_id, PASSWORD, force_change=False)
    admin = {"auth_token": auth.login("governance", PASSWORD)["auth_token"]}
    secret = b32decode(invoke("auth/mfa_setup", admin)["manual_key"])
    factor = totp(secret, int(datetime.now(UTC).timestamp()) // 30)
    codes = iter(invoke("auth/mfa_verify", admin, code=factor)["recovery_codes"])

    def govern(method, action, **params):
        proof = invoke("auth/reauth", admin, credential=PASSWORD, action_scope=action, mfa_code=next(codes))
        return invoke(method, admin, **proof, **params)

    unit = govern("org/create_unit", "org_create", name="Review unit", tier_level=1)
    govern("org/grant_role", "role_grant", user_id=advisor_id, role_name="advisor",
           scope_type="project", scope_id=project)
    guidance = dict(org_unit_id=unit, mentor_id=advisor_id, student_id=owner_id,
                    relation_role="primary_advisor", project_id=project)
    relation = govern("org/assign_guidance", "guidance_assign", **guidance)
    guidance_token = invoke("storage/download_token", advisor, **token_args)
    govern("org/end_guidance", "guidance_end", relation_id=relation)
    with pytest.raises(AuthorizationError):
        invoke("collab/notification_open", advisor, notification_id=notification_id)
    govern("org/assign_guidance", "guidance_assign", **guidance)
    with pytest.raises(AuthorizationError):
        invoke("storage/download_fetch", advisor, **token_args, download_token=guidance_token["download_token"])

    account_token = invoke("storage/download_token", advisor, **token_args)
    govern("admin/account_update_status", "account_admin", user_id=advisor_id, status="disabled")
    with pytest.raises(AuthorizationError):
        invoke("storage/download_fetch", advisor, **token_args, download_token=account_token["download_token"])
    govern("admin/account_update_status", "account_admin", user_id=advisor_id, status="active")
    advisor = {"auth_token": auth.login("beta", PASSWORD)["auth_token"]}
    with pytest.raises(AuthorizationError):
        invoke("storage/download_fetch", advisor, **token_args, download_token=account_token["download_token"])

    token = invoke("storage/download_token", advisor, archive_id=updated["id"], item_path=item_path)
    invoke("collab/project_member_end", project_id=project, user_id=advisor_id, project_role="advisor")
    with pytest.raises(AuthorizationError):
        invoke("storage/download_fetch", advisor, archive_id=updated["id"], item_path=item_path,
               download_token=token["download_token"])
    with pytest.raises(AuthorizationError):
        invoke("collab/notification_open", advisor, **notification_args)
    assert invoke("collab/search", advisor, query="Candidate")["items"] == []

    invoke("collab/project_member_upsert", project_id=project, user_id=advisor_id, project_role="advisor")
    with pytest.raises(AuthorizationError):
        invoke("storage/download_fetch", advisor, archive_id=updated["id"], item_path=item_path,
               download_token=token["download_token"])

    with pytest.raises(AuthorizationError):
        invoke("collab/project_handover", project_id=project, successor_id=lead_id, reauth_token=23)
    proof = auth.verify_reauth(owner["auth_token"], PASSWORD, action_scope="project_handover")["reauth_token"]
    handover = {**owner, "project_id": project, "successor_id": lead_id,
                "reauth_token": proof, "_operation_id": "handover-retry"}
    result = bridge.dispatch("project/handover", handover)
    assert result["handover_status"] == "handed_over"
    with pytest.raises(AuthorizationError):
        bridge.dispatch("collab/project_handover", handover)
    with pytest.raises(AuthorizationError):
        invoke("collab/project_update_stage", project_id=project, to_stage="Review",
               _operation_id="lost-response")
    with pytest.raises(AuthorizationError):
        invoke("archive/detail", archive_id=original["id"])
    assert invoke("archive/detail", lead, archive_id=original["id"])["archive_no"] == original["archive_no"]
    with auth.db.read_connection() as conn:
        locked_owner = conn.execute("SELECT created_by FROM archive_records WHERE id=?", (original["id"],)).fetchone()[0]
    assert locked_owner == owner_id


def test_denied_routes_keep_audit_action(authenticated_pair):
    from youth_research.application.auth_security_service import AuthorizationError

    bridge, auth, _, _ = authenticated_pair
    routes = ("org/list_members", "content/literature_projects", "content/literature_search")
    for route in routes:
        with pytest.raises(AuthorizationError):
            bridge.dispatch(route, {"auth_token": "invalid"})
    with auth.db.read_connection() as conn:
        actions = {row[0] for row in conn.execute("SELECT action FROM security_audit_logs WHERE result='denied'")}
    assert actions.issuperset(routes)


@pytest.mark.parametrize("payload", [
    b" " * (2 * 1024 * 1024 + 32) + b"sk-TESTONLY person@example.org",
    "sk-TESTONLY".encode("utf-16-le"),
    ("\u79d1\u7814" * 50 + " person@example.org").encode("utf-16-be"),
], ids=["late-utf8", "utf16le", "utf16be"])
def test_freeze_rescans_completed_blob(authenticated_pair, tmp_path, monkeypatch, payload):
    from base64 import b64encode
    from hashlib import sha256

    from youth_research.application import pre_submission_check_service
    from youth_research.application.task_calendar_service import ValidationError

    bridge, auth, (owner_id, _), (owner, _) = authenticated_pair

    def invoke(method, **params):
        return bridge.dispatch(method, {**owner, **params})

    project = invoke("create_project", name="Scan project")["project_id"]
    service = bridge._actor_bridge.service
    source = tmp_path / "scan.txt"
    source.write_bytes(payload)
    asset = service.research.add_asset(user_id=owner_id, project_id=project, name="Output",
                                       asset_type="other", source_path=source, storage_mode="managed_copy",
                                       classification_reason="Research output")
    with auth.db.read_connection() as conn:
        version = conn.execute("SELECT id FROM asset_versions WHERE asset_id=?", (asset,)).fetchone()[0]
    # Simulate a previously accepted precheck produced before the blob was scanned correctly.
    with monkeypatch.context() as patch:
        def accept_old_scan(path, *, file_name):
            from pathlib import Path

            assert Path(file_name).name == source.name
            return False, False, False

        patch.setattr(pre_submission_check_service, "scan_file", accept_old_scan)
        check = invoke("workbench/research/pre_submission_check", project_id=project,
                       asset_ids=[asset], confirmed=True)
    assert check["status"] == "passed"
    upload = invoke("storage/upload_init", project_id=project, file_name="scan.txt",
                    expected_size=len(payload), expected_sha256=sha256(payload).hexdigest(),
                    asset_id=asset, asset_version_id=version)
    chunk_size = upload["chunk_size"]
    for index, start in enumerate(range(0, len(payload), chunk_size)):
        invoke("storage/upload_chunk", upload_id=upload["upload_id"], chunk_index=index,
               data_base64=b64encode(payload[start:start + chunk_size]).decode())
    invoke("storage/upload_complete", upload_id=upload["upload_id"])
    with pytest.raises(ValidationError, match="secret or private"):
        invoke("submission/freeze", project_id=project, title="Research",
               upload_ids=[upload["upload_id"]], precheck_run_id=check["id"])


def test_bridge_normalizes_filesystem_errors(authenticated_pair, monkeypatch):
    from youth_research.application.collaboration_review_service import CollaborationReviewService
    from youth_research.application.task_calendar_service import ValidationError

    bridge, _, _, (owner, _) = authenticated_pair

    def fail(*args, **kwargs):
        raise OSError("internal filesystem details")

    monkeypatch.setattr(CollaborationReviewService, "projects", fail)
    with pytest.raises(ValidationError, match="Storage operation failed"):
        bridge.dispatch("collab/projects", owner)


@pytest.mark.parametrize("large", [False, True])
def test_privacy_requires_public_r4_confirmation(authenticated_pair, tmp_path, request, large):
    from base64 import b64encode
    from hashlib import sha256
    from pathlib import Path

    from youth_research.application.collaboration_review_service import _remove_archive
    from youth_research.application.task_calendar_service import ValidationError

    bridge, _, (owner_id, advisor_id), (owner, advisor) = authenticated_pair

    def call(route, caller=owner, **params):
        return bridge.dispatch(route, {**caller, **params})

    project = call("create_project", name="Large output")["project_id"]
    service = bridge._actor_bridge.service
    source = tmp_path / "large.txt"
    payload = b"person@example.org\n" + (b"x" * (8 * 1024 * 1024) if large else b"")
    source.write_bytes(payload)
    asset = service.research.add_asset(user_id=owner_id, project_id=project, name="Large output",
                                      asset_type="other", source_path=source, storage_mode="managed_copy",
                                      classification_reason="Research output")
    check = call("workbench/research/pre_submission_check", project_id=project, asset_ids=[asset], confirmed=True)
    with service.connection_manager.read_connection() as conn:
        version = conn.execute("SELECT id FROM asset_versions WHERE asset_id=?", (asset,)).fetchone()[0]
    upload = call("storage/upload_init", project_id=project, file_name=source.name, expected_size=len(payload),
                  expected_sha256=sha256(payload).hexdigest(), asset_id=asset, asset_version_id=version)
    size = upload["chunk_size"]
    for index, offset in enumerate(range(0, len(payload), size)):
        call("storage/upload_chunk", upload_id=upload["upload_id"], chunk_index=index,
             data_base64=b64encode(payload[offset:offset + size]).decode())
    call("storage/upload_complete", upload_id=upload["upload_id"])
    args = dict(project_id=project, title="Large candidate", upload_ids=[upload["upload_id"]],
                precheck_run_id=check["id"])
    with pytest.raises(ValidationError, match="secret or private"):
        call("submission/freeze", **args)

    with pytest.raises(ValidationError):
        call("workbench/research/pre_submission_check_confirm", run_id=check["id"],
             rule_code="R4_secrets_privacy_scan", action="confirm", exception_reason="   ")
    call("workbench/research/pre_submission_check_confirm", run_id=check["id"],
         rule_code="R4_secrets_privacy_scan", action="confirm", exception_reason="Manually inspected entire file")
    call("collab/project_member_upsert", project_id=project, user_id=advisor_id, project_role="advisor", can_approve=True)
    from youth_research.application.collaboration_review_service import CollaborationReviewService

    review = CollaborationReviewService(authenticated_pair[1], service.paths.base_dir)
    with service.connection_manager.transaction() as conn:
        result = review.submission_freeze(conn, owner_id, **args, operation_id="direct-freeze")
        assert review.submission_freeze(conn, owner_id, **args, operation_id="direct-freeze") == result
        submission = result[0]["submission_id"]
        assert conn.execute("SELECT operation_id FROM submission_packages WHERE id=?",
                            (submission,)).fetchone()[0] == "direct-freeze"
    assert call("submission/freeze", **args, operation_id="direct-freeze")["submission_id"] == submission
    call("collab/project_member_upsert", project_id=project, user_id=advisor_id, project_role="subject_lead")
    call("submission/submit", submission_id=submission)
    assert len(call("collab/notifications_list", advisor)["items"]) == 1
    review_result = call("submission/review", advisor, submission_id=submission, decision="comment")
    assert review_result["reviews"][-1]["reviewer_role"] == "subject_lead"
    call("submission/review", advisor, submission_id=submission, decision="approve")
    archive = call("archive/finalize", submission_id=submission)
    directory = Path(service.paths.base_dir) / "server_storage" / "archives" / archive["archive_no"]
    request.addfinalizer(lambda: _remove_archive(directory))
    assert call("archive/verify_standalone", archive_id=archive["id"])["ok"]


@pytest.mark.parametrize("field", ["Author", "Title", "Subject", "Keywords", "Creator", "Producer", "Custom"])
def test_pdf_metadata_is_scanned(tmp_path, field):
    from pypdf import PdfWriter
    from youth_research.application.pre_submission_check_service import scan_file

    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.add_metadata({f"/{field}": "sk-TESTONLY"})
    path = tmp_path / "metadata.pdf"
    writer.write(path)
    assert scan_file(path) == (True, False, False)


def test_pdf_page_and_decompressed_content_limits(tmp_path):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject
    from youth_research.application.pre_submission_check_service import (
        MAX_PDF_CONTENT_BYTES, MAX_PDF_PAGES, scan_file,
    )

    def append_page(writer, content):
        page = writer.add_blank_page(100, 100)
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())

    writer = PdfWriter()
    for _ in range(MAX_PDF_PAGES):
        append_page(writer, b"BT (plain output) Tj ET")
    append_page(writer, b"BT (sk-TESTONLY) Tj ET")
    path = tmp_path / "pages.pdf"
    writer.write(path)
    assert scan_file(path) == (False, False, True)

    writer = PdfWriter()
    append_page(writer, b"BT (sk-TESTONLY) Tj ET")
    path = tmp_path / "embedded.pdf"
    writer.write(path)
    assert scan_file(path) == (True, False, False)

    writer = PdfWriter()
    append_page(writer, b" " * MAX_PDF_CONTENT_BYTES + b"BT (sk-TESTONLY) Tj ET")
    path = tmp_path / "oversized.pdf"
    writer.write(path)
    assert scan_file(path) == (False, False, True)

def test_upload_abort_and_expiry_reclaim_quota(authenticated_pair, monkeypatch):
    from base64 import b64encode
    from hashlib import sha256
    from pathlib import Path

    from youth_research.application.server_storage_service import ServerStorageService
    from youth_research.application.task_calendar_service import ValidationError

    bridge, auth, _, (owner, _) = authenticated_pair

    def call(route, **params):
        return bridge.dispatch(route, {**owner, **params})

    monkeypatch.setattr(ServerStorageService, "CHUNK_SIZE", 4)
    monkeypatch.setattr(ServerStorageService, "PROJECT_QUOTA", 8)
    project = call("create_project", name="Quota")["project_id"]
    args = dict(project_id=project, file_name="output.txt", expected_size=8,
                expected_sha256=sha256(b"abcdefgh").hexdigest())
    first = call("storage/upload_init", **args)["upload_id"]
    call("storage/upload_chunk", upload_id=first, chunk_index=0, data_base64=b64encode(b"abcd").decode())
    root = Path(bridge._actor_bridge.service.paths.base_dir) / "server_storage" / "staging"
    assert (root / first / "0").is_file()
    with pytest.raises(ValidationError, match="quota"):
        call("storage/upload_init", **args)
    assert call("storage/upload_abort", upload_id=first)["status"] == "aborted"
    assert not (root / first).exists()

    second = call("storage/upload_init", **args)["upload_id"]
    call("storage/upload_chunk", upload_id=second, chunk_index=0, data_base64=b64encode(b"abcd").decode())
    with auth.db.transaction() as conn:
        conn.execute("UPDATE upload_sessions SET updated_at=? WHERE id=?",
                     (auth.stamp(-86401), second))
    assert call("storage/upload_init", **args)["status"] == "in_progress"
    assert call("storage/upload_status", upload_id=second)["status"] == "expired"
    assert not (root / second).exists()


@pytest.mark.parametrize("hidden", ["info", "xmp", "embedded", "annotation", "form"])
def test_pdf_hidden_objects_require_manual_review(tmp_path, hidden):
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject
    from youth_research.application.pre_submission_check_service import scan_file

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    if hidden == "info":
        writer.metadata = {"/Custom": "placeholder"}
        writer._info.get_object()[NameObject("/Custom")] = NumberObject(42)
    elif hidden == "xmp":
        writer.root_object[NameObject("/Metadata")] = DictionaryObject()
    elif hidden == "embedded":
        writer.add_attachment("hidden.txt", b"person@example.org")
    elif hidden == "annotation":
        page[NameObject("/Annots")] = ArrayObject([DictionaryObject()])
    else:
        writer.root_object[NameObject("/AcroForm")] = DictionaryObject()
    blob = tmp_path / "blob"
    writer.write(blob)
    assert scan_file(blob, file_name="original.pdf") == (False, False, True)


def test_idempotency_rows_expire_and_are_pruned(authenticated_pair):
    bridge, auth, _, (owner, _) = authenticated_pair
    project = bridge.dispatch("create_project", {**owner, "name": "Replay TTL"})["project_id"]
    args = {**owner, "project_id": project, "to_stage": "Review", "operation_id": "ttl-stage"}
    bridge.dispatch("collab/project_update_stage", args)
    with auth.db.transaction() as conn:
        conn.execute("UPDATE collab_idempotency_records SET created_at=?", (auth.stamp(-86401),))
    result = bridge.dispatch("collab/project_update_stage", {**args, "to_stage": "Complete"})
    assert result["current_stage"] == "Complete"
    assert len(result["history"]) == 2
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM collab_idempotency_records WHERE created_at<?",
                            (auth.stamp(-86400),)).fetchone()[0] == 0
