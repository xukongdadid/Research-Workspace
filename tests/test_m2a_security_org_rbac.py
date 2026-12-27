from hashlib import sha256
from datetime import UTC, datetime, timedelta
import base64
import json
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

from youth_research.application.auth_security_service import AuthorizationError, AuthSecurityService, totp
from youth_research.application.org_rbac_service import AuthorizationPolicy, OrgGovernanceService, SecurityAuditService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database
from youth_research.infrastructure.database.migration_runner import MigrationRunner


PASSWORD = "Synthetic-Test47"


@pytest.fixture
def security(tmp_path):
    path = tmp_path / "archive.sqlite"
    initialize_database(path)
    db = ConnectionManager(path)
    clock = [datetime(2026, 1, 1, tzinfo=UTC)]
    auth = AuthSecurityService(db, key=bytes(range(32)), archive_id="test", clock=lambda: clock[0])
    return db, auth, clock


def correlation(operation_id):
    return "op:" + sha256(operation_id.encode()).hexdigest()[:16]


def add_user(db, auth, username, role=None, *, scope_type="global", scope_id=None):
    user = str(uuid4())
    with db.transaction() as conn:
        conn.execute("""INSERT INTO users(id,username,display_name,created_at,updated_at)
            VALUES (?,?,?, ?,?)""", (user, username, username, auth.stamp(), auth.stamp()))
        if role:
            conn.execute("""INSERT INTO role_grants
                (id,user_id,role_name,scope_type,scope_id,granted_by,valid_from,created_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (str(uuid4()), user, role, scope_type, scope_id or "", user, auth.stamp(), auth.stamp()))
    return user


def test_upgrade_preserves_legacy_user(security):
    db, auth, _ = security
    runner = MigrationRunner(db)
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    runner.rollback("017")
    assert runner.current_schema_version() == "1.16.0"
    user = add_user(db, auth, "legacy")
    assert runner.migrate() == ["017", "018", "019", "020"]
    assert runner.current_schema_version() == "1.20.0"
    with db.read_connection() as conn:
        assert conn.execute("SELECT username FROM users WHERE id=?", (user,)).fetchone()[0] == "legacy"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        for table, expected in {
            "user_auth_credentials": {"user_id": "users"},
            "auth_device_sessions": {"user_id": "users"},
            "auth_reauth_tokens": {"user_id": "users", "session_id": "auth_device_sessions"},
            "org_units": {"parent_id": "org_units", "lead_user_id": "users"},
            "role_grants": {"user_id": "users", "granted_by": "users", "revoked_by": "users"},
            "guidance_relations": {"org_unit_id": "org_units", "mentor_id": "users",
                                   "student_id": "users", "project_id": "research_projects",
                                   "created_by": "users"},
            "guidance_history": {"relation_id": "guidance_relations"},
        }.items():
            assert {row["from"]: row["table"] for row in conn.execute(
                f"PRAGMA foreign_key_list({table})")} == expected
        for table, fields in {
            "user_auth_credentials": ("password_hash", "password_salt"),
            "security_audit_logs": ("target_id", "request_id", "summary_code"),
            "role_grants": ("scope_id",),
        }.items():
            columns = {row["name"]: row for row in conn.execute(f"PRAGMA table_info({table})")}
            for field in fields:
                assert columns[field]["notnull"] == 1
                assert columns[field]["dflt_value"] == "''"


def test_password_lockout_reauth_recovery_and_revocation(security):
    db, auth, clock = security
    user = add_user(db, auth, "student")
    with pytest.raises(ValidationError):
        auth.provision(user, "weak")
    auth.provision(user, PASSWORD)
    with db.read_connection() as conn:
        row = conn.execute("SELECT password_hash,password_salt FROM user_auth_credentials").fetchone()
        assert PASSWORD not in tuple(row) and len(bytes.fromhex(row[1])) == 16
    for username in ("unknown", "student", "student", "student", "student"):
        with pytest.raises(ValidationError, match="^账号或密码错误$"):
            auth.login(username, "wrong")
    with pytest.raises(ValidationError, match="联系管理员"):
        auth.login("student", "wrong")
    with pytest.raises(ValidationError, match="联系管理员"):
        auth.login("student", PASSWORD)
    clock[0] += timedelta(seconds=301)
    login = auth.login("student", PASSWORD)
    token = login["auth_token"]
    assert login["state"] == "requires_password_change"
    with pytest.raises(AuthorizationError):
        auth.sessions(token)
    reauth = auth.verify_reauth(token, PASSWORD, action_scope="password_change")["reauth_token"]
    clock[0] += timedelta(seconds=301)
    with pytest.raises(AuthorizationError):
        auth.change_password(token, "Replacement41", reauth)
    reauth = auth.verify_reauth(token, PASSWORD, action_scope="password_change")["reauth_token"]
    assert auth.change_password(token, "Replacement41", reauth)["state"] == "active"
    with pytest.raises(AuthorizationError):
        auth.change_password(token, "Replacement42", reauth)
    device = auth.login("student", "Replacement41")
    auth.revoke_session(token, device["session_id"])
    with pytest.raises(AuthorizationError):
        auth.session(device["auth_token"])
    delivered = []
    auth.request_recovery("student", lambda _, value: delivered.append(value))
    auth.complete_recovery(delivered[0], "RecoveredPwd47")
    with pytest.raises(AuthorizationError):
        auth.complete_recovery(delivered[0], PASSWORD)
    with pytest.raises(AuthorizationError):
        auth.session(token)


def test_totp_drift_mandatory_admin_and_one_use_codes(security):
    assert totp(b"12345678901234567890", 59 // 30) == "287082"
    db, auth, clock = security
    admin = add_user(db, auth, "root", "admin")
    auth.provision(admin, PASSWORD, force_change=False)
    login = auth.login("root", PASSWORD)
    assert login["state"] == "requires_mfa_setup"
    token = login["auth_token"]
    secret = auth.mfa_setup(token)["manual_key"]
    with db.read_connection() as conn:
        assert secret not in conn.execute("SELECT mfa_secret_cipher FROM user_auth_credentials").fetchone()[0]
    step = int(clock[0].timestamp()) // 30
    result = auth.mfa_verify(token, totp(base64.b32decode(secret), step - 1))
    assert len(result["recovery_codes"]) == 8
    with pytest.raises(AuthorizationError):
        auth.mfa_disable(token, "")
    other = auth.login("root", PASSWORD)
    assert other["state"] == "requires_mfa_verify"
    code = result["recovery_codes"][0]
    auth.mfa_verify(other["auth_token"], code)
    with pytest.raises(AuthorizationError):
        auth.mfa_verify(auth.login("root", PASSWORD)["auth_token"], code)


def test_access_default_deny_history_and_append_only(security):
    db, auth, _ = security
    policy = AuthorizationPolicy(auth)
    audit = SecurityAuditService(auth, policy)
    org = OrgGovernanceService(auth, policy, audit)
    project_a, project_b, unit = (str(uuid4()) for _ in range(3))
    student = add_user(db, auth, "student-a", "student")
    other = add_user(db, auth, "student-b", "student")
    advisor = add_user(db, auth, "mentor-a", "advisor", scope_type="project", scope_id=project_a)
    actors = [other, add_user(db, auth, "mentor-b", "advisor"),
              add_user(db, auth, "lead", "subject_lead"), add_user(db, auth, "root", "admin"),
              add_user(db, auth, "observer", "auditor")]
    with db.transaction() as conn:
        conn.execute("""INSERT INTO org_units(id,name,tier_level,created_at,updated_at)
            VALUES (?,?,1,?,?)""", (unit, "Private team name", auth.stamp(), auth.stamp()))
        for project in (project_a, project_b):
            conn.execute("""INSERT INTO research_projects(id,user_id,name,created_at,updated_at)
                VALUES (?,?,?,?,?)""", (project, student, "Project", auth.stamp(), auth.stamp()))
        relation_id = str(uuid4())
        conn.execute("""INSERT INTO guidance_relations
            (id,org_unit_id,mentor_id,student_id,relation_role,project_id,valid_from,created_by)
            VALUES (?,?,?,?,'primary_advisor',?,?,?)""", (relation_id, unit, advisor, student, project_a, auth.stamp(), advisor))
        for actor in actors:
            for domain in ("life", "research"):
                with pytest.raises(AuthorizationError, match="^无权访问此内容或内容不存在$"):
                    policy.require_content(conn, actor, domain=domain, owner_id=student, project_id=project_a)
        policy.require_content(conn, student, domain="life", owner_id=student)
        policy.require_content(conn, advisor, domain="research", owner_id=student, project_id=project_a)
        with pytest.raises(AuthorizationError):
            policy.require_content(conn, advisor, domain="research", owner_id=student, project_id=project_b)
        with pytest.raises(AuthorizationError):
            policy.require_admin(conn, student)
        from youth_research.application.advisor_ai_service import AdvisorAiService
        from youth_research.application.research_paper_service import ResearchPaperService

        research = ResearchPaperService(db, user_id=student)
        for project in (project_a, project_b):
            paper = research.create_paper(user_id=student, title="Audit fixture")
            research.link_project_paper(project_id=project, paper_id=paper)
            advisor_service = AdvisorAiService(db)
            kind = advisor_service.create_advisor_item_type(user_id=student, code=f"fixture-{project}", name="Fixture")
            item = advisor_service.create_advisor_item(user_id=student, title="Audit fixture", item_type_id=kind)
            advisor_service.link_project(advisor_item_id=item, project_id=project, user_id=student)
            auth._audit(conn, student, "submission", paper_id=paper, project_id=project_b)
            auth._audit(conn, student, "review", advisor_item_id=item, project_id=project_b)
        assert {(row["action"], row["scope"]) for row in audit.list_audit_logs(advisor)} == {
            ("submission", project_a), ("review", project_a),
        }
        org._history(conn, org._end(conn, relation_id), actors[-2], "guidance_end", None)
        assert all(row["action"] == "guidance_end" for row in audit.list_audit_logs(advisor))

        with pytest.raises(AuthorizationError):
            policy.require_content(conn, advisor, domain="research", owner_id=student, project_id=project_a)
        assert conn.execute("SELECT mentor_id FROM guidance_history").fetchone()[0] == advisor
        audit.record(conn, actor_id=student, action="submission", target_id="C:/Private title.pdf",
                     request_id="secret", scope="Private team name")
        for sql in ("UPDATE security_audit_logs SET action='wrong'", "DELETE FROM security_audit_logs",
                    "INSERT OR REPLACE INTO security_audit_logs SELECT * FROM security_audit_logs"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(sql)
    own = [row for row in audit.list_audit_logs(student) if row["request_id"] == correlation("secret")]
    assert audit.list_audit_logs(advisor, limit=1)[0]["action"] == "guidance_end"
    assert len(own) == 1 and own[0]["target_id"] == "" and own[0]["request_id"] == correlation("secret")
    assert "Private" not in audit.export_csv(actors[-1])


def test_bridge_checks_identity_scope_and_revocation(security, tmp_path):
    from types import SimpleNamespace

    from youth_research.flutter_bridge import Bridge

    db, auth, _ = security
    student = add_user(db, auth, "student-a", "student")
    other = add_user(db, auth, "student-b", "student")
    auth.provision(student, PASSWORD, force_change=False)
    item = str(uuid4())
    with db.transaction() as conn:
        conn.execute("""INSERT INTO literature_items
            (id,user_id,title,visibility_level,created_at,updated_at) VALUES (?,?,?,'L1',?,?)""",
            (item, student, "Owner fixture", auth.stamp(), auth.stamp()))
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    bridge = Bridge.__new__(Bridge)
    bridge.service = SimpleNamespace(connection_manager=db, user_id=student, paths=SimpleNamespace(
        base_dir=tmp_path, projects_dir=tmp_path / "projects", settings_dir=tmp_path / "settings",
        backup_dir=tmp_path / "backups", attachments_dir=tmp_path / "attachments",
    ))
    bridge.session_token = str(uuid4())
    envelope = {"_archive_token": bridge.session_token, "_operation_id": str(uuid4())}
    login = bridge.dispatch("auth/login", {**envelope, "username": "student-a", "password": PASSWORD})
    params = {**envelope, "auth_token": login["auth_token"]}
    assert bridge.dispatch("content/literature_detail", {**params, "literature_id": item})["title"] == "Owner fixture"
    assert bridge.dispatch("content/literature_count", params) == {"count": 1}
    assert bridge.dispatch("list_projects", params) == []
    for route in ("list_literature", "life_vault/status", "workbench/reader/search",
                  "content/literature_detail"):
        with pytest.raises(AuthorizationError):
            bridge.dispatch(route, {**params, "owner_id": other})
    with pytest.raises(AuthorizationError):
        bridge.dispatch("content/literature_list", {**params, "owner_id": other})
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/current", {**params, "actor_id": other})
    student_reauth = bridge.dispatch("auth/verify_reauth", {
        **params, "credential": PASSWORD, "action_scope": "role_grant",
    })
    with pytest.raises(AuthorizationError):
        bridge.dispatch("org/grant_role", {
            **params, "reauth": student_reauth["reauth_token"], "user_id": student,
            "role_name": "admin", "scope_type": "global",
        })
    for route in ("audit/logs_export", "content/literature_export", "profiles/backup"):
        with pytest.raises(AuthorizationError):
            bridge.dispatch(route, params)
    reauth = bridge.dispatch("auth/reauth", {
        **params, "credential": PASSWORD, "action_scope": "content/literature_export",
    })
    assert bridge.dispatch("content/literature_export", {
        **params, **reauth,
    })[0]["id"] == item
    bridge.dispatch("auth/logout", params)
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/status", params)
    with pytest.raises(AuthorizationError):
        bridge.dispatch("content/literature_list", params)
    with pytest.raises(AuthorizationError):
        bridge.dispatch("list_literature", {})


def test_governance_reauth_and_departure(security):
    db, auth, clock = security
    admin = add_user(db, auth, "administrator", "admin")
    student = add_user(db, auth, "member", "student")
    mentor = add_user(db, auth, "mentor", "advisor")
    auth.provision(admin, PASSWORD, force_change=False)
    auth.provision(student, PASSWORD, force_change=False)
    token = auth.login("administrator", PASSWORD)["auth_token"]
    secret = base64.b32decode(auth.mfa_setup(token)["manual_key"])
    auth.mfa_verify(token, totp(secret, int(clock[0].timestamp()) // 30))
    policy = AuthorizationPolicy(auth)
    org = OrgGovernanceService(auth, policy, SecurityAuditService(auth, policy))

    def confirm(action):
        clock[0] += timedelta(seconds=30)
        return auth.verify_reauth(token, PASSWORD, action_scope=action,
                                  mfa_code=totp(secret, int(clock[0].timestamp()) // 30))["reauth_token"]

    unit = org.create_unit(token, confirm("org_create"), name="Faculty", tier_level=1)
    team = org.create_unit(token, confirm("org_create"), name="Team", tier_level=2, parent_id=unit)
    with pytest.raises(ValidationError):
        org.create_unit(token, confirm("org_create"), name="Group", tier_level=3, parent_id=team)
    org.update_setting(token, confirm("org_settings"), key="tier_mode", value="three_tier")
    group = org.create_unit(token, confirm("org_create"), name="Group", tier_level=3, parent_id=team)
    org.grant_role(token, confirm("role_grant"), user_id=student, role_name="student",
                   scope_type="org", scope_id=group)
    relation = org.assign_guidance(token, confirm("guidance_assign"), org_unit_id=group,
                                   mentor_id=mentor, student_id=student, relation_role="primary_advisor")
    with pytest.raises(ValidationError, match="active guidance relation"):
        org.assign_guidance(token, confirm("guidance_assign"), org_unit_id=group,
                            mentor_id=mentor, student_id=student, relation_role="primary_advisor")
    lead = add_user(db, auth, "scoped-lead", "subject_lead", scope_type="org", scope_id=group)
    auth.provision(lead, PASSWORD, force_change=False)
    lead_token = auth.login("scoped-lead", PASSWORD)["auth_token"]
    lead_proof = auth.verify_reauth(lead_token, PASSWORD, action_scope="guidance_end")["reauth_token"]
    student_token = auth.login("member", PASSWORD)["auth_token"]
    assert org.depart_student(lead_token, lead_proof, org_unit_id=group, student_id=student,
                              reason="Completed degree") == {"ended": 1}
    with pytest.raises(AuthorizationError):
        auth.session(student_token, restricted=True)
    with db.read_connection() as conn:
        assert conn.execute("SELECT status FROM guidance_relations WHERE id=?", (relation,)).fetchone()[0] == "ended"
        assert conn.execute("SELECT count(*) FROM guidance_history WHERE relation_id=?", (relation,)).fetchone()[0] == 2
        assert not policy.grants(conn, student)
        assert conn.execute("SELECT reason FROM guidance_history WHERE event_type='guidance_end'").fetchone()[0] == (
            "Completed degree"
        )


@pytest.mark.parametrize("password", ["Password123!", "Admin12345", "1234567890a", "Qwerty12345!"])
def test_common_passwords_are_denied(security, password):
    db, auth, _ = security
    user = add_user(db, auth, "fixture")
    with pytest.raises(ValidationError):
        auth.provision(user, password)


def test_lockout_records_actor_transition_and_request(security):
    db, auth, _ = security
    user = add_user(db, auth, "fixture", "student")
    auth.provision(user, PASSWORD, force_change=False)
    token = auth.login("fixture", PASSWORD)["auth_token"]
    with db.transaction() as conn:
        conn.executemany("INSERT INTO org_settings VALUES (?,?,?)", [
            ("lockout_max_attempts", "2", auth.stamp()),
            ("lockout_cooldown_seconds", "90", auth.stamp()),
        ])
    with pytest.raises(ValidationError):
        auth.login("fixture", "wrong", request_id="op-123")
    with pytest.raises(ValidationError, match="2026-01-01T00:01:30"):
        auth.login("fixture", "wrong", request_id="123456-abc")
    with pytest.raises(AuthorizationError):
        auth.session(token)
    audit = SecurityAuditService(auth, AuthorizationPolicy(auth))
    rows = audit.list_audit_logs(user, {"result": "denied"})
    assert {(row["action"], row["request_id"]) for row in rows} == {
        ("login_failed", correlation("op-123")), ("login_failed", correlation("123456-abc")),
        ("account_locked", correlation("123456-abc")),
    }
    assert all(row["actor_id"] == user and row["target_type"] == "user" for row in rows)


def test_invitation_requires_one_time_activation(security):
    from youth_research.application.security_bridge import SecurityBridge

    db, auth, clock = security
    clock[0] = datetime.now(UTC)
    admin = add_user(db, auth, "administrator", "admin")
    auth.provision(admin, PASSWORD, force_change=False)
    token = auth.login("administrator", PASSWORD)["auth_token"]
    secret = base64.b32decode(auth.mfa_setup(token)["manual_key"])
    auth.mfa_verify(token, totp(secret, int(clock[0].timestamp()) // 30))
    clock[0] += timedelta(seconds=30)
    reauth = auth.verify_reauth(token, PASSWORD, action_scope="account_admin",
                               mfa_code=totp(secret, int(clock[0].timestamp()) // 30))
    bridge = SecurityBridge(db, "test")
    invite = bridge.dispatch("admin/account_create", {
        "auth_token": token, **reauth, "username": "invitee", "display_name": "Invited",
    }, "op-101")
    with pytest.raises(ValidationError):
        bridge.dispatch("auth/login", {"username": "invitee", "password": PASSWORD}, "op-102")
    invitation = {"activation_token": invite["activation_token"], "password": PASSWORD}
    login = bridge.dispatch("auth/activate", invitation, "op-103")
    assert login["user_id"] == invite["user_id"]
    assert login["state"] == "active"
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/activate", invitation, "op-104")
    with db.read_connection() as conn:
        assert conn.execute("""SELECT account_status,must_change_password,activation_token_hash
            FROM user_auth_credentials WHERE user_id=?""", (invite["user_id"],)).fetchone()[:] == (
            "active", 0, None,
        )
        assert conn.execute("""SELECT actor_id FROM security_audit_logs
            WHERE action='account_activate' AND result='allowed'""").fetchone()[0] == invite["user_id"]

    with db.transaction() as conn:
        conn.execute("""UPDATE user_auth_credentials SET account_status='locked',
            failed_attempts=5,locked_until=? WHERE user_id=?""", (auth.stamp(300), invite["user_id"]))
    clock[0] += timedelta(seconds=30)
    proof = auth.verify_reauth(token, PASSWORD, action_scope="account_admin",
                              mfa_code=totp(secret, int(clock[0].timestamp()) // 30))
    bridge.dispatch("admin/account_reset_password", {
        "auth_token": token, **proof, "user_id": invite["user_id"], "password": "Replacement-Fixture-83",
    }, "op-105")
    with db.read_connection() as conn:
        assert conn.execute("""SELECT account_status,failed_attempts,locked_until,must_change_password
            FROM user_auth_credentials WHERE user_id=?""", (invite["user_id"],)).fetchone()[:] == (
            "active", 0, None, 1,
        )
        assert conn.execute("SELECT revoked_at FROM auth_device_sessions WHERE id=?",
                            (login["session_id"],)).fetchone()[0] is not None
        assert conn.execute("""SELECT actor_id,target_id FROM security_audit_logs WHERE request_id=?
            AND action='account_admin'""", (correlation("op-105"),)).fetchone()[:] == (admin, invite["user_id"])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_local_recovery_and_mfa_survive_bridge_reinstantiation(tmp_path, monkeypatch):
    import json

    from youth_research.application.translation_service import WindowsDpapiProtector
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db)
    user = add_user(db, auth, "release-fixture", "release_manager")
    auth.provision(user, PASSWORD, force_change=False)
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    bridge.dispatch("auth/recovery_request", {"username": "release-fixture"})
    notice, = (tmp_path / "private" / "recovery_outbox").glob("*.dpapi")
    recovery = json.loads(WindowsDpapiProtector().unprotect(notice.read_bytes()))
    assert recovery["user_id"] == user
    new_password = "Updated-Fixture-743"
    bridge.dispatch("auth/recovery_complete", {
        "recovery_token": recovery["recovery_token"], "password": new_password,
    })
    login = bridge.dispatch("auth/login", {"username": "release-fixture", "password": new_password})
    assert login["state"] == "requires_mfa_setup"
    session = {"auth_token": login["auth_token"]}
    setup = bridge.dispatch("auth/mfa_setup", session)
    bridge = Bridge()
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/mfa_verify", {**session, "code": "invalid-code"})
    secret = base64.b32decode(setup["manual_key"])
    code = totp(secret, int(datetime.now(UTC).timestamp()) // 30)
    verified = bridge.dispatch("auth/mfa_verify", {**session, "code": code})
    assert verified["state"] == "active"
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/reauth", {
            **session, "credential": new_password, "action_scope": "audit/logs_export", "mfa_code": code,
        })
    bridge.dispatch("auth/logout", session)
    with db.read_connection() as conn:
        events = {tuple(row) for row in conn.execute(
            "SELECT action,result FROM security_audit_logs WHERE actor_id=?", (user,))}
    assert {
        ("recovery_request", "allowed"), ("recovery_complete", "allowed"),
        ("mfa_setup", "allowed"), ("mfa_verify", "allowed"), ("auth/mfa_verify", "denied"),
        ("auth/reauth", "denied"), ("logout", "allowed"),
    } <= events


def test_authenticated_workbench_role_matrix(tmp_path, monkeypatch):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db, key=bytes(range(32)))
    roles = {
        "student-a": "student", "student-b": "student", "advisor-a": "advisor",
        "advisor-b": "advisor", "lead": "subject_lead", "admin": "admin", "auditor": "auditor",
    }
    actors, sessions = {}, {}
    for name, role in roles.items():
        actors[name] = add_user(db, auth, name, role)
        auth.provision(actors[name], PASSWORD, force_change=False)
        login = auth.login(name, PASSWORD)
        token = login["auth_token"]
        if role == "admin":
            secret = base64.b32decode(auth.mfa_setup(token)["manual_key"])
            auth.mfa_verify(token, totp(secret, int(auth.clock().timestamp()) // 30))
        sessions[name] = {"auth_token": token}
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    owner, student_session = actors["student-a"], sessions["student-a"]
    projects = [
        bridge.dispatch("create_project", {**student_session, "name": name})["project_id"]
        for name in ("Project 1", "Project 2")
    ]
    unit, outsider = str(uuid4()), str(uuid4())
    with db.transaction() as conn:
        for unit_id in (unit, outsider):
            conn.execute("""INSERT INTO org_units(id,name,tier_level,created_at,updated_at)
                VALUES (?, 'Faculty', 1, ?, ?)""", (unit_id, auth.stamp(), auth.stamp()))
        conn.execute("""INSERT INTO guidance_relations
            (id,org_unit_id,mentor_id,student_id,relation_role,project_id,valid_from,created_by)
            VALUES (?,?,?,?,'primary_advisor',?,?,?)""",
            (str(uuid4()), unit, actors["advisor-a"], owner, projects[0], auth.stamp(), actors["advisor-a"]))
        for actor, role, scope_type, scope_id in (
            (actors["advisor-a"], "advisor", "project", projects[0]),
            (actors["lead"], "subject_lead", "org", unit),
        ):
            conn.execute("""INSERT INTO role_grants
                (id,user_id,role_name,scope_type,scope_id,granted_by,valid_from,created_at)
                VALUES (?,?,?,?,?,?,?,?)""", (str(uuid4()), actor, role, scope_type, scope_id, actor,
                                             auth.stamp(), auth.stamp()))
        for project in projects:
            item = str(uuid4())
            conn.execute("""INSERT INTO literature_items
                (id,user_id,title,visibility_level,created_at,updated_at)
                VALUES (?,?,'Sensitive title','L2',?,?)""", (item, owner, auth.stamp(), auth.stamp()))
            conn.execute("""INSERT INTO literature_project_links
                (id,literature_id,project_id,created_at) VALUES (?,?,?,?)""",
                (str(uuid4()), item, project, auth.stamp()))
    for name, session in sessions.items():
        assert bridge.dispatch("auth/status", session)["user_id"] == actors[name]
        if name != "student-a":
            with pytest.raises(AuthorizationError, match="^无权访问此内容或内容不存在$"):
                bridge.dispatch("life_vault/status", {**session, "owner_id": owner})
            bridge.dispatch("create_project", {**session, "name": "Own project"})
            assert [row["name"] for row in bridge.dispatch("list_projects", session)] == ["Own project"]
        for project in projects:
            query = {**session, "owner_id": owner, "project_id": project}
            if name == "student-a" or (name == "advisor-a" and project == projects[0]):
                assert bridge.dispatch("content/literature_count", query) == {"count": 1}
            else:
                with pytest.raises(AuthorizationError, match="^无权访问此内容或内容不存在$"):
                    bridge.dispatch("content/literature_list", query)
    paper = bridge.dispatch("create_paper", {
        **student_session, "title": "Private paper title",
    })["paper_id"]
    bridge._actor_bridge.service.link_paper_project(paper, projects[0])
    bridge.dispatch("workflow_execute", {
        **student_session, "_operation_id": "op-201", "action": "record_submission_round",
        "values": {"paper_id": paper, "round_number": 1, "journal_name": "Private journal"},
    })
    advisor_item = bridge.dispatch("create_advisor_item", {
        **student_session, "title": "Private review title",
    })["advisor_item_id"]
    bridge.dispatch("link_advisor_paper", {**student_session, "item_id": advisor_item, "paper_id": paper})
    bridge.dispatch("add_advisor_communication", {
        **student_session, "_operation_id": "op-202", "advisor_item_id": advisor_item,
        "content": "Private message",
    })
    for name in ("student-a",):
        logs = bridge.dispatch("audit/logs_list", sessions[name])
        assert {(row["action"], row["request_id"]) for row in logs} >= {
            ("submission", correlation("op-201")), ("review", correlation("op-202")),
        }
        assert "Private" not in str(logs)
    advisor_logs = bridge.dispatch("audit/logs_list", sessions["advisor-a"])
    assert {(row["action"], row["scope"]) for row in advisor_logs
            if row["target_type"] in {"submission", "review"}} == {
        ("submission", projects[0]), ("review", projects[0]),
    }
    assert bridge.dispatch("workbench/data/health_check", sessions["student-b"])["ok"]
    lead = sessions["lead"]

    def confirm(action):
        return bridge.dispatch("auth/reauth", {**lead, "credential": PASSWORD, "action_scope": action})

    child = bridge.dispatch("org/create_unit", {
        **lead, **confirm("org_create"), "name": "Team", "tier_level": 2, "parent_id": unit,
    })
    assert {row["id"] for row in bridge.dispatch("org/tree", lead)} == {unit, child}
    with pytest.raises(AuthorizationError):
        bridge.dispatch("org/create_unit", {
            **lead, **confirm("org_create"), "name": "Foreign team", "tier_level": 2, "parent_id": outsider,
        })
    with pytest.raises(AuthorizationError):
        bridge.dispatch("org/grant_role", {
            **lead, **confirm("role_grant"), "user_id": actors["lead"], "role_name": "admin",
            "scope_type": "global",
        })
    own_project = bridge.dispatch("list_projects", lead)[0]["id"]
    grant = bridge.dispatch("org/grant_role", {
        **lead, **confirm("role_grant"), "user_id": owner, "role_name": "advisor",
        "scope_type": "project", "scope_id": own_project, "valid_until": auth.stamp(3600),
    })
    bridge.dispatch("org/revoke_role", {**lead, **confirm("role_revoke"), "grant_id": grant})
    bridge._clear_actor_bridge()


@pytest.mark.parametrize(("route", "foreign_params"), [
    ("content/literature_list", {"owner_id": "foreign"}),
    ("org/grant_role", {"user_id": "foreign", "role_name": "admin", "scope_type": "global"}),
    ("life_vault/status", {"owner_id": "foreign"}),
    ("list_literature", {"owner_id": "foreign"}),
    ("list_projects", {"owner_id": "foreign"}),
])
def test_r2_denial_audit_attribution(tmp_path, monkeypatch, route, foreign_params):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db)
    actor = add_user(db, auth, "caller", "student")
    foreign = add_user(db, auth, "foreign", "student")
    auth.provision(actor, PASSWORD, force_change=False)
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    login = bridge.dispatch("auth/login", {"username": "caller", "password": PASSWORD})
    params = {key: foreign if value == "foreign" else value for key, value in foreign_params.items()}
    with pytest.raises(AuthorizationError, match="^无权访问此内容或内容不存在$"):
        bridge.dispatch(route, {**params, "auth_token": login["auth_token"], "_operation_id": "Secret-2024"})
    with db.read_connection() as conn:
        rows = conn.execute("""SELECT actor_id, action, target_type, target_id, result, request_id
            FROM security_audit_logs WHERE request_id=?""", (correlation("Secret-2024"),)).fetchall()
    assert len(rows) == 1
    assert rows[0]["target_type"]
    assert rows[0][:2] == (actor, route)
    assert rows[0][3:] == (foreign, "denied", correlation("Secret-2024"))


def test_r2_totp_step_zero_replay(security):
    db, auth, clock = security
    clock[0] = datetime(1970, 1, 1, tzinfo=UTC)
    user = add_user(db, auth, "epoch", "student")
    auth.provision(user, PASSWORD, force_change=False)
    token = auth.login("epoch", PASSWORD)["auth_token"]
    setup = auth.mfa_setup(token)
    code = totp(base64.b32decode(setup["manual_key"]), 0)
    auth.mfa_verify(token, code)
    with pytest.raises(AuthorizationError):
        auth.mfa_verify(token, code)


def test_r2_failed_recovery_delivery_preserves_token(security):
    db, auth, _ = security
    user = add_user(db, auth, "recipient", "student")
    auth.provision(user, PASSWORD, force_change=False)
    auth.request_recovery("recipient", lambda *_: None)
    with db.read_connection() as conn:
        original = auth._credentials(conn, user)["recovery_token_hash"]

    def reject_delivery(*_):
        raise OSError("outbox unavailable")

    with pytest.raises(OSError):
        auth.request_recovery("recipient", reject_delivery, "delivery-failed")
    with db.read_connection() as conn:
        assert auth._credentials(conn, user)["recovery_token_hash"] == original
        row = conn.execute("""SELECT actor_id, action, result FROM security_audit_logs
            WHERE request_id=?""", (correlation("delivery-failed"),)).fetchone()
        assert tuple(row) == (user, "recovery_request", "error")


def test_r2_multi_user_vault(tmp_path, monkeypatch):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db)
    primary = bridge.service.user_id
    other = add_user(db, auth, "second-vault-owner", "student")
    for actor in (primary, other):
        auth.provision(actor, PASSWORD, force_change=False)
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
        first_username = conn.execute("SELECT username FROM users WHERE id=?", (primary,)).fetchone()[0]
    first = {"auth_token": auth.login(first_username, PASSWORD)["auth_token"]}
    second = {"auth_token": auth.login("second-vault-owner", PASSWORD)["auth_token"]}
    assert bridge.dispatch("life_vault/enable", {**first, "passphrase": "first-life-vault-99"})["unlocked"]
    assert bridge.dispatch("life_vault/enable", {**second, "passphrase": "second-life-vault-99"})["unlocked"]
    assert (tmp_path / "life" / "life_vault.enc").is_file()
    assert (tmp_path / "life" / "users" / other / "life_vault.enc").is_file()
    assert (tmp_path / "private" / "users" / other / "life-vault.key.json").is_file()
    assert bridge.dispatch("finance/ledger", second)
    assert bridge.dispatch("daily_review_snapshot", second)
    assert bridge.dispatch("life_vault/lock", second)["locked"]
    assert bridge.dispatch("life_vault/unlock", {**second, "passphrase": "second-life-vault-99"})["unlocked"]
    with pytest.raises(AuthorizationError):
        bridge.dispatch("life_vault/status", {**first, "owner_id": other})


def test_r2_offline_local_profile_selection(tmp_path, monkeypatch):
    from youth_research.config.storage_profiles import ProfileCatalog
    from youth_research.flutter_bridge import Bridge

    monkeypatch.delenv("YOUTH_RESEARCH_DATA_DIR", raising=False)
    monkeypatch.delenv("YOUTH_RESEARCH_OFFLINE_PROFILE_ID", raising=False)
    catalog = ProfileCatalog(tmp_path / "catalog", tmp_path / "legacy")
    initial = catalog.create("Organization fixture", "test")
    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(initial.root))
    bridge = Bridge(catalog=catalog)
    db = bridge.service.connection_manager
    organization = bridge.storage.profile_id
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)",
                     (AuthSecurityService(db).stamp(),))
    assert bridge.current_session()["offline_available"] is False
    with pytest.raises(AuthorizationError):
        bridge.open_profile(organization, require_local=True)
    from youth_research.bootstrap import bootstrap_app

    local = catalog.create("Offline fixture", "test")
    bootstrap_app(local.root)
    assert bridge.current_session()["offline_available"] is True
    entered = bridge.dispatch("auth/offline_enter", {})
    assert entered["auth_mode"] == "local"
    assert entered["storage"]["profile_id"] == local.profile_id


@pytest.mark.parametrize(("route", "values", "scope"), [
    ("research/export_package", {}, "research/export_package"),
    ("workbench/jobs/start", {"kind": "research/export_package"}, "research/export_package"),
    ("export_finance", {}, "export_finance"),
    ("profiles/backup", {"confirmed": True}, "profiles/backup"),
    ("workbench/reader/bibliography", {}, "reader/bibliography"),
    ("workbench/reader/export_notes", {}, "reader/export_notes"),
    ("workbench/reader/export_pdf", {}, "reader/export_pdf"),
    ("workbench/data/export_portable_bundle", {}, "data/export_portable_bundle"),
    ("content/literature_export", {}, "content/literature_export"),
    ("audit/logs_export", {}, "audit/logs_export"),
    *[("workflow_execute", {"action": "export_module", "values": {"module": module}}, "workflow_execute")
      for module in ("tasks", "calendar", "research", "literature", "papers", "advisor", "finance", "review")],
])
def test_r2_export_reauth_is_scoped_and_consumed(tmp_path, monkeypatch, route, values, scope):
    from youth_research.application.personal_workbench import PersonalWorkbench
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db)
    user = add_user(db, auth, "exporter", "student")
    auth.provision(user, PASSWORD, force_change=False)
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    token = auth.login("exporter", PASSWORD)["auth_token"]
    params = {"auth_token": token, **values}
    # Test route authorization independently of file generation and background jobs.
    monkeypatch.setattr(Bridge, "_dispatch_workbench", lambda *args: {"exported": True})
    monkeypatch.setattr(PersonalWorkbench, "export_portable_bundle", lambda self: {"exported": True})
    with pytest.raises(AuthorizationError):
        bridge.dispatch(route, params)
    other = auth.verify_reauth(token, PASSWORD, action_scope="different-scope")
    with pytest.raises(AuthorizationError):
        bridge.dispatch(route, {**params, **other})
    proof = auth.verify_reauth(token, PASSWORD, action_scope=scope)
    assert bridge.dispatch(route, {**params, **proof}) is not None
    with pytest.raises(AuthorizationError):
        bridge.dispatch(route, {**params, **proof})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_r2_mfa_rotation_break_glass_and_restarted_outbox(tmp_path, monkeypatch):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db)
    add_user(db, auth, "fixture-admin", "admin")
    member = add_user(db, auth, "fixture-member", "student")
    for username in ("fixture-admin", "fixture-member"):
        with db.read_connection() as conn:
            user_id = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]
        auth.provision(user_id, PASSWORD, force_change=False)
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))

    def enroll(username):
        login = bridge.dispatch("auth/login", {"username": username, "password": PASSWORD})
        session = {"auth_token": login["auth_token"]}
        setup = bridge.dispatch("auth/mfa_setup", session)
        secret = base64.b32decode(setup["manual_key"])
        code = totp(secret, int(datetime.now(UTC).timestamp()) // 30)
        codes = bridge.dispatch("auth/mfa_verify", {**session, "code": code})["recovery_codes"]
        return session, setup, codes

    def proof(session, scope, factor):
        return bridge.dispatch("auth/reauth", {
            **session, "action_scope": scope, "credential": PASSWORD, "mfa_code": factor,
        })

    admin_session, _, admin_codes = enroll("fixture-admin")
    member_session, previous, member_codes = enroll("fixture-member")
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/mfa_rotate", member_session)
    rotated = bridge.dispatch("auth/mfa_rotate", {
        **member_session, **proof(member_session, "auth/mfa_rotate", member_codes[0]),
    })
    assert rotated["manual_key"] != previous["manual_key"]
    assert len(set(rotated["recovery_codes"])) == 8
    with db.transaction() as conn:
        row = auth._credentials(conn, member)
        assert row["last_totp_step"] is None
        assert all(code not in row["recovery_hashes_json"] for code in rotated["recovery_codes"])
        conn.execute("UPDATE user_auth_credentials SET account_status='locked' WHERE user_id=?", (member,))
    bridge.dispatch("auth/recovery_request", {"username": "fixture-member"})
    bridge = Bridge()
    (tmp_path / "private" / "recovery_outbox" / "corrupt.dpapi").write_bytes(b"invalid")
    outbox = bridge.dispatch("admin/recovery_outbox", {
        **admin_session, **proof(admin_session, "admin/recovery_outbox", admin_codes[0]),
    })
    entry, = outbox["items"]
    assert entry["user_id"] == member
    with db.transaction() as conn:
        conn.execute("UPDATE user_auth_credentials SET account_status='active' WHERE user_id=?", (member,))
    fresh = bridge.dispatch("auth/login", {"username": "fixture-member", "password": PASSWORD})
    member_for_vault = {"auth_token": fresh["auth_token"]}
    secret = base64.b32decode(rotated["manual_key"])
    bridge.dispatch("auth/mfa_verify", {
        **member_for_vault, "code": totp(secret, int(datetime.now(UTC).timestamp()) // 30),
    })
    bridge.dispatch("life_vault/enable", {**member_for_vault, "passphrase": "fixture-life-vault"})
    cached_vault = bridge._actor_bridge.service.life_vault
    bridge.dispatch("admin/account_update_status", {
        **admin_session, **proof(admin_session, "account_admin", admin_codes[1]),
        "user_id": member, "status": "disabled",
    })
    assert bridge._actor_bridge is None
    assert cached_vault.status()["locked"]
    bridge.dispatch("admin/account_update_status", {
        **admin_session, **proof(admin_session, "account_admin", admin_codes[2]),
        "user_id": member, "status": "locked",
    })
    bridge.dispatch("admin/account_reset_mfa", {
        **admin_session, **proof(admin_session, "admin/account_reset_mfa", admin_codes[3]),
        "user_id": member, "reason": "Lost device",
    })
    with db.read_connection() as conn:
        row = auth._credentials(conn, member)
        assert (row["account_status"], row["mfa_enabled"], row["mfa_secret_cipher"],
                row["recovery_hashes_json"], row["last_totp_step"], row["must_change_password"]) == (
                    "active", 0, "", "[]", None, 1)
        events = [tuple(event) for event in conn.execute("SELECT * FROM security_audit_logs")]
        assert entry["recovery_token"] not in str(events)
        assert any("recovery_outbox_read" in event for event in events)
        assert any("admin_mfa_reset" in event for event in events)
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/current", member_session)


@pytest.fixture
def authenticated_pair(tmp_path, monkeypatch):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path / "archive"))
    bridge = Bridge()
    db = bridge.service.connection_manager
    auth = AuthSecurityService(db)
    users = [add_user(db, auth, name, "student") for name in ("alpha", "beta")]
    for user in users:
        auth.provision(user, PASSWORD, force_change=False)
    with db.transaction() as conn:
        conn.execute("INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)", (auth.stamp(),))
    sessions = [{"auth_token": auth.login(name, PASSWORD)["auth_token"]} for name in ("alpha", "beta")]
    try:
        yield bridge, auth, users, sessions
    finally:
        bridge._clear_actor_bridge()


def test_r3_owner_only_routes(authenticated_pair, tmp_path):
    bridge, auth, users, (caller, owner) = authenticated_pair
    source = tmp_path / "attachment.txt"
    source.write_text("fixture", encoding="utf-8")
    owner_project = bridge.dispatch("create_project", {**owner, "name": "Owner"})["project_id"]
    caller_project = bridge.dispatch("create_project", {**caller, "name": "Caller"})["project_id"]
    owner_service = bridge.service.__class__(auth.db, users[1], bridge.service.paths)
    attachment = owner_service.add_attachment(source)
    paper = owner_service.research.create_paper(user_id=users[1], title="Owner paper")
    deadline = owner_service.research.add_deadline(
        paper_id=paper, deadline_type="submission", title="Deadline", due_at="2027-01-01T00:00:00+00:00",
    )["deadline_id"]
    item = owner_service.advisor.create_advisor_item(user_id=users[1], title="Owner item")
    caller_service = bridge.service.__class__(auth.db, users[0], bridge.service.paths)
    caller_paper = caller_service.research.create_paper(user_id=users[0], title="Caller paper")
    for method, key, foreign, extra in (
        ("open_attachment", "attachment_id", attachment, {}),
        ("verify_attachment", "attachment_id", attachment, {}),
        ("complete_paper_deadline", "deadline_id", deadline, {}),
        ("link_advisor_project", "item_id", item, {"project_id": caller_project}),
        ("link_advisor_paper", "item_id", item, {"paper_id": caller_paper}),
        ("set_entity_tags", "entity_id", owner_project, {"entity_type": "research_project", "tag_ids": []}),
        ("add_entity_attachment", "entity_id", owner_project, {
            "entity_type": "research_project", "source_path": str(source),
        }),
    ):
        for identity in (foreign, str(uuid4())):
            routes = [(method, {key: identity, **extra})]
            if method in {"open_attachment", "verify_attachment", "complete_paper_deadline"}:
                routes.append(("workflow_execute", {"action": method, "values": {key: identity}}))
            if method in {"set_entity_tags", "add_entity_attachment"}:
                values = {k: v for k, v in extra.items() if k != "entity_type"}
                values["entity"] = f"research_project:{identity}"
                routes.append(("workflow_execute", {"action": method, "values": values}))
            for route, params in routes:
                request = str(uuid4())
                with pytest.raises(AuthorizationError, match="^" + str(AuthorizationError()) + "$"):
                    bridge.dispatch(route, {**caller, **params, "_operation_id": request})
                with auth.db.read_connection() as conn:
                    assert conn.execute("SELECT result FROM security_audit_logs WHERE request_id=?",
                                        (correlation(request),)).fetchone()[0] == "denied"
    for check in (
        lambda: caller_service.common.open_attachment(attachment_id=attachment, user_id=users[0]),
        lambda: caller_service.common.verify_attachment(attachment_id=attachment, user_id=users[0]),
        lambda: caller_service.verify_attachment(attachment),
        lambda: caller_service.set_entity_tags("research_project", owner_project, []),
        lambda: caller_service.complete_paper_deadline(deadline),
        lambda: caller_service.advisor.link_project(advisor_item_id=item, project_id=caller_project, user_id=users[0]),
        lambda: caller_service.advisor.link_paper(advisor_item_id=item, paper_id=caller_paper, user_id=users[0]),
        lambda: caller_service.add_entity_attachment(
            entity_type="research_project", entity_id=owner_project, source_path=str(source)),
    ):
        with pytest.raises(AuthorizationError):
            check()
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT completed_at FROM paper_deadlines WHERE id=?", (deadline,)).fetchone()[0] is None
        assert not conn.execute("SELECT 1 FROM attachment_links").fetchone()
        assert not conn.execute("SELECT 1 FROM advisor_project_links").fetchone()
        assert not conn.execute("SELECT 1 FROM advisor_paper_links").fetchone()
    from youth_research.application.workflow_service import WorkflowService

    for action in ("start_reminders", "notification_test", "notification_preference"):
        with pytest.raises(AuthorizationError):
            WorkflowService(caller_service).execute(action, {}, confirmed=True)
        with pytest.raises(AuthorizationError):
            bridge.dispatch("workflow_execute", {**caller, "action": action, "values": {}})


def test_r3_vault_lock_and_revocation_isolate_drafts(authenticated_pair, tmp_path):
    bridge, auth, users, (first, second) = authenticated_pair
    literature = []
    for user in users:
        service = bridge.service.__class__(auth.db, user, bridge.service.paths)
        literature.append(service.create_literature({"title": "Fixture", "read_status": "inbox", "priority": "medium"}))
    for user, item in zip(users, literature):
        directory = bridge.service.paths.base_dir / "settings" / "users" / user / "reader-drafts"
        directory.mkdir(parents=True)
        (directory / "fixture.json").write_text("{}", encoding="utf-8")
        with auth.db.transaction() as conn:
            conn.execute("""INSERT INTO reader_drafts(user_id,literature_id,note_key,payload_json,updated_at)
                VALUES (?,?,?,'{}',?)""", (user, item, str(uuid4()), auth.stamp()))
    bridge.dispatch("life_vault/enable", {**first, "passphrase": "fixture-life-vault"})
    vault = bridge._actor_bridge.service.life_vault
    bridge.dispatch("auth/logout", second)
    assert bridge._actor_bridge.service.life_vault is vault
    assert vault.status()["unlocked"]
    session_id = auth.session(first["auth_token"])["session_id"]
    bridge.dispatch("auth/revoke_session", {**first, "session_id": session_id})
    assert bridge._actor_bridge is None
    assert vault.status()["locked"]
    assert (bridge.service.paths.base_dir / "settings" / "users" / users[1] / "reader-drafts" / "fixture.json").is_file()
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT user_id FROM reader_drafts").fetchall()[0][0] == users[1]


def test_r3_offline_cli_recovers_sole_admin(tmp_path):
    data = tmp_path / "archive"
    database = data / "database" / "youth_research.db"
    initialize_database(database)
    auth = AuthSecurityService(ConnectionManager(database), key=bytes(range(32)),
                               clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    admin = add_user(auth.db, auth, "only-admin", "admin")
    auth.provision(admin, PASSWORD, force_change=False)
    session = auth.login("only-admin", PASSWORD)
    secret = base64.b32decode(auth.mfa_setup(session["auth_token"])["manual_key"])
    auth.mfa_verify(session["auth_token"], totp(secret, int(auth.clock().timestamp()) // 30))
    issued = []
    auth.request_recovery("only-admin", lambda _user, token: issued.append(token))
    assert issued
    outbox_files = []
    if sys.platform == "win32":
        from youth_research.application.translation_service import WindowsDpapiProtector

        outbox = data / "private" / "recovery_outbox"
        outbox.mkdir(parents=True)
        protector = WindowsDpapiProtector()
        for user, name in ((admin, "admin"), (str(uuid4()), "other")):
            path = outbox / f"{name}.dpapi"
            path.write_bytes(protector.protect(json.dumps({"user_id": user, "recovery_token": issued[0]}).encode()))
            outbox_files.append(path)
    reason = "lost device / private fixture"
    result = subprocess.run([sys.executable, "-m", "youth_research.security_cli", "recover-admin-mfa",
                             "--data-dir", str(data), "--user-id", admin, "--reason", reason],
                            capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    if outbox_files:
        assert not outbox_files[0].exists()
        assert outbox_files[1].exists()
    with pytest.raises(AuthorizationError):
        auth.session(session["auth_token"], restricted=True)
    with pytest.raises(AuthorizationError):
        auth.complete_recovery(issued[0], "Different-Fixture48")
    assert auth.login("only-admin", PASSWORD)["state"] == "requires_mfa_setup"
    with auth.db.read_connection() as conn:
        row = auth._credentials(conn, admin)
        assert (row["mfa_enabled"], row["mfa_required"], row["password_version"]) == (0, 1, 2)
        assert row["recovery_token_hash"] is None
        assert row["recovery_token_expires_at"] is None
        assert row["activation_token_hash"] is None
        event = conn.execute("SELECT * FROM security_audit_logs WHERE action='admin_mfa_recover'").fetchone()
        assert (event["source"], event["target_type"], event["target_id"]) == ("cli", "account", admin)
        assert reason not in str(tuple(event))


def test_r4_cross_user_calendar_workflows(authenticated_pair):
    bridge, auth, (caller_id, owner_id), (caller, _) = authenticated_pair
    service = bridge.service.tasks
    own_task = service.create_task(user_id=caller_id, title="Own").task_id
    foreign_task = service.create_task(user_id=owner_id, title="Foreign").task_id
    event_id = service.create_event(user_id=owner_id, title="Foreign event", start_at="2026-01-01T12:00:00Z")
    template_id = service.create_template(user_id=owner_id, name="Foreign template", items=[])
    cases = [
        ("add_task_dependency", {"predecessor_task_id": own_task, "successor_task_id": foreign_task}),
        ("add_task_dependency", {"predecessor_task_id": foreign_task, "successor_task_id": own_task}),
        ("create_task_from_event", {"event_id": event_id}),
        ("create_task_from_event", {"event_id": str(uuid4())}),
        ("generate_task_template", {"template_id": template_id}),
    ]

    def state(conn):
        return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
                for table in ("tasks", "calendar_events", "task_dependencies", "task_templates")}

    with auth.db.read_connection() as conn:
        before = state(conn)
    for action, values in cases:
        request = str(uuid4())
        with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
            bridge.dispatch("workflow_execute", {**caller, "action": action, "values": values,
                                                 "_operation_id": request})
        with auth.db.read_connection() as conn:
            assert conn.execute("SELECT result FROM security_audit_logs WHERE request_id=?",
                                (correlation(request),)).fetchone()[0] == "denied"
            assert state(conn) == before


def test_r4_secondary_attachment_sources(authenticated_pair, tmp_path):
    bridge, auth, (primary, secondary), (_, session) = authenticated_pair
    protected = [
        "private/life-vault.key.json",
        f"private/users/{primary}/life-vault.key.json",
        f"private/users/{secondary}/life-vault.key.json",
        f"life/users/{primary}/life_vault.enc",
        f"life/users/{secondary}/life_vault.enc",
        "private/baidu-translation.dpapi",
        "private/ai-providers.dpapi",
        "private/recovery_outbox/fixture.dpapi",
    ]
    archive = bridge.service.paths.base_dir
    attachments = archive / "attachments"
    files_before = {path for path in attachments.rglob("*") if path.is_file()}
    for index, relative in enumerate(protected):
        path = archive / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(f"fixture {index}", encoding="utf-8")
        with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
            bridge.dispatch("workflow_execute", {**session, "action": "add_attachment",
                                                 "values": {"source_path": str(path),
                                                            "managed_copy": True}})
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT count(*) FROM attachments WHERE user_id=?", (secondary,)).fetchone()[0] == 0
    assert {path for path in attachments.rglob("*") if path.is_file()} == files_before
    source = tmp_path / "permitted.txt"
    source.write_text("permitted", encoding="utf-8")
    assert bridge.dispatch("workflow_execute", {**session, "action": "add_attachment",
                                               "values": {"source_path": str(source),
                                                          "managed_copy": True}})


def test_r4_workflow_and_bridge_identifier_fields(authenticated_pair):
    import ast
    import inspect
    import textwrap

    from youth_research.application.resource_ownership import (
        IMPORT_PATH_FIELDS, OWNED_FIELDS, OWNED_LIST_FIELDS, POLYMORPHIC_ENTITY_ACTIONS,
        bridge_owned_fields,
    )
    from youth_research.application.workflow_service import OPERATIONS
    from youth_research.flutter_bridge import Bridge

    def target_field(key):
        return key.endswith(("_id", "_ids")) or key in {"entity", "item_key"}

    workflow_fields = {field["key"] for op in OPERATIONS.values() for field in op["fields"]
                       if target_field(field["key"])}
    tree = ast.parse(textwrap.dedent(inspect.getsource(Bridge._dispatch_workbench)))
    keys = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "params":
            keys.append(node.slice)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "params"
                and node.func.attr == "get" and node.args):
            keys.append(node.args[0])
    bridge_fields = {key.value for key in keys if isinstance(key, ast.Constant)
                     and isinstance(key.value, str) and target_field(key.value)}
    bridge, _, _, (session, _) = authenticated_pair
    bridge.dispatch("workflow_snapshot", {**session, "section": "research"})
    personal = bridge._actor_bridge.personal
    personal_tree = ast.parse(textwrap.dedent(inspect.getsource(type(personal).dispatch)))
    handlers = next(node.value for node in ast.walk(personal_tree)
                    if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                        and target.id == "handlers" for target in node.targets))
    for route, handler in zip(handlers.keys, handlers.values):
        method = personal
        attributes = []
        while isinstance(handler, ast.Attribute):
            attributes.append(handler.attr)
            handler = handler.value
        for attribute in reversed(attributes):
            method = getattr(method, attribute)
        fields = {name for name in inspect.signature(method).parameters if target_field(name)}
        classified_for_route = {"operation_id"}
        if route.value in POLYMORPHIC_ENTITY_ACTIONS:
            classified_for_route.add("entity_id")
        for name in set(inspect.signature(method).parameters) & {"source_path", "path", "paths"}:
            if route.value == "backup/drill":
                assert name == "path"  # Local backup validation intentionally opens managed backups.
            else:
                assert IMPORT_PATH_FIELDS.get(route.value) == name, route.value
        assert fields - OWNED_FIELDS.keys() - OWNED_LIST_FIELDS.keys() - classified_for_route == set(), route.value

    for action, operation in OPERATIONS.items():
        for field in operation["fields"]:
            if field["key"] in {"entity", "entity_id"}:
                assert action in POLYMORPHIC_ENTITY_ACTIONS
            if field["key"] in {"source_path", "path", "paths"}:
                assert IMPORT_PATH_FIELDS.get(action) == field["key"]

    classified = {
        "entity", "item_key",  # Polymorphic keys resolved with their resource type.
        "profile_id", "expected_profile_id",  # Local archive profile selection.
    }
    workflow_fields.discard("entity_id")  # Checked action by action above.
    assert (workflow_fields | bridge_fields) - OWNED_FIELDS.keys() - OWNED_LIST_FIELDS.keys() - classified == set()

    for route, action, field, kind in (
        ("jobs/cancel", "jobs/cancel", "job_id", "workbench_job"),
        ("jobs/list", "jobs/list", "job_id", "workbench_job"),
        ("workflow_execute", "generate_task_template", "template_id", "task_template"),
        ("workflow_execute", "structured_review", "template_id", "review_template"),
        ("reader/templates", "reader/templates", "template_id", "reading_note_template"),
        ("reward_items/create", "reward_items/create", "category_id", "reward_category"),
        ("finance/transactions", "finance/transactions", "category_id", "transaction_category"),
    ):
        assert bridge_owned_fields(route, action, route)[field] == kind

    service = personal.service
    for name, requirements in R5_DIRECT_OWNERSHIP.items():
        method = getattr(service, name)
        assert requirements.keys() == {key for key in inspect.signature(method).parameters if target_field(key)}
        method_tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
        guards = {
            node.args[1].id: node.args[0].value
            for node in ast.walk(method_tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_require_owned"
        }
        assert guards == requirements, name

    assert Bridge.DIRECT_ATTACHMENT_FIELDS == set(inspect.signature(service.add_attachment).parameters)
    assert Bridge.WORKFLOW_ATTACHMENT_FIELDS == {
        field["key"] for field in OPERATIONS["add_attachment"]["fields"]
    }


def test_r4_direct_research_services_and_malformed_scalars(authenticated_pair):
    from youth_research.application.workflow_service import WorkflowService

    bridge, _, (caller, owner), (session, _) = authenticated_pair
    bridge.dispatch("workflow_snapshot", {**session, "section": "research"})
    service = bridge._actor_bridge.service
    workflow = WorkflowService(service)
    research = service.research
    project = research.create_project(user_id=owner, name="Foreign project")
    own_project = research.create_project(user_id=caller, name="Own project")
    paper = research.create_paper(user_id=owner, title="Foreign paper")
    from youth_research.application.research_paper_service import ResearchPaperService

    experiment = ResearchPaperService(service.connection_manager, user_id=owner).record_experiment(
        user_id=owner, project_id=project, name="Foreign experiment",
    )
    task = service.tasks.create_task(user_id=owner, title="Foreign task").task_id
    for action, values in [
        ("record_submission_round", {"paper_id": paper, "round_number": 1, "journal_name": "Fixture"}),
        ("record_experiment_reproduction", {"experiment_id": experiment, "success": True, "result_summary": "Fixture"}),
        ("link_project_task", {"project_id": own_project, "task_id": task}),
        ("link_project_paper", {"project_id": own_project, "paper_id": paper}),
        ("create_experiment", {"project_id": project, "name": "Fixture"}),
    ]:
        with pytest.raises(AuthorizationError):
            getattr(service, action)(**values)
        with pytest.raises(AuthorizationError):
            workflow.execute(action, values)
    assert workflow.execute("create_experiment", {"project_id": own_project, "name": "Owned experiment"})
    for malformed in ([], {}, True, "invalid", float("inf")):
        with pytest.raises(ValidationError, match="必须为整数"):
            workflow.execute("record_submission_round", {"paper_id": paper, "round_number": malformed,
                                                         "journal_name": "Fixture"})
    for malformed in ([], {}, "task", ":task", "task:"):
        with pytest.raises(ValidationError, match="关联对象格式无效"):
            workflow.execute("set_entity_tags", {"entity": malformed})


def test_r4_advisor_audit_scope_ignores_client_project(authenticated_pair):
    bridge, auth, (student, _), (session, _) = authenticated_pair
    actual = bridge.dispatch("create_project", {**session, "name": "Actual"})["project_id"]
    unrelated = bridge.dispatch("create_project", {**session, "name": "Unrelated"})["project_id"]
    item = bridge.dispatch("create_advisor_item", {**session, "title": "Review"})["advisor_item_id"]
    bridge.dispatch("link_advisor_project", {**session, "item_id": item, "project_id": actual})
    unit = str(uuid4())
    advisors = [add_user(auth.db, auth, name, "advisor", scope_type="project", scope_id=project)
                for name, project in zip(("actual-advisor", "unrelated-advisor"), (actual, unrelated))]
    with auth.db.transaction() as conn:
        conn.execute("INSERT INTO org_units(id,name,tier_level,created_at,updated_at) VALUES (?, ?, 1, ?, ?)",
                     (unit, "Audit unit", auth.stamp(), auth.stamp()))
        for advisor, project in zip(advisors, (actual, unrelated)):
            conn.execute("""INSERT INTO guidance_relations
                (id,org_unit_id,mentor_id,student_id,relation_role,project_id,valid_from,created_by)
                VALUES (?,?,?,?,'primary_advisor',?,?,?)""",
                (str(uuid4()), unit, advisor, student, project, auth.stamp(), advisor))
    audit = SecurityAuditService(auth, AuthorizationPolicy(auth))
    for method, params in (("add_advisor_communication", {"content": "Fixture"}),
                           ("update_advisor_item", {"changes": {"title": "Updated"}})):
        request = str(uuid4())
        bridge.dispatch(method, {**session, **params, "advisor_item_id": item,
                                 "project_id": unrelated, "_operation_id": request})
        actual_logs = [row for row in audit.list_audit_logs(advisors[0]) if row["request_id"] == correlation(request)]
        assert [(row["action"], row["scope"]) for row in actual_logs] == [("review", actual)]
        assert all(row["request_id"] != correlation(request) for row in audit.list_audit_logs(advisors[1]))


def test_r4_subject_lead_assigns_initial_project_relation(security):
    from youth_research.application.research_paper_service import ResearchPaperService

    db, auth, _ = security
    parent, child = str(uuid4()), str(uuid4())
    with db.transaction() as conn:
        for unit, above, tier in ((parent, None, 1), (child, parent, 2)):
            conn.execute("""INSERT INTO org_units(id,parent_id,name,tier_level,created_at,updated_at)
                VALUES (?,?,?,?,?,?)""", (unit, above, unit, tier, auth.stamp(), auth.stamp()))
    lead = add_user(db, auth, "lead", "subject_lead", scope_type="org", scope_id=parent)
    mentor = add_user(db, auth, "mentor", "advisor", scope_type="org", scope_id=child)
    student = add_user(db, auth, "student", "student", scope_type="org", scope_id=child)
    project = ResearchPaperService(db).create_project(user_id=student, name="First project")
    auth.provision(lead, PASSWORD, force_change=False)
    token = auth.login("lead", PASSWORD)["auth_token"]
    proof = auth.verify_reauth(token, PASSWORD, action_scope="guidance_assign")["reauth_token"]
    policy = AuthorizationPolicy(auth)
    org = OrgGovernanceService(auth, policy, SecurityAuditService(auth, policy))
    relation = org.assign_guidance(token, proof, org_unit_id=child, mentor_id=mentor, student_id=student,
                                   relation_role="primary_advisor", project_id=project)
    with db.read_connection() as conn:
        assert conn.execute("SELECT project_id FROM guidance_relations WHERE id=?", (relation,)).fetchone()[0] == project


def test_r4_change_password_evicts_actor_vault(authenticated_pair):
    bridge, auth, _, (session, _) = authenticated_pair
    bridge.dispatch("life_vault/enable", {**session, "passphrase": "fixture vault password"})
    cached = bridge._actor_bridge
    assert not cached.service.life_vault.status()["locked"]
    other_session = auth.login("alpha", PASSWORD)["auth_token"]
    proof = auth.verify_reauth(session["auth_token"], PASSWORD, action_scope="password_change")["reauth_token"]
    bridge.dispatch("auth/change_password", {**session, "password": "Updated-Fixture48", "reauth_token": proof})
    assert bridge._actor_bridge is None
    assert cached.service.life_vault.status()["locked"]
    with pytest.raises(AuthorizationError):
        auth.session(other_session)


def test_r4_deleted_and_repository_missing_errors_are_uniform(authenticated_pair, monkeypatch):
    from youth_research.infrastructure.database.repositories.base import NotFoundError

    bridge, auth, (caller, owner), (session, _) = authenticated_pair
    calendar = bridge.service.tasks
    deleted = calendar.create_event(user_id=caller, title="Deleted", start_at="2026-01-01T12:00:00Z")
    foreign = calendar.create_event(user_id=owner, title="Foreign", start_at="2026-01-01T12:00:00Z")
    owned = calendar.create_event(user_id=caller, title="Existing", start_at="2026-01-01T12:00:00Z")
    calendar.soft_delete_event(user_id=caller, event_id=deleted, expected_version=1)
    bridge.dispatch("workflow_snapshot", {**session, "section": "calendar"})

    def missing(*args, **kwargs):
        raise NotFoundError("internal_calendar_table:fixture")

    monkeypatch.setattr(bridge._actor_bridge.service, "create_task_from_event", missing)
    for event_id in (deleted, foreign, str(uuid4()), owned):
        request = str(uuid4())
        with pytest.raises(AuthorizationError, match="^无权访问此内容或内容不存在$"):
            bridge.dispatch("workflow_execute", {**session, "action": "create_task_from_event",
                                                 "values": {"event_id": event_id}, "_operation_id": request})
        with auth.db.read_connection() as conn:
            assert conn.execute("SELECT result FROM security_audit_logs WHERE request_id=?",
                                (correlation(request),)).fetchone()[0] == "denied"

R5_DIRECT_OWNERSHIP = {
    "link_paper_task": {"paper_id": "paper", "task_id": "task"},
    "link_paper_advisor": {"paper_id": "paper", "advisor_item_id": "advisor_item"},
    "list_paper_status_history": {"paper_id": "paper"},
    "list_paper_modules": {"paper_id": "paper"},
    "list_paper_deadlines": {"paper_id": "paper"},
    "list_paper_submission_rounds": {"paper_id": "paper"},
    "paper_links": {"paper_id": "paper"},
    "project_links": {"project_id": "research_project"},
    "advisor_links": {"advisor_item_id": "advisor_item"},
}


def test_r5_attachment_archive_confinement(authenticated_pair, tmp_path):
    from pathlib import Path

    bridge, auth, (caller_id, owner_id), (caller, owner) = authenticated_pair
    archive = bridge.service.paths.base_dir
    external = tmp_path / "outside.txt"
    external.write_text("external original", encoding="utf-8")
    foreign_id = bridge.dispatch("add_attachment", {
        **owner, "source_path": str(external), "managed_copy": True,
    })
    bridge.dispatch("life_vault/enable", {**caller, "passphrase": "fixture-life-vault"})
    service = bridge._actor_bridge.service
    protected = [archive / relative for relative in (
        f"settings/users/{owner_id}/reader-drafts/fixture.json",
        "projects/fixture/attachments/project.txt",
        "literature/fixture.pdf",
        "backup/snapshot.zip",
        "attachments/shared/fixture.txt",
        f"attachments/{caller_id}/unregistered.txt",
        "archive-root.txt",
        "life/protected/fixture.txt",
        "private/protected/fixture.txt",
    )]
    for index, path in enumerate(protected):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"protected fixture {index}".encode())
    with auth.db.read_connection() as conn:
        protected.append(Path(conn.execute(
            "SELECT managed_path FROM attachments WHERE id=?", (foreign_id,),
        ).fetchone()[0]))
    database = archive / "database" / "youth_research.db"
    assert database == Path(auth.db.path_string)
    aliases = []
    for name in ("life", "private"):
        target = archive / name / "protected"
        alias = tmp_path / f"{name}-alias"
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(alias))
        else:
            alias.symlink_to(target, target_is_directory=True)
        aliases.append(alias / "fixture.txt")

    def state():
        with auth.db.read_connection() as conn:
            public = [tuple(row) for row in conn.execute("SELECT * FROM attachments ORDER BY id")]
        with service.life_connection_manager.read_connection() as conn:
            private = [tuple(row) for row in conn.execute("SELECT * FROM attachments ORDER BY id")]
        copied = {path: path.read_bytes()
                  for root in (archive / "attachments", service.life_vault.life_dir)
                  for path in root.rglob("*") if path.is_file()}
        return public, private, copied

    # Hold a WAL read snapshot so audit writes cannot change the database file under comparison.
    with auth.db.read_connection() as snapshot:
        snapshot.execute("BEGIN")
        snapshot.execute("SELECT count(*) FROM attachments").fetchone()
        originals = {path: path.read_bytes() for path in [*protected, database]}
        before = state()
        for path in [*protected, database, *aliases]:
            with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
                bridge.dispatch("workflow_execute", {
                    **caller, "action": "add_attachment",
                    "values": {"source_path": str(path), "managed_copy": True},
                })
            with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
                service.add_attachment(path, managed_copy=True, domain_scope="life_private")
            assert state() == before
            assert {original: original.read_bytes() for original in originals} == originals

    owned_id = service.add_attachment(external, managed_copy=True)
    with auth.db.read_connection() as conn:
        owned_path = Path(conn.execute(
            "SELECT managed_path FROM attachments WHERE id=?", (owned_id,),
        ).fetchone()[0])
    private_id = service.add_attachment(owned_path, domain_scope="life_private")
    with service.life_connection_manager.read_connection() as conn:
        assert conn.execute("SELECT managed_path FROM attachments WHERE id=?", (private_id,)).fetchone()[0]
    assert owned_path.read_bytes() == external.read_bytes() == b"external original"


@pytest.mark.parametrize("extra", [
    {"entity_id": "unexpected"}, {"storage_mode": "managed_copy"}, {"managed_copy": "true"},
])
def test_r5_authenticated_attachment_whitelist(authenticated_pair, tmp_path, extra):
    bridge, auth, _, (caller, _) = authenticated_pair
    source = tmp_path / "outside.txt"
    source.write_text("original", encoding="utf-8")
    values = {"source_path": str(source), **extra}
    with pytest.raises(AuthorizationError):
        bridge.dispatch("add_attachment", {**caller, **values})
    with pytest.raises(AuthorizationError):
        bridge.dispatch("workflow_execute", {**caller, "action": "add_attachment", "values": values})
    with auth.db.read_connection() as conn:
        assert not conn.execute("SELECT 1 FROM attachments").fetchone()
    assert source.read_text(encoding="utf-8") == "original"


def test_r5_direct_workbench_ownership(authenticated_pair):
    bridge, auth, users, (caller, _) = authenticated_pair
    bridge.dispatch("workflow_snapshot", {**caller, "section": "research"})
    service = bridge._actor_bridge.service

    def resources(user):
        return {
            "paper_id": service.research.create_paper(user_id=user, title="Paper"),
            "task_id": service.tasks.create_task(user_id=user, title="Task").task_id,
            "advisor_item_id": service.advisor.create_advisor_item(user_id=user, title="Advisor item"),
            "project_id": service.research.create_project(user_id=user, name="Project"),
        }

    own, foreign = map(resources, users)
    for name, requirements in R5_DIRECT_OWNERSHIP.items():
        call = getattr(service, name)
        params = {key: own[key] for key in requirements}
        for key in params:
            with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
                call(**{**params, key: foreign[key]})
    with auth.db.read_connection() as conn:
        for table in ("task_paper_links", "advisor_paper_links"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
    for name, requirements in R5_DIRECT_OWNERSHIP.items():
        getattr(service, name)(**{key: own[key] for key in requirements})


def test_r5_authenticated_jobs_cancel(authenticated_pair, tmp_path, monkeypatch, request):
    from test_m1a_reader_translation import make_pdf

    bridge, auth, users, (caller, owner) = authenticated_pair
    def translate(text, source, target):
        return "Fixture translation"

    bridge.internal_translation = translate
    owner_bridge = type(bridge)(internal_translation=translate)
    request.addfinalizer(owner_bridge._clear_actor_bridge)
    pdf = tmp_path / "paper.pdf"
    make_pdf(pdf)
    jobs = []
    for user, session, client in zip(users, (caller, owner), (bridge, owner_bridge)):
        client.dispatch("workbench/jobs/list", session)
        personal = client._actor_bridge.personal
        # Hold work in its queued state so cancellation does not race a worker.
        monkeypatch.setattr(personal.full_translation.executor, "submit", lambda *args: None)
        monkeypatch.setattr(personal.executor, "submit", lambda *args: None)
        literature = personal.service.research_workspace.import_pdf(
            user_id=user, path=pdf, storage_mode="reference",
        )["literature_id"]
        task = client.dispatch("workbench/reader/translation_prepare", {
            **session, "literature_id": literature, "provider": "internal",
        })
        translation = client.dispatch("workbench/jobs/start", {
            **session, "kind": "reader/full_translate", "params": {"task_id": task["id"]},
        })["job_id"]
        background = client.dispatch("workbench/jobs/start", {
            **session, "kind": "assets/verify", "params": {},
        })["job_id"]
        assert translation == task["id"]
        listed = client.dispatch("workbench/jobs/list", session)["items"]
        assert {row["id"]: row["kind"] for row in listed} == {
            translation: "reader/full_translate", background: "assets/verify",
        }
        assert client.dispatch("workbench/jobs/list", {**session, "job_id": translation})["items"][0]["id"] == translation
        jobs.append((translation, background))
        if session == caller:
            for job_id in jobs[0]:
                assert client.dispatch("workbench/jobs/cancel", {**caller, "job_id": job_id}) == {"requested": True}
    rejected = {}
    for job_id in (*jobs[1], str(uuid4())):
        request_id = f"cancel-denied-{job_id}"
        rejected[correlation(request_id)] = job_id
        with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
            bridge.dispatch("workbench/jobs/cancel", {**caller, "job_id": job_id, "_operation_id": request_id})
        with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
            bridge._actor_bridge.personal.cancel_job(job_id=job_id)
    with auth.db.read_connection() as conn:
        for (translation, _), status in zip(jobs, ("cancelled", "queued")):
            assert conn.execute("SELECT status FROM translation_tasks WHERE id=?",
                                (translation,)).fetchone()[0] == status
        for (_, background), requested in zip(jobs, (1, 0)):
            assert conn.execute("SELECT cancel_requested FROM background_jobs WHERE id=?",
                                (background,)).fetchone()[0] == requested

        for request_id, target in rejected.items():
            row = conn.execute(
                """SELECT actor_id,action,target_type,target_id,result,summary_code
                   FROM security_audit_logs WHERE request_id=?""", (request_id,),
            ).fetchone()
            assert tuple(row) == (
                users[0], "workbench/jobs/cancel", "job",
                target if "-" in target else "", "denied", "denied",
            )
    with pytest.raises(sqlite3.DatabaseError):
        with auth.db.transaction() as conn:
            conn.execute("DELETE FROM security_audit_logs WHERE action='workbench/jobs/cancel'")

    # An owned background job can share the ID of a foreign translation.
    collision = jobs[1][0]
    with auth.db.transaction() as conn:
        conn.execute(
            """INSERT INTO background_jobs(id,user_id,kind,status,created_at,updated_at)
               VALUES (?,?,'assets/verify','queued',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
            (collision, users[0]),
        )
    assert bridge.dispatch("workbench/jobs/cancel", {**caller, "job_id": collision}) == {"requested": True}
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT status FROM translation_tasks WHERE id=?", (collision,)).fetchone()[0] == "queued"
        assert conn.execute("SELECT cancel_requested FROM background_jobs WHERE id=?", (collision,)).fetchone()[0] == 1

    owned_translation = jobs[0][0]
    passphrase = "fixture-life-vault"
    bridge.dispatch("life_vault/enable", {**caller, "passphrase": passphrase})
    for locked in (False, True):
        if locked:
            assert bridge.dispatch("life_vault/lock", caller)["locked"]
        with auth.db.transaction() as conn:
            conn.execute("UPDATE translation_tasks SET status='queued' WHERE id=?", (owned_translation,))
        assert bridge.dispatch("workbench/jobs/cancel", {**caller, "job_id": owned_translation}) == {"requested": True}
        with auth.db.read_connection() as conn:
            assert conn.execute("SELECT status FROM translation_tasks WHERE id=?", (owned_translation,)).fetchone()[0] == "cancelled"


def test_r5_locked_vault_guards_direct_paper_module_update(authenticated_pair):
    from youth_research.application.life_vault_service import LifeVaultLockedError

    bridge, auth, (caller_id, _), (caller, _) = authenticated_pair
    bridge.dispatch("workflow_snapshot", {**caller, "section": "research"})
    service = bridge._actor_bridge.service
    paper = service.research.create_paper(user_id=caller_id, title="Private paper")
    service.common.mark_life_private(user_id=caller_id, entity_type="paper", entity_id=paper)
    service.life_vault.enable("fixture-life-vault", lock_after_enable=True)

    def module():
        with auth.db.read_connection() as conn:
            return dict(conn.execute("SELECT * FROM paper_modules WHERE paper_id=? ORDER BY sort_order",
                                     (paper,)).fetchone())

    before = module()
    with pytest.raises(LifeVaultLockedError):
        service.research.update_module_status(
            paper_id=paper, module_type=before["module_type"], status=before["status"], notes="blocked",
        )
    assert module() == before


@pytest.mark.parametrize("predecessors", ['["first","missing"]', "first,missing"])
def test_r5_template_unknown_predecessor_rolls_back(authenticated_pair, predecessors):
    bridge, auth, (caller, _), _ = authenticated_pair
    service = bridge.service.tasks
    template = service.create_template(user_id=caller, name="Invalid predecessor", items=[
        {"local_key": "first", "title": "First"},
        {"local_key": "second", "title": "Second", "predecessor_local_keys_json": predecessors},
    ])

    def state():
        with auth.db.read_connection() as conn:
            return [[tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
                    for table in ("tasks", "task_dependencies")]

    before = state()
    with pytest.raises(ValidationError, match="Unknown template predecessor: missing"):
        service.generate_from_template(user_id=caller, template_id=template)
    assert state() == before


def test_r6_import_routes_confine_archive(authenticated_pair, tmp_path, monkeypatch):
    from test_m1a_reader_translation import make_pdf

    bridge, auth, (caller_id, victim_id), (caller, _) = authenticated_pair
    bridge.dispatch("workbench/jobs/list", caller)
    personal = bridge._actor_bridge.personal
    service = personal.service
    submitted = []
    monkeypatch.setattr(personal.executor, "submit", lambda *args: submitted.append(args))
    archive = service.paths.base_dir
    external = tmp_path / "external.pdf"
    make_pdf(external)
    project = service.research.create_project(user_id=caller_id, name="Import project")
    asset = service.research.add_asset(
        user_id=caller_id, project_id=project, name="Existing asset", asset_type="other",
        source_path=external, legacy_compat=True,
    )
    protected = [archive / relative for relative in (
        f"private/users/{victim_id}/life-vault.key.json",
        "private/recovery_outbox/fixture.json", "private/fixture.dpapi",
        f"attachments/{victim_id}/fixture.pdf",
        f"settings/users/{victim_id}/reader-drafts/fixture.json",
        "projects/fixture.pdf", "literature/fixture.pdf", "backup/fixture.pdf", "life/fixture.pdf",
    )]
    for path in protected:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(external.read_bytes())
    alias = tmp_path / "private-alias"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(archive / "private"), str(alias))
    else:
        alias.symlink_to(archive / "private", target_is_directory=True)

    def requests(path):
        value = str(path)
        metadata = dict(author="Researcher", version=1, confidentiality="internal", status="draft")
        return (
            ("create_research_asset", {"project_id": project, "name": "Import", "asset_type": "document",
                                       "type_metadata": metadata, "source_path": value}),
            ("workflow_execute", {"action": "import_pdf", "values": {"path": value, "storage_mode": "reference"}}),
            ("workbench/reader/import_pdfs", {"paths": [value]}),
            ("workbench/jobs/start", {"kind": "assets/import", "params": {"project_id": project, "paths": [value],
                            "asset_type": "document", "type_metadata": metadata}}),
            ("workbench/assets/relocate", {"asset_id": asset, "path": value, "accept_changed": True}),
        )

    def state():
        tables = ("research_assets", "asset_versions", "literature_files", "literature_items",
                  "background_jobs", "attachments", "operation_logs")
        with auth.db.read_connection() as conn:
            rows = {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
                    for table in tables}
        files = {path: path.read_bytes() for directory in ("projects", "attachments", "literature", "life")
                 for path in (archive / directory).rglob("*") if path.is_file()}
        return rows, files

    before = state()
    database = archive / "database/youth_research.db"
    if sys.platform == "win32":
        protected.append("\\\\?\\" + str(database))
    with auth.db.read_connection() as conn:
        audit_start = conn.execute("SELECT coalesce(max(rowid), 0) FROM security_audit_logs").fetchone()[0]
    denied_paths = (*protected, database, alias / "fixture.dpapi")
    expected_actions = []
    for path in denied_paths:
        for method, params in requests(path):
            with pytest.raises(AuthorizationError, match="无权访问此内容或内容不存在"):
                bridge.dispatch(method, {**caller, **params})
            expected_actions.append(method)
    with auth.db.read_connection() as conn:
        denied = conn.execute("""SELECT * FROM security_audit_logs
            WHERE rowid>? AND result='denied' ORDER BY rowid""", (audit_start,)).fetchall()
    assert [row["action"] for row in denied] == expected_actions
    assert all(row["actor_id"] == caller_id and row["source"] == "bridge" for row in denied)
    assert all(row["summary_code"] == "denied" for row in denied)
    audit_payload = json.dumps([dict(row) for row in denied])
    assert all(str(path.name if hasattr(path, "name") else path) not in audit_payload for path in denied_paths)
    assert caller["auth_token"] not in audit_payload

    assert state() == before
    assert submitted == []
    for method, params in requests(external):
        result = bridge.dispatch(method, {**caller, **params})
        assert result
        if method == "workbench/reader/import_pdfs":
            assert result["items"][0]["status"] == "imported"
        if method == "workbench/jobs/start":
            (run, *args), = submitted
            run(*args)
            job = bridge.dispatch("workbench/jobs/list", {**caller, "job_id": result["job_id"]})["items"][0]
            assert job["status"] == "completed"
            assert json.loads(job["result_json"])["items"][0]["status"] == "imported"


def test_r6_direct_attachment_tag_and_advisor_ownership(authenticated_pair, tmp_path):
    bridge, auth, (caller_id, victim_id), (caller, victim) = authenticated_pair
    source = tmp_path / "attachment.txt"
    source.write_text("fixture", encoding="utf-8")
    attachment = bridge.dispatch("add_attachment", {**victim, "source_path": str(source), "category": "original"})
    bridge.dispatch("workbench/jobs/list", caller)
    service = bridge._actor_bridge.service
    paper = service.research.create_paper(user_id=victim_id, title="Foreign paper")
    project = service.research.create_project(user_id=victim_id, name="Foreign project")
    with pytest.raises(AuthorizationError):
        service.update_attachment_category(attachment, "changed")
    with pytest.raises(AuthorizationError):
        service.tags_for_entity("paper", paper)
    for links in ({"project_ids": [project]}, {"paper_ids": [paper]}):
        with pytest.raises(AuthorizationError):
            service.advisor.create_advisor_item(user_id=caller_id, title="Forbidden link", **links)
    with auth.db.read_connection() as conn:
        assert conn.execute("SELECT category FROM attachments WHERE id=?", (attachment,)).fetchone()[0] == "original"
        assert not conn.execute("SELECT 1 FROM advisor_items WHERE title='Forbidden link'").fetchone()


@pytest.mark.parametrize("predecessors", ["[", '"first"', '["unknown"]'])
def test_r6_invalid_template_predecessors_before_task_creation(authenticated_pair, monkeypatch, predecessors):
    from youth_research.application.task_calendar_service import ValidationError

    bridge, auth, (caller_id, _), (caller, _) = authenticated_pair
    bridge.dispatch("workbench/jobs/list", caller)
    tasks = bridge._actor_bridge.service.tasks
    template = tasks.create_template(user_id=caller_id, name="Invalid", items=[
        {"local_key": "first", "title": "First"},
        {"local_key": "second", "title": "Second", "predecessor_local_keys_json": predecessors},
    ])

    def reject_insert(conn):
        conn.set_trace_callback(statements.append)

    statements = []
    manager = tasks.connection_manager
    connect = manager.connect

    def traced_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        reject_insert(conn)
        return conn

    monkeypatch.setattr(manager, "connect", traced_connect)
    with pytest.raises(ValidationError):
        tasks.generate_from_template(user_id=caller_id, template_id=template)
    assert not any(sql.lstrip().upper().startswith("INSERT") for sql in statements)


def test_r6_managed_attachment_snapshot_survives_migration(authenticated_pair, tmp_path):
    from pathlib import Path

    bridge, auth, (caller_id, _), (caller, _) = authenticated_pair
    source = tmp_path / "source.txt"
    source.write_bytes(b"attachment snapshot")
    first = bridge.dispatch("add_attachment", {**caller, "source_path": str(source), "managed_copy": True})
    service = bridge._actor_bridge.service

    def attachment(identity):
        with auth.db.read_connection() as conn:
            return conn.execute("SELECT * FROM attachments WHERE id=?", (identity,)).fetchone()

    first_path = Path(attachment(first)["managed_path"])
    second = bridge.dispatch("add_attachment", {**caller, "source_path": str(first_path)})
    row = attachment(second)
    second_path = Path(row["managed_path"])
    assert row["storage_mode"] == "managed_copy"
    assert second_path != first_path
    assert Path(row["original_path"]) == second_path
    service.common.mark_life_private(user_id=caller_id, entity_type="attachment", entity_id=first)
    assert bridge.dispatch("life_vault/enable", {**caller, "passphrase": "fixture-life-vault"})["enabled"]
    assert not first_path.exists()
    assert second_path.read_bytes() == b"attachment snapshot"


def test_r6_local_vault_background_job_cancel(tmp_path, monkeypatch):
    from youth_research.flutter_bridge import Bridge

    monkeypatch.setenv("YOUTH_RESEARCH_DATA_DIR", str(tmp_path / "archive"))
    bridge = Bridge()
    personal = bridge.personal
    try:
        assert bridge.dispatch("life_vault/enable", {"passphrase": "fixture-life-vault"})["enabled"]
        job_id = str(uuid4())
        manager = personal.service.life_connection_manager
        with manager.transaction() as conn:
            conn.execute(
                """INSERT INTO background_jobs(id,user_id,kind,status,created_at,updated_at)
                   VALUES (?,?,'finance/import_preview','queued',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
                (job_id, personal.user),
            )
        assert personal.cancel_job(job_id=job_id) == {"requested": True}
        with manager.read_connection() as conn:
            assert conn.execute("SELECT cancel_requested FROM background_jobs WHERE id=?", (job_id,)).fetchone()[0] == 1
    finally:
        personal.close()



@pytest.mark.parametrize("parent", ["missing", "second"])
def test_template_rejects_unknown_or_forward_parent(authenticated_pair, parent):
    bridge, auth, (caller_id, _), (caller, _) = authenticated_pair
    bridge.dispatch("workbench/jobs/list", caller)
    tasks = bridge._actor_bridge.service.tasks
    template = tasks.create_template(user_id=caller_id, name="Invalid parent", items=[
        {"local_key": "first", "title": "First", "parent_local_key": parent},
        {"local_key": "second", "title": "Second"},
    ])
    with pytest.raises(ValidationError, match="Unknown or forward-referenced"):
        tasks.generate_from_template(user_id=caller_id, template_id=template)
    with auth.db.read_connection() as conn:
        assert not conn.execute(
            "SELECT 1 FROM tasks WHERE user_id=? AND title IN ('First','Second')", (caller_id,),
        ).fetchone()


@pytest.mark.parametrize("action", ["validate_backup", "restore_backup", "create_backup"])
def test_authenticated_workflow_blocks_direct_backup_actions(authenticated_pair, action):
    from youth_research.application.workflow_service import WorkflowService

    bridge, _, _, (caller, _) = authenticated_pair
    bridge.dispatch("workbench/jobs/list", caller)
    with pytest.raises(AuthorizationError):
        WorkflowService(bridge._actor_bridge.service).execute(action, {}, confirmed=True)


def test_authenticated_link_children_are_filtered(authenticated_pair):
    bridge, auth, (owner, other), (caller, _) = authenticated_pair
    bridge.dispatch("workflow_snapshot", {**caller, "section": "research"})
    service = bridge._actor_bridge.service
    own_project = service.research.create_project(user_id=owner, name="Own project")
    hidden_project = service.research.create_project(user_id=other, name="Other project")
    own_paper = service.research.create_paper(user_id=owner, title="Own paper")
    hidden_paper = service.research.create_paper(user_id=other, title="Other paper")
    own_advisor = service.advisor.create_advisor_item(user_id=owner, title="Own advisor")
    with auth.db.transaction() as conn:
        for project, paper in [(own_project, own_paper), (own_project, hidden_paper), (hidden_project, own_paper)]:
            conn.execute("INSERT INTO project_paper_links(id,project_id,paper_id,created_at) VALUES (?,?,?,?)",
                         (str(uuid4()), project, paper, auth.stamp()))
        for project in (own_project, hidden_project):
            conn.execute("INSERT INTO advisor_project_links(id,advisor_item_id,project_id,created_at) VALUES (?,?,?,?)",
                         (str(uuid4()), own_advisor, project, auth.stamp()))
        for paper in (own_paper, hidden_paper):
            conn.execute("INSERT INTO advisor_paper_links(id,advisor_item_id,paper_id,created_at) VALUES (?,?,?,?)",
                         (str(uuid4()), own_advisor, paper, auth.stamp()))
    assert [row["id"] for row in service.project_links(own_project)["papers"]] == [own_paper]
    assert [row["id"] for row in service.paper_links(own_paper)["projects"]] == [own_project]
    advisor = service.advisor_links(own_advisor)
    assert [row["id"] for row in advisor["projects"]] == [own_project]
    assert [row["id"] for row in advisor["papers"]] == [own_paper]


def test_owned_asset_snapshot_reimport_and_nested_source_path(authenticated_pair, tmp_path):
    from pathlib import Path
    from test_m1a_reader_translation import make_pdf

    bridge, auth, (owner, other), (caller, _) = authenticated_pair
    bridge.dispatch("workflow_snapshot", {**caller, "section": "research"})
    service = bridge._actor_bridge.service
    source = tmp_path / "document.pdf"
    make_pdf(source)
    project = service.research.create_project(user_id=owner, name="Owner project")
    foreign_project = service.research.create_project(user_id=other, name="Other project")
    params = {
        "project_id": project, "name": "Reimported copy", "asset_type": "document",
        "type_metadata": {"author": "Researcher", "version": 1, "confidentiality": "internal", "status": "draft"},
    }
    snapshots = []
    for user, identity in ((owner, project), (other, foreign_project)):
        asset = service.research.add_asset(
            user_id=user, project_id=identity, name="Source", asset_type="other", source_path=source,
            legacy_compat=True,
        )
        with auth.db.read_connection() as conn:
            snapshots.append(Path(conn.execute("SELECT snapshot_path FROM asset_versions WHERE asset_id=?",
                                               (asset,)).fetchone()[0]))
    with pytest.raises(AuthorizationError):
        bridge.dispatch("workbench/assets/create", {**caller, **params, "source_path": str(snapshots[1])})
    created = bridge.dispatch("workbench/assets/create", {**caller, **params, "source_path": str(snapshots[0])})
    with auth.db.read_connection() as conn:
        row = conn.execute("SELECT user_id,project_id FROM research_assets WHERE id=?", (created["asset_id"],)).fetchone()
    assert tuple(row) == (owner, project)


def test_non_string_factors_and_reauth_proofs_are_rejected_and_audited(authenticated_pair):
    bridge, auth, _, (caller, _) = authenticated_pair
    with pytest.raises(AuthorizationError):
        auth.mfa_verify(caller["auth_token"], {"code": "fixture-secret"})
    with pytest.raises(AuthorizationError):
        bridge.dispatch("auth/mfa_disable", {**caller, "reauth_token": {"proof": "fixture-secret"}})
    with auth.db.read_connection() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM security_audit_logs WHERE result='denied'")]
    assert any(row["action"] == "mfa_verify" for row in rows)
    assert any(row["action"] == "auth/mfa_disable" for row in rows)
    assert "fixture-secret" not in json.dumps(rows)
