"""Token-authenticated routes for the archive bridge."""

import json
import secrets
from pathlib import Path
from sqlite3 import IntegrityError
from uuid import uuid4

from youth_research.application.auth_security_service import AuthSecurityService, AuthorizationError, digest
from youth_research.application.collaboration_review_service import CollaborationReviewService
from youth_research.application.life_vault_service import private_entity_ids, private_literature_ids
from youth_research.application.migration_backup_e2ee_service import MigrationBackupE2eeService
from youth_research.application.org_rbac_service import AuthorizationPolicy, OrgGovernanceService, SecurityAuditService
from youth_research.application.resource_ownership import import_archive_root
from youth_research.application.server_storage_service import ServerStorageService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.translation_service import WindowsDpapiProtector
from youth_research.infrastructure.database.repositories.base import NotFoundError


class SecurityBridge:
    def __init__(self, db, archive_id, recovery_delivery=None, *, archive_root=None, evict_actor=None, vault_for_session=None):
        self.db = db
        self.archive_id = archive_id
        self.recovery_delivery = recovery_delivery
        self.evict_actor = evict_actor
        self.vault_for_session = vault_for_session
        database_dir = Path(db.path_string).parent
        root = Path(archive_root) if archive_root else database_dir
        self.archive_root = root if archive_root else import_archive_root(db)
        self.outbox = root / "private" / "recovery_outbox"

    def authenticated_mode(self):
        with self.db.read_connection() as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='org_settings'").fetchone():
                return False
            row = conn.execute("SELECT value FROM org_settings WHERE key='auth_mode'").fetchone()
            return bool(row and row[0] == "authenticated")

    def _key(self):
        protector = WindowsDpapiProtector()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT value FROM org_settings WHERE key='mfa_archive_key'").fetchone()
            if row:
                return protector.unprotect(bytes.fromhex(row[0]))
            key = secrets.token_bytes(32)
            conn.execute("INSERT INTO org_settings VALUES ('mfa_archive_key',?,CURRENT_TIMESTAMP)",
                         (protector.protect(key).hex(),))
            return key

    ALIASES = {
        **CollaborationReviewService.ALIASES,
        "auth/status": "auth/current", "auth/reauth": "auth/verify_reauth",
        "auth/recovery_request": "auth/request_recovery", "auth/recovery_complete": "auth/complete_recovery",
        "org/tree": "org/list_units", "org/settings_update": "org/update_setting",
        "org/guidance_assign": "org/assign_guidance", "org/guidance_end": "org/end_guidance",
        "audit/logs_list": "audit/list", "audit/logs_export": "audit/export",
        "admin/accounts_list": "admin/list_accounts",
        "admin/mfa_reset": "admin/account_reset_mfa",
    }
    AUTH_ACTIONS = {
        "auth/revoke_session": "session_revoke", "auth/verify_reauth": "reauth",
        "auth/change_password": "password_change", "auth/mfa_verify": "mfa_verify",
        "auth/mfa_rotate": "mfa_rotate", "auth/mfa_disable": "mfa_disable", "auth/mfa_setup": "mfa_setup", "auth/logout": "logout",
        "auth/activate": "account_activate", "auth/complete_recovery": "recovery_complete",
        "auth/request_recovery": "recovery_request",
    }

    AUDIT_ROUTES = ALIASES.keys() | ALIASES.values() | MigrationBackupE2eeService.ROUTES.keys() | AUTH_ACTIONS.keys() | ServerStorageService.ROUTES.keys() | CollaborationReviewService.ROUTES.keys() | CollaborationReviewService.SUBMISSION_ROUTES.keys() | {
        "auth/login", "auth/sessions", "auth/offline_enter", "admin/account_create",
        "admin/account_update_status", "admin/account_reset_password", "admin/account_action",
        "admin/recovery_outbox", "admin/account_reset_mfa", "org/create_unit", "org/grant_role",
        "org/revoke_role", "org/depart_student", "org/transfer_guidance", "org/guidance_list",
        "org/list_members", "content/literature_projects", "content/literature_search",
        "org/members", "org/member_governance", "content/literature_list",
        "content/literature_detail", "content/literature_count", "content/literature_export",
    }

    def dispatch(self, method, params, operation_id):
        route = method
        method = self.ALIASES.get(method, method)
        audit_params = {} if method in MigrationBackupE2eeService.ROUTES else params
        auth = AuthSecurityService(self.db, archive_id=self.archive_id)
        try:
            result = self._dispatch(method, dict(params), operation_id, auth, self.AUTH_ACTIONS.get(method))
            if self.evict_actor is not None:
                if method in {"auth/revoke_session", "auth/logout"}:
                    self.evict_actor(result)
                elif method in {"auth/change_password", "admin/account_update_status", "admin/account_reset_password",
                                "admin/account_action", "admin/account_reset_mfa"}:
                    self.evict_actor(result["user_id"])
                elif method == "org/depart_student":
                    self.evict_actor(params["student_id"])
            return {} if method in {"auth/revoke_session", "auth/logout"} else result
        except (AuthorizationError, NotFoundError):
            if method != "auth/login":
                auth.audit_route_rejection(params.get("auth_token"), route, audit_params, operation_id)
            raise AuthorizationError() from None
        except (IntegrityError, TypeError, KeyError, ValidationError, ValueError, OSError) as exc:
            missing = isinstance(exc, (ValidationError, ValueError)) and any(
                marker in str(exc).casefold() for marker in ("不存在", "无权", "not found", "does not exist")
            )
            if method not in {"auth/login", "auth/request_recovery"}:
                auth.audit_route_rejection(params.get("auth_token"), route, audit_params, operation_id,
                                           result="denied" if missing else "error")
                if missing:
                    raise AuthorizationError() from None
            if isinstance(exc, OSError):
                raise ValidationError("Storage operation failed") from None
            if isinstance(exc, (IntegrityError, TypeError, KeyError)):
                raise ValidationError("请求参数缺失、重复或引用无效") from None
            raise

    def _dispatch(self, method, params, operation_id, auth, action):
        token = params.pop("auth_token", None)
        asserted_actor = params.pop("actor_id", None)
        policy = AuthorizationPolicy(auth)
        audit = SecurityAuditService(auth, policy)
        org = OrgGovernanceService(auth, policy, audit)
        if token is None and asserted_actor is None:
            if method == "auth/login":
                return auth.login(request_id=operation_id, **params)
            if method == "auth/activate":
                return auth.activate(request_id=operation_id, **params)
            if method == "auth/request_recovery":
                if self.recovery_delivery is None:
                    raise ValidationError("请联系管理员获取恢复令牌")
                auth.request_recovery(params["username"], self.recovery_delivery, operation_id)
                return {}
            if method == "auth/complete_recovery":
                with self.db.transaction() as conn:
                    actor = auth.complete_recovery(params["recovery_token"], params["password"])
                    auth._audit(conn, actor, action, operation_id)
                return {}
        auth_methods = {
            "auth/current": auth.session, "auth/sessions": auth.sessions,
            "auth/revoke_session": auth.revoke_session, "auth/verify_reauth": auth.verify_reauth,
            "auth/change_password": auth.change_password, "auth/mfa_setup": auth.mfa_setup,
            "auth/mfa_rotate": auth.mfa_rotate, "auth/mfa_verify": auth.mfa_verify, "auth/mfa_disable": auth.mfa_disable,
        }
        org_methods = {
            "org/update_setting": org.update_setting, "org/create_unit": org.create_unit,
            "org/grant_role": org.grant_role, "org/revoke_role": org.revoke_role,
            "org/assign_guidance": org.assign_guidance, "org/end_guidance": org.end_guidance,
            "org/transfer_guidance": org.transfer_guidance,
            "org/depart_student": org.depart_student,
        }
        identity = auth.session(token, restricted=method in {"auth/current", "auth/logout", "auth/change_password",
                                                            "auth/verify_reauth", "auth/mfa_setup", "auth/mfa_verify"})
        actor = identity["user_id"]
        if asserted_actor is not None and asserted_actor != actor:
            raise AuthorizationError()
        if method in MigrationBackupE2eeService.ROUTES:
            if not self.authenticated_mode():
                raise AuthorizationError()
            return MigrationBackupE2eeService(auth, self.vault_for_session, self.archive_root).dispatch(
                method, token, actor, params, operation_id,
            )
        if method in CollaborationReviewService.SUBMISSION_ROUTES:
            if not self.authenticated_mode():
                raise AuthorizationError()
            return CollaborationReviewService(auth, self.archive_root).dispatch_submission(
                method, token, actor, params, operation_id,
            )
        if method in CollaborationReviewService.ROUTES:
            if not self.authenticated_mode():
                raise AuthorizationError()
            service = CollaborationReviewService(auth)
            return getattr(service, service.ROUTES[method])(token, actor, request_id=operation_id, **params)
        if method in ServerStorageService.ROUTES:
            if not self.authenticated_mode():
                raise AuthorizationError()
            return ServerStorageService(auth, self.archive_root).dispatch(method, token, actor, params, operation_id)
        if method == "auth/current":
            with self.db.read_connection() as conn:
                identity["mfa_enabled"] = bool(auth._credentials(conn, actor)["mfa_enabled"])
                identity["roles"] = sorted({g["role_name"] for g in policy.grants(conn, actor)})
            return identity
        if method in {"auth/mfa_setup", "auth/mfa_verify", "auth/mfa_rotate"} or (
            method == "auth/verify_reauth" and params.get("mfa_code")
        ):
            auth.key = self._key()
        if method == "auth/logout":
            with self.db.transaction() as conn:
                conn.execute("UPDATE auth_device_sessions SET revoked_at=? WHERE id=?",
                             (auth.stamp(), identity["session_id"]))
                auth._audit(conn, actor, "logout", operation_id)
            return actor
        if method in auth_methods:
            if method in {"auth/mfa_verify", "auth/verify_reauth"}:
                params["request_id"] = operation_id
            result = auth_methods[method](token, **params)
            if action:
                with self.db.transaction() as conn:
                    audit.record(conn, actor_id=actor, action=action,
                                 target_id=params.get("session_id") or actor, request_id=operation_id)
            return result
        if method.startswith(("org/", "admin/")) and method not in {"org/guidance_list"}:
            if "reauth_token" in params:
                params["reauth"] = params.pop("reauth_token")
        if method in org_methods:
            params.setdefault("reauth", None)
            return org_methods[method](token, request_id=operation_id, **params)
        if method == "content/literature_projects":
            with self.db.read_connection() as conn:
                grants = policy.grants(conn, actor)
                if not any(g["role_name"] in {"advisor", "subject_lead"} for g in grants):
                    raise AuthorizationError()
                projects = []
                for grant in grants:
                    if grant["scope_type"] != "project" or grant["role_name"] not in {"advisor", "subject_lead"}:
                        continue
                    row = conn.execute("""SELECT p.id AS project_id,p.name,p.user_id AS owner_id,
                        u.display_name AS owner_name FROM research_projects p JOIN users u ON u.id=p.user_id
                        WHERE p.id=? AND p.is_deleted=0 AND u.is_deleted=0""", (grant["scope_id"],)).fetchone()
                    if row is not None and row["owner_id"] != actor:
                        try:
                            policy.require_content(conn, actor, domain="research", owner_id=row["owner_id"],
                                                   project_id=row["project_id"])
                        except AuthorizationError:
                            continue
                        if dict(row) not in projects:
                            projects.append(dict(row))
                return projects
        if method in {"content/literature_list", "content/literature_detail", "content/literature_count",
                      "content/literature_search", "content/literature_export"}:
            return self._literature(auth, policy, token, method, **params)
        if method == "audit/list":
            return audit.list_audit_logs(actor, **params)
        if method == "audit/export":
            with self.db.transaction() as conn:
                session, _, _ = auth._session(conn, token)
                auth.consume_reauth(conn, session, params.pop("reauth_token", None), "audit/logs_export")
                return {"csv": audit.export_csv(actor, **params)}
        if method == "org/list_units":
            with self.db.read_connection() as conn:
                grants = policy.grants(conn, actor)
                ids = policy.unit_scope(conn, actor, roles=tuple({g["role_name"] for g in grants}))
                ids.update(row[0] for row in conn.execute("""SELECT org_unit_id FROM guidance_relations
                    WHERE mentor_id=? OR student_id=?""", (actor, actor)))
                admin = any(g["role_name"] == "admin" and g["scope_type"] == "global" for g in grants)
                return [dict(row) for row in conn.execute("""WITH RECURSIVE tree AS (
                    SELECT *, id AS ordering FROM org_units WHERE parent_id IS NULL
                    UNION ALL
                    SELECT child.*, tree.ordering || '/' || child.id FROM org_units child
                    JOIN tree ON child.parent_id=tree.id WHERE child.tier_level=tree.tier_level+1
                ) SELECT id,name,tier_level,parent_id,lead_user_id,status FROM tree ORDER BY ordering""")
                        if admin or row["id"] in ids]
        if method == "org/list_members":
            unit_id = params.get("unit_id")
            with self.db.read_connection() as conn:
                grants = policy.grants(conn, actor)
                managed = any(g["role_name"] == "admin" and g["scope_type"] == "global" for g in grants)
                managed = managed or unit_id in policy.unit_scope(conn, actor)
                if not managed:
                    return [dict(row) for row in conn.execute("""SELECT DISTINCT u.id,u.display_name
                        FROM guidance_relations r JOIN users u ON u.id=r.student_id
                        WHERE r.org_unit_id=? AND r.mentor_id=? AND r.status='active'
                        AND r.valid_from<=? AND (r.valid_until IS NULL OR r.valid_until>?)
                        AND u.is_deleted=0 ORDER BY u.display_name""",
                        (unit_id, actor, auth.stamp(), auth.stamp()))]
                return [dict(row) for row in conn.execute("""SELECT DISTINCT u.id,u.display_name
                    FROM users u
                    WHERE u.is_deleted=0 AND (EXISTS (
                        SELECT 1 FROM role_grants g WHERE g.user_id=u.id AND g.scope_type='org'
                        AND g.scope_id=? AND g.revoked_at IS NULL AND g.valid_from<=?
                        AND (g.valid_until IS NULL OR g.valid_until>?)
                    ) OR EXISTS (
                        SELECT 1 FROM guidance_relations r WHERE r.org_unit_id=? AND r.status='active'
                        AND (r.student_id=u.id OR r.mentor_id=u.id) AND r.valid_from<=?
                        AND (r.valid_until IS NULL OR r.valid_until>?)
                    )) ORDER BY u.display_name""",
                    (unit_id, auth.stamp(), auth.stamp(), unit_id, auth.stamp(), auth.stamp()))]
        if method == "org/member_governance":
            with self.db.read_connection() as conn:
                unit_id, user_id = params["unit_id"], params["user_id"]
                policy.require_governance(conn, actor, "org", unit_id)
                grants = conn.execute("""SELECT id,role_name,scope_type,scope_id,valid_from,valid_until
                    FROM role_grants WHERE user_id=? AND revoked_at IS NULL AND
                    ((scope_type='org' AND scope_id=?) OR (scope_type='project' AND EXISTS (
                        SELECT 1 FROM guidance_relations r WHERE r.org_unit_id=?
                        AND r.project_id=role_grants.scope_id AND r.status='active'
                        AND r.valid_from<=? AND (r.valid_until IS NULL OR r.valid_until>?)
                    ))) ORDER BY created_at,id""", (user_id, unit_id, unit_id, auth.stamp(), auth.stamp()))
                guidance = conn.execute("""SELECT id,mentor_id,student_id,relation_role,project_id
                    FROM guidance_relations WHERE org_unit_id=? AND student_id=? AND status='active'
                    ORDER BY valid_from,id""", (unit_id, user_id))
                return {"grants": [dict(row) for row in grants],
                        "guidance": [dict(row) for row in guidance]}
        if method == "admin/list_accounts":
            with self.db.read_connection() as conn:
                policy.require_admin(conn, actor)
                return [dict(row) for row in conn.execute("""SELECT u.id,u.username,u.display_name,
                    c.account_status,c.must_change_password,c.mfa_enabled
                    FROM users u JOIN user_auth_credentials c ON c.user_id=u.id WHERE u.is_deleted=0
                    ORDER BY u.username""")]
        if method == "org/guidance_list":
            with self.db.read_connection() as conn:
                unit = params.get("org_unit_id") or params.get("unit_id")
                managed = any(g["role_name"] == "admin" and g["scope_type"] == "global"
                              for g in policy.grants(conn, actor))
                units = policy.unit_scope(conn, actor)
                rows = conn.execute("""SELECT * FROM guidance_relations
                    WHERE (? IS NULL OR org_unit_id=?) ORDER BY valid_from,id""", (unit, unit))
                return [dict(row) for row in rows if managed or row["org_unit_id"] in units
                        or actor in (row["mentor_id"], row["student_id"])]
        if method == "admin/recovery_outbox":
            with self.db.transaction() as conn:
                actor = org._authorize(conn, token, params.get("reauth"), "admin/recovery_outbox")
                entries = []
                protector = WindowsDpapiProtector()
                for path in sorted(self.outbox.glob("*.dpapi")):
                    try:
                        if path.is_symlink():
                            continue
                        notice = json.loads(protector.unprotect(path.read_bytes()))
                        row = auth._credentials(conn, notice["user_id"])
                        recovery = notice.get("recovery_token")
                        activation = notice.get("activation_token")
                        if row and ((recovery and row["account_status"] in {"active", "locked"}
                                     and row["recovery_token_hash"] == digest(recovery)
                                     and (row["recovery_token_expires_at"] or "") > auth.stamp())
                                    or (activation and row["account_status"] == "pending_activation"
                                        and row["activation_token_hash"] == digest(activation))):
                            entries.append({**notice, "username": row["username"]})
                        else:
                            path.unlink(missing_ok=True)
                    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                        continue
                auth._audit(conn, actor, "recovery_outbox_read", operation_id)
                return {"items": entries}
        if method == "admin/account_reset_mfa":
            reason = params.get("reason")
            with self.db.transaction() as conn:
                actor = org._authorize(conn, token, params.get("reauth"), "admin/account_reset_mfa")
                if not isinstance(reason, str) or not reason.strip():
                    raise ValidationError("请输入重置原因")
                user_id = params.get("user_id")
                row = auth._credentials(conn, user_id)
                if row is None or user_id == actor:
                    raise AuthorizationError()
                conn.execute("""UPDATE user_auth_credentials SET mfa_enabled=0, mfa_secret_cipher='',
                    recovery_hashes_json='[]', last_totp_step=NULL, must_change_password=1,
                    account_status=CASE WHEN account_status='locked' THEN 'active' ELSE account_status END,
                    failed_attempts=0, locked_until=NULL, updated_at=? WHERE user_id=?""", (auth.stamp(), user_id))
                conn.execute("UPDATE auth_device_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                             (auth.stamp(), user_id))
                audit.record(conn, actor_id=actor, action="admin_mfa_reset", target_id=user_id,
                             request_id=operation_id)
                return {"user_id": user_id}
        if method == "admin/account_create":
            params["action"] = "invite"
        elif method == "admin/account_reset_password":
            params["action"] = "reset_password"
        elif method == "admin/account_update_status":
            status = params.pop("account_status", params.pop("status", None))
            if status is not None:
                params["action"] = {"active": "enable", "disabled": "disable", "locked": "lock", "unlock": "unlock", "pending_activation": "pending_activation"}.get(status)
        if method in {"admin/account_action", "admin/account_create", "admin/account_reset_password",
                      "admin/account_update_status"}:
            return self._account_action(auth, org, audit, token, operation_id, **params)
        raise AuthorizationError()

    def _literature(self, auth, policy, token, method, *, owner_id=None, project_id=None,
                    literature_id=None, query="", limit=100, offset=0, reauth_token=None):
        with self.db.transaction() as conn:
            session, _, _ = auth._session(conn, token)
            actor = session["user_id"]
            if method == "content/literature_export":
                auth.consume_reauth(conn, session, reauth_token, method)
            owner = owner_id or actor
            visibility, visibility_args = policy.literature_scope(conn, actor, owner, project_id)
            sql = """FROM literature_items li WHERE li.user_id=? AND li.is_deleted=0"""
            args = [owner]
            private = private_entity_ids(conn, owner)
            excluded = private_literature_ids(conn, private) if private else ()
            if excluded:
                sql += " AND li.id NOT IN (SELECT value FROM json_each(?))"
                args.append(json.dumps(sorted(excluded)))
            sql += visibility
            args.extend(visibility_args)
            if method.endswith("/literature_detail"):
                sql += " AND li.id=?"
                args.append(literature_id)
            if query:
                sql += " AND instr(lower(li.title),lower(?))>0"
                args.append(query)
            if method.endswith("/literature_count"):
                return {"count": conn.execute("SELECT count(*) " + sql, args).fetchone()[0]}
            columns = "li.id,li.title,li.abstract,li.authors,li.doi,li.updated_at"
            if method.endswith("/literature_detail"):
                row = conn.execute("SELECT " + columns + " " + sql, args).fetchone()
                if row is None:
                    raise AuthorizationError()
                return dict(row)
            return [dict(row) for row in conn.execute(
                "SELECT " + columns + " " + sql + " ORDER BY li.updated_at DESC,li.id LIMIT ? OFFSET ?",
                (*args, max(1, min(500, int(limit))), max(0, int(offset))),
            )]

    def _account_action(self, auth, org, audit, token, request_id, *, reauth, action,
                        user_id=None, username=None, display_name=None, password=None):
        with self.db.transaction() as conn:
            actor = org._authorize(conn, token, reauth, "account_admin")
            now = auth.stamp()
            if not action:
                raise ValidationError("请输入重置原因")
            if action == "invite":
                user_id = str(uuid4())
                if not username or not display_name:
                    raise AuthorizationError()
                conn.execute("""INSERT INTO users(id,username,display_name,created_at,updated_at)
                    VALUES (?,?,?,?,?)""", (user_id, username, display_name, now, now))
                activation_token = secrets.token_urlsafe(32)
                conn.execute("""INSERT INTO user_auth_credentials
                    (user_id,account_status,must_change_password,activation_token_hash,created_at,updated_at)
                    VALUES (?,'pending_activation',1,?,?,?)""",
                    (user_id, digest(activation_token), now, now))
                conn.execute("""INSERT INTO role_grants
                    (id,user_id,role_name,scope_type,granted_by,valid_from,created_at)
                    VALUES (?,?,'student','global',?,?,?)""", (str(uuid4()), user_id, actor, now, now))
            else:
                row = auth._credentials(conn, user_id)
                if row is None or actor == user_id:
                    raise AuthorizationError()
                statuses = {"enable": "active", "disable": "disabled", "lock": "locked", "unlock": "active"}
                if action == "pending_activation":
                    activation_token = secrets.token_urlsafe(32)
                    conn.execute("""UPDATE user_auth_credentials SET account_status='pending_activation',
                        activation_token_hash=?, must_change_password=1, updated_at=? WHERE user_id=?""",
                        (digest(activation_token), now, user_id))
                elif action in statuses and row["account_status"] != "pending_activation":
                    conn.execute("""UPDATE user_auth_credentials SET account_status=?,locked_until=NULL,
                        failed_attempts=0, updated_at=? WHERE user_id=?""", (statuses[action], now, user_id))
                elif action == "reset_password" and password is not None and row["account_status"] != "pending_activation":
                    auth._replace_password(conn, row, password)
                    conn.execute("""UPDATE user_auth_credentials SET must_change_password=1,account_status=?
                        WHERE user_id=?""", ("disabled" if row["account_status"] == "disabled" else "active", user_id))
                elif action != "revoke_sessions":
                    raise AuthorizationError()
                conn.execute("""UPDATE auth_device_sessions SET revoked_at=? WHERE user_id=?
                    AND revoked_at IS NULL""", (now, user_id))
            if action in {"invite", "pending_activation"}:
                self.outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
                notice = json.dumps({"user_id": user_id, "activation_token": activation_token}).encode()
                (self.outbox / f"{uuid4()}.dpapi").write_bytes(WindowsDpapiProtector().protect(notice))
            audit.record(conn, actor_id=actor, action="account_admin", target_id=user_id, request_id=request_id)
            return {"user_id": user_id, "activation_token": activation_token} if action in {"invite", "pending_activation"} else {"user_id": user_id}
