"""Archive-local password, MFA, session and reauthentication lifecycle."""

import base64
import hashlib
import hmac
import json
import secrets
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode
from uuid import uuid4

from youth_research.domain.task_errors import ValidationError
from youth_research.infrastructure.crypto.life_vault_crypto import decrypt_aes_gcm, encrypt_aes_gcm
from youth_research.infrastructure.database.seed import seed_user_defaults


class AuthorizationError(ValidationError):
    def __init__(self):
        super().__init__("无权访问此内容或内容不存在")


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310000).hex()


def totp(secret, step):
    mac = hmac.digest(secret, step.to_bytes(8, "big"), "sha1")
    offset = mac[-1] & 15
    return f"{(int.from_bytes(mac[offset:offset + 4], 'big') & 0x7fffffff) % 1000000:06d}"


class AuthSecurityService:
    def __init__(self, db, *, key=None, archive_id="", clock=None, threshold=5, cooldown=300):
        self.db = db
        self.key = key
        self.archive_id = archive_id
        self.clock = clock or (lambda: datetime.now(UTC))
        self.threshold = threshold
        self.cooldown = cooldown

    def stamp(self, seconds=0):
        return (self.clock().astimezone(UTC) + timedelta(seconds=seconds)).isoformat()

    def _credentials(self, conn, user_id):
        return conn.execute("""SELECT c.*, u.username FROM user_auth_credentials c
            JOIN users u ON u.id=c.user_id WHERE c.user_id=? AND u.is_deleted=0
            AND u.status='active'""", (user_id,)).fetchone()

    def _password_values(self, username, password):
        if (len(password) < 10 or len(password) > 1024 or username.casefold() in password.casefold()
                or re.sub(r"[^a-z0-9]", "", password.casefold()) in
                {"password123", "admin12345", "1234567890a", "qwerty12345", "password1234", "letmein123"}
                or not all(any(predicate(c) for c in password) for predicate in
                           (str.isupper, str.islower, str.isdigit))):
            raise ValidationError("密码须至少十位，包含大小写字母和数字，且不能包含账号")
        salt = secrets.token_bytes(16)
        return password_hash(password, salt), salt.hex()

    def provision(self, user_id, password, *, force_change=True):
        """Trusted provisioning entry point. Callers must authorize account creation."""
        with self.db.transaction() as conn:
            user = conn.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
            if user is None:
                raise AuthorizationError()
            hashed, salt = self._password_values(user["username"], password)
            if not conn.execute("SELECT 1 FROM life_vault_configs WHERE user_id=? AND enabled=1",
                                (user_id,)).fetchone():
                seed_user_defaults(conn, user_id)
            conn.execute("""INSERT INTO user_auth_credentials
                (user_id,password_hash,password_salt,must_change_password,created_at,updated_at)
                VALUES (?,?,?,?,?,?)""", (user_id, hashed, salt, int(force_change), self.stamp(), self.stamp()))

    def bootstrap_admin(self, user_id, password):
        """Initialize the first administrator from a trusted archive maintenance process."""
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM role_grants WHERE role_name='admin'").fetchone():
                raise AuthorizationError()
            self.provision(user_id, password)
            now = self.stamp()
            conn.execute("""INSERT INTO role_grants
                (id,user_id,role_name,scope_type,granted_by,valid_from,created_at)
                VALUES (?,?,'admin','global',?,?,?)""", (str(uuid4()), user_id, user_id, now, now))
            conn.execute("""INSERT INTO org_settings VALUES ('auth_mode','authenticated',?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""", (now,))

    def _lockout_settings(self, conn):
        settings = dict(conn.execute("""SELECT key,value FROM org_settings
            WHERE key IN ('lockout_max_attempts','lockout_cooldown_seconds')"""))
        return (int(settings.get("lockout_max_attempts", self.threshold)),
                int(settings.get("lockout_cooldown_seconds", self.cooldown)))

    def _audit(self, conn, actor, action, request_id=None, *, result="allowed", project_id=None,
               paper_id=None, advisor_item_id=None, source="bridge", summary_code=None):
        from youth_research.application.org_rbac_service import AuthorizationPolicy, SecurityAuditService

        projects = set()
        if action in {"submission", "review"}:
            if action == "submission" and paper_id:
                projects.update(row[0] for row in conn.execute(
                    """SELECT link.project_id FROM project_paper_links link
                       JOIN papers p ON p.id=link.paper_id
                       JOIN research_projects pr ON pr.id=link.project_id AND pr.user_id=p.user_id
                       WHERE p.id=? AND p.user_id=? AND p.is_deleted=0 AND pr.is_deleted=0""",
                    (paper_id, actor)))
            if action == "review" and advisor_item_id:
                projects.update(row[0] for row in conn.execute("""
                    WITH linked_projects AS (
                        SELECT project_id FROM advisor_project_links WHERE advisor_item_id=?
                        UNION SELECT p.project_id FROM advisor_paper_links a
                        JOIN papers paper ON paper.id=a.paper_id AND paper.is_deleted=0
                        JOIN project_paper_links p ON p.paper_id=a.paper_id
                        WHERE a.advisor_item_id=? AND paper.user_id=?
                    )
                    SELECT pr.id FROM linked_projects link
                    JOIN research_projects pr ON pr.id=link.project_id
                    JOIN advisor_items item ON item.id=? AND item.user_id=pr.user_id
                    WHERE item.user_id=? AND item.is_deleted=0 AND pr.is_deleted=0
                    """, (advisor_item_id, advisor_item_id, actor, advisor_item_id, actor)))
        elif project_id:
            projects.add(project_id)
        audit = SecurityAuditService(self, AuthorizationPolicy(self))
        for scope in sorted(projects) or [None]:
            audit.record(conn, actor_id=actor, action=action, target_id=actor, scope=scope,
                         request_id=request_id, result=result, source=source, summary_code=summary_code)

    def recover_admin_mfa(self, admin_user_id: str, *, reason: str, revoke_sessions: bool = True):
        """Reset an administrator's MFA enrollment from trusted offline maintenance."""
        from youth_research.application.org_rbac_service import AuthorizationPolicy

        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("A recovery reason is required")
        if not revoke_sessions:
            raise ValidationError("Administrator MFA recovery requires session revocation")
        with self.db.transaction() as conn:
            row = self._credentials(conn, admin_user_id)
            if row is None:
                raise AuthorizationError()
            AuthorizationPolicy(self).require_admin(conn, admin_user_id)
            now = self.stamp()
            conn.execute("""UPDATE user_auth_credentials SET mfa_enabled=0,mfa_required=1,
                mfa_secret_cipher='',recovery_hashes_json='[]',last_totp_step=NULL,
                recovery_token_hash=NULL,recovery_token_expires_at=NULL,activation_token_hash=NULL,
                password_version=password_version+1,
                account_status=CASE WHEN account_status='locked' THEN 'active' ELSE account_status END,
                failed_attempts=0,locked_until=NULL,updated_at=? WHERE user_id=?""", (now, admin_user_id))
            conn.execute("""UPDATE auth_device_sessions SET revoked_at=?
                WHERE user_id=? AND revoked_at IS NULL""", (now, admin_user_id))
            conn.execute("""UPDATE auth_reauth_tokens SET used_at=?
                WHERE user_id=? AND used_at IS NULL""", (now, admin_user_id))
            self._audit(conn, admin_user_id, "admin_mfa_recover", source="cli",
                        summary_code="admin_mfa_reenrollment_required")

        self._purge_recovery_outbox(admin_user_id)

    def _purge_recovery_outbox(self, user_id):
        from youth_research.application.translation_service import WindowsDpapiProtector

        database_dir = Path(self.db.path_string).parent
        roots = {database_dir}
        if database_dir.name == "database":
            roots.add(database_dir.parent)
        with self.db.transaction() as conn:
            credentials = self._credentials(conn, user_id)
            for root in roots:
                outbox = root / "private" / "recovery_outbox"
                if not outbox.resolve().is_relative_to(root.resolve()):
                    continue
                for path in outbox.glob("*.dpapi"):
                    if path.is_symlink():
                        continue
                    try:
                        notice = json.loads(WindowsDpapiProtector().unprotect(path.read_bytes()))
                    except (OSError, ValueError, TypeError, RuntimeError):
                        continue
                    if not isinstance(notice, dict) or notice.get("user_id") != user_id:
                        continue
                    # Preserve notices issued after the recovery transaction committed.
                    if credentials and any(
                        isinstance(token := notice.get(key), str)
                        and digest(token) == credentials[f"{key}_hash"]
                        for key in ("recovery_token", "activation_token")
                    ):
                        continue
                    path.unlink(missing_ok=True)

    def _failed_factor(self, conn, row, request_id=None):
        attempts = row["failed_attempts"] + 1
        threshold, cooldown = self._lockout_settings(conn)
        if attempts < threshold:
            conn.execute("UPDATE user_auth_credentials SET failed_attempts=?,updated_at=? WHERE user_id=?",
                         (attempts, self.stamp(), row["user_id"]))
            return
        conn.execute("""UPDATE user_auth_credentials SET failed_attempts=?,account_status='locked',
            locked_until=?,updated_at=? WHERE user_id=?""",
            (attempts, self.stamp(cooldown), self.stamp(), row["user_id"]))
        conn.execute("UPDATE auth_device_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                     (self.stamp(), row["user_id"]))
        self._audit(conn, row["user_id"], "account_locked", request_id, result="denied")

    @staticmethod
    def _matches(row, password):
        salt = bytes.fromhex(row["password_salt"]) if row and row["password_salt"] else bytes(16)
        expected = row["password_hash"] if row and row["password_hash"] else "0" * 64
        matched = hmac.compare_digest(password_hash(password[:1024], salt), expected)
        return len(password) <= 1024 and matched

    def _mandatory(self, conn, row):
        setting = conn.execute("SELECT value FROM org_settings WHERE key='mfa_enforce_all'").fetchone()
        grant = conn.execute("""SELECT 1 FROM role_grants WHERE user_id=?
            AND role_name IN ('admin','release_manager') AND revoked_at IS NULL AND valid_from<=?
            AND (valid_until IS NULL OR valid_until>?)""", (row["user_id"], self.stamp(), self.stamp())).fetchone()
        return bool(row["mfa_required"] or grant or (setting and setting[0] == "1"))

    def _state(self, conn, row, session):
        if row["must_change_password"]:
            return "requires_password_change"
        if row["mfa_enabled"]:
            return "active" if session["mfa_verified"] else "requires_mfa_verify"
        return "requires_mfa_setup" if self._mandatory(conn, row) else "active"

    def login(self, username, password, *, device_name="", os_name="", request_id=None):
        error = "账号或密码错误"
        now = self.stamp()
        with self.db.transaction() as conn:
            threshold, cooldown = self._lockout_settings(conn)
            user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
            row = self._credentials(conn, user["id"]) if user else None
            matches = self._matches(row, password)
            if row and row["account_status"] in {"active", "locked"}:
                user_id = row["user_id"]
                expired = row["account_status"] == "locked" and row["locked_until"] and row["locked_until"] <= now
                if row["account_status"] == "locked" and not expired:
                    error = f"账号已锁定，解锁时间：{row['locked_until'] or '请联系管理员'}。请等待冷却或联系管理员"
                elif not matches:
                    attempts = 1 if expired else row["failed_attempts"] + 1
                    lock = attempts >= threshold
                    conn.execute("""UPDATE user_auth_credentials SET failed_attempts=?,account_status=?,
                        locked_until=?,updated_at=? WHERE user_id=?""",
                        (attempts, "locked" if lock else "active",
                         self.stamp(cooldown) if lock else None, now, user_id))
                    if lock:
                        error = f"账号已锁定，解锁时间：{self.stamp(cooldown)}。请等待冷却或联系管理员"
                        conn.execute("UPDATE auth_device_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                                     (now, user_id))
                        self._audit(conn, user_id, "account_locked", request_id, result="denied")
                else:
                    token, session_id = secrets.token_urlsafe(32), str(uuid4())
                    state = self._state(conn, row, {"mfa_verified": 0})
                    conn.execute("""UPDATE user_auth_credentials SET account_status='active',
                        locked_until=NULL, failed_attempts=?,updated_at=? WHERE user_id=?""",
                        (0 if expired or state == "active" else row["failed_attempts"], now, user_id))
                    conn.execute("""INSERT INTO auth_device_sessions
                        (id,user_id,token_hash,device_name,os_name,last_active_at,expires_at,created_at)
                        VALUES (?,?,?,?,?,?,?,?)""",
                        (session_id, user_id, digest(token), device_name[:120], os_name[:80],
                         now, self.stamp(86400), now))
                    self._audit(conn, user_id, "login", request_id)
                    return {"auth_token": token, "session_id": session_id, "user_id": user_id,
                            "state": state, "mfa_enabled": bool(row["mfa_enabled"])}
            self._audit(conn, user[0] if user else None, "login_failed", request_id, result="denied")
        raise ValidationError(error)

    def _session(self, conn, token, *, restricted=False):
        if not isinstance(token, str) or not token:
            raise AuthorizationError()
        session = conn.execute("""SELECT * FROM auth_device_sessions
            WHERE token_hash=? AND revoked_at IS NULL AND expires_at>?""",
            (digest(token), self.stamp())).fetchone()
        row = self._credentials(conn, session["user_id"]) if session else None
        if row is None or row["account_status"] != "active":
            raise AuthorizationError()
        state = self._state(conn, row, session)
        if not restricted and state != "active":
            raise AuthorizationError()
        return session, row, state

    def audit_route_rejection(self, token, method, params, request_id, *, result="denied"):
        from youth_research.application.org_rbac_service import AuthorizationPolicy, SecurityAuditService

        from youth_research.application.security_bridge import SecurityBridge
        from youth_research.application.workflow_service import OPERATIONS

        workbench_routes = {
            "workflow_execute", "workflow_snapshot", "list_literature", "list_projects",
            "life_vault/status", "life_vault/unlock", "life_vault/enable", "life_vault/lock",
            "jobs/cancel", "create_research_asset", "reader/import_pdfs", "jobs/start",
            "reader/relocate", "assets/create", "assets/import", "assets/relocate", "reader/bibliography",
            "finance/import_preview",
            "open_attachment", "verify_attachment", "complete_deadline", "link_advisor_project",
            "link_advisor_paper", "rename_tag", "update_tag", "delete_tag", "project_detail",
            "paper_detail", "advisor_detail", "reader/draft", "reader/get", "profiles/backup",
            "add_advisor_communication", "update_advisor_item", "research/pre_submission_check",
        }
        if (method not in SecurityBridge.AUDIT_ROUTES
                and method.removeprefix("workbench/") not in workbench_routes | OPERATIONS.keys()):
            method = "unknown_method"
        with self.db.transaction() as conn:
            row = conn.execute("SELECT user_id FROM auth_device_sessions WHERE token_hash=?",
                               (digest(token),)).fetchone() if isinstance(token, str) and token else None
            actor = row["user_id"] if row else None
            values = dict(params)
            for key in ("values", "params"):
                nested = params.get(key)
                if isinstance(nested, dict):
                    values.update(nested)
            action = params.get("action") if method == "workflow_execute" else method.removeprefix("workbench/")
            if action in ("record_submission_round", "research/pre_submission_check", "pre_submission_check"):
                paper = values.get("paper_id")
                self._audit(conn, actor, "submission", request_id, result=result,
                            paper_id=paper if isinstance(paper, str) else None)
                return
            if action in ("add_advisor_communication", "update_advisor_item"):
                item = values.get("advisor_item_id") or values.get("item_id")
                self._audit(conn, actor, "review", request_id, result=result,
                            advisor_item_id=item if isinstance(item, str) else None)
                return
            scope = next((values[key] for key in ("project_id", "scope_id", "org_unit_id", "unit_id")
                          if values.get(key)), None)
            target = next((values[key] for key in (
                "upload_id", "submission_id", "archive_id", "notification_id", "student_id", "attachment_id", "deadline_id", "item_id", "entity_id", "note_id", "paper_id", "job_id",
                "literature_id", "project_id", "relation_id", "grant_id", "session_id",
                "user_id", "owner_id", "target_user_id", "actor_id"
            ) if values.get(key)), scope or actor)
            if method.startswith("storage/upload_"):
                upload_id = values.get("upload_id")
                upload = conn.execute(
                    "SELECT project_id FROM upload_sessions WHERE id=? AND user_id=?", (upload_id, actor)
                ).fetchone() if isinstance(upload_id, str) and actor else None
                scope = upload["project_id"] if upload else values.get("project_id")
                project = conn.execute(
                    "SELECT id FROM research_projects WHERE id=?", (scope,)
                ).fetchone() if isinstance(scope, str) else None
                scope = project["id"] if project else None
            for key, table in (
                ("submission_id", "submission_packages"), ("archive_id", "archive_records"),
                ("notification_id", "collaboration_notifications"),
            ):
                identity = values.get(key)
                if not isinstance(identity, str) or not method.startswith(("submission/", "archive/", "storage/", "collab/")):
                    continue
                project = conn.execute(f"SELECT project_id FROM {table} WHERE id=?", (identity,)).fetchone()
                scope = project["project_id"] if project else None
                break
            SecurityAuditService(self, AuthorizationPolicy(self)).record(
                conn, actor_id=actor, action=method, target_id=target, scope=scope,
                request_id=request_id, result=result)

    def session(self, token, *, restricted=False):
        with self.db.transaction() as conn:
            session, _, state = self._session(conn, token, restricted=restricted)
            conn.execute("UPDATE auth_device_sessions SET last_active_at=? WHERE id=?",
                         (self.stamp(), session["id"]))
            return {"session_id": session["id"], "user_id": session["user_id"], "state": state}

    def sessions(self, token):
        with self.db.read_connection() as conn:
            session, _, _ = self._session(conn, token)
            return [dict(row, is_current=row["id"] == session["id"]) for row in conn.execute("""
                SELECT id,device_name,os_name,last_active_at,expires_at,created_at FROM auth_device_sessions
                WHERE user_id=? AND revoked_at IS NULL AND expires_at>? ORDER BY last_active_at DESC""",
                (session["user_id"], self.stamp()))]

    def revoke_session(self, token, session_id):
        with self.db.transaction() as conn:
            session, _, _ = self._session(conn, token)
            if not conn.execute("""UPDATE auth_device_sessions SET revoked_at=?
                WHERE id=? AND user_id=? AND revoked_at IS NULL""",
                (self.stamp(), session_id, session["user_id"])).rowcount:
                raise AuthorizationError()

            return session["user_id"]

    def request_recovery(self, username, deliver, request_id=None):
        """Deliver through a trusted out-of-band callback. Return no account information."""
        user = None
        try:
            with self.db.transaction() as conn:
                user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
                row = self._credentials(conn, user[0]) if user else None
                if row is None or row["account_status"] not in {"active", "locked"}:
                    self._audit(conn, user[0] if user else None, "recovery_request", request_id, result="denied")
                    return
                token = secrets.token_urlsafe(32)
                deliver(user[0], token)
                conn.execute("""UPDATE user_auth_credentials SET recovery_token_hash=?,
                    recovery_token_expires_at=? WHERE user_id=?""", (digest(token), self.stamp(900), user[0]))
                self._audit(conn, user[0], "recovery_request", request_id)
        except Exception:
            with self.db.transaction() as conn:
                self._audit(conn, user[0] if user else None, "recovery_request", request_id, result="error")
            raise

    def complete_recovery(self, token, password):
        with self.db.transaction() as conn:
            match = conn.execute("""SELECT user_id FROM user_auth_credentials
                WHERE recovery_token_hash=? AND recovery_token_expires_at>?""",
                (digest(token), self.stamp())).fetchone()
            row = self._credentials(conn, match[0]) if match else None
            if row is None or row["account_status"] not in {"active", "locked"}:
                raise AuthorizationError()
            self._replace_password(conn, row, password)
            return row["user_id"]

    def activate(self, activation_token, password, *, request_id=None, **device):
        with self.db.transaction() as conn:
            match = conn.execute("""SELECT user_id FROM user_auth_credentials
                WHERE account_status='pending_activation' AND activation_token_hash=?""",
                (digest(activation_token),)).fetchone()
            row = self._credentials(conn, match[0]) if match else None
            if row is None:
                raise AuthorizationError()
            self._replace_password(conn, row, password)
            conn.execute("UPDATE user_auth_credentials SET activation_token_hash=NULL WHERE user_id=?",
                         (row["user_id"],))
            seed_user_defaults(conn, row["user_id"])
            self._audit(conn, row["user_id"], "account_activate", request_id)
            return self.login(row["username"], password, request_id=request_id, **device)

    def _replace_password(self, conn, row, password, keep_session=None):
        hashed, salt = self._password_values(row["username"], password)
        now = self.stamp()
        conn.execute("""UPDATE user_auth_credentials SET password_hash=?,password_salt=?,
            password_version=password_version+1,must_change_password=0,failed_attempts=0,
            account_status='active',locked_until=NULL,recovery_token_hash=NULL,
            recovery_token_expires_at=NULL,updated_at=? WHERE user_id=?""",
            (hashed, salt, now, row["user_id"]))
        conn.execute("""UPDATE auth_device_sessions SET revoked_at=?
            WHERE user_id=? AND revoked_at IS NULL AND id<>?""", (now, row["user_id"], keep_session or ""))
        conn.execute("UPDATE auth_reauth_tokens SET used_at=? WHERE user_id=? AND used_at IS NULL",
                     (now, row["user_id"]))

    def change_password(self, token, password, reauth_token):
        with self.db.transaction() as conn:
            session, row, _ = self._session(conn, token, restricted=True)
            self.consume_reauth(conn, session, reauth_token, "password_change")
            self._replace_password(conn, row, password, session["id"])
            return self.session(token, restricted=True)

    def _aad(self, user_id):
        return json.dumps(["m2a-totp", self.archive_id, user_id]).encode()

    def _factor(self, conn, row, code, *, recovery=True):
        if not isinstance(code, str) or not code or not row["mfa_secret_cipher"] or self.key is None:
            return False
        secret = decrypt_aes_gcm(self.key, bytes.fromhex(row["mfa_secret_cipher"]), self._aad(row["user_id"]))
        step = int(self.clock().timestamp()) // 30
        for candidate in (step, step - 1, step + 1):
            if (candidate >= 0 and candidate > (-1 if row["last_totp_step"] is None else row["last_totp_step"])
                    and hmac.compare_digest(totp(secret, candidate).encode(), code.encode())):
                conn.execute("UPDATE user_auth_credentials SET last_totp_step=? WHERE user_id=?",
                             (candidate, row["user_id"]))
                return True
        hashes = json.loads(row["recovery_hashes_json"])
        hashed = digest(code)
        if recovery and hashed in hashes:
            hashes.remove(hashed)
            conn.execute("UPDATE user_auth_credentials SET recovery_hashes_json=? WHERE user_id=?",
                         (json.dumps(hashes), row["user_id"]))
            return True
        return False

    def mfa_setup(self, token):
        with self.db.transaction() as conn:
            _, row, state = self._session(conn, token, restricted=True)
            if self.key is None or row["mfa_enabled"] or state == "requires_password_change":
                raise AuthorizationError()
            secret = secrets.token_bytes(20)
            cipher = encrypt_aes_gcm(self.key, secret, self._aad(row["user_id"]))
            conn.execute("""UPDATE user_auth_credentials SET mfa_secret_cipher=?,last_totp_step=NULL
                WHERE user_id=?""", (cipher.hex(), row["user_id"]))
            manual_key = base64.b32encode(secret).decode()
            query = urlencode({"secret": manual_key, "issuer": "Research Workspace"})
            label = quote("Research Workspace:" + row["username"], safe="")
            return {"manual_key": manual_key, "uri": f"otpauth://totp/{label}?{query}"}

    def mfa_rotate(self, token, reauth_token=None):
        with self.db.transaction() as conn:
            session, row, _ = self._session(conn, token)
            if self.key is None or not row["mfa_enabled"]:
                raise AuthorizationError()
            self.consume_reauth(conn, session, reauth_token, "auth/mfa_rotate")
            secret = secrets.token_bytes(20)
            cipher = encrypt_aes_gcm(self.key, secret, self._aad(row["user_id"]))
            codes = [secrets.token_urlsafe(12) for _ in range(8)]
            conn.execute("""UPDATE user_auth_credentials SET mfa_secret_cipher=?,
                recovery_hashes_json=?,last_totp_step=NULL WHERE user_id=?""",
                (cipher.hex(), json.dumps([digest(code) for code in codes]), row["user_id"]))
            manual_key = base64.b32encode(secret).decode()
            query = urlencode({"secret": manual_key, "issuer": "Research Workspace"})
            label = quote("Research Workspace:" + row["username"], safe="")
            return {"manual_key": manual_key, "uri": f"otpauth://totp/{label}?{query}",
                    "recovery_codes": codes}

    def mfa_verify(self, token, code, *, request_id=None):
        with self.db.transaction() as conn:
            session, row, state = self._session(conn, token, restricted=True)
            if state == "requires_password_change":
                raise AuthorizationError()
            if self._factor(conn, row, code, recovery=row["mfa_enabled"]):
                codes = [] if row["mfa_enabled"] else [secrets.token_urlsafe(12) for _ in range(8)]
                if codes:
                    conn.execute("""UPDATE user_auth_credentials SET mfa_enabled=1,recovery_hashes_json=?
                        WHERE user_id=?""", (json.dumps([digest(code) for code in codes]), row["user_id"]))
                conn.execute("UPDATE user_auth_credentials SET failed_attempts=0 WHERE user_id=?", (row["user_id"],))
                conn.execute("UPDATE auth_device_sessions SET mfa_verified=1 WHERE id=?", (session["id"],))
                return {"state": "active", "recovery_codes": codes}
            if not isinstance(code, str):
                self._audit(conn, row["user_id"], "mfa_verify", request_id, result="denied")
            self._failed_factor(conn, row, request_id)
        raise AuthorizationError()

    def mfa_disable(self, token, reauth_token):
        with self.db.transaction() as conn:
            session, row, _ = self._session(conn, token)
            if self._mandatory(conn, row):
                raise AuthorizationError()
            self.consume_reauth(conn, session, reauth_token, "mfa_disable")
            conn.execute("""UPDATE user_auth_credentials SET mfa_enabled=0,mfa_secret_cipher='',
                recovery_hashes_json='[]',last_totp_step=NULL WHERE user_id=?""", (row["user_id"],))
            conn.execute("UPDATE auth_device_sessions SET mfa_verified=0 WHERE user_id=?", (row["user_id"],))

    def verify_reauth(self, token, credential, *, action_scope, mfa_code=None, request_id=None):
        with self.db.transaction() as conn:
            session, row, state = self._session(conn, token, restricted=True)
            permitted = state == "active" or (state == "requires_password_change" and action_scope == "password_change")
            if not permitted:
                raise AuthorizationError()
            if self._matches(row, credential) and (not row["mfa_enabled"] or self._factor(conn, row, mfa_code)):
                reauth = secrets.token_urlsafe(32)
                conn.execute("""INSERT INTO auth_reauth_tokens
                    (token_hash,user_id,session_id,action_scope,expires_at) VALUES (?,?,?,?,?)""",
                    (digest(reauth), row["user_id"], session["id"], action_scope, self.stamp(300)))
                conn.execute("UPDATE user_auth_credentials SET failed_attempts=0 WHERE user_id=?", (row["user_id"],))
                if state == "requires_password_change" and row["mfa_enabled"]:
                    conn.execute("UPDATE auth_device_sessions SET mfa_verified=1 WHERE id=?", (session["id"],))
                return {"reauth_token": reauth}
            self._failed_factor(conn, row, request_id)
        raise AuthorizationError()

    def consume_reauth(self, conn, session, token, action_scope):
        if not conn.execute("""UPDATE auth_reauth_tokens SET used_at=? WHERE token_hash=?
            AND user_id=? AND session_id=? AND action_scope=? AND expires_at>? AND used_at IS NULL""",
            (self.stamp(), digest(token if isinstance(token, str) else ""), session["user_id"], session["id"], action_scope,
             self.stamp())).rowcount:
            raise AuthorizationError()

