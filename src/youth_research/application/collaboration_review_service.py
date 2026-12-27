"""Project-scoped collaboration views."""

from base64 import b64encode
from hashlib import sha256
from inspect import signature
import json
from pathlib import Path
from shutil import copyfile, rmtree
from os import name as os_name
from secrets import token_urlsafe
from uuid import uuid4

from .server_storage_service import read_text_preview
from .pre_submission_check_service import _contains_privacy, _contains_secret, scan_file
from .standalone_archive import MAX_ENTRIES, archive_item_path, checksum, verify_standalone
from .task_calendar_service import ValidationError
from .auth_security_service import AuthorizationError, digest
from .life_vault_service import private_entity_ids, private_literature_ids
from .org_rbac_service import AuthorizationPolicy, SecurityAuditService


def _remove_archive(directory):
    if directory.exists():
        if os_name != "nt":
            directory.chmod(0o755)
        for path in directory.rglob("*"):
            if path.is_symlink():
                continue
            if os_name == "nt" and path.is_file():
                path.chmod(0o644)
            elif os_name != "nt" and path.is_dir():
                path.chmod(0o755)
    rmtree(directory, ignore_errors=True)


class CollaborationReviewService:
    REVIEW_PRECEDENCE = ("subject_lead", "primary_advisor", "advisor", "co_advisor", "reviewer")
    REVIEW_ROLES = set(REVIEW_PRECEDENCE)
    ADVISOR_ROLES = {"primary_advisor", "advisor", "co_advisor"}
    MEMBER_ROLES = (REVIEW_ROLES - {"primary_advisor"}) | {"student"}

    ROUTES = {
        "collab/student_reading_l3": "student_reading_l3",
        "collab/reading_projects": "reading_projects",
    }

    ALIASES = {
        "project/update_stage": "collab/project_update_stage",
        "project/handover": "collab/project_handover",
        "project/share_note": "collab/share_note",
        "project/add_comment": "collab/add_comment",
        "notifications/coop_list": "collab/notifications_list",
        "notifications/open_link": "collab/notification_open",
    }

    MUTATIONS = {
        "collab/share_note", "collab/add_comment", "collab/project_update_stage",
        "collab/project_member_upsert", "collab/project_member_end", "collab/project_update_settings",
        "collab/project_handover", "submission/review", "submission/withdraw", "archive/finalize",
        "submission/freeze", "submission/submit", "archive/new_revision", "collab/notification_open",
    }

    SUBMISSION_ROUTES = {
        "submission/freeze": "submission_freeze",
        "submission/submit": "submission_submit",
        "submission/withdraw": "submission_withdraw",
        "submission/detail": "submission_detail",
        "submission/preview": "submission_preview",
        "submission/list": "submission_list",
        "submission/review": "submission_review",
        "archive/finalize": "archive_finalize",
        "archive/detail": "archive_detail",
        "archive/verify_standalone": "verify_archive",
        "archive/new_revision": "archive_new_revision",
        "storage/download_token": "download_token",
        "storage/download_fetch": "download_fetch",
        "collab/project_update_stage": "project_update_stage",
        "collab/project_member_upsert": "project_member_upsert",
        "collab/project_member_end": "project_member_end",
        "collab/project_update_settings": "project_update_settings",
        "collab/project_detail": "project_detail",
        "collab/projects": "projects",
        "collab/submission_options": "submission_options",
        "collab/project_handover": "project_handover",
        "collab/share_note": "share_note",
        "collab/add_comment": "add_comment",
        "collab/notifications_list": "notifications_list",
        "collab/notification_open": "notification_open",
        "collab/search": "search",
    }

    def __init__(self, auth, archive_root=None):
        self.auth = auth
        self.storage_root = Path(archive_root) / "server_storage" if archive_root else None
        self.policy = AuthorizationPolicy(auth)
        self.audit = SecurityAuditService(auth, self.policy)

    def dispatch_submission(self, method, token, actor, params, request_id):
        method = self.ALIASES.get(method, method)
        handler = getattr(self, self.SUBMISSION_ROUTES[method])
        params = dict(params)
        mutation = method in self.MUTATIONS
        if mutation:
            operation_id = params.pop("operation_id", request_id)
            if not isinstance(operation_id, str) or not 0 < len(operation_id) <= 128:
                raise ValidationError("Invalid operation ID")
        published = []
        try:
            with self.auth.db.transaction() as conn:
                session, _, _ = self.auth._session(conn, token)
                if session["user_id"] != actor:
                    raise AuthorizationError()
                if method == "collab/project_handover":
                    params.setdefault("reauth_token", None)
                    params["session"] = session
                    params["request_id"] = request_id
                if method == "archive/finalize":
                    params["published"] = published
                if method in {"submission/freeze", "submission/submit", "archive/new_revision"}:
                    params["operation_id"] = operation_id
                if mutation:
                    bound = signature(handler).bind(conn, actor, **params)
                    bound.apply_defaults()
                    request = {key: value for key, value in bound.arguments.items()
                               if key not in {"conn", "actor", "operation_id", "reauth_token",
                                              "session", "request_id", "published"}}
                    encoded = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    request_hash = sha256(encoded.encode()).hexdigest()
                    cutoff = self.auth.stamp(-24 * 60 * 60)
                    conn.execute("DELETE FROM collab_idempotency_records WHERE created_at < ?", (cutoff,))
                    record = conn.execute("""SELECT request_sha256,response_json FROM collab_idempotency_records
                        WHERE user_id=? AND route=? AND operation_id=? AND created_at>=?""",
                        (actor, method, operation_id, cutoff)).fetchone()
                    if record:
                        if record["request_sha256"] != request_hash:
                            raise ValidationError("Operation ID already used for another request")
                        result = json.loads(record["response_json"])
                        self._authorize_replay(conn, actor, method, request, result, operation_id)
                        return result
                result, project_id, target_id = handler(conn, actor, **params)
                if mutation:
                    conn.execute("""INSERT INTO collab_idempotency_records
                        (user_id,route,operation_id,request_sha256,response_json,created_at)
                        VALUES (?,?,?,?,?,?)""",
                        (actor, method, operation_id, request_hash, json.dumps(result), self.auth.stamp()))
                self.audit.record(conn, actor_id=actor, action=method, scope=project_id,
                                  target_id=target_id, request_id=request_id)
        except BaseException:
            for directory in published:
                _remove_archive(directory)
            raise
        return result

    def _authorize_replay(self, conn, actor, method, request, result, operation_id):
        if method == "collab/notification_open":
            self._open_notification_target(conn, actor, request["notification_id"])
            return
        if method in {"collab/project_member_upsert", "collab/project_member_end", "collab/project_update_settings"}:
            manage, settings = self._project_permissions(conn, actor, request["project_id"])
            if not (settings if method == "collab/project_update_settings" else manage):
                raise AuthorizationError()
            if result["can_collaborate"]:
                self._submission_access(conn, actor, request["project_id"])
            return
        if "archive_id" in request:
            archive, roles = self._archive_access(conn, actor, request["archive_id"])
            row, _ = self._submission(conn, actor, archive["submission_id"])
            if (row["submitter_id"] != actor and "owner" not in roles
                    or not roles.keys() & {"owner", "student"}):
                raise AuthorizationError()
        elif "submission_id" in request:
            row, roles = self._submission(conn, actor, request["submission_id"])
            if method == "submission/review":
                self._review_roles(actor, row, roles, request["decision"])
            elif method == "archive/finalize":
                if not roles.keys() & ({"owner", "student", "subject_lead"} | self.ADVISOR_ROLES):
                    raise AuthorizationError()
                self._archive_access(conn, actor, result["id"])
            elif row["submitter_id"] != actor:
                raise AuthorizationError()
            elif method == "submission/submit" and (row["status"] != "submitted"
                                                     or row["submit_operation_id"] != operation_id):
                raise ValidationError("Submission cannot be submitted")
            return
        else:
            project_id = request["project_id"]
            project, roles = self._submission_access(conn, actor, project_id)
            if method == "collab/project_handover" and (project["user_id"] != actor or "owner" not in roles):
                raise AuthorizationError()
            if method in {"submission/freeze", "collab/project_update_stage"} and not roles.keys() & {"owner", "student"}:
                raise AuthorizationError()
            if method == "collab/add_comment":
                self._require_comment_target(conn, actor, project_id, request["target_type"], request["target_id"])
        if method in {"submission/freeze", "archive/new_revision"}:
            self._submission(conn, actor, result["submission_id"])

    def reading_projects(self, token, actor, *, request_id=None):
        with self.auth.db.transaction() as conn:
            session, _, _ = self.auth._session(conn, token)
            if session["user_id"] != actor:
                raise AuthorizationError()
            projects = conn.execute("""SELECT p.id AS project_id,p.name,p.user_id AS owner_id,
                u.display_name AS owner_name FROM research_projects p JOIN users u ON u.id=p.user_id
                WHERE p.is_deleted=0 AND p.handover_status<>'closed' AND p.user_id<>?
                ORDER BY p.name,p.id""", (actor,))
            items = []
            for project in projects:
                project_id, owner = project["project_id"], project["owner_id"]
                try:
                    self._require_supervision(conn, actor, project_id, owner, owner)
                except AuthorizationError:
                    continue
                if ("research_project", project_id) not in private_entity_ids(conn, owner):
                    items.append(dict(project))
            return {"items": items}

    def student_reading_l3(self, token, actor, *, project_id, student_id=None, request_id=None):
        with self.auth.db.transaction() as conn:
            session, _, _ = self.auth._session(conn, token)
            if session["user_id"] != actor:
                raise AuthorizationError()
            project = conn.execute("""SELECT p.user_id FROM research_projects p
                JOIN users u ON u.id=p.user_id AND u.is_deleted=0
                JOIN user_auth_credentials c ON c.user_id=u.id AND c.account_status='active'
                WHERE p.id=? AND p.is_deleted=0 AND p.handover_status<>'closed'""",
                (project_id,)).fetchone()
            if not project:
                raise AuthorizationError()
            owner = project["user_id"]
            student = owner if student_id is None else student_id
            if student == actor:
                raise AuthorizationError()
            self._require_supervision(conn, actor, project_id, owner, student)
            if ("research_project", project_id) in private_entity_ids(conn, owner):
                raise AuthorizationError()
            private = private_literature_ids(conn, private_entity_ids(conn, student))
            rows = conn.execute("""SELECT l.id AS literature_id, l.title, l.authors,
                    l.publication_year, l.doi, l.read_status, rs.code AS reading_state, l.last_read_at
                FROM literature_items l JOIN literature_project_links link ON link.literature_id=l.id
                LEFT JOIN reading_states rs ON rs.id=l.reading_state_id AND rs.user_id=l.user_id
                    AND rs.is_deleted=0
                WHERE l.user_id=? AND link.project_id=? AND l.is_deleted=0 AND l.visibility_level='L2'
                ORDER BY l.title,l.id""", (student, project_id))
            items = [{**dict(row), "project_ids": [project_id]}
                     for row in rows if row["literature_id"] not in private]
            self.audit.record(conn, actor_id=actor, action="collab/student_reading_l3",
                              scope=project_id, target_id=student, request_id=request_id)
            return {"items": items}

    def _require_supervision(self, conn, actor, project_id, owner, student):
        now = self.auth.stamp()
        if not conn.execute("""SELECT 1 FROM users u JOIN user_auth_credentials c ON c.user_id=u.id
            WHERE u.id=? AND u.is_deleted=0 AND c.account_status='active'""", (student,)).fetchone():
            raise AuthorizationError()
        member_roles = {row["project_role"] for row in conn.execute("""
            SELECT project_role FROM project_memberships
            WHERE project_id=? AND user_id=? AND status='active' AND revoked_at IS NULL
                AND valid_from<=? AND (valid_until IS NULL OR valid_until>?)
            """, (project_id, actor, now, now))}
        if student != owner and not conn.execute("""SELECT 1 FROM project_memberships
            WHERE project_id=? AND user_id=? AND project_role='student' AND status='active'
                AND revoked_at IS NULL AND valid_from<=? AND (valid_until IS NULL OR valid_until>?)
            """, (project_id, student, now, now)).fetchone():
            raise AuthorizationError()
        if member_roles & {"advisor", "co_advisor", "subject_lead"}:
            self._require_current_guidance(conn, actor, project_id, student)
            return
        recorded_roles = {row[0] for row in conn.execute(
            "SELECT project_role FROM project_memberships WHERE project_id=? AND user_id=?", (project_id, actor))}
        if not any(grant["scope_type"] == "project" and grant["scope_id"] == project_id
                   and grant["role_name"] in {"advisor", "subject_lead"} - recorded_roles
                   for grant in self.policy.grants(conn, actor)):
            raise AuthorizationError()
        self.policy.require_content(conn, actor, domain="research", owner_id=student, project_id=project_id)

    def _submission_access(self, conn, actor, project_id):
        project = conn.execute("SELECT user_id,org_unit_id,require_lead_final,handover_status FROM research_projects "
                               "WHERE id=? AND is_deleted=0", (project_id,)).fetchone()
        if (not project or project["handover_status"] == "closed"
                or ("research_project", project_id) in private_entity_ids(conn, project["user_id"])):
            raise AuthorizationError()
        now = self.auth.stamp()
        roles = {row["project_role"]: row["can_approve"] for row in conn.execute("""
            SELECT project_role,max(can_approve) AS can_approve FROM project_memberships
            WHERE project_id=? AND user_id=? AND status='active' AND revoked_at IS NULL
                AND valid_from<=? AND (valid_until IS NULL OR valid_until>?)
            GROUP BY project_role""", (project_id, actor, now, now))}
        if actor == project["user_id"] and project["handover_status"] == "active":
            roles["owner"] = 0
        if actor != project["user_id"]:
            recorded_roles = {row[0] for row in conn.execute(
                "SELECT project_role FROM project_memberships WHERE project_id=? AND user_id=?", (project_id, actor))}
            try:
                self.policy.require_content(conn, actor, domain="research", owner_id=project["user_id"],
                                            project_id=project_id)
            except AuthorizationError:
                if not roles:
                    raise
            else:
                roles.update({grant["role_name"]: 1 for grant in self.policy.grants(conn, actor)
                              if grant["scope_type"] == "project" and grant["scope_id"] == project_id
                              and grant["role_name"] in {"advisor", "subject_lead"} - recorded_roles
                              and (grant["role_name"] != "subject_lead" or "subject_lead" in
                                   self._require_current_guidance(conn, actor, project_id, project["user_id"]))})
        if not roles:
            raise AuthorizationError()
        if roles.keys() & (self.ADVISOR_ROLES | {"subject_lead"}):
            guidance_roles = self._require_current_guidance(conn, actor, project_id, project["user_id"])
            if "advisor" in roles and "primary_advisor" in guidance_roles:
                roles["primary_advisor"] = roles["advisor"]
        return project, roles

    def _require_current_guidance(self, conn, actor, project_id, student_id):
        now = self.auth.stamp()
        guidance = conn.execute("""SELECT relation_role,status,valid_from,valid_until,ended_at
            FROM guidance_relations
            WHERE mentor_id=? AND student_id=? AND (project_id=? OR project_id IS NULL)""",
            (actor, student_id, project_id)).fetchall()
        active = {relation["relation_role"] for relation in guidance
                  if relation["status"] == "active" and relation["ended_at"] is None
                  and relation["valid_from"] <= now
                  and (relation["valid_until"] is None or relation["valid_until"] > now)}
        if guidance and not active:
            raise AuthorizationError()
        return active

    def _submission(self, conn, actor, submission_id):
        row = conn.execute("SELECT * FROM submission_packages WHERE id=?", (submission_id,)).fetchone()
        if not row:
            raise AuthorizationError()
        _, roles = self._submission_access(conn, actor, row["project_id"])
        can_review = bool(roles.keys() & self.REVIEW_ROLES)
        owner_archive = "owner" in roles and row["status"] == "archived"
        if row["submitter_id"] != actor and not (owner_archive or
                can_review and row["submitted_at"] and row["status"] != "withdrawn"):
            raise AuthorizationError()
        return row, roles

    def _result(self, conn, row):
        return {
            "submission_id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "change_summary": row["change_summary"],
            "status": row["status"],
            "round_number": row["round_number"],
            "parent_submission_id": row["parent_submission_id"],
            "manifest": json.loads(row["manifest_json"]),
            "manifest_sha256": row["manifest_sha256"],
            "require_lead_final": bool(row["require_lead_final"]),
            "reviews": [dict(review) for review in conn.execute("""SELECT id,reviewer_id,reviewer_role,
                decision,comment_text,created_at FROM submission_reviews WHERE submission_id=?
                ORDER BY created_at,rowid""", (row["id"],))],
        }

    def submission_detail(self, conn, actor, submission_id):
        row, _ = self._submission(conn, actor, submission_id)
        return self._result(conn, row), row["project_id"], submission_id

    def submission_preview(self, conn, actor, submission_id, item_path):
        submission, _ = self._submission(conn, actor, submission_id)
        item = conn.execute("""SELECT o.storage_rel_path FROM submission_package_items i
            JOIN server_storage_objects o ON o.id=i.storage_object_id
            WHERE i.submission_id=? AND i.relative_path=? AND i.access_scope='project'""",
            (submission_id, item_path)).fetchone()
        if not item:
            raise AuthorizationError()
        return (read_text_preview(self.storage_root / item["storage_rel_path"]),
                submission["project_id"], submission_id)

    def submission_list(self, conn, actor, project_id):
        _, roles = self._submission_access(conn, actor, project_id)
        reviewer = bool(roles.keys() & self.REVIEW_ROLES)
        rows = conn.execute("""SELECT id AS submission_id,title,round_number,status FROM submission_packages
            WHERE project_id=? AND (submitter_id=? OR (? AND submitted_at IS NOT NULL AND status<>'withdrawn')
                OR (? AND status='archived'))
            ORDER BY created_at DESC,id""", (project_id, actor, reviewer, "owner" in roles))
        return {"items": [dict(row) for row in rows]}, project_id, project_id

    def submission_freeze(self, conn, actor, project_id, title, upload_ids, precheck_run_id,
                          operation_id, change_summary="", parent_submission_id=None):
        return self._freeze(conn, actor, project_id, title, upload_ids, precheck_run_id, operation_id,
                            change_summary, parent_submission_id)

    def _freeze(self, conn, actor, project_id, title, upload_ids, precheck_run_id,
                operation_id, change_summary, parent_submission_id, *, revision=False):
        project, roles = self._submission_access(conn, actor, project_id)
        if not roles.keys() & {"student", "owner"}:
            raise AuthorizationError()
        if (not isinstance(title, str) or not title.strip() or len(title) > 256
                or not isinstance(change_summary, str) or len(change_summary) > 4096
                or _contains_secret(title) or _contains_secret(change_summary)
                or _contains_privacy(title) or _contains_privacy(change_summary)
                or not isinstance(operation_id, str) or not 0 < len(operation_id) <= 128
                or not isinstance(upload_ids, list) or not 0 < len(upload_ids) <= MAX_ENTRIES
                or not all(isinstance(identity, str) for identity in upload_ids)
                or len(upload_ids) != len(set(upload_ids))):
            raise ValidationError("Invalid submission fields")
        selection_hash = sha256(json.dumps(upload_ids, separators=(",", ":")).encode()).hexdigest()
        existing = conn.execute("SELECT * FROM submission_packages WHERE submitter_id=? AND operation_id=?",
                                (actor, operation_id)).fetchone()
        if existing:
            manifest = json.loads(existing["manifest_json"])
            if (existing["project_id"], existing["title"], existing["change_summary"],
                    existing["parent_submission_id"], existing["precheck_run_id"], manifest["selection_sha256"]) != (
                    project_id, title, change_summary, parent_submission_id, precheck_run_id, selection_hash):
                raise ValidationError("Operation ID already used for another submission")
            return self._result(conn, existing), project_id, existing["id"]
        latest = self._latest_archive(conn, project_id)
        previous = self._archive_ancestor(conn, parent_submission_id)
        if latest and (not previous or latest["id"] != previous["id"]):
            raise ValidationError("Start a new revision from the latest archive")
        check = conn.execute("""SELECT asset_ids_json,paper_id,summary_json,status FROM pre_submission_check_runs
            WHERE id=? AND user_id=? AND project_id=?""",
            (precheck_run_id, actor, project_id)).fetchone()
        if not check:
            raise ValidationError("A passed or approved precheck is required")
        private = private_entity_ids(conn, actor)
        if ("paper", check["paper_id"]) in private:
            raise AuthorizationError()
        checked_assets = set(json.loads(check["asset_ids_json"]))
        checked_versions = {
            asset["asset_id"]: set(asset["version_ids"])
            for asset in json.loads(check["summary_json"]).get("assets", [])
        }
        round_number = 1
        if parent_submission_id is not None:
            parent, parent_roles = self._submission(conn, actor, parent_submission_id)
            if ((parent["submitter_id"] != actor and not (revision and "owner" in parent_roles))
                    or parent["project_id"] != project_id
                    or parent["status"] != ("archived" if revision else "changes_requested")):
                raise AuthorizationError()
            round_number = parent["round_number"] + 1
        r4_confirmed = conn.execute("""SELECT 1 FROM pre_submission_check_items
            WHERE run_id=? AND rule_code='R4_secrets_privacy_scan' AND status='passed'
            AND acknowledged=1 AND length(trim(coalesce(exception_reason,''))) > 0""",
            (precheck_run_id,)).fetchone()
        items = []
        for upload_id in upload_ids:
            upload = conn.execute("""SELECT u.status,u.file_name,u.asset_id,u.asset_version_id,u.storage_object_id,
                    s.sha256,s.size_bytes,s.storage_rel_path,a.canonical_asset_type,v.checksum_sha256,
                    a.data_classification,a.confidentiality_level,a.license_info,
                    coalesce(nullif(v.original_path,''),nullif(a.original_path,''),u.file_name) AS scan_file_name
                FROM upload_sessions u LEFT JOIN server_storage_objects s ON s.id=u.storage_object_id
                LEFT JOIN research_assets a ON a.id=u.asset_id AND a.is_deleted=0 AND a.user_id=u.user_id
                    AND a.project_id=u.project_id
                LEFT JOIN asset_versions v ON v.id=u.asset_version_id AND v.asset_id=a.id
                WHERE u.id=? AND u.user_id=? AND u.project_id=?""", (upload_id, actor, project_id)).fetchone()
            if not upload:
                raise AuthorizationError()
            if upload["status"] != "completed":
                raise ValidationError("Submission contains an incomplete upload")
            asset, version = upload["asset_id"], upload["asset_version_id"]
            if (asset not in checked_assets or version not in checked_versions.get(asset, ())
                    or not upload["canonical_asset_type"] or upload["data_classification"] == "life_private"
                    or upload["confidentiality_level"] != "internal"
                    or upload["data_classification"] in {"restricted", "confidential"}
                    or upload["sha256"] != upload["checksum_sha256"]
                    or ("research_asset", asset) in private or ("asset_version", version) in private):
                raise ValidationError("Submission requires a checked and shareable asset version")
            relative_path = f"files/{version}/{upload['file_name']}"
            archive_item_path(relative_path)
            blob = self.storage_root / upload["storage_rel_path"]
            try:
                actual = checksum(blob, max_bytes=upload["size_bytes"])
            except OSError:
                raise ValidationError("Submission file is unavailable") from None
            if actual != (upload["sha256"], upload["size_bytes"]):
                raise ValidationError("Submission checksum mismatch")
            secret, privacy, unscanned = scan_file(blob, file_name=upload["scan_file_name"])
            if (privacy or unscanned) and not r4_confirmed:
                raise ValidationError("Submission contains secret or private content")
            if (secret or _contains_secret(upload["license_info"]) or _contains_privacy(upload["license_info"])
                    or _contains_secret(upload["file_name"]) or _contains_privacy(upload["file_name"])):
                raise ValidationError("Submission contains secret or private content")
            items.append({
                "asset_id": asset, "asset_version_id": version, "relative_path": relative_path,
                "canonical_asset_type": upload["canonical_asset_type"], "sha256": upload["sha256"],
                "size_bytes": upload["size_bytes"], "storage_object_id": upload["storage_object_id"],
                "license_info": upload["license_info"],
            })
        if check["status"] not in {"passed", "exception"}:
            raise ValidationError("A passed or approved precheck is required")
        if len({item["relative_path"].casefold() for item in items}) != len(items):
            raise ValidationError("Duplicate submission path")
        manifest = {
            "items": [{key: value for key, value in item.items() if key != "storage_object_id"} for item in items],
            "selection_sha256": selection_hash,
        }
        encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        manifest_hash = sha256(encoded.encode()).hexdigest()
        now, identity = self.auth.stamp(), str(uuid4())
        conn.execute("""INSERT INTO submission_packages
            (id,project_id,paper_id,submitter_id,round_number,parent_submission_id,precheck_run_id,title,
             change_summary,manifest_json,manifest_sha256,status,require_lead_final,operation_id,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,'frozen',?,?,?,?)""",
            (identity, project_id, check["paper_id"], actor, round_number, parent_submission_id, precheck_run_id,
             title, change_summary, encoded, manifest_hash, project["require_lead_final"], operation_id, now, now))
        for item in items:
            conn.execute("""INSERT INTO submission_package_items
                (id,submission_id,asset_id,asset_version_id,relative_path,canonical_asset_type,sha256,
                 size_bytes,storage_object_id,license_info) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (str(uuid4()), identity, *item.values()))
        return self.submission_detail(conn, actor, identity)

    def submission_submit(self, conn, actor, submission_id, operation_id=None):
        row, _ = self._submission(conn, actor, submission_id)
        if row["submitter_id"] != actor:
            raise AuthorizationError()
        if not isinstance(operation_id, str) or not 0 < len(operation_id) <= 128:
            raise ValidationError("Invalid operation ID")
        other = conn.execute("SELECT id FROM submission_packages WHERE submitter_id=? AND submit_operation_id=?",
                             (actor, operation_id)).fetchone()
        if other and other["id"] != submission_id:
            raise ValidationError("Operation ID already used for another submission")
        if row["status"] == "frozen":
            now = self.auth.stamp()
            conn.execute("""UPDATE submission_packages SET status='submitted',submitted_at=?,updated_at=?,
                submit_operation_id=? WHERE id=?""", (now, now, operation_id, submission_id))
            recipients = self._project_reviewers(conn, row["project_id"], actor)
            for user in dict.fromkeys(recipient["user_id"] for recipient in recipients):
                conn.execute("""INSERT INTO collaboration_notifications
                    (id,recipient_id,project_id,target_type,target_id,title,deep_link,created_at)
                    VALUES (?,?,?,'submission',?,'Submission ready for review',?,?)""",
                    (str(uuid4()), user, row["project_id"], submission_id, f"submission/{submission_id}", now))
        elif row["status"] != "submitted" or row["submit_operation_id"] != operation_id:
            raise ValidationError("Submission cannot be submitted")
        return self.submission_detail(conn, actor, submission_id)

    def submission_withdraw(self, conn, actor, submission_id):
        row, _ = self._submission(conn, actor, submission_id)
        if row["submitter_id"] != actor:
            raise AuthorizationError()
        if row["status"] not in {"submitted", "under_review"}:
            raise ValidationError("Submission cannot be withdrawn")
        conn.execute("UPDATE submission_packages SET status='withdrawn',updated_at=? WHERE id=?",
                     (self.auth.stamp(), submission_id))
        return self.submission_detail(conn, actor, submission_id)

    def _review_roles(self, actor, row, roles, decision):
        reviewers = roles.keys() & self.REVIEW_ROLES
        if decision == "lead_final_approve":
            reviewers &= {"subject_lead"}
        elif decision == "approve":
            reviewers = {role for role in reviewers & self.ADVISOR_ROLES if roles[role]}
        if row["submitter_id"] == actor or not reviewers:
            raise AuthorizationError()
        return reviewers

    def submission_review(self, conn, actor, submission_id, decision, comment_text=""):
        row, roles = self._submission(conn, actor, submission_id)
        reviewers = self._review_roles(actor, row, roles, decision)
        role = next(role for role in self.REVIEW_PRECEDENCE if role in reviewers)
        if (not isinstance(comment_text, str) or len(comment_text) > 4096
                or _contains_secret(comment_text) or _contains_privacy(comment_text)):
            raise ValidationError("Invalid review comment")
        if decision == "lead_final_approve":
            if row["status"] != "advisor_approved":
                raise AuthorizationError()
            status = "final_approved"
        else:
            if row["status"] not in {"submitted", "under_review"}:
                raise ValidationError("Submission is not open for review")
            if decision == "approve":
                status = "advisor_approved" if row["require_lead_final"] else "final_approved"
            elif decision == "request_changes" and comment_text.strip():
                status = "changes_requested"
            elif decision == "comment":
                status = "under_review"
            else:
                raise ValidationError("Requesting changes requires a review comment")
        now = self.auth.stamp()
        conn.execute("""INSERT INTO submission_reviews
            (id,submission_id,reviewer_id,reviewer_role,decision,comment_text,created_at) VALUES (?,?,?,?,?,?,?)""",
            (str(uuid4()), submission_id, actor, role, decision, comment_text, now))
        conn.execute("UPDATE submission_packages SET status=?,updated_at=? WHERE id=?", (status, now, submission_id))
        return self.submission_detail(conn, actor, submission_id)

    def archive_new_revision(self, conn, actor, archive_id, title, upload_ids, precheck_run_id,
                             operation_id, change_summary=""):
        archive = conn.execute("SELECT project_id,submission_id FROM archive_records WHERE id=?",
                               (archive_id,)).fetchone()
        if not archive:
            raise AuthorizationError()
        row, roles = self._submission(conn, actor, archive["submission_id"])
        if row["submitter_id"] != actor and "owner" not in roles:
            raise AuthorizationError()
        return self._freeze(conn, actor, archive["project_id"], title, upload_ids, precheck_run_id,
                            operation_id, change_summary, archive["submission_id"], revision=True)

    @staticmethod
    def _latest_archive(conn, project_id):
        return conn.execute("""SELECT id,submission_id FROM archive_records WHERE project_id=?
            ORDER BY revision_number DESC,id DESC LIMIT 1""", (project_id,)).fetchone()

    @staticmethod
    def _archive_ancestor(conn, submission_id):
        return conn.execute("""WITH RECURSIVE lineage(id,parent_submission_id) AS (
            SELECT id,parent_submission_id FROM submission_packages WHERE id=?
            UNION
            SELECT p.id,p.parent_submission_id FROM submission_packages p JOIN lineage l ON p.id=l.parent_submission_id
        ) SELECT a.id,a.revision_number FROM archive_records a JOIN lineage l ON l.id=a.submission_id
        ORDER BY a.revision_number DESC LIMIT 1""", (submission_id,)).fetchone()

    def archive_finalize(self, conn, actor, submission_id, *, published):
        row, roles = self._submission(conn, actor, submission_id)
        if not roles.keys() & ({"owner", "student", "subject_lead"} | self.ADVISOR_ROLES):
            raise AuthorizationError()
        if row["status"] == "archived":
            record = conn.execute("SELECT id,archive_no,revision_number,previous_archive_id FROM archive_records "
                                  "WHERE submission_id=?", (submission_id,)).fetchone()
            return self.archive_detail(conn, actor, archive_id=record["id"])
        if row["status"] != "final_approved":
            raise ValidationError("Final approval is required")
        reviews = conn.execute("""SELECT reviewer_id,decision FROM submission_reviews WHERE submission_id=?
            AND decision IN ('approve','lead_final_approve') ORDER BY created_at DESC,rowid DESC""",
            (submission_id,)).fetchall()
        approvals = {review["decision"]: review["reviewer_id"] for review in reversed(reviews)}
        if "approve" not in approvals or (row["require_lead_final"] and "lead_final_approve" not in approvals):
            raise ValidationError("Final approval is required")
        manifest = json.loads(row["manifest_json"])
        if sha256(row["manifest_json"].encode()).hexdigest() != row["manifest_sha256"]:
            raise ValidationError("Submission manifest checksum mismatch")
        items = conn.execute("""SELECT i.relative_path,i.sha256,i.size_bytes,s.storage_rel_path
            FROM submission_package_items i JOIN server_storage_objects s ON s.id=i.storage_object_id
            WHERE i.submission_id=?""", (submission_id,)).fetchall()
        expected = {item["relative_path"]: (item["sha256"], item["size_bytes"]) for item in manifest["items"]}
        if {item["relative_path"]: (item["sha256"], item["size_bytes"]) for item in items} != expected:
            raise ValidationError("Submission files differ from manifest")
        previous = self._archive_ancestor(conn, row["parent_submission_id"])
        identity = str(uuid4())
        revision = previous["revision_number"] + 1 if previous else 1
        archive_no = f"DWS-{identity}-v{revision}"
        previous_id = previous["id"] if previous else None
        latest = self._latest_archive(conn, row["project_id"])
        if latest and latest["id"] != previous_id:
            raise ValidationError("Start a new revision from the latest archive")
        relative = Path("archives") / archive_no
        final_dir = self.storage_root / relative
        pending = final_dir.with_name(f".{archive_no}.pending")
        try:
            pending.mkdir(parents=True, exist_ok=True)
            readme = f"# {archive_no}\n\nUse SHA256SUMS.txt to verify the manifest and archived files.\n"
            (pending / "README.md").write_bytes(readme.encode())
            (pending / "manifest.json").write_bytes(row["manifest_json"].encode())
            sums = [
                f"{sha256(readme.encode()).hexdigest()}  README.md",
                f"{row['manifest_sha256']}  manifest.json",
            ]
            for item in items:
                destination = pending / archive_item_path(item["relative_path"])
                destination.parent.mkdir(parents=True, exist_ok=True)
                source = self.storage_root / item["storage_rel_path"]
                if checksum(source, max_bytes=item["size_bytes"]) != (item["sha256"], item["size_bytes"]):
                    raise ValidationError("Archive checksum mismatch")
                copyfile(source, destination)
                sums.append(f"{item['sha256']}  {item['relative_path']}")
            (pending / "SHA256SUMS.txt").write_bytes(("\n".join(sums) + "\n").encode())
            verify_standalone(pending)
            for path in pending.rglob("*"):
                if path.is_file():
                    path.chmod(0o444)
                elif os_name != "nt" and path.is_dir():
                    path.chmod(0o555)
            if os_name != "nt":
                pending.chmod(0o555)
            pending.rename(final_dir)
            published.append(final_dir)
            now = self.auth.stamp()
            conn.execute("""INSERT INTO archive_records
                (id,archive_no,project_id,submission_id,revision_number,previous_archive_id,approved_by,
                 lead_approved_by,archive_dir_path,manifest_json,manifest_sha256,archived_at,created_by)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (identity, archive_no, row["project_id"], submission_id, revision, previous_id,
                 approvals["approve"], approvals.get("lead_final_approve"), relative.as_posix(),
                 row["manifest_json"], row["manifest_sha256"], now, actor))
            conn.execute("UPDATE submission_packages SET status='archived',locked_at=?,updated_at=? WHERE id=?",
                         (now, now, submission_id))
        except (OSError, ValidationError):
            _remove_archive(pending)
            raise ValidationError("Archive files could not be verified") from None
        return self.archive_detail(conn, actor, archive_id=identity)

    def archive_detail(self, conn, actor, archive_id=None, submission_id=None):
        if archive_id is None:
            row, _ = self._submission(conn, actor, submission_id)
            record = conn.execute("SELECT id FROM archive_records WHERE submission_id=?", (row["id"],)).fetchone()
            if not record:
                raise AuthorizationError()
            archive_id = record["id"]
        archive, _ = self._archive_access(conn, actor, archive_id)
        history = conn.execute("""WITH RECURSIVE ancestors(id,previous_archive_id) AS (
            SELECT id,previous_archive_id FROM archive_records WHERE id=?
            UNION
            SELECT a.id,a.previous_archive_id FROM archive_records a JOIN ancestors p ON a.id=p.previous_archive_id
        ), revisions(id,archive_no,revision_number,archived_at) AS (
            SELECT a.id,a.archive_no,a.revision_number,a.archived_at FROM archive_records a
            JOIN ancestors p ON a.id=p.id WHERE p.previous_archive_id IS NULL
            UNION
            SELECT a.id,a.archive_no,a.revision_number,a.archived_at
            FROM archive_records a JOIN revisions r ON r.id=a.previous_archive_id
        ) SELECT id,archive_no,revision_number,archived_at FROM revisions ORDER BY revision_number,id""",
            (archive_id,))
        return {
            "id": archive["id"], "archive_no": archive["archive_no"],
            "revision_number": archive["revision_number"], "previous_archive_id": archive["previous_archive_id"],
            "timeline": [dict(item) for item in history],
        }, archive["project_id"], archive["id"]

    def _archive_access(self, conn, actor, archive_id):
        archive = conn.execute("SELECT * FROM archive_records WHERE id=?", (archive_id,)).fetchone()
        if not archive:
            raise AuthorizationError()
        submission, roles = self._submission(conn, actor, archive["submission_id"])
        if submission["status"] != "archived":
            raise AuthorizationError()
        return archive, roles

    def _download_item(self, conn, actor, archive_id, item_path):
        archive, roles = self._archive_access(conn, actor, archive_id)
        item = conn.execute("""SELECT sha256,size_bytes,access_scope FROM submission_package_items
            WHERE submission_id=? AND relative_path=?""", (archive["submission_id"], item_path)).fetchone()
        if not item or item["access_scope"] != "project" or not roles:
            raise AuthorizationError()
        return archive, item

    def download_token(self, conn, actor, archive_id, item_path):
        archive, _ = self._download_item(conn, actor, archive_id, item_path)
        token = token_urlsafe(32)
        expires = self.auth.stamp(120)
        conn.execute("""INSERT INTO archive_download_tokens
            (token_hash,archive_id,user_id,item_path,expires_at,created_at) VALUES (?,?,?,?,?,?)""",
            (digest(token), archive_id, actor, item_path, expires, self.auth.stamp()))
        return {"download_token": token, "expires_at": expires}, archive["project_id"], archive_id

    def download_fetch(self, conn, actor, archive_id, item_path, download_token):
        archive, item = self._download_item(conn, actor, archive_id, item_path)
        now = self.auth.stamp()
        if not isinstance(download_token, str) or not conn.execute("""UPDATE archive_download_tokens
            SET used_at=? WHERE token_hash=? AND archive_id=? AND user_id=? AND item_path=?
            AND expires_at>? AND revoked_at IS NULL AND used_at IS NULL""",
            (now, digest(download_token), archive_id, actor, item_path, now)).rowcount:
            raise AuthorizationError()
        path = self.storage_root / archive["archive_dir_path"] / archive_item_path(item_path)
        try:
            with path.open("rb") as stream:
                data = stream.read(item["size_bytes"] + 1)
        except OSError:
            raise AuthorizationError() from None
        if len(data) != item["size_bytes"] or sha256(data).hexdigest() != item["sha256"]:
            raise AuthorizationError()
        return {"data_base64": b64encode(data).decode("ascii")}, archive["project_id"], archive_id

    def projects(self, conn, actor):
        items = []
        for project in conn.execute("SELECT id,name FROM research_projects WHERE is_deleted=0 ORDER BY name,id"):
            try:
                _, roles = self._submission_access(conn, actor, project["id"])
            except AuthorizationError:
                try:
                    manage, _ = self._project_permissions(conn, actor, project["id"])
                except AuthorizationError:
                    continue
                if not manage:
                    continue
                roles = {}
            items.append({**dict(project), "project_roles": sorted(roles)})
        return {"items": items}, None, actor

    def project_update_stage(self, conn, actor, project_id, to_stage, summary_notes=""):
        _, roles = self._submission_access(conn, actor, project_id)
        if not roles.keys() & {"owner", "student"}:
            raise AuthorizationError()
        self._require_shareable_text(to_stage, maximum=100)
        self._require_shareable_text(summary_notes, maximum=4096, required=False)
        stage = conn.execute("SELECT current_stage FROM research_projects WHERE id=?", (project_id,)).fetchone()[0]
        now, event = self.auth.stamp(), str(uuid4())
        conn.execute("UPDATE research_projects SET current_stage=?,updated_at=? WHERE id=?", (to_stage, now, project_id))
        conn.execute("""INSERT INTO project_stage_gates
            (id,project_id,from_stage,to_stage,actor_id,summary_notes,created_at) VALUES (?,?,?,?,?,?,?)""",
            (event, project_id, stage or "", to_stage, actor, summary_notes, now))
        return self.project_detail(conn, actor, project_id)

    def _project_permissions(self, conn, actor, project_id):
        admin = any(g["role_name"] == "admin" and g["scope_type"] == "global"
                    for g in self.policy.grants(conn, actor))
        project = conn.execute("""SELECT user_id,org_unit_id,handover_status FROM research_projects
            WHERE id=? AND is_deleted=0""", (project_id,)).fetchone()
        if (not project or project["handover_status"] == "closed"
                or ("research_project", project_id) in private_entity_ids(conn, project["user_id"])):
            raise AuthorizationError()
        units = self.policy.unit_scope(conn, actor)
        manage = actor == project["user_id"] or admin or project["org_unit_id"] in units
        if not manage and units and project["org_unit_id"] is None:
            now = self.auth.stamp()
            manage = any(row[0] in units for row in conn.execute("""SELECT org_unit_id FROM guidance_relations
                WHERE project_id=? AND student_id=? AND status='active'
                  AND valid_from<=? AND (valid_until IS NULL OR valid_until>?)""",
                (project_id, project["user_id"], now, now)))
        if manage:
            return True, True
        _, roles = self._submission_access(conn, actor, project_id)
        return False, bool(roles.keys() & (self.ADVISOR_ROLES | {"subject_lead"}))

    def project_member_upsert(self, conn, actor, project_id, user_id, project_role, can_approve=False):
        if not self._project_permissions(conn, actor, project_id)[0]:
            raise AuthorizationError()
        if (not isinstance(project_role, str) or project_role not in self.MEMBER_ROLES
                or type(can_approve) is not bool
                or can_approve and project_role not in {"advisor", "co_advisor", "subject_lead"}):
            raise ValidationError("Invalid project membership")
        if not conn.execute("""SELECT 1 FROM users u JOIN user_auth_credentials c ON c.user_id=u.id
            WHERE u.id=? AND u.is_deleted=0 AND c.account_status='active'""", (user_id,)).fetchone():
            raise AuthorizationError()
        now = self.auth.stamp()
        existing = conn.execute("""SELECT id FROM project_memberships
            WHERE project_id=? AND user_id=? AND project_role=?
            ORDER BY status='active' DESC,created_at DESC,id LIMIT 1""",
            (project_id, user_id, project_role)).fetchone()
        if existing:
            conn.execute("""UPDATE project_memberships SET can_approve=?,status='active',granted_by=?,
                valid_from=?,valid_until=NULL,revoked_at=NULL WHERE id=?""",
                (can_approve, actor, now, existing["id"]))
        else:
            conn.execute("""INSERT INTO project_memberships
                (id,project_id,user_id,project_role,can_approve,granted_by,valid_from,created_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (str(uuid4()), project_id, user_id, project_role, can_approve, actor, now, now))
        return self.project_detail(conn, actor, project_id)

    def project_member_end(self, conn, actor, project_id, user_id, project_role):
        if not self._project_permissions(conn, actor, project_id)[0]:
            raise AuthorizationError()
        if not isinstance(project_role, str) or project_role not in self.MEMBER_ROLES:
            raise ValidationError("Invalid project membership role")
        conn.execute("""UPDATE project_memberships SET status='ended',revoked_at=?
            WHERE project_id=? AND user_id=? AND project_role=? AND status='active'""",
            (self.auth.stamp(), project_id, user_id, project_role))
        return self.project_detail(conn, actor, project_id)

    def project_update_settings(self, conn, actor, project_id, require_lead_final):
        if not self._project_permissions(conn, actor, project_id)[1]:
            raise AuthorizationError()
        if type(require_lead_final) is not bool:
            raise ValidationError("Require lead final must be boolean")
        conn.execute("UPDATE research_projects SET require_lead_final=?,updated_at=? WHERE id=?",
                     (require_lead_final, self.auth.stamp(), project_id))
        return self.project_detail(conn, actor, project_id)

    def _project_reviewers(self, conn, project_id, submitter):
        candidates = conn.execute("""SELECT u.id,u.display_name FROM users u
            JOIN user_auth_credentials c ON c.user_id=u.id
            WHERE u.is_deleted=0 AND c.account_status='active' AND u.id<>? AND (
                u.id IN (SELECT user_id FROM project_memberships WHERE project_id=?)
                OR u.id IN (SELECT user_id FROM role_grants WHERE scope_type='project' AND scope_id=?)
            ) ORDER BY u.display_name,u.id""", (submitter, project_id, project_id))
        reviewers = []
        for user in candidates:
            try:
                _, roles = self._submission_access(conn, user["id"], project_id)
            except AuthorizationError:
                continue
            reviewers.extend({"user_id": user["id"], "display_name": user["display_name"],
                              "project_role": role, "can_approve": bool(roles[role])}
                             for role in sorted(roles.keys() & self.REVIEW_ROLES))
        return reviewers

    def project_detail(self, conn, actor, project_id):
        manage, settings = self._project_permissions(conn, actor, project_id)
        roles = {}
        try:
            _, roles = self._submission_access(conn, actor, project_id)
            can_collaborate = True
        except AuthorizationError:
            can_collaborate = False
        project = conn.execute("SELECT id,user_id,name,current_stage,require_lead_final,handover_status "
                               "FROM research_projects WHERE id=?", (project_id,)).fetchone()
        history = conn.execute("""SELECT id,from_stage,to_stage,actor_id,summary_notes,created_at
            FROM project_stage_gates WHERE project_id=? ORDER BY created_at,rowid""", (project_id,))
        members = conn.execute("""SELECT m.user_id,u.display_name,m.project_role,m.can_approve,m.status
            FROM project_memberships m JOIN users u ON u.id=m.user_id
            WHERE m.project_id=? ORDER BY u.display_name,m.project_role""", (project_id,))
        notes = conn.execute("""SELECT id,author_id,title,content_markdown,created_at FROM project_shared_notes
            WHERE project_id=? AND is_deleted=0 ORDER BY created_at,rowid""", (project_id,))
        comments = conn.execute("""SELECT id,author_id,body_text,created_at FROM project_comments
            WHERE project_id=? AND target_type='project' AND target_id=? AND is_deleted=0 ORDER BY created_at,rowid""",
            (project_id, project_id))
        latest = self._latest_archive(conn, project_id) if can_collaborate else None
        return {
            **{key: project[key] for key in project.keys() if key != "user_id"},
            "can_manage_members": manage, "can_update_settings": settings, "can_collaborate": can_collaborate,
            "can_approve": any(roles.get(role) for role in self.ADVISOR_ROLES),
            "latest_archive_id": latest["id"] if latest else None,
            "reviewers": self._project_reviewers(conn, project_id, project["user_id"]),
            "history": [dict(row) for row in history] if can_collaborate else [],
            "members": [dict(row) for row in members],
            "shared_notes": [dict(row) for row in notes] if can_collaborate else [],
            "comments": [dict(row) for row in comments] if can_collaborate else [],
        }, project_id, project_id

    def project_handover(self, conn, actor, project_id, successor_id, reauth_token, *, session, request_id):
        result = {"project_id": project_id, "handover_status": "handed_over"}
        project, roles = self._submission_access(conn, actor, project_id)
        if project["user_id"] != actor or "owner" not in roles or successor_id == actor:
            raise AuthorizationError()
        if not conn.execute("""SELECT 1 FROM project_memberships m JOIN users u ON u.id=m.user_id
            JOIN user_auth_credentials c ON c.user_id=u.id
            WHERE m.project_id=? AND m.user_id=? AND m.project_role IN ('owner','student')
            AND u.is_deleted=0 AND c.account_status='active' AND m.status='active' AND m.revoked_at IS NULL
            AND m.valid_from<=? AND (m.valid_until IS NULL OR m.valid_until>?)""",
            (project_id, successor_id, self.auth.stamp(), self.auth.stamp())).fetchone():
            raise AuthorizationError()
        self.auth.consume_reauth(conn, session, reauth_token, "project_handover")
        now = self.auth.stamp()
        conn.execute("""UPDATE project_memberships SET status='ended',revoked_at=?
            WHERE project_id=? AND user_id=? AND status='active'""", (now, project_id, actor))
        if not conn.execute("SELECT 1 FROM project_memberships WHERE project_id=? AND user_id=?",
                            (project_id, actor)).fetchone():
            conn.execute("""INSERT INTO project_memberships
                (id,project_id,user_id,project_role,status,granted_by,valid_from,revoked_at,created_at)
                VALUES (?,?,?,'owner','ended',?,?,?,?)""",
                (str(uuid4()), project_id, actor, actor, now, now, now))
        conn.execute("""UPDATE project_memberships SET project_role='owner'
            WHERE project_id=? AND user_id=? AND status='active' AND project_role='student'""",
            (project_id, successor_id))
        conn.execute("""UPDATE research_projects SET user_id=?,handover_status='handed_over',updated_at=?
            WHERE id=?""", (successor_id, now, project_id))
        conn.execute("""UPDATE guidance_relations SET status='ended',ended_at=?
            WHERE project_id=? AND status='active' AND (mentor_id=? OR student_id=?)""",
            (now, project_id, actor, actor))
        conn.execute("""UPDATE archive_download_tokens SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL
            AND archive_id IN (SELECT id FROM archive_records WHERE project_id=?)""", (now, actor, project_id))
        return result, project_id, successor_id

    @staticmethod
    def _require_shareable_text(value, *, maximum, required=True):
        if (not isinstance(value, str) or len(value) > maximum or required and not value.strip()
                or _contains_secret(value) or _contains_privacy(value)):
            raise ValidationError("Invalid shared text")

    def share_note(self, conn, actor, project_id, title, content_markdown, confirmed=False):
        self._submission_access(conn, actor, project_id)
        if confirmed is not True:
            raise ValidationError("Confirm the exact note content to share")
        self._require_shareable_text(title, maximum=256)
        self._require_shareable_text(content_markdown, maximum=32000)
        now, note = self.auth.stamp(), str(uuid4())
        conn.execute("""INSERT INTO project_shared_notes
            (id,project_id,author_id,title,content_markdown,created_at,updated_at) VALUES (?,?,?,?,?,?,?)""",
            (note, project_id, actor, title, content_markdown, now, now))
        return {"note_id": note}, project_id, note

    def add_comment(self, conn, actor, project_id, target_type, target_id, body_text):
        self._submission_access(conn, actor, project_id)
        self._require_comment_target(conn, actor, project_id, target_type, target_id)
        self._require_shareable_text(body_text, maximum=4096)
        identity = str(uuid4())
        conn.execute("""INSERT INTO project_comments
            (id,project_id,target_type,target_id,author_id,body_text,created_at) VALUES (?,?,?,?,?,?,?)""",
            (identity, project_id, target_type, target_id, actor, body_text, self.auth.stamp()))
        return {"comment_id": identity}, project_id, identity

    def _require_comment_target(self, conn, actor, project_id, target_type, target_id):
        if target_type == "submission":
            row, _ = self._submission(conn, actor, target_id)
            allowed = row["project_id"] == project_id and row["submitted_at"] is not None
        elif target_type == "shared_note":
            allowed = conn.execute("SELECT 1 FROM project_shared_notes WHERE id=? AND project_id=? AND is_deleted=0",
                                   (target_id, project_id)).fetchone()
        else:
            allowed = target_type == "project" and target_id == project_id
        if not allowed:
            raise AuthorizationError()

    def _notification_target(self, conn, actor, notification):
        if notification["target_type"] != "submission":
            raise AuthorizationError()
        target, _ = self._submission(conn, actor, notification["target_id"])
        if target["project_id"] != notification["project_id"]:
            raise AuthorizationError()
        return target

    def notifications_list(self, conn, actor):
        rows = conn.execute("SELECT * FROM collaboration_notifications WHERE recipient_id=? "
                            "ORDER BY created_at DESC,rowid DESC", (actor,))
        items = []
        for row in rows:
            try:
                self._notification_target(conn, actor, row)
            except AuthorizationError:
                continue
            items.append({"notification_id": row["id"], "title": row["title"], "is_read": bool(row["is_read"])})
        return {"items": items}, None, actor

    def _open_notification_target(self, conn, actor, notification_id):
        row = conn.execute("SELECT * FROM collaboration_notifications WHERE id=? AND recipient_id=?",
                           (notification_id, actor)).fetchone()
        if not row:
            raise AuthorizationError()
        return self._notification_target(conn, actor, row)

    def notification_open(self, conn, actor, notification_id):
        target = self._open_notification_target(conn, actor, notification_id)
        conn.execute("UPDATE collaboration_notifications SET is_read=1 WHERE id=?", (notification_id,))
        return {"target_type": "submission", "submission_id": target["id"]}, target["project_id"], notification_id

    def search(self, conn, actor, query, project_id=None):
        if not isinstance(query, str) or len(query) > 256:
            raise ValidationError("Invalid search query")
        term = query.strip().casefold()
        if not term:
            return {"items": []}, project_id, project_id
        projects = conn.execute("""SELECT id,name,user_id FROM research_projects
            WHERE is_deleted=0 AND (? IS NULL OR id=?) ORDER BY name,id""", (project_id, project_id))
        items = []
        for project in projects:
            pid = project["id"]
            try:
                self._submission_access(conn, actor, pid)
            except AuthorizationError:
                continue
            if term in project["name"].casefold():
                items.append({"type": "project", "id": pid, "title": project["name"], "project_id": pid})
            for note in conn.execute("""SELECT id,title,content_markdown FROM project_shared_notes
                WHERE project_id=? AND is_deleted=0 ORDER BY title,id""", (pid,)):
                if term in note["title"].casefold() or term in note["content_markdown"].casefold():
                    items.append({"type": "shared_note", "id": note["id"], "title": note["title"], "project_id": pid})
            for submission in self.submission_list(conn, actor, pid)[0]["items"]:
                if submission["status"] not in {"frozen", "withdrawn"} and term in submission["title"].casefold():
                    items.append({"type": "submission", "id": submission["submission_id"],
                                  "title": submission["title"], "project_id": pid})
            for archive in conn.execute("SELECT id,archive_no FROM archive_records WHERE project_id=? "
                                        "ORDER BY revision_number,id", (pid,)):
                if term in archive["archive_no"].casefold():
                    try:
                        self._archive_access(conn, actor, archive["id"])
                    except AuthorizationError:
                        continue
                    items.append({"type": "archive", "id": archive["id"], "title": archive["archive_no"], "project_id": pid})
            if actor != project["user_id"]:
                try:
                    self._require_supervision(conn, actor, pid, project["user_id"], project["user_id"])
                except AuthorizationError:
                    continue
            private = private_literature_ids(conn, private_entity_ids(conn, project["user_id"]))
            for entry in conn.execute("""SELECT l.id,l.title FROM literature_items l
                JOIN literature_project_links p ON p.literature_id=l.id
                WHERE l.user_id=? AND p.project_id=? AND l.is_deleted=0
                AND (? OR l.visibility_level='L2') ORDER BY l.title,l.id""",
                (project["user_id"], pid, actor == project["user_id"])):
                if entry["id"] not in private and term in entry["title"].casefold():
                    items.append({"type": "literature", "id": entry["id"], "title": entry["title"], "project_id": pid})
        return {"items": items[:100]}, project_id, project_id

    def verify_archive(self, conn, actor, archive_id=None, archive_dir=None):
        if (archive_id is None) == (archive_dir is None):
            raise ValidationError("Provide exactly one archive ID or directory")
        root = self.storage_root.resolve() / "archives"
        if root.resolve() != root:
            raise ValidationError("Invalid archive directory")
        if archive_dir is not None:
            if not isinstance(archive_dir, str) or not archive_dir.strip():
                raise ValidationError("Invalid archive directory")
            directory = (root / archive_dir).resolve()
            if directory.parent != root:
                raise ValidationError("Invalid archive directory")
            row = conn.execute("SELECT id FROM archive_records WHERE archive_dir_path=?",
                               (f"archives/{directory.name}",)).fetchone()
            if not row:
                raise AuthorizationError()
            archive_id = row["id"]
        archive, _ = self._archive_access(conn, actor, archive_id)
        directory = (self.storage_root / archive["archive_dir_path"]).resolve()
        if directory.parent != root:
            raise ValidationError("Invalid archive directory")
        result = verify_standalone(directory)
        if result["manifest_sha256"] != archive["manifest_sha256"]:
            raise ValidationError("Archive manifest differs from locked record")
        return result, archive["project_id"], archive_id

    def submission_options(self, conn, actor, project_id):
        _, roles = self._submission_access(conn, actor, project_id)
        if not roles.keys() & {"owner", "student"}:
            raise AuthorizationError()
        private = private_entity_ids(conn, actor)
        versions = [
            dict(row) for row in conn.execute("""SELECT a.id AS asset_id,a.name,v.id AS asset_version_id,v.version_label
                FROM research_assets a JOIN asset_versions v ON v.asset_id=a.id
                WHERE a.user_id=? AND a.project_id=? AND a.is_deleted=0 AND v.checksum_sha256 IS NOT NULL
                AND a.data_classification IN ('research_internal','public_reference') AND a.confidentiality_level='internal'
                ORDER BY a.name, v.created_at DESC,v.id""", (actor, project_id))
            if ("research_asset", row["asset_id"]) not in private
            and ("asset_version", row["asset_version_id"]) not in private
        ]
        version_ids = {version["asset_version_id"] for version in versions}
        uploads = [
            dict(row) for row in conn.execute("""SELECT id AS upload_id,file_name,asset_id,asset_version_id
                FROM upload_sessions WHERE project_id=? AND user_id=? AND status='completed'
                ORDER BY updated_at DESC,id""", (project_id, actor))
            if row["asset_version_id"] in version_ids
        ]
        checks = [
            dict(row) for row in conn.execute("""SELECT id AS precheck_run_id,status,created_at,paper_id
                FROM pre_submission_check_runs WHERE project_id=? AND user_id=? AND status IN ('passed','exception')
                ORDER BY created_at DESC,id""", (project_id, actor))
            if ("paper", row["paper_id"]) not in private
        ]
        return {
            "versions": versions, "uploads": uploads, "prechecks": checks,
            "reviewers": self._project_reviewers(conn, project_id, actor),
        }, project_id, project_id
