"""Scoped authorization, organization changes, and structured security audit."""

import csv
from hashlib import sha256
import io
import re
from datetime import UTC, datetime
from uuid import uuid4

from youth_research.application.auth_security_service import AuthorizationError
from youth_research.application.task_calendar_service import ValidationError


class AuthorizationPolicy:
    def __init__(self, auth):
        self.auth = auth

    def grants(self, conn, actor_id):
        now = self.auth.stamp()
        return conn.execute("""SELECT role_name,scope_type,scope_id FROM role_grants
            WHERE user_id=? AND revoked_at IS NULL AND valid_from<=?
            AND (valid_until IS NULL OR valid_until>?)""", (actor_id, now, now)).fetchall()

    def require_admin(self, conn, actor_id):
        if not any(row["role_name"] == "admin" and row["scope_type"] == "global"
                   for row in self.grants(conn, actor_id)):
            raise AuthorizationError()

    def require_local_research_export(self, conn, actor_id):
        if conn.execute("""SELECT 1 FROM research_projects
            WHERE user_id=? AND is_deleted=0 LIMIT 1""", (actor_id,)).fetchone():
            return
        self.require_admin(conn, actor_id)

    def require_content(self, conn, actor_id, *, domain, owner_id, project_id=None, action="read"):
        if owner_id == actor_id and domain in {"life", "research"}:
            return
        if domain == "research" and project_id and action in {"read", "review"}:
            grants = self.grants(conn, actor_id)
            roles = {grant["role_name"] for grant in grants}
            if not roles & {"admin", "auditor"} and any(
                grant["role_name"] in {"advisor", "subject_lead"}
                and grant["scope_type"] == "project" and grant["scope_id"] == project_id
                for grant in grants
            ) and conn.execute("""SELECT 1 FROM guidance_relations
                WHERE mentor_id=? AND student_id=? AND status='active'
                AND (project_id=? OR project_id IS NULL)
                AND valid_from<=? AND (valid_until IS NULL OR valid_until>?)""",
                (actor_id, owner_id, project_id, self.auth.stamp(), self.auth.stamp())).fetchone():
                return
        raise AuthorizationError()

    def literature_scope(self, conn, actor_id, owner_id, project_id):
        self.require_content(conn, actor_id, domain="research", owner_id=owner_id, project_id=project_id)
        if project_id:
            return """ AND li.visibility_level='L2' AND EXISTS (
                SELECT 1 FROM literature_project_links link
                WHERE link.literature_id=li.id AND link.project_id=?)""", [project_id]
        return "", []

    def unit_scope(self, conn, actor_id, *, roles=("subject_lead",)):
        roots = [g["scope_id"] for g in self.grants(conn, actor_id)
                 if g["scope_type"] == "org" and g["role_name"] in roles]
        if not roots:
            return set()
        marks = ",".join("?" for _ in roots)
        return {row[0] for row in conn.execute(f"""WITH RECURSIVE tree(id) AS (
            SELECT id FROM org_units WHERE id IN ({marks}) AND status='active'
            UNION SELECT u.id FROM org_units u JOIN tree t ON u.parent_id=t.id
            WHERE u.status='active'
        ) SELECT id FROM tree""", roots)}

    def require_governance(self, conn, actor, scope_type, scope_id, role_name=None):
        try:
            self.require_admin(conn, actor)
            return
        except AuthorizationError:
            pass
        if role_name in {"admin", "auditor", "release_manager"}:
            raise AuthorizationError()
        units = self.unit_scope(conn, actor)
        if scope_type == "org" and scope_id in units:
            return
        if scope_type == "project" and units:
            project = conn.execute("SELECT user_id FROM research_projects WHERE id=? AND is_deleted=0",
                                   (scope_id,)).fetchone()
            if project and (project[0] == actor or any(
                row[0] in units for row in conn.execute("""SELECT org_unit_id FROM guidance_relations
                    WHERE project_id=? AND status='active' AND valid_from<=?
                    AND (valid_until IS NULL OR valid_until>?)""",
                    (scope_id, self.auth.stamp(), self.auth.stamp()))
            )):
                return
        raise AuthorizationError()


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(
        r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
        value,
    ):
        return value
    return ""


