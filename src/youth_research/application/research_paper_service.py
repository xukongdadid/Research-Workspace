from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from youth_research.application.life_vault_service import guard_private_write
from .auth_security_service import AuthorizationError
from .resource_ownership import require_owned

from youth_research.application.task_calendar_service import TaskCalendarService, ValidationError
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.seed import DEFAULT_USERNAME

PAPER_MODULES = [
    ("abstract", "摘要"),
    ("introduction", "引言"),
    ("method", "方法"),
    ("experiment", "实验"),
    ("results", "结果"),
    ("discussion", "讨论"),
    ("conclusion", "结论"),
    ("figures", "图表"),
    ("supplementary", "补充材料"),
    ("submission_materials", "投稿材料"),
    ("revision_materials", "返修材料"),
]


from youth_research.application.asset_lifecycle import AssetLifecycle


STAGES = ['研究问题', '文献证据', '实验验证', '成果整理', '论文提交']

class ResearchPaperService(AssetLifecycle):
    def __init__(
        self, connection_manager: ConnectionManager, managed_root: Path | None = None,
        *, vault_base_dir: Path | None = None, life_connection_manager=None, user_id: str | None = None,
    ) -> None:
        self.connection_manager = connection_manager
        self.user_id = user_id
        self.vault_base_dir = vault_base_dir
        self.life_connection_manager = life_connection_manager
        self.life_vault = getattr(life_connection_manager, "vault", None)
        self.managed_root = managed_root or Path.cwd() / "data" / "managed_research"

    def _actor(self, conn, requested_user_id=None):
        if self.user_id is not None:
            if requested_user_id is not None and requested_user_id != self.user_id:
                raise AuthorizationError()
            return self.user_id
        if requested_user_id is not None:
            return requested_user_id
        authenticated = conn.execute(
            "SELECT 1 FROM org_settings WHERE key='auth_mode' AND value='authenticated'"
        ).fetchone()
        if not authenticated:
            default = conn.execute("SELECT id FROM users WHERE username=? AND is_deleted=0",
                                   (DEFAULT_USERNAME,)).fetchone()
            if default is not None:
                return default["id"]
            users = conn.execute("SELECT id FROM users WHERE is_deleted=0 LIMIT 2").fetchall()
            if len(users) == 1:
                return users[0]["id"]
        raise AuthorizationError()

    def create_project(self, *, user_id: str, name: str, research_idea: str | None = None, scientific_questions: str | None = None, objectives: str | None = None, technical_route: str | None = None, status: str = "planning") -> str:
        if not name.strip():
            raise ValidationError("科研项目名称不能为空")
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            project_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO research_projects(
                    id, user_id, name, research_idea, scientific_questions, objectives,
                    technical_route, current_stage, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (project_id, user_id, name, research_idea, scientific_questions, objectives, technical_route, STAGES[0], status, now, now),
            )
            self._log(conn, user_id, "research", "create", "research_project", project_id)
            return project_id

    def link_project_task(self, *, project_id: str, task_id: str) -> str:
        with self.connection_manager.transaction() as conn:
            actor = self._actor(conn)
            require_owned(conn, actor, "research_project", project_id, vault=self.life_vault)
            require_owned(conn, actor, "task", task_id, vault=self.life_vault)
            guard_private_write(conn, self.life_vault, actor, "research_project", project_id, ("task", task_id))
            existing = conn.execute('SELECT id FROM task_project_links WHERE task_id=? AND project_id=?',
                                    (task_id,project_id)).fetchone()
            if existing is not None:
                return existing['id']
            link_id = str(uuid4())
            conn.execute(
                "INSERT INTO task_project_links(id, task_id, project_id, created_at) VALUES (?, ?, ?, ?)",
                (link_id, task_id, project_id, utc_now_iso()),
            )
            return link_id

    def verify_asset_hash(self, *, asset_id: str) -> str:
        with self.connection_manager.transaction() as conn:
            require_owned(conn, self._actor(conn), "research_asset", asset_id, vault=self.life_vault)
            asset = self._asset(conn, asset_id)
            path_value = asset["managed_path"] or asset["original_path"]
            if not path_value:
                status = "not_checked"
            else:
                path = Path(path_value)
                if not path.exists():
                    status = "missing"
                elif not path.is_file():
                    status = "inaccessible"
                else:
                    try:
                        info = self._file_info(path)
                        status = "normal" if info["checksum"] == asset["checksum_sha256"] else "changed"
                    except OSError:
                        status = 'inaccessible'
            conn.execute(
                "UPDATE research_assets SET verification_status = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (status, utc_now_iso(), asset_id),
            )
            return status

    def record_experiment(self, *, user_id: str, project_id: str, name: str, parameters_json: str | None = None, result_summary: str | None = None, status: str = "planned", paper_id: str | None = None, task_id: str | None = None) -> str:
        with self.connection_manager.transaction() as conn:
            user_id = self._actor(conn, user_id)
            parents = (("paper", paper_id), ("task", task_id))
            local_vault = self.life_vault is not None and not self.life_vault.authenticated_archive
            if local_vault:
                guard_private_write(conn, self.life_vault, user_id, "research_project", project_id, *parents)
            require_owned(conn, user_id, "research_project", project_id, vault=self.life_vault)
            if paper_id is not None:
                require_owned(conn, user_id, "paper", paper_id, vault=self.life_vault)
            if task_id is not None:
                require_owned(conn, user_id, "task", task_id, vault=self.life_vault)
            if not local_vault:
                guard_private_write(conn, self.life_vault, user_id, "research_project", project_id, *parents)
            now = utc_now_iso()
            experiment_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO experiment_records(
                    id, user_id, project_id, name, parameters_json, result_summary, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (experiment_id, user_id, project_id, name, parameters_json, result_summary, status, now, now),
            )
            return experiment_id

    def record_reproduction(self, *, experiment_id: str, success: bool, result_summary: str, differences: str | None = None) -> str:
        with self.connection_manager.transaction() as conn:
            require_owned(conn, self._actor(conn), "experiment", experiment_id, vault=self.life_vault)
            experiment = conn.execute("SELECT user_id FROM experiment_records WHERE id=?", (experiment_id,)).fetchone()
            if experiment is not None:
                guard_private_write(conn, self.life_vault, experiment["user_id"], "experiment", experiment_id)
            record_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO reproduction_records(
                    id, experiment_id, reproduced_at, result_summary, success, differences, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (record_id, experiment_id, utc_now_iso(), result_summary, int(success), differences, utc_now_iso()),
            )
            return record_id

    def create_paper(self, *, user_id: str, title: str, working_title: str | None = None, target_journal: str | None = None) -> str:
        if not title.strip():
            raise ValidationError("论文标题不能为空")
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            paper_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO papers(id, user_id, title, working_title, target_journal, lifecycle_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'idea', ?, ?)
                """,
                (paper_id, user_id, title, working_title, target_journal, now, now),
            )
            for index, (module_type, name) in enumerate(PAPER_MODULES):
                conn.execute(
                    """
                    INSERT INTO paper_modules(id, paper_id, module_type, name, status, sort_order, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 'not_started', ?, ?, ?)
                    """,
                    (str(uuid4()), paper_id, module_type, name, index, now, now),
                )
            self._log(conn, user_id, "paper", "create", "paper", paper_id)
            return paper_id

    def change_paper_status(self, *, user_id: str, paper_id: str, new_status: str, note: str | None = None, review_round: int | None = None) -> None:
        with self.connection_manager.transaction() as conn:
            require_owned(conn, self._actor(conn, user_id), "paper", paper_id, vault=self.life_vault)
            from .life_vault_service import guard_private_write

            paper = self._paper(conn, paper_id)
            guard_private_write(conn, self.life_vault, paper["user_id"], "paper", paper_id)
            now = utc_now_iso()
            conn.execute(
                "UPDATE papers SET lifecycle_status = ?, review_round = COALESCE(?, review_round), updated_at = ?, version = version + 1 WHERE id = ?",
                (new_status, review_round, now, paper_id),
            )
            conn.execute(
                """
                INSERT INTO paper_status_history(
                    id, paper_id, old_status, new_status, changed_at, note, review_round, created_by_user_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (str(uuid4()), paper_id, paper["lifecycle_status"], new_status, now, note, review_round, user_id),
            )
            self._log(conn, user_id, "paper", "update", "paper", paper_id, before=paper, after={"status": new_status})

    def update_module_status(self, *, paper_id: str, module_type: str, status: str, notes: str | None = None) -> None:
        from .life_vault_service import guard_private_write

        with self.connection_manager.transaction() as conn:
            actor = self._actor(conn)
            require_owned(conn, actor, "paper", paper_id, vault=self.life_vault)
            guard_private_write(conn, self.life_vault, actor, "paper", paper_id)
            conn.execute(
                """
                UPDATE paper_modules
                SET status = ?, notes = ?, updated_at = ?, version = version + 1
                WHERE paper_id = ? AND module_type = ? AND is_deleted = 0
                """,
                (status, notes, utc_now_iso(), paper_id, module_type),
            )

    def record_submission_round(self, *, paper_id: str, round_number: int, journal_name: str, submitted_at: str | None = None, decision: str | None = None, response_deadline: str | None = None) -> str:
        with self.connection_manager.transaction() as conn:
            require_owned(conn, self._actor(conn), "paper", paper_id, vault=self.life_vault)
            from .life_vault_service import guard_private_write

            paper = self._paper(conn, paper_id)
            guard_private_write(conn, self.life_vault, paper["user_id"], "paper", paper_id)
            round_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO paper_submission_rounds(
                    id, paper_id, round_number, journal_name, submitted_at, decision, response_deadline, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (round_id, paper_id, round_number, journal_name, submitted_at, decision, response_deadline, now, now),
            )
            return round_id

    def add_deadline(self, *, paper_id: str, deadline_type: str, title: str, due_at: str, create_task_and_event: bool = False, user_id: str | None = None) -> dict[str, str | None]:
        from .life_vault_service import private_entity_ids, private_search_entities

        manager = self.connection_manager
        vault = getattr(self.life_connection_manager, "vault", None)
        private = False
        if create_task_and_event and user_id is None:
            raise ValidationError("Creating deadline tasks requires user_id")
        if vault is not None and vault.status()["enabled"]:
            with manager.read_connection() as conn:
                owner = self._actor(conn, user_id)
                require_owned(conn, owner, "paper", paper_id, vault=vault)
                private = ("paper", paper_id) in private_search_entities(conn, private_entity_ids(conn, owner))
            if private:
                vault.require_unlocked()
        with self.connection_manager.transaction() as conn:
            require_owned(conn, self._actor(conn, user_id), "paper", paper_id, vault=self.life_vault)
            deadline_id = str(uuid4())
            now = utc_now_iso()
            conn.execute(
                "INSERT INTO paper_deadlines(id, paper_id, deadline_type, title, due_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (deadline_id, paper_id, deadline_type, title, due_at, now, now),
            )
        task_id = None
        event_id = None
        if create_task_and_event:
            task_service = TaskCalendarService(self.life_connection_manager if private else manager)
            created = task_service.create_task(
                user_id=user_id, title=title, source_type="paper", source_ref_id=paper_id,
                due_at=due_at, create_calendar_event=True,
                domain_scope="life_private" if private else None,
            )
            task_id = created.task_id
            event_id = created.calendar_event_id
        return {"deadline_id": deadline_id, "task_id": task_id, "event_id": event_id}

    def link_project_paper(self, *, project_id: str, paper_id: str, relation_note: str | None = None) -> str:
        with self.connection_manager.transaction() as conn:
            actor = self._actor(conn)
            require_owned(conn, actor, "research_project", project_id, vault=self.life_vault)
            require_owned(conn, actor, "paper", paper_id, vault=self.life_vault)
            guard_private_write(conn, self.life_vault, actor, "research_project", project_id, ("paper", paper_id))
            link_id = str(uuid4())
            conn.execute(
                "INSERT INTO project_paper_links(id, project_id, paper_id, relation_note, created_at) VALUES (?, ?, ?, ?, ?)",
                (link_id, project_id, paper_id, relation_note, utc_now_iso()),
            )
            return link_id

    def _asset(self, conn, asset_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM research_assets WHERE id = ? AND is_deleted = 0", (asset_id,)).fetchone()
        if row is None:
            raise ValidationError("科研资产不存在")
        return dict(row)

    def _paper(self, conn, paper_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM papers WHERE id = ? AND is_deleted = 0", (paper_id,)).fetchone()
        if row is None:
            raise ValidationError("论文不存在")
        return dict(row)

    def _file_info(self, path: Path) -> dict[str, Any]:
        if not path.exists() or not path.is_file():
            raise ValidationError("文件不存在或不可访问")
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                progress = getattr(self.connection_manager._local,'file_progress',None)
                if progress:
                    progress(0,0,f'校验 {path.name}')
                hasher.update(chunk)
        stat = path.stat()
        return {
            "checksum": hasher.hexdigest(),
            "size": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }

    def _log(self, conn, user_id: str, module: str, action: str, entity_type: str, entity_id: str, before=None, after=None) -> None:
        import json

        conn.execute(
            """
            INSERT INTO operation_logs(
                id, user_id, module_name, action_type, entity_type, entity_id,
                before_json, after_json, is_undoable, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                str(uuid4()),
                user_id,
                module,
                action,
                entity_type,
                entity_id,
                None if before is None else json.dumps(before, ensure_ascii=False, default=str),
                None if after is None else json.dumps(after, ensure_ascii=False, default=str),
                utc_now_iso(),
            ),
        )


