from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from youth_research.application.personal_research import DENIED
from youth_research.application.life_vault_service import guard_private_write
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager


DEFAULT_READING_STATES = (
    ("queued", "待读", "#94a3b8", 10),
    ("reading", "阅读中", "#0f9f94", 20),
    ("intensive", "精读", "#2563eb", 30),
    ("read", "已读", "#16a34a", 40),
    ("revisit", "重点回看", "#d97706", 50),
)

LEGACY_STATUS_BY_READING_STATE = {
    "queued": "queued",
    "reading": "reading",
    "intensive": "reading",
    "read": "read",
    "revisit": "archived",
}

ANNOTATION_SCOPES = {"global", "project"}
NOTE_TYPES = {"general", "structured", "project", "excerpt"}
PROVENANCE_TYPES = {"manual", "imported", "ai_suggested"}
STORAGE_MODES = {"reference", "managed_copy"}
DUPLICATE_ACTIONS = {"reuse", "create", "reject"}


def _reader_visibility(alias, user_id, project_id, include_private, include_other_projects):
    filters, params = [], []
    if include_private:
        filters.append(f"({alias}.visibility_level = 'L1' AND {alias}.user_id = ?)")
        params.append(user_id)
    if include_other_projects and project_id is None:
        filters.append(f"({alias}.visibility_level = 'L2' AND {alias}.user_id = ?)")
        params.append(user_id)
    elif include_other_projects:
        filters.append(f"""({alias}.visibility_level = 'L2' AND {alias}.user_id = ?
            AND EXISTS (SELECT 1 FROM research_projects visible_project
                        WHERE visible_project.id = {alias}.project_id
                        AND visible_project.user_id = ? AND visible_project.is_deleted = 0))""")
        params.extend((user_id, user_id))
    elif project_id is not None:
        filters.append(f"({alias}.visibility_level = 'L2' AND {alias}.project_id = ? AND {alias}.user_id = ?)")
        params.extend((project_id, user_id))
    return ("(" + " OR ".join(filters) + ")" if filters else "0 = 1"), tuple(params)


