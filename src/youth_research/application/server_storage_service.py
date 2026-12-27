"""Inert, resumable storage for authenticated project contributors."""

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from .auth_security_service import AuthorizationError
from .life_vault_service import private_entity_ids
from .org_rbac_service import AuthorizationPolicy, SecurityAuditService
from .resource_ownership import require_owned
from .task_calendar_service import ValidationError


def read_text_preview(path):
    """Return at most 8 KiB of inert UTF-8 text without parsing the file format."""
    try:
        with path.open("rb") as stream:
            sample = stream.read(8193)
        text = sample[:8192].decode("utf-8")
    except UnicodeDecodeError:
        return {"text": "", "preview_available": False}
    except OSError:
        raise AuthorizationError() from None
    if any(ord(char) < 32 and char not in "\n\r\t" for char in text):
        return {"text": "", "preview_available": False}
    return {"text": text, "preview_available": True, "truncated": len(sample) > 8192}


class ServerStorageService:
    ROUTES = {
        "storage/upload_init": "upload_init",
        "storage/upload_chunk": "upload_chunk",
        "storage/upload_complete": "upload_complete",
        "storage/upload_status": "upload_status",
        "storage/upload_abort": "upload_abort",
        "storage/upload_preview": "upload_preview",
    }
    CHUNK_SIZE = 1024 * 1024
    MAX_FILE = 256 * CHUNK_SIZE
    PROJECT_QUOTA = 1024 * CHUNK_SIZE

    def __init__(self, auth, archive_root):
        self.auth = auth
        self.root = Path(archive_root) / "server_storage"
        self.audit = SecurityAuditService(auth, AuthorizationPolicy(auth))

    def dispatch(self, method, token, actor, params, request_id):
        if method == "storage/upload_init":
            params.setdefault("operation_id", request_id)
        with self.auth.db.transaction() as conn:
            session, _, _ = self.auth._session(conn, token)
            if session["user_id"] != actor:
                raise AuthorizationError()
            expired = conn.execute("""UPDATE upload_sessions SET status='expired',updated_at=?
                WHERE status='in_progress' AND updated_at<? RETURNING id""",
                (self.auth.stamp(), self.auth.stamp(-24 * 60 * 60))).fetchall()
        self._clean_staging(row["id"] for row in expired)
        with self.auth.db.transaction() as conn:
            session, _, _ = self.auth._session(conn, token)
            if session["user_id"] != actor:
                raise AuthorizationError()
            result, project_id = getattr(self, self.ROUTES[method])(conn, actor, **params)
            self.audit.record(conn, actor_id=actor, action=method, scope=project_id,
                              target_id=result["upload_id"], request_id=request_id)
        if method in {"storage/upload_complete", "storage/upload_abort"}:
            self._clean_staging([result["upload_id"]])
        return result

    def _clean_staging(self, upload_ids):
        for upload_id in upload_ids:
            shutil.rmtree(self.root / "staging" / upload_id, ignore_errors=True)

    def upload_abort(self, conn, actor, upload_id):
        row = self._session(conn, actor, upload_id)
        if row["status"] == "completed":
            raise ValidationError("Completed uploads cannot be aborted")
        if row["status"] == "in_progress":
            conn.execute("UPDATE upload_sessions SET status='aborted',updated_at=? WHERE id=?",
                         (self.auth.stamp(), upload_id))
        return self.upload_status(conn, actor, upload_id)

    def _require_project(self, conn, actor, project_id):
        now = self.auth.stamp()
        project = conn.execute("""SELECT user_id, handover_status FROM research_projects
            WHERE id=? AND is_deleted=0""", (project_id,)).fetchone()
        if (not project or project["handover_status"] == "closed"
                or ("research_project", project_id) in private_entity_ids(conn, project["user_id"])):
            raise AuthorizationError()
        member = conn.execute("""SELECT 1 FROM project_memberships
            WHERE project_id=? AND user_id=? AND project_role IN ('owner','student')
            AND status='active' AND revoked_at IS NULL AND valid_from<=?
            AND (valid_until IS NULL OR valid_until>?)""", (project_id, actor, now, now)).fetchone()
        if not member and (project["user_id"] != actor or project["handover_status"] != "active"):
            raise AuthorizationError()

    def _session(self, conn, actor, upload_id):
        row = conn.execute("SELECT * FROM upload_sessions WHERE id=? AND user_id=?",
                           (upload_id, actor)).fetchone()
        if not row:
            raise AuthorizationError()
        self._require_project(conn, actor, row["project_id"])
        return row

    @staticmethod
    def _response(row):
        return {
            "upload_id": row["id"],
            "chunk_size": row["chunk_size"],
            "file_name": row["file_name"],
            "expected_sha256": row["expected_sha256"],
            "asset_version_id": row["asset_version_id"],
            "total_chunks": row["total_chunks"],
            "received_chunks": json.loads(row["received_chunks_json"]),
            "uploaded_bytes": row["uploaded_bytes"],
            "status": row["status"],
            "sha256_verified": row["status"] == "completed",
        }, row["project_id"]

    def upload_init(self, conn, actor, project_id, file_name, expected_size, expected_sha256,
                    operation_id=None, asset_id=None, asset_version_id=None):
        self._require_project(conn, actor, project_id)
        if (not isinstance(file_name, str) or not file_name or len(file_name) > 180
                or file_name in {".", ".."} or file_name != file_name.strip()
                or PureWindowsPath(file_name).suffix.lower() in {
                    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".dll", ".scr", ".lnk",
                } or file_name.endswith(".") or PureWindowsPath(file_name).is_reserved()
                or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', file_name)
                or any(ord(char) in range(0x202A, 0x202F) for char in file_name)):
            raise ValidationError("Invalid upload filename")
        if type(expected_size) is not int or not 0 <= expected_size <= self.MAX_FILE:
            raise ValidationError("Invalid upload size")
        if not isinstance(expected_sha256, str) or not re.fullmatch("[a-fA-F0-9]{64}", expected_sha256):
            raise ValidationError("Invalid SHA-256")
        expected_sha256 = expected_sha256.lower()
        if operation_id is not None and (not isinstance(operation_id, str) or not 0 < len(operation_id) <= 128):
            raise ValidationError("Invalid operation ID")
        private = private_entity_ids(conn, actor)
        if ("research_asset", asset_id) in private or ("asset_version", asset_version_id) in private:
            raise AuthorizationError()
        if asset_id is not None:
            require_owned(conn, actor, "research_asset", asset_id)
            if not conn.execute("SELECT 1 FROM research_assets WHERE id=? AND project_id=?",
                                (asset_id, project_id)).fetchone():
                raise AuthorizationError()
        if asset_version_id is not None:
            require_owned(conn, actor, "asset_version", asset_version_id)
            if not conn.execute("SELECT 1 FROM asset_versions WHERE id=? AND asset_id=?",
                                (asset_version_id, asset_id)).fetchone():
                raise AuthorizationError()
        fields = {
            "project_id": project_id, "file_name": file_name, "expected_size": expected_size,
            "expected_sha256": expected_sha256, "asset_id": asset_id, "asset_version_id": asset_version_id,
        }
        if operation_id:
            existing = conn.execute("SELECT * FROM upload_sessions WHERE user_id=? AND operation_id=?",
                                    (actor, operation_id)).fetchone()
            if existing:
                if any(existing[key] != value for key, value in fields.items()):
                    raise ValidationError("Operation ID already used for another upload")
                return self._response(existing)
        reserved = conn.execute("""SELECT coalesce(sum(expected_size),0) FROM upload_sessions
            WHERE project_id=? AND status IN ('in_progress','completed')""", (project_id,)).fetchone()[0]
        if reserved + expected_size > self.PROJECT_QUOTA:
            raise ValidationError("Project storage quota exceeded")
        upload_id = str(uuid4())
        stamp = self.auth.stamp()
        total = (expected_size + self.CHUNK_SIZE - 1) // self.CHUNK_SIZE
        conn.execute("""INSERT INTO upload_sessions
            (id,user_id,project_id,file_name,expected_size,expected_sha256,asset_id,asset_version_id,
             chunk_size,total_chunks,status,operation_id,staging_rel_path,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,'in_progress',?,?,?,?)""",
            (upload_id, actor, *fields.values(), self.CHUNK_SIZE, total,
             operation_id, f"staging/{upload_id}", stamp, stamp))
        return self.upload_status(conn, actor, upload_id)

    def upload_status(self, conn, actor, upload_id):
        return self._response(self._session(conn, actor, upload_id))

    def upload_preview(self, conn, actor, upload_id):
        row = self._session(conn, actor, upload_id)
        if row["status"] != "completed":
            raise ValidationError("Upload is incomplete")
        result, project = self._response(row)
        digest = row["expected_sha256"]
        result.update(read_text_preview(self.root / "blobs" / digest[:2] / digest))
        return result, project

    def upload_chunk(self, conn, actor, upload_id, chunk_index, data_base64):
        row = self._session(conn, actor, upload_id)
        if row["status"] != "in_progress":
            raise ValidationError("Upload is not in progress")
        if type(chunk_index) is not int or not 0 <= chunk_index < row["total_chunks"]:
            raise ValidationError("Invalid chunk index")
        size = min(row["chunk_size"], row["expected_size"] - chunk_index * row["chunk_size"])
        if not isinstance(data_base64, str) or len(data_base64) != 4 * ((size + 2) // 3):
            raise ValidationError("Invalid chunk data")
        try:
            payload = base64.b64decode(data_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ValidationError("Invalid chunk data") from None
        if len(payload) != size:
            raise ValidationError("Invalid chunk size")
        received = set(json.loads(row["received_chunks_json"]))
        staging = self.root / row["staging_rel_path"]
        staging.mkdir(parents=True, exist_ok=True)
        part = staging / str(chunk_index)
        pending = staging / f"{chunk_index}-{uuid4().hex}.part"
        try:
            pending.write_bytes(payload)
            os.replace(pending, part)
        finally:
            pending.unlink(missing_ok=True)
        if chunk_index not in received:
            received.add(chunk_index)
            conn.execute("""UPDATE upload_sessions SET received_chunks_json=?,uploaded_bytes=uploaded_bytes+?,
                updated_at=? WHERE id=?""", (json.dumps(sorted(received)), size, self.auth.stamp(), upload_id))
        else:
            conn.execute("UPDATE upload_sessions SET updated_at=? WHERE id=?", (self.auth.stamp(), upload_id))
        return self.upload_status(conn, actor, upload_id)

    def upload_complete(self, conn, actor, upload_id):
        row = self._session(conn, actor, upload_id)
        if row["status"] == "completed":
            return self._response(row)
        if (row["status"] != "in_progress"
                or len(json.loads(row["received_chunks_json"])) != row["total_chunks"]):
            raise ValidationError("Upload chunks are incomplete")
        staging = self.root / row["staging_rel_path"]
        staging.mkdir(parents=True, exist_ok=True)
        candidate = staging / "candidate"
        checksum = hashlib.sha256()
        size = 0
        try:
            with candidate.open("wb") as output:
                for index in range(row["total_chunks"]):
                    with (staging / str(index)).open("rb") as part:
                        chunk = part.read(row["chunk_size"] + 1)
                    size += len(chunk)
                    checksum.update(chunk)
                    output.write(chunk)
            sha256 = checksum.hexdigest()
            if size != row["expected_size"] or sha256 != row["expected_sha256"]:
                raise ValidationError("Upload checksum or size mismatch")
            relative = f"blobs/{sha256[:2]}/{sha256}"
            blob = self.root / relative
            blob.parent.mkdir(parents=True, exist_ok=True)
            os.replace(candidate, blob)
        finally:
            candidate.unlink(missing_ok=True)
        now = self.auth.stamp()
        object_id = conn.execute("""INSERT INTO server_storage_objects
            (id,sha256,size_bytes,storage_rel_path,created_by,created_at) VALUES (?,?,?,?,?,?)
            ON CONFLICT(sha256) DO UPDATE SET ref_count=ref_count+1 RETURNING id""",
            (str(uuid4()), sha256, size, relative, actor, now)).fetchone()[0]
        conn.execute("UPDATE upload_sessions SET status='completed',storage_object_id=?,updated_at=? WHERE id=?",
                     (object_id, now, upload_id))
        return self.upload_status(conn, actor, upload_id)