class SecurityAuditService:
    ACTIONS = {
        "login": "account", "login_failed": "user", "account_locked": "user",
        "recovery_request": "account", "recovery_complete": "account", "account_activate": "account",
        "mfa_setup": "account", "logout": "session", "recovery": "account", "submission": "submission",
        "password_change": "account", "mfa_enable": "account", "mfa_disable": "account",
        "mfa_verify": "account", "reauth": "session", "mfa_rotate": "account",
        "admin_mfa_reset": "account", "admin_mfa_recover": "account",
        "recovery_outbox_read": "account", "export_module": "module",
        "role_grant": "role", "role_revoke": "role", "org_settings": "org",
        "org_create": "org", "guidance_assign": "guidance", "guidance_end": "guidance",
        "guidance_transfer": "guidance", "account_admin": "account", "review": "review",
        "access_denied": "resource", "session_revoke": "session",
    }

    def __init__(self, auth, policy):
        self.auth = auth
        self.policy = policy

    def record(self, conn, *, actor_id, action, target_id=None, scope=None,
               result="allowed", request_id=None, source="bridge", summary_code=None):
        route = action.removeprefix("workbench/")
        prefix = route.split("/")[0]
        target_type = self.ACTIONS.get(action, {
            "content": "literature", "reader": "literature", "list_literature": "literature",
            "list_projects": "project", "research": "project", "admin": "account",
            "auth": "account", "life_vault": "life", "finance": "life",
            "export_finance": "life", "profiles": "archive", "data": "archive",
            "workflow_execute": "module", "jobs": "job",
        }.get(prefix, prefix if prefix in {"org", "audit"} else "resource"))
        conn.execute("""INSERT INTO security_audit_logs
            (id,actor_id,action,target_type,target_id,scope,result,source,request_id,summary_code,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (str(uuid4()), _identifier(actor_id), action, target_type, _identifier(target_id), _identifier(scope),
             result, source, ("op:" + sha256(str(request_id).encode()).hexdigest()[:16] if request_id else ""),
             summary_code or result, self.auth.stamp()))

    def list_audit_logs(self, actor_id, filters=None, *, limit=100, offset=0):
        filters = filters or {}
        columns = {"action": "action", "target_type": "target_type", "result": "result",
                   "from": "created_at", "until": "created_at"}
        operators = {"from": ">=", "until": "<="}
        if filters.keys() - columns.keys():
            raise ValidationError("无效筛选条件")
        with self.auth.db.read_connection() as conn:
            grants = self.policy.grants(conn, actor_id)
            if not grants:
                raise AuthorizationError()
            predicates, args = [], []
            for key, value in filters.items():
                predicates.append(f"{columns[key]} {operators.get(key, '=')} ?")
                args.append(value)
            visibility = ["(actor_id=? AND target_type IN ('user','account','session','submission','review'))"]
            visibility_args = [actor_id]
            units = self.policy.unit_scope(conn, actor_id)
            if units:
                marks = ",".join("?" for _ in units)
                visibility.append(f"(scope IN ({marks}) AND target_type IN ('org','role','guidance','review'))")
                visibility_args.extend(sorted(units))
            if any(g["role_name"] == "advisor" for g in grants):
                visibility.append("""(target_type IN ('review','submission') AND EXISTS (
                    SELECT 1 FROM guidance_relations r WHERE r.mentor_id=?
                    AND r.status='active' AND r.valid_from<=?
                    AND (r.valid_until IS NULL OR r.valid_until>?)
                    AND r.student_id=security_audit_logs.target_id
                    AND r.project_id=security_audit_logs.scope
                ))""")
                visibility_args.extend((actor_id, self.auth.stamp(), self.auth.stamp()))
                visibility.append("""(target_type='guidance' AND EXISTS (
                    SELECT 1 FROM guidance_relations r WHERE r.mentor_id=?
                    AND r.id=security_audit_logs.target_id
                ))""")
                visibility_args.append(actor_id)
            if not any(g["role_name"] in {"admin", "auditor"} and g["scope_type"] == "global"
                       for g in grants):
                predicates.append("(" + " OR ".join(visibility) + ")")
                args.extend(visibility_args)
            sql = "SELECT * FROM security_audit_logs"
            if predicates:
                sql += " WHERE " + " AND ".join(predicates)
            return [dict(row) for row in conn.execute(
                sql + " ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                (*args, max(1, min(500, int(limit))), max(0, int(offset))))]

    def export_csv(self, actor_id, filters=None):
        output = io.StringIO()
        fields = ("id", "actor_id", "action", "target_type", "target_id", "scope", "result",
                  "source", "request_id", "summary_code", "created_at")
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for offset in range(0, 2**63 - 1, 500):
            rows = self.list_audit_logs(actor_id, filters, limit=500, offset=offset)
            writer.writerows(rows)
            if len(rows) < 500:
                break
        return output.getvalue()


class OrgGovernanceService:
    def __init__(self, auth, policy, audit):
        self.auth, self.policy, self.audit = auth, policy, audit

    def _authorize(self, conn, token, reauth, action, scope_type="global", scope_id=None, role_name=None):
        session, _, _ = self.auth._session(conn, token)
        actor = session["user_id"]
        self.policy.require_governance(conn, actor, scope_type, scope_id, role_name)
        self.auth.consume_reauth(conn, session, reauth, action)
        return actor

    def update_setting(self, token, reauth, *, key, value, request_id=None):
        choices = {"tier_mode": {"two_tier", "three_tier"}, "mfa_enforce_all": {"0", "1"},
                   "auth_mode": {"authenticated"}}
        value = str(value)
        lockout_bounds = {"lockout_max_attempts": 100, "lockout_cooldown_seconds": 86400}
        numeric = key in lockout_bounds and value.isascii() and value.isdecimal() and len(value) <= 5
        if not (value in choices.get(key, set()) or numeric and 1 <= int(value) <= lockout_bounds[key]):
            raise ValidationError("无效组织设置")
        with self.auth.db.transaction() as conn:
            actor = self._authorize(conn, token, reauth, "org_settings")
            if key == "tier_mode" and value == "two_tier" and conn.execute(
                "SELECT 1 FROM org_units WHERE tier_level=3 AND status='active'"
            ).fetchone():
                raise ValidationError("请先迁移三级组织")
            conn.execute("""INSERT INTO org_settings VALUES (?,?,?) ON CONFLICT(key)
                DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                (key, value, self.auth.stamp()))
            self.audit.record(conn, actor_id=actor, action="org_settings", request_id=request_id)

    def create_unit(self, token, reauth, *, name, tier_level, parent_id=None, lead_user_id=None, request_id=None):
        with self.auth.db.transaction() as conn:
            actor = self._authorize(conn, token, reauth, "org_create", "org", parent_id)
            mode = conn.execute("SELECT value FROM org_settings WHERE key='tier_mode'").fetchone()
            maximum = 3 if mode and mode[0] == "three_tier" else 2
            parent = conn.execute("SELECT tier_level FROM org_units WHERE id=? AND status='active'",
                                  (parent_id,)).fetchone()
            expected = parent[0] + 1 if parent else 1
            if not name.strip() or tier_level != expected or tier_level > maximum or (parent_id and not parent):
                raise ValidationError("无效组织层级")
            if lead_user_id is not None and not conn.execute(
                "SELECT 1 FROM users WHERE id=? AND is_deleted=0", (lead_user_id,),
            ).fetchone():
                raise ValidationError("负责人账号不存在")
            unit = str(uuid4())
            now = self.auth.stamp()
            conn.execute("""INSERT INTO org_units
                (id,name,tier_level,parent_id,lead_user_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?)""",
                (unit, name.strip(), tier_level, parent_id, lead_user_id, now, now))
            self.audit.record(conn, actor_id=actor, action="org_create", target_id=unit, scope=unit, request_id=request_id)
            return unit

    def grant_role(self, token, reauth, *, user_id, role_name, scope_type, scope_id=None,
                   valid_until=None, request_id=None):
        with self.auth.db.transaction() as conn:
            actor = self._authorize(conn, token, reauth, "role_grant", scope_type, scope_id, role_name)
            if actor == user_id or role_name not in {"student", "advisor", "subject_lead", "admin", "auditor", "release_manager"}:
                raise AuthorizationError()
            if scope_type not in {"global", "org", "project"} or (scope_type == "global") != (scope_id is None):
                raise ValidationError("无效角色范围")
            if scope_type != "global":
                table = {"org": "org_units", "project": "research_projects"}[scope_type]
                if not conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (scope_id,)).fetchone():
                    raise AuthorizationError()
            now = self.auth.stamp()
            if valid_until is not None:
                try:
                    expiry = datetime.fromisoformat(valid_until)
                    if expiry.tzinfo is None or expiry <= self.auth.clock():
                        raise ValueError()
                    valid_until = expiry.astimezone(UTC).isoformat()
                except (TypeError, ValueError) as exc:
                    raise ValidationError("无效授权期限") from exc
            grant_id = str(uuid4())
            conn.execute("""INSERT INTO role_grants
                (id,user_id,role_name,scope_type,scope_id,granted_by,valid_from,valid_until,created_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (grant_id, user_id, role_name, scope_type, scope_id or "", actor, now, valid_until, now))
            self.audit.record(conn, actor_id=actor, action="role_grant", target_id=grant_id,
                              scope=scope_id, request_id=request_id)
            return grant_id

    def revoke_role(self, token, reauth, *, grant_id, request_id=None):
        with self.auth.db.transaction() as conn:
            existing = conn.execute("SELECT * FROM role_grants WHERE id=? AND revoked_at IS NULL",
                                    (grant_id,)).fetchone()
            if existing is None:
                raise AuthorizationError()
            actor = self._authorize(conn, token, reauth, "role_revoke", existing["scope_type"],
                                    existing["scope_id"], existing["role_name"])
            grant = conn.execute("""UPDATE role_grants SET revoked_at=?,revoked_by=?
                WHERE id=? AND revoked_at IS NULL RETURNING scope_id""",
                (self.auth.stamp(), actor, grant_id)).fetchone()
            if grant is None:
                raise AuthorizationError()
            self.audit.record(conn, actor_id=actor, action="role_revoke", target_id=grant_id,
                              scope=grant["scope_id"], request_id=request_id)

    def _history(self, conn, relation, actor, event, request_id, reason=None):
        conn.execute("""INSERT INTO guidance_history VALUES (?,?,?,?,?,?,?,?,?,?)""",
                     (str(uuid4()), relation["id"], relation["org_unit_id"], relation["mentor_id"],
                      relation["student_id"], relation["relation_role"], event, actor, reason or event, self.auth.stamp()))
        self.audit.record(conn, actor_id=actor, action=event, target_id=relation["id"],
                          scope=relation["org_unit_id"], request_id=request_id)

    def _assign(self, conn, actor, org_unit_id, mentor_id, student_id, relation_role, project_id, request_id, reason=None):
        if mentor_id == student_id or relation_role not in {"primary_advisor", "co_advisor", "subject_lead"}:
            raise ValidationError("无效指导关系")
        if not conn.execute("SELECT 1 FROM org_units WHERE id=? AND status='active'", (org_unit_id,)).fetchone():
            raise AuthorizationError()
        if project_id and not conn.execute(
            "SELECT 1 FROM research_projects WHERE id=? AND user_id=? AND is_deleted=0",
            (project_id, student_id),
        ).fetchone():
            raise AuthorizationError()
        if conn.execute("SELECT count(*) FROM users WHERE id IN (?,?) AND is_deleted=0",
                        (mentor_id, student_id)).fetchone()[0] != 2:
            raise ValidationError("导师或学生账号不存在")
        mentor_role = "subject_lead" if relation_role == "subject_lead" else "advisor"
        for user_id, role in ((mentor_id, mentor_role), (student_id, "student")):
            if not any(g["role_name"] == role and (
                g["scope_type"] == "global"
                or g["scope_type"] == "org" and g["scope_id"] == org_unit_id
                or g["scope_type"] == "project" and g["scope_id"] == project_id
            ) for g in self.policy.grants(conn, user_id)):
                raise AuthorizationError()
        if conn.execute("""SELECT 1 FROM guidance_relations
            WHERE org_unit_id=? AND mentor_id=? AND student_id=? AND relation_role=?
            AND project_id IS ? AND status='active' AND (valid_until IS NULL OR valid_until>?)""",
            (org_unit_id, mentor_id, student_id, relation_role, project_id, self.auth.stamp())).fetchone():
            raise ValidationError("An active guidance relation already exists")
        relation = conn.execute("""INSERT INTO guidance_relations
            (id,org_unit_id,mentor_id,student_id,relation_role,project_id,valid_from,created_by)
            VALUES (?,?,?,?,?,?,?,?) RETURNING *""",
            (str(uuid4()), org_unit_id, mentor_id, student_id, relation_role, project_id,
             self.auth.stamp(), actor)).fetchone()
        self._history(conn, relation, actor, "guidance_assign", request_id, reason)
        return relation["id"]

    def assign_guidance(self, token, reauth, *, org_unit_id, mentor_id, student_id,
                        relation_role, project_id=None, request_id=None, reason=None):
        with self.auth.db.transaction() as conn:
            actor = self._authorize(conn, token, reauth, "guidance_assign", "org", org_unit_id)
            return self._assign(conn, actor, org_unit_id, mentor_id, student_id, relation_role, project_id, request_id, reason)

    def _end(self, conn, relation_id):
        now = self.auth.stamp()
        relation = conn.execute("""UPDATE guidance_relations SET status='ended',ended_at=?,valid_until=?
            WHERE id=? AND status='active' RETURNING *""", (now, now, relation_id)).fetchone()
        if relation is None:
            raise AuthorizationError()
        return relation

    def end_guidance(self, token, reauth, *, relation_id, request_id=None, reason=None):
        with self.auth.db.transaction() as conn:
            relation = self._end(conn, relation_id)
            actor = self._authorize(conn, token, reauth, "guidance_end", "org", relation["org_unit_id"])
            self._history(conn, relation, actor, "guidance_end", request_id, reason)

    def transfer_guidance(self, token, reauth, *, relation_id, mentor_id, project_id=None, request_id=None, reason=None):
        with self.auth.db.transaction() as conn:
            old = self._end(conn, relation_id)
            actor = self._authorize(conn, token, reauth, "guidance_transfer", "org", old["org_unit_id"])
            if project_id:
                self.policy.require_governance(conn, actor, "project", project_id)
            self._history(conn, old, actor, "guidance_transfer", request_id, reason)
            return self._assign(conn, actor, old["org_unit_id"], mentor_id, old["student_id"],
                                old["relation_role"], project_id or old["project_id"], request_id, reason)

    def depart_student(self, token, reauth, *, org_unit_id, student_id, request_id=None, reason=None):
        with self.auth.db.transaction() as conn:
            actor = self._authorize(conn, token, reauth, "guidance_end", "org", org_unit_id)
            relations = conn.execute("""SELECT id,org_unit_id FROM guidance_relations
                WHERE student_id=? AND status='active'""", (student_id,)).fetchall()
            if actor == student_id or not any(row["org_unit_id"] == org_unit_id for row in relations):
                raise AuthorizationError()
            for row in relations:
                self.policy.require_governance(conn, actor, "org", row["org_unit_id"])
            for row in relations:
                self._history(conn, self._end(conn, row["id"]), actor, "guidance_end", request_id, reason)
            now = self.auth.stamp()
            conn.execute("""UPDATE auth_device_sessions SET revoked_at=?
                WHERE user_id=? AND revoked_at IS NULL""", (now, student_id))
            conn.execute("""UPDATE user_auth_credentials SET account_status='disabled',
                activation_token_hash=NULL,recovery_token_hash=NULL,recovery_token_expires_at=NULL,
                updated_at=? WHERE user_id=?""", (now, student_id))
            grants = conn.execute("""UPDATE role_grants SET revoked_at=?,revoked_by=?
                WHERE user_id=? AND revoked_at IS NULL RETURNING id,scope_id""",
                (now, actor, student_id)).fetchall()
            for grant in grants:
                self.audit.record(conn, actor_id=actor, action="role_revoke", target_id=grant["id"],
                                  scope=grant["scope_id"], request_id=request_id)
            return {"ended": len(relations)}