class ResearchWorkspaceService:
    """Local-first application service for the research evidence workspace.

    SQLite remains the source of truth. Files are hashed before short database
    transactions, and managed copies are written atomically without modifying
    the source file.
    """

    def __init__(
        self,
        connection_manager: ConnectionManager,
        managed_root: Path | str | None = None,
        *, life_vault=None,
    ) -> None:
        self.life_vault = life_vault
        self.connection_manager = connection_manager
        self.managed_root = Path(managed_root or Path.cwd() / "data" / "literature")

    def ensure_default_reading_states(self, *, user_id: str) -> dict[str, str]:
        with self.connection_manager.transaction() as conn:
            self._require_user(conn, user_id)
            now = utc_now_iso()
            for code, name, color_hex, sort_order in DEFAULT_READING_STATES:
                state_id = str(uuid4())
                conn.execute(
                    """
                    INSERT INTO reading_states(
                        id, user_id, code, name, color_hex, sort_order,
                        is_system, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                    ON CONFLICT(user_id, code) DO UPDATE SET
                        name = excluded.name,
                        color_hex = excluded.color_hex,
                        sort_order = excluded.sort_order,
                        is_system = 1,
                        is_deleted = 0,
                        deleted_at = NULL,
                        updated_at = excluded.updated_at,
                        version = reading_states.version + 1
                    """,
                    (state_id, user_id, code, name, color_hex, sort_order, now, now),
                )
            rows = conn.execute(
                """
                SELECT id, code
                FROM reading_states
                WHERE user_id = ? AND is_deleted = 0
                """,
                (user_id,),
            ).fetchall()
            state_ids = {str(row["code"]): str(row["id"]) for row in rows}
            for old_status, new_code in {
                "inbox": "queued",
                "queued": "queued",
                "reading": "reading",
                "read": "read",
                "archived": "revisit",
            }.items():
                conn.execute(
                    """
                    UPDATE literature_items
                    SET reading_state_id = ?
                    WHERE user_id = ? AND read_status = ? AND reading_state_id IS NULL
                    """,
                    (state_ids[new_code], user_id, old_status),
                )
            return state_ids

    def import_pdf(
        self,
        *,
        user_id: str,
        path: Path | str,
        storage_mode: str,
        project_ids: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
        duplicate_action: str = "reuse",
    ) -> dict[str, Any]:
        if storage_mode not in STORAGE_MODES:
            raise ValidationError("PDF 存储方式必须是 reference 或 managed_copy")
        if duplicate_action not in DUPLICATE_ACTIONS:
            raise ValidationError("重复文献处理方式无效")

        source = self._validated_pdf_source(user_id, path)
        file_info = _file_info(source)
        with self.connection_manager.read_connection() as conn:
            self._validate_projects(conn, user_id, project_ids)
        candidates = self.find_pdf_duplicates(
            user_id=user_id,
            checksum_sha256=file_info["checksum"],
        )
        if candidates and duplicate_action == "reject":
            raise ValidationError("检测到内容相同的 PDF，请选择复用或仍然创建副本")
        if candidates and duplicate_action == "reuse":
            candidate = candidates[0]
            with self.connection_manager.transaction() as conn:
                self._require_user(conn, user_id)
                guard_private_write(conn, self.life_vault, user_id, "literature_item", candidate["literature_id"])
                self._validate_projects(conn, user_id, project_ids)
                for project_id in _unique_strings(project_ids):
                    self._link_literature_project(
                        conn,
                        literature_id=str(candidate["literature_id"]),
                        project_id=project_id,
                    )
            return {
                "literature_id": str(candidate["literature_id"]),
                "file_id": str(candidate["file_id"]),
                "reused": True,
                "duplicate_candidates": candidates,
                "storage_mode": str(candidate["storage_mode"]),
                "path": str(candidate["path"]),
            }

        state_ids = self.ensure_default_reading_states(user_id=user_id)
        values = self._normalize_literature_metadata(source, metadata)
        reading_state_code = str(values.pop("reading_state_code", "queued"))
        if reading_state_code not in state_ids:
            raise ValidationError("阅读状态不存在")
        values["reading_state_id"] = state_ids[reading_state_code]
        values["read_status"] = LEGACY_STATUS_BY_READING_STATE.get(
            reading_state_code,
            "queued",
        )

        literature_id = str(uuid4())
        file_id = str(uuid4())
        managed_path: Path | None = None
        managed_dir: Path | None = None
        if storage_mode == "managed_copy":
            managed_dir, managed_path = self._copy_to_managed_storage(
                source,
                user_id=user_id,
                literature_id=literature_id,
            )
        effective_path = managed_path or source

        try:
            with self.connection_manager.transaction() as conn:
                self._require_user(conn, user_id)
                self._validate_projects(conn, user_id, project_ids)
                now = utc_now_iso()
                columns = [
                    "id",
                    "user_id",
                    *values.keys(),
                    "local_path",
                    "pdf_status",
                    "created_at",
                    "updated_at",
                ]
                placeholders = ", ".join("?" for _ in columns)
                conn.execute(
                    f"INSERT INTO literature_items({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    (
                        literature_id,
                        user_id,
                        *values.values(),
                        str(effective_path),
                        "normal",
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO literature_files(
                        id, literature_id, storage_mode, original_path, managed_path,
                        imported_checksum_sha256, current_checksum_sha256,
                        file_size_bytes, file_modified_at, verification_status,
                        last_verified_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'normal', ?, ?, ?)
                    """,
                    (
                        file_id,
                        literature_id,
                        storage_mode,
                        str(source),
                        None if managed_path is None else str(managed_path),
                        file_info["checksum"],
                        file_info["checksum"],
                        file_info["size"],
                        file_info["modified"],
                        now,
                        now,
                        now,
                    ),
                )
                for project_id in _unique_strings(project_ids):
                    self._link_literature_project(
                        conn,
                        literature_id=literature_id,
                        project_id=project_id,
                    )
        except sqlite3.IntegrityError as exc:
            self._cleanup_managed_copy(managed_path, managed_dir)
            raise ValidationError("文献元数据与现有记录冲突") from exc
        except Exception:
            self._cleanup_managed_copy(managed_path, managed_dir)
            raise

        return {
            "literature_id": literature_id,
            "file_id": file_id,
            "reused": False,
            "duplicate_candidates": candidates,
            "storage_mode": storage_mode,
            "path": str(effective_path),
        }

    def find_pdf_duplicates(
        self,
        *,
        user_id: str,
        checksum_sha256: str,
    ) -> list[dict[str, Any]]:
        checksum = checksum_sha256.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValidationError("PDF SHA-256 无效")
        conn = self.connection_manager.connect()
        try:
            self._require_user(conn, user_id)
            rows = conn.execute(
                """
                SELECT
                    li.id AS literature_id,
                    li.title,
                    lf.id AS file_id,
                    lf.storage_mode,
                    CASE
                        WHEN lf.storage_mode = 'managed_copy' THEN lf.managed_path
                        ELSE lf.original_path
                    END AS path,
                    lf.verification_status
                FROM literature_files lf
                JOIN literature_items li
                  ON li.id = lf.literature_id
                 AND li.user_id = ?
                 AND li.is_deleted = 0
                WHERE lf.is_deleted = 0
                  AND COALESCE(
                        lf.current_checksum_sha256,
                        lf.imported_checksum_sha256
                      ) = ?
                ORDER BY lf.updated_at DESC, lf.created_at DESC
                """,
                (user_id, checksum),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def verify_pdf(self, *, user_id: str, file_id: str) -> str:
        conn = self.connection_manager.connect()
        try:
            file_row = self._require_literature_file(conn, user_id, file_id)
        finally:
            conn.close()

        path = self._effective_file_path(file_row)
        status, current = self._inspect_file(path, file_row["imported_checksum_sha256"])
        now = utc_now_iso()
        with self.connection_manager.transaction() as conn:
            current_row = self._require_literature_file(conn, user_id, file_id)
            if current_row['current_checksum_sha256'] != current.get('checksum'):
                conn.execute("UPDATE literature_files SET index_status='stale' WHERE id=?",(file_id,))
            conn.execute("""UPDATE annotation_anchors SET anchor_status='needs_repair',updated_at=?
                WHERE annotation_id IN (SELECT id FROM pdf_annotations WHERE literature_file_id=?)
                AND COALESCE(file_checksum_sha256,'') != COALESCE(?,'')""",(now,file_id,current.get('checksum')))
            conn.execute(
                """
                UPDATE literature_files
                SET current_checksum_sha256 = ?, file_size_bytes = ?,
                    file_modified_at = ?, verification_status = ?,
                    last_verified_at = ?, updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (
                    current.get("checksum"),
                    current.get("size"),
                    current.get("modified"),
                    status,
                    now,
                    now,
                    file_id,
                ),
            )
            conn.execute(
                """
                UPDATE literature_items
                SET pdf_status = ?, updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (status, now, current_row["literature_id"]),
            )
        return status

    def relocate_pdf(
        self,
        *,
        user_id: str,
        file_id: str,
        new_path: Path | str,
        storage_mode: str | None = None,
    ) -> dict[str, Any]:
        source = self._validated_pdf_source(user_id, new_path)
        file_info = _file_info(source)
        conn = self.connection_manager.connect()
        try:
            current = self._require_literature_file(conn, user_id, file_id)
        finally:
            conn.close()

        selected_mode = storage_mode or str(current["storage_mode"])
        if selected_mode not in STORAGE_MODES:
            raise ValidationError("PDF 存储方式必须是 reference 或 managed_copy")

        managed_path: Path | None = None
        managed_dir: Path | None = None
        if selected_mode == "managed_copy":
            managed_dir, managed_path = self._copy_to_managed_storage(
                source,
                user_id=user_id,
                literature_id=str(current["literature_id"]),
                avoid_collision=True,
            )
        status = (
            "normal"
            if not current["imported_checksum_sha256"]
            or file_info["checksum"] == current["imported_checksum_sha256"]
            else "changed"
        )
        effective_path = managed_path or source
        try:
            with self.connection_manager.transaction() as conn:
                current = self._require_literature_file(conn, user_id, file_id)
                now = utc_now_iso()
                conn.execute(
                    """
                    UPDATE literature_files
                    SET storage_mode = ?, original_path = ?, managed_path = ?,
                        current_checksum_sha256 = ?, file_size_bytes = ?,
                        file_modified_at = ?, verification_status = ?,
                        last_verified_at = ?, updated_at = ?, version = version + 1
                    WHERE id = ?
                    """,
                    (
                        selected_mode,
                        str(source),
                        None if managed_path is None else str(managed_path),
                        file_info["checksum"],
                        file_info["size"],
                        file_info["modified"],
                        status,
                        now,
                        now,
                        file_id,
                    ),
                )
                conn.execute(
                    """
                    UPDATE literature_items
                    SET local_path = ?, pdf_status = ?, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (str(effective_path), status, now, current["literature_id"]),
                )
        except Exception:
            self._cleanup_managed_copy(managed_path, managed_dir)
            raise
        return {
            "file_id": file_id,
            "literature_id": str(current["literature_id"]),
            "storage_mode": selected_mode,
            "path": str(effective_path),
            "verification_status": status,
        }

    def list_literature(
        self,
        *,
        user_id: str,
        status: str | None = None,
        project_id: str | None = None,
        query: str | None = None,
        limit: int = 1000,
        include_private: bool = True,
    ) -> list[dict[str, Any]]:
        if limit < 1:
            return []
        conn = self.connection_manager.connect()
        try:
            self._require_user(conn, user_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            where = ["li.user_id = ?", "li.is_deleted = 0"]
            params: list[Any] = [user_id]
            if status:
                where.append("(rs.code = ? OR li.read_status = ?)")
                params.extend((status, status))
            if project_id is not None:
                where.append(self._literature_project_predicate())
                params.append(project_id)
            if not include_private:
                where.append("li.visibility_level = 'L2'")
            if query and query.strip():
                like = f"%{query.strip()}%"
                where.append(
                    "(li.title LIKE ? OR COALESCE(li.authors, '') LIKE ? "
                    "OR COALESCE(li.doi, '') LIKE ? OR COALESCE(li.keywords, '') LIKE ?)"
                )
                params.extend((like, like, like, like))
            params.append(int(limit))
            annotation_filter = note_filter = project_filter = ""
            metadata_params: list[Any] = []
            if not include_private:
                annotation_filter = "AND pa.visibility_level = 'L2'"
                note_filter = "AND rn.visibility_level = 'L2'"
                if project_id is not None:
                    project_filter = "WHERE lpl.project_id = ?"
                    annotation_filter += " AND pa.project_id = ?"
                    note_filter += " AND rn.project_id = ?"
                    metadata_params.extend([project_id] * 3)
            rows = conn.execute(
                f"""
                WITH latest_file AS (
                    SELECT ranked.*
                    FROM (
                        SELECT lf.*,
                               ROW_NUMBER() OVER (
                                   PARTITION BY lf.literature_id
                                   ORDER BY lf.updated_at DESC, lf.created_at DESC
                               ) AS row_number
                        FROM literature_files lf
                        WHERE lf.is_deleted = 0
                    ) ranked
                    WHERE ranked.row_number = 1
                ),
                project_rollup AS (
                    SELECT lpl.literature_id,
                           GROUP_CONCAT(rp.name, '、') AS project_names,
                           GROUP_CONCAT(rp.id, ',') AS project_ids
                    FROM literature_project_links lpl
                    JOIN research_projects rp
                      ON rp.id = lpl.project_id AND rp.is_deleted = 0
                    {project_filter}
                    GROUP BY lpl.literature_id
                )
                SELECT
                    li.*,
                    rs.code AS reading_state_code,
                    rs.name AS reading_state_name,
                    rs.color_hex AS reading_state_color,
                    lf.id AS primary_file_id,
                    lf.storage_mode AS file_storage_mode,
                    CASE
                        WHEN lf.storage_mode = 'managed_copy' THEN lf.managed_path
                        ELSE lf.original_path
                    END AS file_path,
                    lf.verification_status AS file_status,
                    lf.current_checksum_sha256 AS file_checksum_sha256,
                    COALESCE(pr.project_names, '') AS project_names,
                    COALESCE(pr.project_ids, '') AS project_ids,
                    (
                        SELECT COUNT(*) FROM pdf_annotations pa
                        WHERE pa.literature_id = li.id AND pa.is_deleted = 0
                          {annotation_filter}
                    ) AS annotation_count,
                    (
                        SELECT COUNT(*) FROM reading_notes rn
                        WHERE rn.literature_id = li.id AND rn.is_deleted = 0
                          {note_filter}
                    ) AS note_count
                FROM literature_items li
                LEFT JOIN reading_states rs
                  ON rs.id = li.reading_state_id AND rs.is_deleted = 0
                LEFT JOIN latest_file lf ON lf.literature_id = li.id
                LEFT JOIN project_rollup pr ON pr.literature_id = li.id
                WHERE {' AND '.join(where)}
                ORDER BY COALESCE(li.last_read_at, li.updated_at) DESC
                LIMIT ?
                """,
                (*metadata_params, *params),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def open_document(
        self,
        *,
        user_id: str,
        literature_id: str,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        conn = self.connection_manager.connect()
        try:
            hidden, _ = self._reader_privacy(conn, user_id, literature_id, project_id)
            if hidden:
                raise ValidationError("Literature not found")
            self._require_literature(conn, user_id, literature_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            file_row = conn.execute(
                """
                SELECT lf.*
                FROM literature_files lf
                WHERE lf.literature_id = ? AND lf.is_deleted = 0
                ORDER BY lf.updated_at DESC, lf.created_at DESC
                LIMIT 1
                """,
                (literature_id,),
            ).fetchone()
            if file_row is None:
                raise ValidationError("当前文献尚未关联 PDF，请从文献库导入 PDF")
            file_id = str(file_row["id"])
        finally:
            conn.close()

        status = self.verify_pdf(user_id=user_id, file_id=file_id)
        if status in {"missing", "inaccessible"}:
            raise ValidationError("PDF 文件不可访问，请先重新定位")

        with self.connection_manager.transaction() as conn:
            literature = self._require_literature(conn, user_id, literature_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            file_row = self._require_literature_file(conn, user_id, file_id)
            previous = conn.execute(
                """
                SELECT zoom_factor, reading_mode
                FROM reading_sessions
                WHERE literature_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (literature_id,),
            ).fetchone()
            page_index = int(literature["last_read_page"] or 0)
            zoom_factor = float(previous["zoom_factor"] or 1.0) if previous else 1.0
            reading_mode = str(previous["reading_mode"] or "continuous") if previous else "continuous"
            now = utc_now_iso()
            session_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO reading_sessions(
                    id, literature_id, project_id, started_at, start_page,
                    zoom_factor, reading_mode, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    literature_id,
                    project_id,
                    now,
                    page_index,
                    zoom_factor,
                    reading_mode,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE literature_items
                SET last_read_at = ?, last_read_project_id = ?, pdf_status = ?,
                    updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (now, project_id, status, now, literature_id),
            )
            return {
                "literature_id": literature_id,
                "file_id": file_id,
                "session_id": session_id,
                "path": self._effective_file_path(file_row),
                "verification_status": status,
                "file_checksum": file_row["current_checksum_sha256"],
                "page_index": page_index,
                "zoom_factor": zoom_factor,
                "reading_mode": reading_mode,
                "project_id": project_id,
            }

    def save_reader_state(
        self,
        *,
        user_id: str,
        literature_id: str,
        page_index: int,
        zoom_factor: float,
        reading_mode: str,
        project_id: str | None = None,
        session_id: str | None = None,
    ) -> str:
        if page_index < 0:
            raise ValidationError("阅读页码不能小于 0")
        if zoom_factor <= 0:
            raise ValidationError("缩放比例必须大于 0")
        if not reading_mode.strip():
            raise ValidationError("阅读模式不能为空")
        with self.connection_manager.transaction() as conn:
            if self._reader_privacy(conn, user_id, literature_id, project_id)[0]:
                raise ValidationError(DENIED)
            self._require_literature(conn, user_id, literature_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            now = utc_now_iso()
            if session_id is not None:
                row = conn.execute(
                    """
                    SELECT rs.id
                    FROM reading_sessions rs
                    JOIN literature_items li
                      ON li.id = rs.literature_id AND li.user_id = ?
                    WHERE rs.id = ? AND rs.literature_id = ?
                    """,
                    (user_id, session_id, literature_id),
                ).fetchone()
                if row is None:
                    raise ValidationError("阅读会话不存在")
                conn.execute(
                    """
                    UPDATE reading_sessions
                    SET project_id = ?, ended_at = ?, end_page = ?,
                        zoom_factor = ?, reading_mode = ?
                    WHERE id = ?
                    """,
                    (
                        project_id,
                        now,
                        page_index,
                        zoom_factor,
                        reading_mode,
                        session_id,
                    ),
                )
            else:
                session_id = str(uuid4())
                conn.execute(
                    """
                    INSERT INTO reading_sessions(
                        id, literature_id, project_id, started_at, ended_at,
                        start_page, end_page, zoom_factor, reading_mode, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        literature_id,
                        project_id,
                        now,
                        now,
                        page_index,
                        page_index,
                        zoom_factor,
                        reading_mode,
                        now,
                    ),
                )
            conn.execute(
                """
                UPDATE literature_items
                SET last_read_page = ?, last_read_at = ?, last_read_project_id = ?,
                    updated_at = ?, version = version + 1
                WHERE id = ?
                """,
                (page_index, now, project_id, now, literature_id),
            )
            return session_id

    def create_annotation(
        self,
        *,
        user_id: str,
        literature_id: str,
        annotation_type: str,
        page_index: int,
        scope: str = "global",
        project_id: str | None = None,
        literature_file_id: str | None = None,
        page_label: str | None = None,
        color_hex: str | None = None,
        selected_text: str | None = None,
        comment_text: str | None = None,
        tags: Sequence[str] = (),
        anchor: Mapping[str, Any] | None = None,
    ) -> str:
        if scope not in ANNOTATION_SCOPES:
            raise ValidationError("标注范围无效")
        if not annotation_type.strip():
            raise ValidationError("标注类型不能为空")
        if page_index < 0:
            raise ValidationError("标注页码不能小于 0")
        _validate_color(color_hex)
        anchor_data = dict(anchor or {})
        with self.connection_manager.transaction() as conn:
            self._require_literature(conn, user_id, literature_id)
            if literature_file_id is None:
                row = conn.execute(
                    """
                    SELECT id FROM literature_files
                    WHERE literature_id = ? AND is_deleted = 0
                    ORDER BY updated_at DESC, created_at DESC
                    LIMIT 1
                    """,
                    (literature_id,),
                ).fetchone()
                if row is None:
                    raise ValidationError("文献尚未关联 PDF")
                literature_file_id = str(row["id"])
            file_row = self._require_literature_file(conn, user_id, literature_file_id)
            if str(file_row["literature_id"]) != literature_id:
                raise ValidationError("PDF 文件不属于该文献")

            annotation_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO pdf_annotations(
                    id, literature_id, literature_file_id, project_id, scope, visibility_level,
                    annotation_type, color_hex, selected_text, comment_text,
                    page_index, page_label, tags_json, created_at, updated_at, user_id
                ) VALUES (?, ?, ?, NULL, 'global', 'L1', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    annotation_id,
                    literature_id,
                    literature_file_id,
                    annotation_type.strip(),
                    color_hex,
                    selected_text,
                    comment_text,
                    page_index,
                    page_label,
                    _json_dump(list(tags)),
                    now,
                    now,
                    user_id,
                ),
            )
            selected_hash = (
                hashlib.sha256(selected_text.encode("utf-8")).hexdigest()
                if selected_text
                else None
            )
            anchor_status = str(anchor_data.get("anchor_status") or "active")
            if anchor_status not in {"active", "relocated", "needs_repair"}:
                raise ValidationError("标注锚点状态无效")
            conn.execute(
                """
                INSERT INTO annotation_anchors(
                    annotation_id, file_checksum_sha256, selected_text_hash,
                    context_prefix, context_suffix, normalized_rects_json,
                    quad_points_json, anchor_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    annotation_id,
                    anchor_data.get("file_checksum_sha256")
                    or file_row["current_checksum_sha256"]
                    or file_row["imported_checksum_sha256"],
                    anchor_data.get("selected_text_hash") or selected_hash,
                    anchor_data.get("context_prefix"),
                    anchor_data.get("context_suffix"),
                    _json_dump(anchor_data.get("normalized_rects", [])),
                    _json_dump(anchor_data.get("quad_points", [])),
                    anchor_status,
                    now,
                    now,
                ),
            )
            return annotation_id

    def _reader_privacy(self, conn, user_id, literature_id, project_id):
        if self.life_vault and self.life_vault.status()["locked"]:
            from .life_vault_service import private_entity_ids, private_search_entities

            private = private_search_entities(conn, private_entity_ids(conn, user_id))
            hidden = (("literature_item", literature_id) in private
                      or ("research_project", project_id) in private)
            return hidden, private
        return False, set()

    def list_annotations(
        self,
        *,
        user_id: str,
        literature_id: str,
        project_id: str | None = None,
        include_private: bool = True,
        include_other_projects: bool = False,
        scopes: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        requested = set(scopes or ANNOTATION_SCOPES)
        if not requested <= ANNOTATION_SCOPES:
            raise ValidationError("标注范围无效")
        conn = self.connection_manager.connect()
        try:
            hidden, private = self._reader_privacy(conn, user_id, literature_id, project_id)
            if hidden:
                return []
            self._require_literature(conn, user_id, literature_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            filters = ["pa.literature_id = ?", "pa.is_deleted = 0"]
            params: list[Any] = [literature_id]
            visibility, visibility_params = _reader_visibility(
                "pa", user_id, project_id, include_private, include_other_projects,
            )
            filters.append(visibility)
            params.extend(visibility_params)
            if scopes:
                filters.append(f"pa.scope IN ({','.join('?' for _ in requested)})")
                params.extend(sorted(requested))
            rows = conn.execute(
                f"""
                SELECT pa.*, aa.file_checksum_sha256, aa.selected_text_hash,
                       aa.context_prefix, aa.context_suffix,
                       aa.normalized_rects_json, aa.quad_points_json,
                       aa.anchor_status
                FROM pdf_annotations pa
                LEFT JOIN annotation_anchors aa ON aa.annotation_id = pa.id
                WHERE {' AND '.join(filters)}
                ORDER BY pa.page_index, pa.created_at
                """,
                tuple(params),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                if (("research_project", row["project_id"]) in private
                        or ("pdf_annotation", row["id"]) in private):
                    continue
                item = dict(row)
                item["tags"] = _json_load(item.pop("tags_json"), [])
                item["normalized_rects"] = _json_load(
                    item.pop("normalized_rects_json"),
                    [],
                )
                item["quad_points"] = _json_load(item.pop("quad_points_json"), [])
                results.append(item)
            return results
        finally:
            conn.close()

    def delete_annotation(self, *, user_id: str, annotation_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            annotation = conn.execute(
                """
                SELECT pa.id, pa.literature_id, pa.project_id
                FROM pdf_annotations pa
                JOIN literature_items li ON li.id = pa.literature_id
                WHERE pa.id = ? AND li.user_id = ? AND pa.is_deleted = 0
                  AND li.is_deleted = 0
                """,
                (annotation_id, user_id),
            ).fetchone()
            if annotation is None:
                raise ValidationError("批注不存在")
            hidden, private = self._reader_privacy(
                conn, user_id, annotation["literature_id"], annotation["project_id"],
            )
            if hidden or ("pdf_annotation", annotation_id) in private:
                from .life_vault_service import LifeVaultLockedError

                raise LifeVaultLockedError(DENIED)
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE pdf_annotations
                SET is_deleted = 1, deleted_at = ?, updated_at = ?,
                    version = version + 1
                WHERE id = ?
                """,
                (now, now, annotation_id),
            )

    def save_reading_note(
        self,
        *,
        user_id: str,
        literature_id: str,
        title: str,
        markdown_text: str,
        project_id: str | None = None,
        domain_scope: str | None = None,
        note_type: str = "general",
        plain_text: str | None = None,
        template_id: str | None = None,
        note_id: str | None = None,
        fields: Sequence[Mapping[str, Any]] | None = None,
        source: Mapping[str, Any] | None = None,
        source_type: str | None = None,
    ) -> str:
        if source_type not in (None, "original", "translation"):
            raise ValidationError("阅读笔记来源类型无效")
        if not title.strip():
            raise ValidationError("阅读笔记标题不能为空")
        if note_type not in NOTE_TYPES:
            raise ValidationError("阅读笔记类型无效")
        note_plain_text = plain_text if plain_text is not None else _markdown_to_plain(markdown_text)
        manager = self.connection_manager
        vault = self.life_vault
        if vault and vault.status()["enabled"]:
            if domain_scope == "life_private":
                vault.require_unlocked()
                if note_id is not None:
                    vault.migrate_private_entity("reading_note", note_id)
                manager = vault.connection_manager
            elif note_id is not None and vault.status()["unlocked"]:
                if vault.require_unlocked().execute(
                    "SELECT 1 FROM main.reading_notes WHERE id=? AND user_id=?", (note_id, user_id),
                ).fetchone():
                    manager = vault.connection_manager
        with manager.transaction() as conn:
            self._require_literature(conn, user_id, literature_id)
            if domain_scope == "life_private" and project_id is not None:
                self._require_project(conn, user_id, project_id)
            else:
                project_id = None
            visibility_level = "L1"
            if note_id is not None:
                note = self._require_reading_note(conn, user_id, note_id)
                if str(note["literature_id"]) != literature_id:
                    raise ValidationError("阅读笔记不属于该文献")
                project_id = note["project_id"]
                visibility_level = note["visibility_level"]
            if template_id is not None:
                template = conn.execute(
                    """
                    SELECT id FROM reading_note_templates
                    WHERE id = ? AND user_id = ? AND is_deleted = 0
                    """,
                    (template_id, user_id),
                ).fetchone()
                if template is None:
                    raise ValidationError("阅读笔记模板不存在")
            if source is not None:
                source = dict(source)
                source['literature_id'] = literature_id
                if int(source.get('page_index',0)) < 0:
                    raise ValidationError('来源页码无效')
                if source.get('file_id'):
                    file = self._require_literature_file(conn,user_id,source['file_id'])
                    if file['literature_id'] != literature_id:
                        raise ValidationError('来源文件不属于本文献')
                    source.setdefault('file_checksum',file['current_checksum_sha256'])
            now = utc_now_iso()
            if note_id is None:
                note_id = str(uuid4())
                conn.execute(
                    """
                    INSERT INTO reading_notes(
                        id, user_id, literature_id, project_id, visibility_level, template_id,
                        note_type, title, markdown_text, plain_text,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        note_id,
                        user_id,
                        literature_id,
                        project_id,
                        visibility_level,
                        template_id,
                        note_type,
                        title.strip(),
                        markdown_text,
                        note_plain_text,
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE reading_notes
                    SET project_id = ?, template_id = ?, note_type = ?, title = ?,
                        markdown_text = ?, plain_text = ?, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (
                        project_id,
                        template_id,
                        note_type,
                        title.strip(),
                        markdown_text,
                        note_plain_text,
                        now,
                        note_id,
                    ),
                )
            if source_type is not None:
                conn.execute('UPDATE reading_notes SET source_type=? WHERE id=?', (source_type, note_id))
            if source is not None:
                conn.execute('UPDATE reading_notes SET source_json=? WHERE id=?',(json.dumps(source,ensure_ascii=False),note_id))
            if fields is not None:
                conn.execute("DELETE FROM reading_note_fields WHERE note_id = ?", (note_id,))
                for index, field in enumerate(fields):
                    field_key = str(field.get("field_key") or "").strip()
                    field_label = str(field.get("field_label") or "").strip()
                    if not field_key or not field_label:
                        raise ValidationError("结构化笔记字段缺少键或标题")
                    conn.execute(
                        """
                        INSERT INTO reading_note_fields(
                            id, note_id, field_key, field_label, value_markdown,
                            sort_order, is_required, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid4()),
                            note_id,
                            field_key,
                            field_label,
                            field.get("value_markdown"),
                            int(field.get("sort_order", index)),
                            int(bool(field.get("is_required", False))),
                            now,
                            now,
                        ),
                    )
            if manager is self.connection_manager:
                conn.execute(
                    """
                    UPDATE literature_items
                    SET note_status = 'has_notes', updated_at = ?, version = version + 1
                    WHERE id = ?
                    """,
                    (now, literature_id),
                )
            if domain_scope == "life_private":
                from youth_research.application.common_service import CommonService
                CommonService(self.connection_manager).mark_life_private(
                    user_id=user_id, entity_type="reading_note", entity_id=note_id, conn=conn,
                )
            return note_id

    def list_reading_notes(
        self,
        *,
        user_id: str,
        literature_id: str,
        project_id: str | None = None,
        include_private: bool = True,
        include_other_projects: bool = False,
    ) -> list[dict[str, Any]]:
        options = dict(user_id=user_id, literature_id=literature_id, project_id=project_id,
                       include_private=include_private, include_other_projects=include_other_projects)
        notes = self._list_reading_notes(self.connection_manager, **options)
        if include_private and self.life_vault and self.life_vault.status()["unlocked"]:
            merged = {note["id"]: note for note in notes}
            merged.update((note["id"], note) for note in
                          self._list_reading_notes(self.life_vault.connection_manager, **options))
            notes = sorted(merged.values(), key=lambda note: (note["updated_at"], note["id"]), reverse=True)
        return notes

    def _list_reading_notes(self, manager, *, user_id, literature_id, project_id,
                            include_private, include_other_projects):
        conn = manager.connect()
        try:
            hidden, private = self._reader_privacy(conn, user_id, literature_id, project_id)
            if hidden:
                return []
            self._require_literature(conn, user_id, literature_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            where = ["rn.literature_id = ?", "rn.is_deleted = 0"]
            params: list[Any] = [literature_id]
            visibility, visibility_params = _reader_visibility(
                "rn", user_id, project_id, include_private, include_other_projects,
            )
            where.append(visibility)
            params.extend(visibility_params)
            notes = [
                dict(row)
                for row in conn.execute(
                    f"""
                    SELECT rn.*, rp.name AS project_name, rnt.name AS template_name
                    FROM reading_notes rn
                    LEFT JOIN research_projects rp ON rp.id = rn.project_id
                    LEFT JOIN reading_note_templates rnt ON rnt.id = rn.template_id
                    WHERE {' AND '.join(where)}
                    ORDER BY rn.updated_at DESC
                    """,
                    tuple(params),
                ).fetchall()
            ]
            for note in notes:
                note["source"] = json.loads(note["source_json"]) if note.get("source_json") else None
                note["fields"] = [
                    dict(row)
                    for row in conn.execute(
                        """
                        SELECT * FROM reading_note_fields
                        WHERE note_id = ?
                        ORDER BY sort_order, created_at
                        """,
                        (note["id"],),
                    ).fetchall()
                ]
            return [note for note in notes
                    if ("reading_note", note["id"]) not in private
                    and ("research_project", note["project_id"]) not in private]
        finally:
            conn.close()

    def dashboard_snapshot(self, *, user_id: str, limit: int = 6) -> dict[str, Any]:
        if limit < 1:
            raise ValidationError("驾驶舱数量限制必须大于 0")
        literature = self.list_literature(user_id=user_id, limit=max(limit * 3, limit))
        recent_reading = [item for item in literature if item.get("last_read_at")][:limit]
        conn = self.connection_manager.connect()
        try:
            self._require_user(conn, user_id)
            recent_projects = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT p.*,
                           (SELECT COUNT(*) FROM literature_project_links lpl
                            JOIN literature_items li ON li.id = lpl.literature_id
                            WHERE lpl.project_id = p.id AND li.is_deleted = 0)
                               AS literature_count,
                           (SELECT COUNT(*) FROM research_assets ra
                            WHERE ra.project_id = p.id AND ra.is_deleted = 0)
                               AS asset_count,
                           (SELECT COUNT(*) FROM research_progress_logs rpl
                            WHERE rpl.project_id = p.id AND rpl.is_deleted = 0)
                               AS progress_log_count
                    FROM research_projects p
                    WHERE p.user_id = ? AND p.is_deleted = 0
                    ORDER BY p.updated_at DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
            ]
            pending_tasks = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT t.id, t.title, t.due_at, t.priority, t.source_ref_id,
                           ts.code AS status_code, ts.name AS status_name,
                           GROUP_CONCAT(rp.name, '、') AS project_names
                    FROM tasks t
                    JOIN task_statuses ts ON ts.id = t.status_id
                    LEFT JOIN task_project_links tpl ON tpl.task_id = t.id
                    LEFT JOIN research_projects rp
                      ON rp.id = tpl.project_id AND rp.is_deleted = 0
                    WHERE t.user_id = ? AND t.is_deleted = 0
                      AND ts.is_terminal = 0
                      AND (t.source_type = 'research' OR tpl.project_id IS NOT NULL)
                    GROUP BY t.id
                    ORDER BY t.due_at IS NULL, t.due_at, t.updated_at DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
            ]
            recent_assets = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT ra.id, ra.name, ra.asset_type, ra.verification_status,
                           ra.updated_at, ra.project_id, p.name AS project_name
                    FROM research_assets ra
                    JOIN research_projects p
                      ON p.id = ra.project_id AND p.is_deleted = 0
                    WHERE ra.user_id = ? AND ra.is_deleted = 0
                    ORDER BY ra.updated_at DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
            ]
            progress_logs = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT rpl.*, p.name AS project_name
                    FROM research_progress_logs rpl
                    JOIN research_projects p
                      ON p.id = rpl.project_id AND p.user_id = ? AND p.is_deleted = 0
                    WHERE rpl.is_deleted = 0
                    ORDER BY rpl.log_date DESC, rpl.updated_at DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
            ]
            counts = dict(
                conn.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM literature_files lf
                         JOIN literature_items li ON li.id = lf.literature_id
                         WHERE li.user_id = ? AND li.is_deleted = 0
                           AND lf.is_deleted = 0
                           AND lf.verification_status IN ('missing','changed','inaccessible'))
                            AS file_attention_count,
                        (SELECT COUNT(*) FROM pdf_annotations pa
                         JOIN literature_items li ON li.id = pa.literature_id
                         WHERE li.user_id = ? AND li.is_deleted = 0
                           AND pa.is_deleted = 0
                           AND NOT EXISTS (
                               SELECT 1 FROM annotation_references ar
                               WHERE ar.annotation_id = pa.id
                           )) AS unorganized_annotation_count,
                        (SELECT COUNT(*) FROM literature_items li
                         WHERE li.user_id = ? AND li.is_deleted = 0
                           AND NOT EXISTS (
                               SELECT 1 FROM reading_notes rn
                               WHERE rn.literature_id = li.id AND rn.is_deleted = 0
                           )) AS without_note_count
                    """,
                    (user_id, user_id, user_id),
                ).fetchone()
            )
            return {
                "recent_reading": recent_reading,
                "recent_projects": recent_projects,
                "pending_tasks": pending_tasks,
                "recent_assets": recent_assets,
                "progress_logs": progress_logs,
                "counts": counts,
            }
        finally:
            conn.close()

    def create_progress_log(
        self,
        *,
        user_id: str,
        project_id: str,
        log_date: str,
        summary_markdown: str,
        source_summary: Mapping[str, Any] | None = None,
    ) -> str:
        try:
            date.fromisoformat(log_date)
        except ValueError as exc:
            raise ValidationError("进展日志日期必须使用 YYYY-MM-DD") from exc
        if not summary_markdown.strip():
            raise ValidationError("进展日志内容不能为空")
        with self.connection_manager.transaction() as conn:
            guard_private_write(conn, self.life_vault, user_id, "research_project", project_id)
            self._require_project(conn, user_id, project_id)
            log_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO research_progress_logs(
                    id, user_id, project_id, log_date, summary_markdown,
                    source_summary_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    user_id,
                    project_id,
                    log_date,
                    summary_markdown,
                    _json_dump(dict(source_summary or {})),
                    now,
                    now,
                ),
            )
            return log_id

    def list_progress_logs(
        self,
        *,
        user_id: str,
        project_id: str,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        conn = self.connection_manager.connect()
        try:
            self._require_project(conn, user_id, project_id)
            where = ["user_id = ?", "project_id = ?", "is_deleted = 0"]
            params: list[Any] = [user_id, project_id]
            if date_from:
                where.append("log_date >= ?")
                params.append(date_from)
            if date_to:
                where.append("log_date <= ?")
                params.append(date_to)
            params.append(max(0, int(limit)))
            rows = conn.execute(
                f"""
                SELECT * FROM research_progress_logs
                WHERE {' AND '.join(where)}
                ORDER BY log_date DESC, updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["source_summary"] = _json_load(
                    item.pop("source_summary_json"),
                    {},
                )
                results.append(item)
            return results
        finally:
            conn.close()

    def create_knowledge_relation(
        self,
        *,
        user_id: str,
        source_type: str,
        source_id: str,
        target_type: str,
        target_id: str,
        relation_type: str,
        project_id: str | None = None,
        description: str | None = None,
        provenance: str = "manual",
    ) -> str:
        if provenance not in PROVENANCE_TYPES:
            raise ValidationError("知识关系来源无效")
        if not relation_type.strip():
            raise ValidationError("知识关系类型不能为空")
        if source_type == target_type and source_id == target_id:
            raise ValidationError("科研对象不能与自身建立关系")
        with self.connection_manager.transaction() as conn:
            guard_private_write(conn, self.life_vault, user_id, "research_project", project_id,
                                (source_type, source_id), (target_type, target_id))
            self._require_user(conn, user_id)
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
            self._require_owned_entity(conn, user_id, source_type, source_id)
            self._require_owned_entity(conn, user_id, target_type, target_id)
            relation_id = str(uuid4())
            now = utc_now_iso()
            confirmed_at = now if provenance != "ai_suggested" else None
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_relations(
                    id, user_id, project_id, source_type, source_id,
                    target_type, target_id, relation_type, description,
                    provenance, confirmed_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    relation_id,
                    user_id,
                    project_id,
                    source_type,
                    source_id,
                    target_type,
                    target_id,
                    relation_type.strip(),
                    description,
                    provenance,
                    confirmed_at,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM knowledge_relations
                WHERE source_type = ? AND source_id = ?
                  AND target_type = ? AND target_id = ? AND relation_type = ?
                """,
                (
                    source_type,
                    source_id,
                    target_type,
                    target_id,
                    relation_type.strip(),
                ),
            ).fetchone()
            return str(row["id"])

    def list_knowledge_relations(
        self,
        *,
        user_id: str,
        project_id: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        conn = self.connection_manager.connect()
        try:
            self._require_user(conn, user_id)
            where = ["user_id = ?"]
            params: list[Any] = [user_id]
            if project_id is not None:
                self._require_project(conn, user_id, project_id)
                where.append("project_id = ?")
                params.append(project_id)
            if entity_type is not None or entity_id is not None:
                if not entity_type or not entity_id:
                    raise ValidationError("按对象筛选关系时必须同时提供类型和 ID")
                self._require_owned_entity(conn, user_id, entity_type, entity_id)
                where.append(
                    "((source_type = ? AND source_id = ?) "
                    "OR (target_type = ? AND target_id = ?))"
                )
                params.extend((entity_type, entity_id, entity_type, entity_id))
            params.append(max(0, int(limit)))
            rows = conn.execute(
                f"""
                SELECT * FROM knowledge_relations
                WHERE {' AND '.join(where)}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def _normalize_literature_metadata(
        self,
        source: Path,
        metadata: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        supplied = dict(metadata or {})
        allowed = {
            "title",
            "subtitle",
            "authors",
            "corresponding_authors",
            "publication_year",
            "venue",
            "volume",
            "issue",
            "page_range",
            "doi",
            "url",
            "abstract",
            "keywords",
            "literature_type",
            "language",
            "import_source",
            "metadata_source",
            "priority",
            "core_findings",
            "methods",
            "limitations",
            "relevance_notes",
            "rating",
            "reading_state_code",
        }
        unknown = set(supplied) - allowed
        if unknown:
            raise ValidationError(f"包含不支持的文献字段：{', '.join(sorted(unknown))}")
        title = str(supplied.get("title") or source.stem).strip()
        if not title:
            raise ValidationError("文献标题不能为空")
        priority = str(supplied.get("priority") or "medium")
        if priority not in {"low", "medium", "high"}:
            raise ValidationError("文献优先级无效")
        values: dict[str, Any] = {
            "title": title,
            "subtitle": supplied.get("subtitle"),
            "authors": supplied.get("authors"),
            "corresponding_authors": supplied.get("corresponding_authors"),
            "publication_year": supplied.get("publication_year"),
            "venue": supplied.get("venue"),
            "volume": supplied.get("volume"),
            "issue": supplied.get("issue"),
            "page_range": supplied.get("page_range"),
            "doi": _normalize_doi(supplied.get("doi")),
            "url": supplied.get("url"),
            "abstract": supplied.get("abstract"),
            "keywords": supplied.get("keywords"),
            "literature_type": supplied.get("literature_type"),
            "language": supplied.get("language"),
            "import_source": supplied.get("import_source") or "local_pdf",
            "metadata_source": supplied.get("metadata_source") or "manual",
            "priority": priority,
            "core_findings": supplied.get("core_findings"),
            "methods": supplied.get("methods"),
            "limitations": supplied.get("limitations"),
            "relevance_notes": supplied.get("relevance_notes"),
            "rating": supplied.get("rating"),
            "reading_state_code": supplied.get("reading_state_code") or "queued",
        }
        return values

    def _copy_to_managed_storage(
        self,
        source: Path,
        *,
        user_id: str,
        literature_id: str,
        avoid_collision: bool = False,
    ) -> tuple[Path, Path]:
        target_dir = self.managed_root / user_id / literature_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / source.name
        if avoid_collision or target.exists():
            target = target_dir / f"{uuid4()}_{source.name}"
        temporary = target_dir / f".{uuid4()}.tmp"
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise ValidationError("无法复制 PDF 到托管文献库") from exc
        return target_dir, target.resolve()

    def _cleanup_managed_copy(
        self,
        managed_path: Path | None,
        managed_dir: Path | None,
    ) -> None:
        if managed_path is not None:
            managed_path.unlink(missing_ok=True)
        if managed_dir is not None:
            try:
                managed_dir.rmdir()
            except OSError:
                pass

    def _inspect_file(
        self,
        path_value: str | None,
        imported_checksum: str | None,
    ) -> tuple[str, dict[str, Any]]:
        if not path_value:
            return "inaccessible", {}
        path = Path(path_value)
        if not path.exists():
            return "missing", {}
        if not path.is_file():
            return "inaccessible", {}
        try:
            current = _file_info(path)
        except OSError:
            return "inaccessible", {}
        status = (
            "normal"
            if not imported_checksum or current["checksum"] == imported_checksum
            else "changed"
        )
        return status, current

    def _validated_pdf_source(self, user_id, path):
        from .resource_ownership import authenticated_import_mode, import_archive_root, validate_import_source_path

        with self.connection_manager.read_connection() as conn:
            source = validate_import_source_path(
                conn, import_archive_root(self.connection_manager, self.life_vault), user_id, path,
                authenticated=authenticated_import_mode(conn, self.life_vault),
            )
        return self._require_pdf_path(source)

    def _require_pdf_path(self, path: Path | str) -> Path:
        candidate = Path(path).expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise ValidationError("PDF 文件不存在或不可访问") from exc
        if not resolved.is_file():
            raise ValidationError("PDF 文件不存在或不可访问")
        if resolved.suffix.lower() != ".pdf":
            raise ValidationError("只能导入 PDF 文件")
        return resolved

    def _effective_file_path(self, file_row: Mapping[str, Any]) -> str | None:
        if file_row["storage_mode"] == "managed_copy":
            return file_row["managed_path"]
        return file_row["original_path"]

    @staticmethod
    def _literature_project_predicate() -> str:
        return ("EXISTS (SELECT 1 FROM literature_project_links l "
                "WHERE l.literature_id = li.id AND l.project_id = ?)")

    def _validate_projects(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        project_ids: Sequence[str],
    ) -> None:
        for project_id in _unique_strings(project_ids):
            guard_private_write(conn, self.life_vault, user_id, "research_project", project_id)
            self._require_project(conn, user_id, project_id)

    def _link_literature_project(
        self,
        conn: sqlite3.Connection,
        literature_id: str,
        project_id: str,
        *,
        confirmed_share: bool = False,
    ) -> str:
        row = conn.execute(
            """
            SELECT id FROM literature_project_links
            WHERE literature_id = ? AND project_id = ?
            """,
            (literature_id, project_id),
        ).fetchone()
        if row is not None:
            return str(row["id"])
        literature = conn.execute(
            "SELECT * FROM literature_items WHERE id = ?", (literature_id,),
        ).fetchone()
        guard_private_write(conn, self.life_vault, literature["user_id"], "literature_item", literature_id,
                            ("research_project", project_id))
        if not confirmed_share and dict(literature).get("visibility_level") == "L2":
            raise ValidationError("已共享文献不能直接关联其他项目，请先取消共享或使用显式共享确认")
        link_id = str(uuid4())
        conn.execute(
            """
            INSERT INTO literature_project_links(id, literature_id, project_id, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (link_id, literature_id, project_id, utc_now_iso()),
        )
        return link_id

    def _require_user(
        self,
        conn: sqlite3.Connection,
        user_id: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM users WHERE id = ? AND is_deleted = 0",
            (user_id,),
        ).fetchone()
        if row is None:
            raise ValidationError("用户不存在")
        return dict(row)

    def _require_project(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        project_id: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT * FROM research_projects
            WHERE id = ? AND user_id = ? AND is_deleted = 0
            """,
            (project_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("科研项目不存在")
        return dict(row)

    def _require_literature(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        literature_id: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT * FROM literature_items
            WHERE id = ? AND user_id = ? AND is_deleted = 0
            """,
            (literature_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("文献不存在")
        return dict(row)

    def _require_literature_file(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        file_id: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT lf.*
            FROM literature_files lf
            JOIN literature_items li
              ON li.id = lf.literature_id
             AND li.user_id = ?
             AND li.is_deleted = 0
            WHERE lf.id = ? AND lf.is_deleted = 0
            """,
            (user_id, file_id),
        ).fetchone()
        if row is None:
            raise ValidationError("PDF 文件记录不存在")
        return dict(row)

    def _require_reading_note(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        note_id: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT * FROM reading_notes
            WHERE id = ? AND user_id = ? AND is_deleted = 0
            """,
            (note_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("阅读笔记不存在")
        return dict(row)

    def _require_owned_entity(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        entity_type: str,
        entity_id: str,
    ) -> None:
        direct_tables = {
            "literature_item": "literature_items",
            "reading_note": "reading_notes",
            "research_project": "research_projects",
            "research_asset": "research_assets",
            "experiment": "experiment_records",
            "research_map": "research_maps",
            "whiteboard": "whiteboards",
            "task": "tasks",
            "paper": "papers",
            "advisor_item": "advisor_items",
            "progress_log": "research_progress_logs",
        }
        if entity_type in direct_tables:
            table = direct_tables[entity_type]
            row = conn.execute(
                f"SELECT id FROM {table} "
                "WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (entity_id, user_id),
            ).fetchone()
        elif entity_type == "literature_file":
            row = conn.execute(
                """
                SELECT lf.id FROM literature_files lf
                JOIN literature_items li ON li.id = lf.literature_id
                WHERE lf.id = ? AND li.user_id = ?
                  AND lf.is_deleted = 0 AND li.is_deleted = 0
                """,
                (entity_id, user_id),
            ).fetchone()
        elif entity_type == "pdf_annotation":
            row = conn.execute(
                """
                SELECT pa.id FROM pdf_annotations pa
                JOIN literature_items li ON li.id = pa.literature_id
                WHERE pa.id = ? AND li.user_id = ?
                  AND pa.is_deleted = 0 AND li.is_deleted = 0
                """,
                (entity_id, user_id),
            ).fetchone()
        elif entity_type == "research_node":
            row = conn.execute(
                """
                SELECT rn.id FROM research_nodes rn
                JOIN research_maps rm ON rm.id = rn.map_id
                WHERE rn.id = ? AND rm.user_id = ?
                  AND rn.is_deleted = 0 AND rm.is_deleted = 0
                """,
                (entity_id, user_id),
            ).fetchone()
        else:
            raise ValidationError("知识关系对象类型不受支持")
        if row is None:
            raise ValidationError("知识关系对象不存在或不属于当前用户")


def _file_info(path: Path) -> dict[str, Any]:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    stat = path.stat()
    return {
        "checksum": hasher.hexdigest(),
        "size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
    }


def _normalize_doi(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    return text.lower() or None


def _unique_strings(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values if str(value)))


def _json_dump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValidationError("科研数据包含无法序列化的内容") from exc


def _json_load(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _validate_color(color_hex: str | None) -> None:
    if color_hex is not None and not re.fullmatch(r"#[0-9a-fA-F]{6}", color_hex):
        raise ValidationError("颜色必须使用 #RRGGBB")


def _markdown_to_plain(markdown_text: str) -> str:
    text = re.sub(r"```.*?```", " ", markdown_text, flags=re.DOTALL)
    text = re.sub(r"!\[[^]]*]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^]]+)]\([^)]*\)", r"\1", text)
    text = re.sub(r"[#>*_`~-]+", " ", text)
    return " ".join(text.split())
