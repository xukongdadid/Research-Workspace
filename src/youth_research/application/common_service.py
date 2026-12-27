from __future__ import annotations

import hashlib
import json
import mimetypes
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from youth_research.application.advisor_ai_service import AdvisorAiService
from youth_research.application.finance_service import FinanceService
from youth_research.application.task_calendar_service import TaskCalendarService, ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager

TAG_ENTITY_TYPES = {
    "task",
    "calendar_event",
    "research_project",
    "research_asset",
    "literature_item",
    "paper",
    "advisor_item",
    "review_record",
    "attachment",
    "reading_note",
}

ATTACHMENT_ENTITY_TYPES = {
    "task",
    "calendar_event",
    "research_project",
    "research_asset",
    "experiment",
    "literature_item",
    "paper",
    "paper_module",
    "advisor_item",
    "advisor_communication",
    "review_record",
    "transaction",
    "reading_note",
}

RECYCLE_TABLES = {
    "task": "tasks",
    "calendar_event": "calendar_events",
    "research_project": "research_projects",
    "research_asset": "research_assets",
    "literature_item": "literature_items",
    "paper": "papers",
    "advisor_item": "advisor_items",
    "review_record": "review_records",
    "attachment": "attachments",
    "transaction": "transactions",
    "tag": "tags",
}

SECOND_CONFIRM_ENTITY_TYPES = {"transaction", "research_project", "research_asset"}
CONFIRM_TEXT = "确认删除"


@dataclass(frozen=True)
class SearchResult:
    entity_type: str
    entity_id: str
    title: str
    snippet: str


@dataclass(frozen=True)
class AttachmentPreview:
    preview_type: str
    path: str | None
    text: str | None
    mime_type: str | None


def ensure_reading_note_tags(conn):
    """Expand the legacy polymorphic tag constraint on existing archives."""
    _allow_reading_note(conn, "tag_relations", "'attachment'", "'attachment','reading_note','literature_item'")


def ensure_reading_note_attachment_links(conn):
    _allow_reading_note(conn, "attachment_links", "'transaction'", "'transaction','reading_note'")


def _allow_reading_note(conn, table, old_types, new_types):
    sql = conn.execute("SELECT sql FROM main.sqlite_master WHERE name=?", (table,)).fetchone()[0]
    if "'reading_note'" in sql:
        return
    indexes = conn.execute(
        "SELECT sql FROM main.sqlite_master WHERE tbl_name=? AND type='index' AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    conn.execute(f"ALTER TABLE main.{table} RENAME TO legacy_{table}")
    conn.execute(sql.replace(old_types, new_types))
    conn.execute(f"INSERT INTO main.{table} SELECT * FROM main.legacy_{table}")
    conn.execute(f"DROP TABLE main.legacy_{table}")
    for (index,) in indexes:
        conn.execute(index)


class CommonService:
    def __init__(self, connection_manager: ConnectionManager, managed_attachment_root: Path | None = None, *, life_connection_manager=None) -> None:
        self.connection_manager = connection_manager
        self.life_connection_manager = life_connection_manager or connection_manager
        self.managed_attachment_root = managed_attachment_root or Path.cwd() / "data" / "attachments"

    def create_tag_group(
        self,
        *,
        user_id: str,
        name: str,
        color_hex: str | None = None,
        description: str | None = None,
        sort_order: int = 0,
    ) -> str:
        self._require_text(name, "标签分组名称不能为空")
        self._validate_color(color_hex)
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            group_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO tag_groups(
                    id, user_id, name, sort_order, color_hex, description, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (group_id, user_id, name, sort_order, color_hex, description, now, now),
            )
            return group_id

    def create_tag(
        self,
        *,
        user_id: str,
        name: str,
        group_id: str | None = None,
        color_hex: str | None = None,
        description: str | None = None,
    ) -> str:
        self._require_text(name, "标签名称不能为空")
        self._validate_color(color_hex)
        with self.connection_manager.transaction() as conn:
            if group_id is not None:
                self._require_owned_row(conn, "tag_groups", group_id, user_id)
            now = utc_now_iso()
            tag_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO tags(
                    id, user_id, group_id, name, color_hex, description, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tag_id, user_id, group_id, name, color_hex, description, now, now),
            )
            self._insert_operation(
                conn,
                user_id=user_id,
                module_name="common",
                action_type="create",
                entity_type="tag",
                entity_id=tag_id,
                after={"_table": "tags", "id": tag_id, "name": name},
                is_undoable=True,
            )
            return tag_id

    def update_tag(
        self,
        *,
        user_id: str,
        tag_id: str,
        changes: dict[str, Any],
        expected_version: int,
    ) -> dict[str, Any]:
        allowed = {"name", "group_id", "color_hex", "description"}
        if not changes or set(changes) - allowed:
            raise ValidationError("标签更新字段无效")
        if "color_hex" in changes:
            self._validate_color(changes["color_hex"])
        with self.connection_manager.transaction() as conn:
            before = self._require_owned_row(conn, "tags", tag_id, user_id)
            self._guard_tag_write(conn, user_id, before["name"], changes.get("name"))
            if "name" in changes and changes["name"] != before["name"] and any(
                isinstance(name, str) and name.casefold() == "life_private"
                for name in (before["name"], changes["name"])
            ):
                raise ValidationError("life_private 为系统保留隐私标签，禁止通过重命名转入或移出")
            set_sql = ", ".join(f"{key} = ?" for key in changes)
            params = [*changes.values(), utc_now_iso(), tag_id, expected_version]
            cursor = conn.execute(
                f"""
                UPDATE tags
                SET {set_sql}, updated_at = ?, version = version + 1
                WHERE id = ? AND version = ? AND is_deleted = 0
                """,
                params,
            )
            if cursor.rowcount != 1:
                raise ValidationError("标签版本冲突")
            after = self._require_owned_row(conn, "tags", tag_id, user_id)
            self._insert_operation(
                conn,
                user_id=user_id,
                module_name="common",
                action_type="update",
                entity_type="tag",
                entity_id=tag_id,
                before={**before, "_table": "tags"},
                after={**after, "_table": "tags"},
                is_undoable=True,
            )
            return after

    def _vault_locked(self, conn, user_id):
        from .life_vault_service import vault_enabled

        vault = getattr(self.life_connection_manager, "vault", None)
        if vault is not None and vault.user_id == user_id:
            return vault.status()["locked"]
        return vault_enabled(conn, user_id)

    def _guard_tag_write(self, conn, user_id, *names):
        from .life_vault_service import LifeVaultLockedError

        if any(isinstance(name, str) and name.lower() == "life_private" for name in names):
            if self._vault_locked(conn, user_id):
                raise LifeVaultLockedError("生活域已锁定，禁止在锁定状态下变更私密标签")

    def rename_tag(self, *, user_id: str, tag_id: str, name: str) -> dict[str, Any]:
        self._require_text(name, "????????")
        with self.connection_manager.read_connection() as conn:
            tag = self._require_owned_row(conn, "tags", tag_id, user_id)
        return self.update_tag(user_id=user_id, tag_id=tag_id, changes={"name": name},
                               expected_version=tag["version"])

    def delete_tag(self, *, user_id: str, tag_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            tag = self._require_owned_row(conn, "tags", tag_id, user_id)
            self._guard_tag_write(conn, user_id, tag["name"])
            now = utc_now_iso()
            conn.execute(
                "UPDATE tags SET is_deleted=1, deleted_at=?, updated_at=?, version=version+1 WHERE id=?",
                (now, now, tag_id),
            )
            self._insert_operation(
                conn, user_id=user_id, module_name="common", action_type="delete",
                entity_type="tag", entity_id=tag_id, before={**tag, "_table": "tags"},
                is_undoable=True,
            )

    def mark_life_private(self, *, user_id, entity_type, entity_id, conn=None):
        if entity_type not in TAG_ENTITY_TYPES:
            raise ValidationError("Invalid private entity type")
        vault = getattr(self.life_connection_manager, "vault", None)
        if conn is None and vault and vault.status()["enabled"]:
            vault.require_unlocked()
            with self.connection_manager.read_connection() as source:
                existing = source.execute(
                    "SELECT id FROM tags WHERE user_id=? AND lower(name)='life_private' AND is_deleted=0",
                    (user_id,),
                ).fetchone()
            tag_id = existing[0] if existing else self.create_tag(user_id=user_id, name="life_private")
            return self.tag_entity(tag_id=tag_id, entity_type=entity_type, entity_id=entity_id)
        if conn is None:
            with self.connection_manager.transaction() as transaction:
                return self.mark_life_private(user_id=user_id, entity_type=entity_type,
                                              entity_id=entity_id, conn=transaction)
        if entity_type == "reading_note":
            ensure_reading_note_tags(conn)
        now = utc_now_iso()
        tag = conn.execute(
            "SELECT id FROM tags WHERE user_id=? AND lower(name)='life_private' AND is_deleted=0",
            (user_id,),
        ).fetchone()
        tag_id = tag[0] if tag else str(uuid4())
        if tag is None:
            conn.execute("INSERT INTO tags(id,user_id,name,created_at,updated_at) VALUES(?,?,?,?,?)",
                         (tag_id, user_id, "life_private", now, now))
        conn.execute("INSERT OR IGNORE INTO tag_relations(id,tag_id,entity_type,entity_id,created_at) "
                     "VALUES(?,?,?,?,?)", (str(uuid4()), tag_id, entity_type, entity_id, now))

        from .life_vault_service import scrub_private_references, vault_enabled

        if vault_enabled(conn, user_id):
            scrub_private_references(conn, {(entity_type, entity_id)}, private_only=True)

    def tag_entity(self, *, tag_id: str, entity_type: str, entity_id: str) -> str:
        if entity_type not in TAG_ENTITY_TYPES:
            raise ValidationError("标签关联对象类型无效")
        vault = getattr(self.life_connection_manager, "vault", None)
        private_tag = False
        if vault and vault.status()["enabled"]:
            with self.connection_manager.read_connection() as source:
                tag = source.execute("SELECT name FROM tags WHERE id=? AND is_deleted=0", (tag_id,)).fetchone()
            private_tag = tag and tag["name"].lower() == "life_private"
            if private_tag:
                vault.require_unlocked()
            from .life_vault_service import PRIVATE_CONTENT
            if entity_type in PRIVATE_CONTENT and (
                private_tag or vault.stores_private_content(entity_type, entity_id, writing=True)
            ):
                vault.migrate_private_entity(entity_type, entity_id, tag_ids=[tag_id])
                return vault.require_unlocked().execute(
                    "SELECT id FROM main.tag_relations WHERE tag_id=? AND entity_type=? AND entity_id=?",
                    (tag_id, entity_type, entity_id),
                ).fetchone()["id"]
        with self.connection_manager.transaction() as conn:
            if entity_type == "reading_note":
                ensure_reading_note_tags(conn)
            link_id = str(uuid4())
            conn.execute(
                """
                INSERT OR IGNORE INTO tag_relations(id, tag_id, entity_type, entity_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (link_id, tag_id, entity_type, entity_id, utc_now_iso()),
            )
            row = conn.execute(
                "SELECT id FROM tag_relations WHERE tag_id = ? AND entity_type = ? AND entity_id = ?",
                (tag_id, entity_type, entity_id),
            ).fetchone()
            if private_tag:
                from .life_vault_service import scrub_private_references

                scrub_private_references(conn, {(entity_type, entity_id)}, private_only=True)
                if entity_type in {"literature_item", "research_project"}:
                    draft_paths = vault.clean_private_drafts(conn, {(entity_type, entity_id)})
        if private_tag and entity_type in {"literature_item", "research_project"}:
            vault.finish_private_draft_cleanup(draft_paths)
        return row["id"]

    def filter_by_tag(self, *, user_id: str, tag_id: str, entity_type: str | None = None) -> list[dict[str, Any]]:
        with self.connection_manager.transaction() as conn:
            self._require_owned_row(conn, "tags", tag_id, user_id)
            sql = "SELECT entity_type, entity_id FROM tag_relations WHERE tag_id = ?"
            params: list[Any] = [tag_id]
            if entity_type is not None:
                sql += " AND entity_type = ?"
                params.append(entity_type)
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def _guard_attachment_parent(self, vault, entity_type, entity_id):
        from .life_vault_service import LifeVaultLockedError, private_entity_ids, private_search_entities

        if vault is not None and vault.status()["locked"]:
            with self.connection_manager.read_connection() as conn:
                private = private_search_entities(conn, private_entity_ids(conn, vault.user_id))
            if (entity_type, entity_id) in private:
                raise LifeVaultLockedError("Life vault is locked; private attachment links cannot be changed")

    def add_attachment(
        self,
        *,
        user_id: str,
        source_path: Path,
        display_name: str | None = None,
        storage_mode: str = "reference",
        category: str | None = None,
        notes: str | None = None,
        domain_scope: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        link_role: str | None = None,
    ) -> str:
        from .resource_ownership import authenticated_import_mode, import_archive_root, validate_import_source_path

        vault = getattr(self.life_connection_manager, "vault", None)
        archive_root = import_archive_root(self.connection_manager, vault)
        with self.connection_manager.read_connection() as conn:
            authenticated = authenticated_import_mode(conn, vault)
            source_path = validate_import_source_path(
                conn, archive_root, user_id, source_path, authenticated=authenticated,
                allow_owned_managed_attachment=True, vault=vault,
            )
        managed_source = source_path.is_relative_to(Path(archive_root).resolve())
        if authenticated and managed_source and storage_mode == "reference":
            storage_mode = "managed_copy"
        if entity_type is not None or entity_id is not None:
            if entity_type not in ATTACHMENT_ENTITY_TYPES or not entity_id:
                raise ValidationError("Invalid attachment parent")
            from .resource_ownership import require_owned

            with self.connection_manager.read_connection() as conn:
                require_owned(conn, user_id, entity_type, entity_id, vault=vault)
            self._guard_attachment_parent(vault, entity_type, entity_id)
        if storage_mode not in {"reference", "managed_copy"}:
            raise ValidationError("附件存储方式无效")
        if not source_path.exists() or not source_path.is_file():
            raise ValidationError("附件文件不存在")
        manager = self.connection_manager
        private = domain_scope == "life_private" and vault is not None and vault.status()["enabled"]
        if vault is not None and entity_type is not None:
            private |= vault.stores_private_content(entity_type, entity_id, writing=True)
        if private:
            vault.require_unlocked()
            manager = self.life_connection_manager
        attachment_id = str(uuid4())
        info = file_info(source_path)
        mime_type, _ = mimetypes.guess_type(str(source_path))
        managed_path = None
        original_path = str(source_path)
        ciphertext = None
        if private:
            if storage_mode == "managed_copy" or managed_source:
                ciphertext = vault.write_private_attachment(attachment_id, source_path.read_bytes())
                managed_path = str(ciphertext)
                if managed_source:
                    original_path = managed_path
        elif storage_mode == "managed_copy":
            target_dir = self.managed_attachment_root / user_id
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / source_path.name
            if target.exists():
                target = target_dir / attachment_id / source_path.name
                target.parent.mkdir()
            shutil.copy2(source_path, target)
            managed_path = str(target.resolve())
        if authenticated and managed_source:
            original_path = managed_path
        try:
            with manager.transaction() as conn:
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO attachments(
                        id, user_id, display_name, storage_mode, original_path, managed_path,
                        mime_type, file_extension, file_size_bytes, file_modified_at,
                        checksum_sha256, verification_status, category, notes, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'normal', ?, ?, ?, ?)
                    """,
                    (
                        attachment_id,
                        user_id,
                        display_name or source_path.name,
                        storage_mode,
                        original_path,
                        managed_path,
                        mime_type,
                        source_path.suffix.lower(),
                        info["size"],
                        info["modified"],
                        info["checksum"],
                        category,
                        notes,
                        now,
                        now,
                    ),
                )
                if entity_type is not None:
                    self._insert_attachment_link(conn, attachment_id, entity_type, entity_id, link_role)
                if domain_scope == "life_private":
                    self.mark_life_private(user_id=user_id, entity_type="attachment",
                                           entity_id=attachment_id, conn=conn)
        except BaseException:
            if ciphertext is not None:
                ciphertext.unlink(missing_ok=True)
            elif managed_path is not None:
                Path(managed_path).unlink(missing_ok=True)
            raise
        # This import creates a new record. Existing records still own their source files.
        return attachment_id

    def attachment_manager(self, attachment_id: str):
        vault = getattr(self.life_connection_manager, "vault", None)
        if vault is not None:
            if vault.stores_private_content("attachment", attachment_id):
                return self.life_connection_manager
            if vault.status()["locked"]:
                from .life_vault_service import excluded_attachment_parents, private_entities, private_search_entities

                with self.connection_manager.read_connection() as conn:
                    roots = private_entities(conn) | excluded_attachment_parents(conn, include_missing=True)
                    if ("attachment", attachment_id) in private_search_entities(conn, roots):
                        raise ValidationError("Unlock the life vault to access this attachment")
        return self.connection_manager

    def _encrypted_attachment(self, manager, attachment):
        return (manager is not self.connection_manager
                and attachment["managed_path"] == str(manager.vault._attachment_path(attachment["id"])))

    def link_attachment(
        self,
        *,
        attachment_id: str,
        entity_type: str,
        entity_id: str,
        link_role: str | None = None,
    ) -> str:
        if entity_type not in ATTACHMENT_ENTITY_TYPES:
            raise ValidationError("附件关联对象类型无效")
        vault = getattr(self.life_connection_manager, "vault", None)
        self._guard_attachment_parent(vault, entity_type, entity_id)
        manager = self.attachment_manager(attachment_id)

        def insert_link(conn):
            self._require_row(conn, "attachments", attachment_id)
            return self._insert_attachment_link(conn, attachment_id, entity_type, entity_id, link_role)

        if vault is not None and vault.stores_private_content(entity_type, entity_id, writing=True):
            if manager is self.connection_manager:
                return vault._migrate_private_entities({("attachment", attachment_id)}, prepare=insert_link)
        with manager.transaction() as conn:
            return insert_link(conn)

    @staticmethod
    def _insert_attachment_link(conn, attachment_id, entity_type, entity_id, link_role):
        if entity_type == "reading_note":
            ensure_reading_note_attachment_links(conn)
        conn.execute(
            """
            INSERT OR IGNORE INTO attachment_links(
                id, attachment_id, entity_type, entity_id, link_role, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(uuid4()), attachment_id, entity_type, entity_id, link_role, utc_now_iso()),
        )
        return conn.execute(
            "SELECT id FROM attachment_links WHERE attachment_id = ? AND entity_type = ? AND entity_id = ?",
            (attachment_id, entity_type, entity_id),
        ).fetchone()["id"]

    def _require_attachment_owner(self, attachment_id, user_id):
        if user_id is not None:
            from .resource_ownership import require_owned

            with self.connection_manager.read_connection() as conn:
                require_owned(conn, user_id, "attachment", attachment_id,
                              vault=getattr(self.life_connection_manager, "vault", None))

    def verify_attachment(self, *, attachment_id: str, user_id: str | None = None) -> str:
        self._require_attachment_owner(attachment_id, user_id)
        manager = self.attachment_manager(attachment_id)
        with manager.transaction() as conn:
            attachment = self._require_row(conn, "attachments", attachment_id)
            path_value = attachment["managed_path"] or attachment["original_path"]
            if self._encrypted_attachment(manager, attachment):
                try:
                    content = manager.vault.read_private_attachment_bytes(attachment_id)
                except FileNotFoundError:
                    status = "missing"
                else:
                    status = ("normal" if hashlib.sha256(content).hexdigest()
                              == attachment["checksum_sha256"] else "changed")
            elif not path_value:
                status = "not_checked"
            else:
                path = Path(path_value)
                if not path.exists():
                    status = "missing"
                elif not path.is_file():
                    status = "inaccessible"
                else:
                    info = file_info(path)
                    status = "normal" if info["checksum"] == attachment["checksum_sha256"] else "changed"
            conn.execute(
                "UPDATE attachments SET verification_status = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (status, utc_now_iso(), attachment_id),
            )
            return status

    def open_attachment(self, *, attachment_id: str, user_id: str | None = None) -> AttachmentPreview:
        return self.preview_attachment(attachment_id=attachment_id, user_id=user_id)

    def preview_attachment(self, *, attachment_id: str, max_chars: int = 4000,
                           user_id: str | None = None) -> AttachmentPreview:
        self._require_attachment_owner(attachment_id, user_id)
        manager = self.attachment_manager(attachment_id)
        with manager.read_connection() as conn:
            attachment = self._require_row(conn, "attachments", attachment_id)
        if self._encrypted_attachment(manager, attachment):
            try:
                content = manager.vault.read_private_attachment_bytes(attachment_id)
            except FileNotFoundError as exc:
                raise ValidationError("Attachment file not found") from exc
            mime_type = attachment["mime_type"]
            if (mime_type or "").startswith("text/") or attachment["file_extension"] in {
                ".txt", ".md", ".csv", ".json", ".py", ".sql",
            }:
                return AttachmentPreview("text", None, content.decode("utf-8", errors="replace")[:max_chars], mime_type)
            return AttachmentPreview("system", None, None, mime_type)
        path = Path(attachment["managed_path"] or attachment["original_path"])
        if not path.exists() or not path.is_file():
            raise ValidationError("附件文件不存在")
        mime_type = attachment["mime_type"]
        extension = attachment["file_extension"] or path.suffix.lower()
        if (mime_type or "").startswith("image/"):
            return AttachmentPreview("image", str(path), None, mime_type)
        if extension == ".pdf" or mime_type == "application/pdf":
            return AttachmentPreview("pdf", str(path), None, mime_type)
        if (mime_type or "").startswith("text/") or extension in {".txt", ".md", ".csv", ".json", ".py", ".sql"}:
            text = path.read_text(encoding="utf-8", errors="replace")[:max_chars]
            return AttachmentPreview("text", str(path), text, mime_type)
        return AttachmentPreview("system", str(path), None, mime_type)

    def system_open_path_for_attachment(self, *, attachment_id: str) -> str:
        preview = self.preview_attachment(attachment_id=attachment_id, max_chars=0)
        if preview.path is None:
            raise ValidationError("附件没有可打开路径")
        return preview.path

    def bulk_update_attachment_category(self, *, attachment_ids: list[str], category: str | None, user_id: str | None = None) -> int:
        if not attachment_ids:
            return 0
        if user_id is not None:
            from .resource_ownership import require_owned

            with self.connection_manager.read_connection() as conn:
                for identity in attachment_ids:
                    require_owned(conn, user_id, "attachment", identity,
                                  vault=getattr(self.life_connection_manager, "vault", None))
        groups = {}
        for attachment_id in attachment_ids:
            groups.setdefault(self.attachment_manager(attachment_id), []).append(attachment_id)
        return sum(self._update_attachment_categories(manager, ids, category, user_id=user_id)
                   for manager, ids in groups.items())

    def _update_attachment_categories(self, manager, attachment_ids, category, user_id: str | None = None):
        from .resource_ownership import require_owned

        with manager.transaction() as conn:
            placeholders = ", ".join("?" for _ in attachment_ids)
            if user_id is not None:
                for identity in attachment_ids:
                    require_owned(conn, user_id, "attachment", identity)
            owner_filter = " AND user_id = ?" if user_id is not None else ""
            owner_args = () if user_id is None else (user_id,)
            cursor = conn.execute(
                f"""
                UPDATE attachments
                SET category = ?, updated_at = ?, version = version + 1
                WHERE id IN ({placeholders}) AND is_deleted = 0{owner_filter}
                """,
                [category, utc_now_iso(), *attachment_ids, *owner_args],
            )
            return cursor.rowcount

    def rebuild_search_index(self, *, user_id: str) -> int:
        rows = self._collect_search_rows(user_id)
        with self.connection_manager.transaction() as conn:
            conn.execute("DELETE FROM global_search_fts WHERE user_id = ?", (user_id,))
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO global_search_fts(user_id, entity_type, entity_id, title, body)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (user_id, row["entity_type"], row["entity_id"], row["title"], row["body"]),
                )
            return len(rows)

    def search(
        self,
        *,
        user_id: str,
        query: str,
        entity_types: list[str] | None = None,
        limit: int = 20,
    ) -> list[SearchResult]:
        self._require_text(query, "搜索关键词不能为空")
        conn = self.connection_manager.connect()
        try:
            params: list[Any] = [user_id, query]
            sql = """
                SELECT entity_type, entity_id, title, body
                FROM global_search_fts
                WHERE user_id = ? AND global_search_fts MATCH ?
            """
            if entity_types:
                placeholders = ", ".join("?" for _ in entity_types)
                sql += f" AND entity_type IN ({placeholders})"
                params.extend(entity_types)
            sql += " LIMIT ?"
            params.append(limit)
            try:
                rows = conn.execute(sql, params).fetchall()
            except Exception:
                rows = []
            if not rows:
                rows = self._fallback_search(conn, user_id, query, entity_types, limit)
            from .life_vault_service import (
                excluded_attachment_parents, private_entity_ids, private_search_entities, vault_enabled,
            )

            private = private_entity_ids(conn, user_id)
            if vault_enabled(conn, user_id):
                private.update(excluded_attachment_parents(conn, include_missing=True))
                private = private_search_entities(conn, private)
            else:
                private = {pair for pair in private if pair[0] == "task"}
            rows = [row for row in rows if (row["entity_type"], row["entity_id"]) not in private]
            return [SearchResult(row["entity_type"], row["entity_id"], row["title"], _snippet(row["body"], query)) for row in rows]
        finally:
            conn.close()

    def record_operation(
        self,
        *,
        user_id: str,
        module_name: str,
        action_type: str,
        entity_type: str,
        entity_id: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
        is_undoable: bool = False,
    ) -> str:
        with self.connection_manager.transaction() as conn:
            return self._insert_operation(
                conn,
                user_id=user_id,
                module_name=module_name,
                action_type=action_type,
                entity_type=entity_type,
                entity_id=entity_id,
                before=before,
                after=after,
                reason=reason,
                is_undoable=is_undoable,
            )

    def undo_operation(self, *, operation_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            operation = self._operation(conn, operation_id)
            from .life_vault_service import LifeVaultLockedError, operation_touches_private

            if (self._vault_locked(conn, operation["user_id"])
                    and operation_touches_private(conn, operation)):
                raise LifeVaultLockedError("生活域已锁定，禁止撤销私密标签或私密附件操作")
            if not operation["is_undoable"] or operation["is_undone"]:
                raise ValidationError("操作不可撤销或已撤销")
            before = json.loads(operation["before_json"] or "{}")
            after = json.loads(operation["after_json"] or "{}")
            snapshot = before or after
            table_name = snapshot.get("_table")
            if table_name not in {"tags", "attachments"}:
                raise ValidationError("当前仅支持撤销标签与附件操作")
            entity_id = snapshot.get("id") or operation.get("entity_id")
            now = utc_now_iso()
            if operation["action_type"] == "create":
                conn.execute(
                    f"""
                    UPDATE {table_name}
                    SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1
                    WHERE id = ? AND is_deleted = 0
                    """,
                    (now, now, entity_id),
                )
            elif operation["action_type"] == "delete":
                conn.execute(
                    f"""
                    UPDATE {table_name}
                    SET is_deleted = 0, deleted_at = NULL, updated_at = ?, version = version + 1
                    WHERE id = ? AND is_deleted = 1
                    """,
                    (now, entity_id),
                )
            elif operation["action_type"] == "update":
                restore_values = {
                    key: value
                    for key, value in before.items()
                    if key not in {
                        "_table", "id", "created_at", "updated_at",
                        "deleted_at", "is_deleted", "version",
                    }
                }
                if not restore_values:
                    raise ValidationError("操作缺少可恢复快照")
                set_sql = ", ".join(f"{key} = ?" for key in restore_values)
                conn.execute(
                    f"""
                    UPDATE {table_name}
                    SET {set_sql}, updated_at = ?, version = version + 1
                    WHERE id = ? AND is_deleted = 0
                    """,
                    [*restore_values.values(), now, entity_id],
                )
            else:
                raise ValidationError("该操作类型暂不支持撤销")
            conn.execute("UPDATE operation_logs SET is_undone = 1 WHERE id = ?", (operation_id,))

    def move_to_recycle_bin(
        self,
        *,
        user_id: str,
        entity_type: str,
        entity_id: str,
        display_name: str | None = None,
        confirm_text: str | None = None,
    ) -> str:
        if entity_type == "transaction":
            raise ValidationError("财务交易必须通过财务服务反向记账后删除")
        table_name = RECYCLE_TABLES.get(entity_type)
        if table_name is None:
            raise ValidationError("回收站对象类型无效")
        if entity_type in SECOND_CONFIRM_ENTITY_TYPES and confirm_text != CONFIRM_TEXT:
            raise ValidationError("财务和科研对象进入回收站需要二次确认")
        with self.connection_manager.transaction() as conn:
            row = self._require_owned_row(conn, table_name, entity_id, user_id)
            if entity_type == "tag":
                self._guard_tag_write(conn, user_id, row["name"])
            now = utc_now_iso()
            bin_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO recycle_bin_items(
                    id, user_id, entity_type, entity_id, display_name, snapshot_json, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (bin_id, user_id, entity_type, entity_id, display_name, safe_json(row), now),
            )
            if "is_deleted" in row:
                conn.execute(
                    f"UPDATE {table_name} SET is_deleted = 1, deleted_at = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (now, now, entity_id),
                )
            self._insert_operation(
                conn,
                user_id=user_id,
                module_name="common",
                action_type="delete",
                entity_type=entity_type,
                entity_id=entity_id,
                before={**row, "_table": table_name},
                reason="move_to_recycle_bin",
                is_undoable=True,
            )
            return bin_id

    def restore_from_recycle_bin(self, *, bin_item_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            item = self._recycle_item(conn, bin_item_id)
            from .life_vault_service import guard_private_write

            guard_private_write(conn, getattr(self.life_connection_manager, "vault", None),
                                item["user_id"], item["entity_type"], item["entity_id"])
            table_name = RECYCLE_TABLES.get(item["entity_type"])
            if table_name is None:
                raise ValidationError("回收站对象类型无效")
            now = utc_now_iso()
            conn.execute(
                f"UPDATE {table_name} SET is_deleted = 0, deleted_at = NULL, updated_at = ?, version = version + 1 WHERE id = ?",
                (now, item["entity_id"]),
            )
            conn.execute(
                "UPDATE recycle_bin_items SET status = 'restored', restored_at = ? WHERE id = ?",
                (now, bin_item_id),
            )

    def permanently_delete_from_recycle_bin(self, *, bin_item_id: str, confirm_text: str) -> None:
        if confirm_text != CONFIRM_TEXT:
            raise ValidationError("永久删除需要二次确认")
        with self.connection_manager.transaction() as conn:
            item = self._recycle_item(conn, bin_item_id)
            from .life_vault_service import guard_private_write

            guard_private_write(conn, getattr(self.life_connection_manager, "vault", None),
                                item["user_id"], item["entity_type"], item["entity_id"])
            table_name = RECYCLE_TABLES.get(item["entity_type"])
            if table_name is None:
                raise ValidationError("回收站对象类型无效")
            conn.execute(f"DELETE FROM {table_name} WHERE id = ?", (item["entity_id"],))
            conn.execute(
                """
                UPDATE recycle_bin_items
                SET status = 'permanently_deleted', permanently_deleted_at = ?
                WHERE id = ?
                """,
                (utc_now_iso(), bin_item_id),
            )

    def quick_create(self, *, user_id: str, kind: str, payload: dict[str, Any]) -> dict[str, str | None]:
        if kind == "task":
            created = TaskCalendarService(self.connection_manager).create_task(user_id=user_id, **payload)
            return {"entity_type": "task", "entity_id": created.task_id, "calendar_event_id": created.calendar_event_id}
        if kind == "calendar_event":
            event_id = TaskCalendarService(self.connection_manager).create_event(user_id=user_id, **payload)
            return {"entity_type": "calendar_event", "entity_id": event_id, "calendar_event_id": event_id}
        if kind == "income":
            tx_id = FinanceService(self.life_connection_manager).record_income(user_id=user_id, **payload)
            return {"entity_type": "transaction", "entity_id": tx_id, "calendar_event_id": None}
        if kind == "cash_expense":
            tx_id = FinanceService(self.life_connection_manager).record_cash_expense(user_id=user_id, **payload)
            return {"entity_type": "transaction", "entity_id": tx_id, "calendar_event_id": None}
        if kind == "advisor_item":
            item_id = AdvisorAiService(self.connection_manager).create_advisor_item(user_id=user_id, **payload)
            return {"entity_type": "advisor_item", "entity_id": item_id, "calendar_event_id": None}
        raise ValidationError("快捷新增类型无效")

    def _collect_search_rows(self, user_id: str) -> list[dict[str, str]]:
        conn = self.connection_manager.connect()
        try:
            from .life_vault_service import (
                excluded_attachment_parents, private_entity_ids, private_search_entities, vault_enabled,
            )

            isolated = vault_enabled(conn, user_id)
            private = private_entity_ids(conn, user_id)
            if isolated:
                private.update(excluded_attachment_parents(conn, include_missing=True))
                private = private_search_entities(conn, private)
            else:
                private = {pair for pair in private if pair[0] == "task"}
            specs = [
                ("task", "tasks", "title", "COALESCE(description, '')"),
                ("calendar_event", "calendar_events", "title", "COALESCE(description, '')"),
                ("research_project", "research_projects", "name", "COALESCE(research_idea, '') || ' ' || COALESCE(objectives, '')"),
                ("literature_item", "literature_items", "title", "COALESCE(authors, '') || ' ' || COALESCE(venue, '') || ' ' || COALESCE(doi, '') || ' ' || COALESCE(keywords, '') || ' ' || COALESCE(core_findings, '') || ' ' || COALESCE(relevance_notes, '')"),
                ("paper", "papers", "title", "COALESCE(working_title, '') || ' ' || COALESCE(target_journal, '')"),
                ("advisor_item", "advisor_items", "title", "COALESCE(original_content, '') || ' ' || COALESCE(context_text, '')"),
                ("review_record", "review_records", "period_type", "COALESCE(answers_json, '') || ' ' || COALESCE(ai_suggestion, '')"),
                ("attachment", "attachments", "display_name", "COALESCE(notes, '') || ' ' || COALESCE(category, '')"),
                ("ai_call", "ai_call_records", "feature_type", "COALESCE(prompt_text, '') || ' ' || COALESCE(response_text, '')"),
                ("transaction", "transactions", "transaction_type", "COALESCE(description, '') || ' ' || amount_cents"),
            ]
            rows: list[dict[str, str]] = []
            for entity_type, table, title_expr, body_expr in specs:
                if isolated and entity_type in {"transaction", "review_record"}:
                    continue
                table_rows = conn.execute(
                    f"""
                    SELECT id, {title_expr} AS title, {body_expr} AS body
                    FROM {table}
                    WHERE user_id = ? AND is_deleted = 0
                    """ if table != "ai_call_records" else f"""
                    SELECT id, {title_expr} AS title, {body_expr} AS body
                    FROM {table}
                    WHERE user_id = ?
                    """,
                    (user_id,),
                ).fetchall()
                for row in table_rows:
                    if (entity_type, row["id"]) in private:
                        continue
                    rows.append(
                        {
                            "entity_type": entity_type,
                            "entity_id": row["id"],
                            "title": str(row["title"] or ""),
                            "body": str(row["body"] or ""),
                        }
                    )
            return rows
        finally:
            conn.close()

    def _fallback_search(self, conn, user_id: str, query: str, entity_types: list[str] | None, limit: int):
        like = f"%{query}%"
        sql = """
            SELECT entity_type, entity_id, title, body
            FROM global_search_fts
            WHERE user_id = ? AND (title LIKE ? OR body LIKE ?)
        """
        params: list[Any] = [user_id, like, like]
        if entity_types:
            placeholders = ", ".join("?" for _ in entity_types)
            sql += f" AND entity_type IN ({placeholders})"
            params.extend(entity_types)
        sql += " LIMIT ?"
        params.append(limit)
        return conn.execute(sql, params).fetchall()

    def _insert_operation(
        self,
        conn,
        *,
        user_id: str,
        module_name: str,
        action_type: str,
        entity_type: str,
        entity_id: str | None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
        is_undoable: bool = False,
    ) -> str:
        operation_id = str(uuid4())
        conn.execute(
            """
            INSERT INTO operation_logs(
                id, user_id, module_name, action_type, entity_type, entity_id,
                before_json, after_json, reason, is_undoable, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                operation_id,
                user_id,
                module_name,
                action_type,
                entity_type,
                entity_id,
                None if before is None else safe_json(before),
                None if after is None else safe_json(after),
                reason,
                int(is_undoable),
                utc_now_iso(),
            ),
        )
        return operation_id

    def _operation(self, conn, operation_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM operation_logs WHERE id = ?", (operation_id,)).fetchone()
        if row is None:
            raise ValidationError("操作日志不存在")
        return dict(row)

    def _recycle_item(self, conn, bin_item_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM recycle_bin_items WHERE id = ? AND status = 'in_bin'",
            (bin_item_id,),
        ).fetchone()
        if row is None:
            raise ValidationError("回收站项目不存在或状态不可操作")
        return dict(row)

    def _require_owned_row(
        self,
        conn,
        table_name: str,
        entity_id: str,
        user_id: str,
        require_user: bool = True,
    ) -> dict[str, Any]:
        has_user = require_user or table_name not in {"tag_relations", "attachment_links"}
        if has_user:
            row = conn.execute(
                f"SELECT * FROM {table_name} WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (entity_id, user_id),
            ).fetchone()
        else:
            row = conn.execute(f"SELECT * FROM {table_name} WHERE id = ? AND is_deleted = 0", (entity_id,)).fetchone()
        if row is None:
            raise ValidationError("记录不存在")
        return dict(row)

    def _require_row(self, conn, table_name: str, entity_id: str) -> dict[str, Any]:
        row = conn.execute(f"SELECT * FROM {table_name} WHERE id = ? AND is_deleted = 0", (entity_id,)).fetchone()
        if row is None:
            raise ValidationError("记录不存在")
        return dict(row)

    def _validate_color(self, color_hex: str | None) -> None:
        if color_hex is None:
            return
        if len(color_hex) != 7 or not color_hex.startswith("#"):
            raise ValidationError("颜色必须使用 #RRGGBB")
        try:
            int(color_hex[1:], 16)
        except ValueError as exc:
            raise ValidationError("颜色必须使用 #RRGGBB") from exc

    def _require_text(self, value: str, message: str) -> None:
        if not value or not value.strip():
            raise ValidationError(message)


def file_info(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.is_file():
        raise ValidationError("文件不存在或不可访问")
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


def safe_json(value: dict[str, Any]) -> str:
    return json.dumps(_sanitize_for_log(value), ensure_ascii=False, sort_keys=True, default=str)


def _sanitize_for_log(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            lower_key = str(key).lower()
            if any(marker in lower_key for marker in ("content", "payload", "bytes", "blob")):
                sanitized[key] = "[omitted]"
            else:
                sanitized[key] = _sanitize_for_log(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_for_log(item) for item in value]
    if isinstance(value, str) and len(value) > 1000:
        return value[:1000] + "...[truncated]"
    return value


def _snippet(body: str, query: str, width: int = 80) -> str:
    if not body:
        return ""
    index = body.lower().find(query.lower())
    if index < 0:
        return body[:width]
    start = max(index - 20, 0)
    end = min(index + len(query) + 40, len(body))
    return body[start:end]



