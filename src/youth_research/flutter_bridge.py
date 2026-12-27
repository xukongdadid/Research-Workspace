from __future__ import annotations

import json
import sqlite3
from contextlib import closing
import os
import re
import sys
import traceback
from copy import copy
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4


from youth_research import (
    BUILD_NUMBER, EXPECTED_SCHEMA_VERSION, MIN_UPGRADE_VERSION, RELEASE_NAME,
    UPDATE_CHANNEL, __version__,
)
from youth_research.infrastructure.database.migration_runner import MigrationRunner
from youth_research.infrastructure.database.repositories.base import NotFoundError
from youth_research.application.advisor_ai_service import AiContextItem  # noqa: E402
from youth_research.application.daily_review_workbench import DailyReviewWorkbench  # noqa: E402
from youth_research.application.translation_service import (  # noqa: E402
    BAIDU_PAGE_TIMEOUT_SECONDS, BAIDU_REQUEST_TIMEOUT_SECONDS,
    EncryptedTranslationSettingsStore, TranslationError, TranslationService,
)
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.workbench_ui_service import WorkbenchUiService  # noqa: E402
from youth_research.application.workflow_service import AUTHENTICATED_SYSTEM_ACTIONS, WorkflowService  # noqa: E402
from youth_research.bootstrap import bootstrap_app  # noqa: E402
from youth_research.config.storage_profiles import ProfileCatalog, profile_for_explicit_root, read_profile  # noqa: E402
from youth_research.application.local_identity import LocalIdentity  # noqa: E402


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "__dict__") and not isinstance(value, (str, bytes, int, float, bool)):
        return {str(key): _jsonable(item) for key, item in vars(value).items()}
    return value


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class Bridge:
    def __init__(self, *, translation_service: TranslationService | None = None,
                 catalog: ProfileCatalog | None = None,
                 internal_translation: Callable[[str, str, str], str] | None = None,
                 recovery_delivery: Callable[[str, str], None] | None = None) -> None:
        override = os.environ.get("YOUTH_RESEARCH_DATA_DIR")
        self.catalog = catalog if catalog is not None else (None if override else ProfileCatalog.from_environment())
        pinned = os.environ.get("YOUTH_RESEARCH_PINNED_PROFILE")
        if pinned:
            self.storage = read_profile(Path(pinned))
            if not (self.storage.root / "database" / "youth_research.db").is_file():
                raise ValueError("当前存档数据库缺失，禁止自动回退或创建空库")
            if self.catalog is not None and self.catalog.get(self.storage.profile_id).root != self.storage.root:
                raise ValueError("重连存档路径不一致")
            if override and Path(override).resolve() != self.storage.root:
                raise ValueError("外部启动禁止重连其他存档")
        else:
            self.storage = profile_for_explicit_root(Path(override)) if override else self.catalog.startup()
        self.session_token = os.environ.get("YOUTH_RESEARCH_SESSION_TOKEN") or str(uuid4())
        self.context = bootstrap_app(self.storage.root)
        self.service = WorkbenchUiService.from_context(self.context)
        self._personal = None
        self.internal_translation = internal_translation
        self.recovery_delivery = recovery_delivery or self._deliver_recovery
        self._actor_bridge = None
        self.translation = translation_service if translation_service is not None else TranslationService(
            EncryptedTranslationSettingsStore(
                self.context.config.paths.base_dir / "private" / "baidu-translation.dpapi"
            ),
            # FullBridgeClient defaults to 120 s. Keep page work below that;
            # stdin queueing before dispatch is separate (see the testing note).
            timeout=BAIDU_REQUEST_TIMEOUT_SECONDS,
            total_timeout=BAIDU_PAGE_TIMEOUT_SECONDS,
        )

    @property
    def personal(self):
        from youth_research.application.personal_workbench import PersonalWorkbench
        cached = getattr(self,'_personal',None)
        if cached is None or cached.service is not self.service:
            if cached is not None:
                cached.close()
            self._personal = PersonalWorkbench(
                self.service, translation=self.translation,
                internal_translation=getattr(self, "internal_translation", None),
                authenticated=hasattr(self, "_active_session_id"),
            )
        return self._personal

    def _deliver_recovery(self, user_id, token):
        outbox = self.storage.root / "private" / "recovery_outbox"
        outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        from youth_research.application.translation_service import WindowsDpapiProtector

        notice = json.dumps({"user_id": user_id, "recovery_token": token}).encode()
        (outbox / f"{uuid4()}.dpapi").write_bytes(WindowsDpapiProtector().protect(notice))

    def _clear_actor_bridge(self, user_id=None):
        actor_bridge = getattr(self, "_actor_bridge", None)
        if actor_bridge is not None and (user_id is None or actor_bridge.service.user_id == user_id):
            self._actor_bridge = None
            actor_bridge.service.life_vault.lock()
            if actor_bridge._personal is not None:
                actor_bridge._personal.close()

    # Workflow inputs are the fields exposed by the attachment import operation.
    WORKFLOW_ATTACHMENT_FIELDS = frozenset({"source_path", "managed_copy", "category"})
    DIRECT_ATTACHMENT_FIELDS = WORKFLOW_ATTACHMENT_FIELDS | {"domain_scope", "notes"}

    def _authenticated_workbench(self, security, method, params, operation_id):
        from youth_research.application.auth_security_service import AuthSecurityService, AuthorizationError
        from youth_research.application.org_rbac_service import AuthorizationPolicy, SecurityAuditService
        from youth_research.application.resource_ownership import (
            IMPORT_PATH_FIELDS, OWNED_LIST_FIELDS, POLYMORPHIC_ENTITY_ACTIONS,
            bridge_owned_fields, require_owned, validate_import_paths,
        )

        token = params.pop("auth_token", None)
        asserted_actor = params.pop("actor_id", None)
        auth = AuthSecurityService(security.db)
        policy = AuthorizationPolicy(auth)
        with security.db.transaction() as conn:
            session, _, _ = auth._session(conn, token)
            conn.execute("UPDATE auth_device_sessions SET last_active_at=? WHERE id=?",
                         (auth.stamp(), session["id"]))
            actor = session["user_id"]
            if asserted_actor is not None and asserted_actor != actor:
                raise AuthorizationError()
            route = method.removeprefix("workbench/")
            action = params.get("action") if method == "workflow_execute" else route
            if not isinstance(action, str):
                raise AuthorizationError()
            life = route.startswith(("life_vault/", "finance/", "daily_review_", "point_", "reward_", "growth_"))
            payloads = (params, params.get("values"), params.get("params"), params.get("changes"))
            for values in payloads:
                if isinstance(values, dict):
                    for key in ("owner_id", "user_id", "target_user_id", "actor_id"):
                        owner = values.get(key)
                        if owner is not None and owner != actor:
                            raise AuthorizationError()
            params.pop("owner_id", None)
            params.pop("user_id", None)
            params.pop("target_user_id", None)
            policy.require_content(conn, actor, domain="life" if life else "research", owner_id=actor)
            cached = getattr(self, "_actor_bridge", None)
            vault = cached.service.life_vault if cached and cached._active_session_id == session["id"] else None
            if action == "add_attachment":
                workflow = method == "workflow_execute"
                values = params.get("values") if workflow else params
                allowed = self.WORKFLOW_ATTACHMENT_FIELDS if workflow else self.DIRECT_ATTACHMENT_FIELDS
                if (not isinstance(values, dict) or values.keys() - allowed
                        or not isinstance(values.get("source_path"), str) or not values["source_path"].strip()
                        or not isinstance(values.get("managed_copy", False), bool)
                        or any(value is not None and not isinstance(value, str)
                               for key, value in values.items() if key not in {"source_path", "managed_copy"})):
                    raise AuthorizationError()
            effective_route = params.get("kind") if route == "jobs/start" else route
            import_action = effective_route if route == "jobs/start" else action
            field = IMPORT_PATH_FIELDS.get(import_action) if isinstance(import_action, str) else None
            if field is not None:
                values = (params.get("params") if route == "jobs/start" else
                          params.get("values") if method == "workflow_execute" else params)
                if not isinstance(values, dict):
                    raise AuthorizationError()
                validate_import_paths(
                    conn, security.db, actor, values, field, authenticated=True, vault=vault,
                    allow_owned_managed_attachment=import_action in {"add_attachment", "add_entity_attachment"},
                    allow_owned_asset_snapshot=import_action in {
                        "create_research_asset", "assets/create", "assets/import", "assets/version", "assets/relocate",
                    },
                )
            targets = bridge_owned_fields(route, action, effective_route)
            for values in payloads:
                if not isinstance(values, dict):
                    continue
                item_key = values.get("item_key")
                if item_key is not None:
                    if not isinstance(item_key, str) or len(parts := item_key.split(":", 2)) != 3:
                        raise AuthorizationError()
                    require_owned(conn, actor, parts[1], parts[2], vault=vault, deleted=True)
                for key, entity_type in targets.items():
                    if key == "project_id" and action in {"add_advisor_communication", "update_advisor_item"}:
                        continue
                    target = values.get(key)
                    if target is not None and target != "":
                        require_owned(conn, actor, entity_type, target, vault=vault)
                for field, kind in OWNED_LIST_FIELDS.items():
                    identities = values.get(field)
                    if identities is not None:
                        if not isinstance(identities, list):
                            raise AuthorizationError()
                        for identity in identities:
                            require_owned(conn, actor, kind, identity, vault=vault)
                if action in POLYMORPHIC_ENTITY_ACTIONS:
                    kind, identity = values.get("entity_type"), values.get("entity_id")
                    encoded = values.get("entity")
                    if isinstance(encoded, str):
                        kind, _, identity = encoded.partition(":")
                    if action == "reader/set_visibility" and isinstance(kind, str):
                        kind = {"literature": "literature_item", "literature_items": "literature_item",
                                "note": "reading_note", "reading_notes": "reading_note",
                                "annotation": "pdf_annotation", "pdf_annotations": "pdf_annotation"}.get(kind, kind)
                    if kind is not None or identity is not None:
                        require_owned(conn, actor, kind, identity, vault=vault)
            if (method.startswith("profiles/") and method != "profiles/backup"
                    or method in {"user_profile/save", "hello"}
                    or route.startswith("backup/") and (route != "backup/settings" or params)
                    or route == "jobs/start" and str(params.get("kind", "")).startswith("backup/")
                    or action in {"create_backup", "restore_backup", "validate_backup", "configure_startup"}
                    or action in AUTHENTICATED_SYSTEM_ACTIONS):
                raise AuthorizationError()
            export_route = params.get("kind") if route == "jobs/start" else route
            if export_route in {
                "profiles/backup", "research/export_package", "export_finance",
                "reader/bibliography", "reader/export_notes", "reader/export_pdf", "data/export_portable_bundle",
            } or method == "workflow_execute" and action == "export_module":
                auth.consume_reauth(conn, session, params.pop("reauth_token", None), export_route)
            session_id = session["id"]

        scoped = getattr(self, "_actor_bridge", None)
        if scoped is None or scoped._active_session_id != session_id:
            self._clear_actor_bridge()
            scoped = copy(self)
            scoped.service = WorkbenchUiService(
                security.db, actor, self.service.paths, archive_primary_user_id=self.service.user_id)
            scoped._personal = None
            scoped._actor_bridge = None
            scoped._active_session_id = session_id
            self._actor_bridge = scoped
        if method == "profiles/backup":
            if params.get("confirmed") is not True or params.keys() - {"confirmed", "scope"}:
                raise ValidationError("请确认创建当前存档备份")
            if params.get("scope") not in {None, "research"}:
                raise AuthorizationError()
            return scoped.personal.export_portable_bundle()
        if route == "jobs/cancel":
            with security.db.transaction() as conn:
                auth._session(conn, token)
                result = scoped._dispatch_workbench(method, params, operation_id)
                SecurityAuditService(auth, policy).record(
                    conn, actor_id=actor, action=method, target_id=params["job_id"], request_id=operation_id,
                )
                return result
        audit_action = {"record_submission_round": "submission", "research/pre_submission_check": "submission",
                        "pre_submission_check": "submission", "add_advisor_communication": "review",
                        "update_advisor_item": "review", "export_module": "export_module"}.get(action)
        if audit_action:
            values = params.get("values") if method == "workflow_execute" else params
            with security.db.transaction() as conn:
                auth._session(conn, token)
                result = scoped._dispatch_workbench(method, params, operation_id)
                auth._audit(conn, actor, audit_action, operation_id,
                            paper_id=values.get("paper_id") if audit_action == "submission" else None,
                            advisor_item_id=(values.get("advisor_item_id") or values.get("item_id"))
                            if audit_action == "review" else None)
                return result
        return scoped._dispatch_workbench(method, params, operation_id)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        params = dict(params)
        operation_id = params.pop("_operation_id", None)
        token = params.pop("_archive_token", None)
        if method != "session/current" and token is not None and token != getattr(self, "session_token", None):
            raise ValueError("存档已切换，旧页面的操作已拒绝，请重新打开页面")
        from youth_research.application.auth_security_service import AuthorizationError
        from youth_research.application.security_bridge import SecurityBridge

        manager = getattr(self.service, "connection_manager", None)
        archive_id = getattr(getattr(self, "storage", None), "profile_id", None)
        def vault_for_session(session_id):
            cached = getattr(self, "_actor_bridge", None)
            if cached and cached._active_session_id == session_id:
                return cached.service.life_vault
            return None

        security = (SecurityBridge(manager, archive_id or manager.path_string, getattr(self, "recovery_delivery", None),
                                   archive_root=getattr(getattr(self, "storage", None), "root", None),
                                   evict_actor=self._clear_actor_bridge, vault_for_session=vault_for_session)
                    if manager is not None else None)
        if method in {"auth/offline", "auth/offline_enter"} and not params:
            profile_id = self._offline_profile_id()
            if profile_id is None:
                raise AuthorizationError()
            return self.open_profile(profile_id, require_local=True)
        if method in SecurityBridge.ALIASES or method.startswith(("auth/", "admin/", "org/", "audit/", "content/", "storage/", "collab/", "submission/", "archive/", "life_sync/", "ops/", "migration/")):
            if security is None:
                raise AuthorizationError()
            return security.dispatch(method, params, operation_id or str(uuid4()))
        if security is not None and security.authenticated_mode():
            if method == "session/current" and not params:
                return self.current_session()
            request_id = operation_id or str(uuid4())
            try:
                return self._authenticated_workbench(security, method, dict(params), request_id)
            except (ValidationError, ValueError, NotFoundError, TypeError, KeyError):
                from youth_research.application.auth_security_service import AuthSecurityService

                AuthSecurityService(security.db).audit_route_rejection(
                    params.get("auth_token"), method, params, request_id)
                raise AuthorizationError() from None
        if params.keys() & {"actor_id", "auth_token"}:
            raise AuthorizationError()
        return self._dispatch_workbench(method, params, operation_id)

    def _dispatch_workbench(self, method, params, operation_id):
        if method.startswith("finance/") and hasattr(self, "_active_session_id"):
            method = "workbench/" + method
        if method.startswith("life_vault/"):
            vault = self.service.life_vault
            handlers = {
                "status": vault.status, "enable": vault.enable, "unlock": vault.unlock,
                "retry_cleanup": vault.retry_cleanup,
                "lock": vault.lock, "settings": vault.update_settings,
                "change_passphrase": vault.change_passphrase,
                "backup": vault.create_life_backup, "restore": vault.restore_life_backup,
            }
            action = method.removeprefix("life_vault/")
            if action not in handlers:
                raise ValueError("Unsupported life vault action")
            if action in {"backup", "restore"} and params.get("confirmed") is not True:
                raise ValueError("Confirm the life vault backup or restore")
            result = handlers[action](**params)
            return vault.status() if action == "lock" else result
        life_method = (
            method.startswith(("finance/", "workbench/finance/", "daily_review_", "point_", "reward_"))
            or method in {"growth_snapshot", "add_growth_goal", "update_growth_goal", "upsert_daily_state",
                          "create_or_complete_today_review", "save_structured_review", "review_search_target",
                          "redeem_reward", "export_finance", "create_task_from_growth_goal"}
        )
        if life_method:
            self.service.life_vault.require_unlocked()
        route = method.removeprefix("workbench/")
        if route in {
            "rename_tag", "update_tag", "open_attachment", "verify_attachment", "set_entity_tags",
            "complete_deadline", "complete_paper_deadline", "link_advisor_project", "link_advisor_paper",
            "add_entity_attachment",
        }:
            return getattr(self.service, route)(**params)
        if route == "add_attachment":
            return self.service.add_attachment(**{**params, "source_path": Path(params["source_path"])})
        if method in {"research/export_package", "reader/bibliography", "reader/export_notes",
                      "reader/export_pdf", "data/export_portable_bundle"}:
            method = "workbench/" + method
        if method.startswith('workbench/'):
            from youth_research.application.personal_workbench import RESEARCH_FINANCE_MUTATIONS

            route = method.removeprefix('workbench/')
            if operation_id is not None and route in RESEARCH_FINANCE_MUTATIONS:
                return self.personal.once(operation_id, route, params,
                                          lambda: self.personal.dispatch(route, dict(params)))
            wb_params = {**params, "_operation_id": operation_id} if operation_id is not None else params
            return self.personal.dispatch(method.removeprefix('workbench/'), wb_params)
        if method == "export_finance":
            output = params.get("output_path")
            if not output:
                raise ValidationError("请选择财务导出路径")
            return {"path": str(self.service.export_finance(Path(output)))}
        if method == "profiles/backup":
            scope = params.get("scope")
            if scope not in (None, "research", "full_legacy"):
                raise ValidationError("Invalid backup scope")
            if params.get("confirmed") is not True or params.keys() - {"confirmed", "scope"}:
                raise ValueError("请确认创建当前存档备份")
            return {"path": str(self.service.create_backup(scope=scope))}
        if operation_id and (method in {'save_literature_note','create_project','create_experiment','create_paper'} or
            (method=='workflow_execute' and str(params.get('action','')).startswith(('record_','create_account','create_or_update_budget','adjust_','update_finance','set_savings','create_savings','update_savings','delete_savings','delete_finance')))):
            return self.personal.once(operation_id,method,params,lambda:self._dispatch_workbench(method,params,None))
        if method == "session/current":
            if params:
                raise ValueError("身份查询不接受额外参数")
            self.personal  # Start periodic backup checks for this archive.
            return self.current_session()
        if method == "user_profile/save":
            return LocalIdentity(self.service).save(params)
        if method == "profiles/list":
            if params:
                raise ValueError("存档列表不接受额外参数")
            return {"items": self.catalog.list() if self.catalog else [self.storage.summary()],
                    "can_manage": self.catalog is not None}
        if method in {"profiles/create", "profiles/import", "profiles/open"}:
            if self.catalog is None:
                raise ValueError("当前由外部数据目录启动，仅限当前存档；请正常启动软件后管理存档")
            if method == "profiles/create":
                if set(params) != {"name", "kind"}:
                    raise ValueError("存档参数无效")
                profile = self.catalog.create(params["name"], params["kind"])
                from youth_research.config.logging_config import configure_logging
                try:
                    bootstrap_app(profile.root)
                finally:
                    configure_logging(self.context.config)
                return profile.summary()
            if method == "profiles/import":
                if set(params) != {"path"}:
                    raise ValueError("请选择一个已有存档目录")
                return self.catalog.import_existing(params["path"]).summary()
            if set(params) != {"profile_id", "expected_profile_id", "confirmed"} or params["confirmed"] is not True:
                raise ValueError("切换存档需要明确确认")
            if params["expected_profile_id"] != self.storage.profile_id:
                raise ValueError("当前存档已变化，请重新确认")
            return self.open_profile(params["profile_id"])
        if method in {"daily_review_snapshot", "daily_review_save", "daily_review_module_snapshot", "daily_review_unlock"}:
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            reviews = DailyReviewWorkbench(self.service)
            handlers = {
                "daily_review_snapshot": reviews.snapshot,
                "daily_review_save": reviews.save,
                "daily_review_module_snapshot": reviews.module_snapshot,
                "daily_review_unlock": reviews.unlock,
            }
            return handlers[method](**params)
        if method in {"translation_settings", "translation_settings/get", "translation_settings_get"}:
            if params:
                raise TranslationError("invalid_params")
            return self.translation.get_settings()
        if method in {"translation_settings/save", "translation_settings_save"}:
            return self.translation.save_settings(params)
        if method in {"translation_settings/test", "translation_settings_test"}:
            if not isinstance(params, dict):
                raise TranslationError("invalid_params")
            return self.translation.test_connection(
                confirmed=params.get("confirmed") is True,
                values={key: value for key, value in params.items() if key != "confirmed"},
            )
        if method == 'workflow_snapshot':
            return WorkflowService(self.service).snapshot(str(params['section']))
        if method in {"delete_tag", "undo_last_operation"}:
            return getattr(self.service, method)(**params)
        if method == 'workflow_execute':
            action = str(params['action'])
            result = WorkflowService(self.service).execute(action, dict(params.get('values') or {}),
                                                           confirmed=params.get('confirmed') is True)
            if action == 'restore_backup':
                self.service.life_vault.lock()
                self.context = bootstrap_app(self.context.config.paths.base_dir)
                self.service = WorkbenchUiService.from_context(self.context)
            return result
        if method == 'start_reminders':
            if getattr(self, "storage", None) is not None and self.storage.kind != "formal":
                return {"process_id": None, "disabled_reason": "测试/演示存档不启动系统提醒"}
            from youth_research.reminder_service.runtime import start_reminder_worker
            return {'process_id': start_reminder_worker(self.context.config.paths.database_path)}
        if method == 'choose_path':
            from PySide6.QtWidgets import QApplication, QFileDialog
            app = QApplication.instance() or QApplication([])
            if params.get('multiple'):
                paths, _ = QFileDialog.getOpenFileNames(None, '选择文件', '', str(params.get('filter') or '所有文件 (*)'))
                return {'paths': paths}
            if params.get('directory'):
                return {'path': QFileDialog.getExistingDirectory(None, '选择已有存档根目录')}
            if params.get('save'):
                path, _ = QFileDialog.getSaveFileName(None, '导出数据', str(params.get('name') or 'DWS导出.xlsx'), str(params.get('filter') or '所有文件 (*);;Excel (*.xlsx);;CSV (*.csv)'))
            else:
                path, _ = QFileDialog.getOpenFileName(None, '选择文件', '', str(params.get('filter') or '所有文件 (*);;PDF (*.pdf);;备份 (*.zip)'))
            return {'path': path}
        if method == "version/baseline":
            schema = MigrationRunner(self.service.connection_manager).current_schema_version()
            return {
                "app_version": __version__,
                "release_name": RELEASE_NAME,
                "build_number": BUILD_NUMBER,
                "schema_version": schema,
                "expected_schema_version": EXPECTED_SCHEMA_VERSION,
                "channel": UPDATE_CHANNEL,
                "min_upgrade_version": MIN_UPGRADE_VERSION,
                "version_consistent": schema == EXPECTED_SCHEMA_VERSION,
            }
        if method == "hello":
            return {
                "application": self.context.config.display_name,
                **self.dispatch("version/baseline", {}),
                "user_id": self.context.database.default_user_id,
            }
        if method == "home_snapshot":
            snapshot = self.service.dashboard()
            tasks = self.service.list_tasks(limit=80)
            if snapshot.life_vault_locked:
                private = self.service._life_private_entities()
                tasks = [row for row in tasks if ("task", row["id"]) not in private]
            return {
                "dashboard": snapshot,
                "projects": self.service.list_projects(limit=8),
                "advisor_items": self.service.list_advisor_items(limit=8),
                "reviews": [] if snapshot.life_vault_locked else self.service.list_reviews(limit=8),
                "life_vault": snapshot.life_vault,
                "life_vault_locked": snapshot.life_vault_locked,
                "today_review": snapshot.today_review,
                "tasks": tasks,
                "visible_cards": self.service.get_setting("home.visible_cards"),
                "custom_countdowns": self.service.custom_countdowns(),
                "user_profile": LocalIdentity(self.service).current(),
            }
        if method == "countdowns/list":
            if params:
                raise ValueError("倒计时列表不接受额外参数")
            return {"items": self.service.custom_countdowns()}
        if method == "countdowns/save":
            if set(params) - {"title", "target_date", "countdown_id"}:
                raise ValueError("倒计时参数无效")
            target = params.get("target_date")
            if not isinstance(target, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", target):
                raise ValueError("目标日期需为 YYYY-MM-DD")
            return {"countdown_id": self.service.save_custom_countdown(
                title=params.get("title"), due_at=target, countdown_id=params.get("countdown_id"),
            )}
        if method == "countdowns/delete":
            if set(params) != {"countdown_id", "confirmed"} or params["confirmed"] is not True:
                raise ValueError("删除倒计时前请确认")
            self.service.delete_custom_countdown(params["countdown_id"])
            return {"deleted": True}
        if method == "dashboard":
            return self.service.dashboard()

        if method == "list_tasks":
            return self.service.list_tasks(
                limit=_optional_int(params.get("limit")),
                due_from=_str_or_none(params.get("due_from")),
                due_to=_str_or_none(params.get("due_to")),
            )
        if method == "list_task_statuses":
            return self.service.list_task_statuses()
        if method == "create_task":
            allowed = {
                "title", "status_code", "due_at", "priority", "risk_level", "description",
                "planned_start_at", "source_type", "parent_task_id", "reminder_offsets",
                "recurrence_frequency", "domain_scope",
            }
            payload = {key: value for key, value in params.items() if key in allowed}
            return {"task_id": self.service.create_task(**payload)}
        if method == "update_task":
            self.service.update_task(
                str(params["task_id"]),
                title=str(params.get("title") or ""),
                description=_str_or_none(params.get("description")),
                planned_start_at=_str_or_none(params.get("planned_start_at")),
                due_at=_str_or_none(params.get("due_at")),
                priority=str(params.get("priority") or "medium"),
                risk_level=str(params.get("risk_level") or "normal"),
                status_code=str(params.get("status_code") or "not_started"),
                parent_task_id=_str_or_none(params.get("parent_task_id")),
                reminder_offsets=params.get("reminder_offsets"),
                recurrence_frequency=_str_or_none(params.get("recurrence_frequency")),
            )
            return {"task_id": str(params["task_id"]), "updated": True}
        if method == "tasks/batch_shift_day":
            return {"updated": self.service.batch_tasks(
                "postpone", params.get("task_ids"), shift_day=True
            )}
        if method == "tasks/batch":
            return {"updated": self.service.batch_tasks(
                params.get("action"), params.get("task_ids"), params.get("new_due_at")
            )}
        if method == "literature/batch_update":
            return {"updated": self.service.batch_update_literature(
                params.get("literature_ids"), params.get("read_status"), params.get("add_tags")
            )}
        if method == "complete_task":
            task_id = str(params["task_id"])
            self.service.complete_task(task_id, summary=str(params.get("summary") or "Flutter 计划完成"))
            return {"task_id": task_id, "completed": True}
        if method == "reopen_task":
            return self.service.reopen_task(
                str(params.get("task_id") or ""), str(params.get("reason") or "撤销任务完成")
            )
        if method == "postpone_task":
            return self.service.postpone_task(
                str(params["task_id"]),
                new_due_at=str(params["new_due_at"]),
                reason=str(params.get("reason") or "Flutter 调整计划时间"),
            )
        if method == "mark_task_failed":
            task_id = str(params["task_id"])
            self.service.mark_task_failed(task_id, str(params.get("reason") or "计划未完成"))
            return {"task_id": task_id, "failed": True}

        if method == "delete_task":
            task_id = str(params["task_id"])
            self.service.soft_delete_task(
                task_id,
                delete_linked_event=bool(params.get("delete_linked_event", False)),
            )
            return {"task_id": task_id, "deleted": True}
        if method == "list_projects":
            return self.service.list_projects(limit=_optional_int(params.get("limit")))
        if method == "list_literature":
            return self.service.list_literature(
                status=_str_or_none(params.get("status")),
                project_id=_str_or_none(params.get("project_id")),
                limit=int(params.get("limit") or 200),
                include_private=params.get("include_private") is not False,
            )
        if method == "open_literature_document":
            return self.service.open_literature_document(
                literature_id=str(params["literature_id"]),
                project_id=_str_or_none(params.get("project_id")),
            )
        if method == "save_literature_reader_state":
            return {"session_id": self.service.save_literature_reader_state(
                literature_id=str(params["literature_id"]),
                page_index=int(params.get("page_index") or 0),
                zoom_factor=float(params.get("zoom_factor") or 1.0),
                reading_mode=str(params.get("reading_mode") or "continuous"),
                project_id=_str_or_none(params.get("project_id")),
                session_id=_str_or_none(params.get("session_id")),
            )}
        if method == "list_literature_annotations":
            return self.service.list_literature_annotations(
                literature_id=str(params["literature_id"]),
                project_id=_str_or_none(params.get("project_id")),
                include_private=params.get("include_private") is not False,
                include_other_projects=params.get("include_other_projects") is True,
            )
        if method == "create_literature_annotation":
            return {"annotation_id": self.service.create_literature_annotation(
                literature_id=str(params["literature_id"]),
                annotation_type=str(params.get("annotation_type") or "highlight"),
                page_index=int(params.get("page_index") or 0),
                scope=str(params.get("scope") or "global"),
                project_id=_str_or_none(params.get("project_id")),
                literature_file_id=_str_or_none(params.get("literature_file_id")),
                page_label=_str_or_none(params.get("page_label")),
                selected_text=_str_or_none(params.get("selected_text")),
                comment_text=_str_or_none(params.get("comment_text")),
                color_hex=_str_or_none(params.get("color_hex")),
                tags=params.get("tags") or (),
                anchor=params.get("anchor") or {},
            )}
        if method == "delete_literature_annotation":
            self.service.delete_literature_annotation(
                annotation_id=str(params["annotation_id"]),
            )
            return {"deleted": True}
        if method == "list_literature_notes":
            return self.service.list_literature_notes(
                literature_id=str(params["literature_id"]),
                project_id=_str_or_none(params.get("project_id")),
                include_private=params.get("include_private") is not False,
                include_other_projects=params.get("include_other_projects") is True,
            )
        if method == "save_literature_note":
            return {"note_id": self.service.save_literature_note(
                literature_id=str(params["literature_id"]),
                title=str(params.get("title") or "阅读笔记"),
                markdown_text=str(params.get("markdown_text") or ""),
                note_type=str(params.get("note_type") or "excerpt"),
                project_id=_str_or_none(params.get("project_id")),
                plain_text=_str_or_none(params.get("plain_text")),
                note_id=_str_or_none(params.get("note_id")),
                fields=params.get("fields"),
                domain_scope=params.get("domain_scope"),
                source=params.get("source"),
                source_type=params.get("source_type"),
            )}
        if method == "link_literature_project":
            return {"link_id": self.service.link_literature_project(
                literature_id=str(params["literature_id"]),
                project_id=str(params["project_id"]),
            )}
        if method == "research_progress_snapshot":
            return self.service.research_progress_snapshot(
                limit=_optional_int(params.get("limit"))
            )
        if method == "create_project":
            return {"project_id": self.service.create_project(
                name=str(params.get("name") or ""),
                idea=_str_or_none(params.get("idea")),
                scientific_questions=_str_or_none(params.get("scientific_questions")),
                objectives=_str_or_none(params.get("objectives")),
                technical_route=_str_or_none(params.get("technical_route")),
                status=str(params.get("status") or "planning"),
            )}
        if method == "update_project":
            self.service.update_project(str(params["project_id"]), dict(params.get("changes") or {}))
            return {"project_id": str(params["project_id"]), "updated": True}
        if method == "project_detail":
            project_id = str(params["project_id"])
            return {
                "assets": self.service.list_project_assets(project_id, limit=200),
                "experiments": self.service.list_project_experiments(project_id, limit=200),
                "links": self.service.project_links(project_id),
            }
        if method == "create_research_asset":
            controls = {key: params[key] for key in (
                "secondary_type", "ownership", "visibility_level", "confidentiality_level",
                "data_classification", "license_info", "classification_reason",
                "type_metadata", "na_reasons", "paper_id", "task_id", "advisor_item_id",
            ) if key in params}
            return {"asset_id": self.service.create_research_asset(
                project_id=str(params["project_id"]),
                name=str(params.get("name") or ""),
                asset_type=str(params.get("asset_type") or "other"),
                external_url=_str_or_none(params.get("external_url")),
                source_path=_str_or_none(params.get("source_path")),
                managed_copy=bool(params.get("managed_copy")),
                description=_str_or_none(params.get("description")),
                **controls,
            )}
        if method == "create_experiment":
            return {"experiment_id": self.service.create_experiment(
                project_id=str(params["project_id"]),
                name=str(params.get("name") or ""),
                status=str(params.get("status") or "planned"),
                result_summary=_str_or_none(params.get("result_summary")),
                paper_id=_str_or_none(params.get("paper_id")),
                task_id=_str_or_none(params.get("task_id")),
            )}
        if method == "update_experiment":
            self.service.update_experiment(str(params["experiment_id"]), dict(params.get("changes") or {}))
            return {"experiment_id": str(params["experiment_id"]), "updated": True}
        if method == "list_research_assets":
            return self.service.list_research_assets(limit=_optional_int(params.get("limit")))

        if method == "list_papers":
            return self.service.list_papers(limit=_optional_int(params.get("limit")))
        if method == "create_paper":
            return {"paper_id": self.service.create_paper(
                title=str(params.get("title") or ""),
                working_title=_str_or_none(params.get("working_title")),
                target_journal=_str_or_none(params.get("target_journal")),
            )}
        if method == "update_paper":
            self.service.update_paper(str(params["paper_id"]), dict(params.get("changes") or {}))
            return {"paper_id": str(params["paper_id"]), "updated": True}
        if method == "paper_detail":
            paper_id = str(params["paper_id"])
            return {
                "modules": self.service.list_paper_modules(paper_id),
                "deadlines": self.service.list_paper_deadlines(paper_id),
                "rounds": self.service.list_paper_submission_rounds(paper_id),
                "history": self.service.list_paper_status_history(paper_id),
                "links": self.service.paper_links(paper_id),
            }
        if method == "change_paper_status":
            self.service.change_paper_status(
                str(params["paper_id"]),
                str(params.get("new_status") or "draft"),
                _str_or_none(params.get("note")),
            )
            return {"paper_id": str(params["paper_id"]), "updated": True}
        if method == "update_paper_module":
            self.service.update_paper_module(
                str(params["paper_id"]),
                str(params.get("module_type") or "other"),
                str(params.get("status") or "not_started"),
                _str_or_none(params.get("notes")),
            )
            return {"paper_id": str(params["paper_id"]), "updated": True}
        if method == "complete_paper_deadline":
            self.service.complete_paper_deadline(str(params["deadline_id"]))
            return {"deadline_id": str(params["deadline_id"]), "completed": True}

        if method == "list_advisor_items":
            return self.service.list_advisor_items(limit=_optional_int(params.get("limit")))
        if method == "list_advisor_item_types":
            return self.service.list_advisor_item_types()
        if method == "create_advisor_item":
            return {"advisor_item_id": self.service.create_advisor_item(
                title=str(params.get("title") or ""),
                item_type_code=str(params.get("item_type_code") or "task_assignment"),
                advisor_name=_str_or_none(params.get("advisor_name")),
                source_channel=_str_or_none(params.get("source_channel")),
                original_content=_str_or_none(params.get("original_content")),
                context_text=_str_or_none(params.get("context_text")),
                report_at=_str_or_none(params.get("report_at")),
                status=str(params.get("status") or "open"),
                reply_status=_str_or_none(params.get("reply_status")),
            )}
        if method == "update_advisor_item":
            self.service.update_advisor_item(str(params["advisor_item_id"]), dict(params.get("changes") or {}))
            return {"advisor_item_id": str(params["advisor_item_id"]), "updated": True}
        if method == "advisor_detail":
            item_id = str(params["advisor_item_id"])
            return {
                "communications": self.service.list_advisor_communications(item_id),
                "links": self.service.advisor_links(item_id),
            }
        if method == "add_advisor_communication":
            return {"communication_id": self.service.add_advisor_communication(
                advisor_item_id=str(params["advisor_item_id"]),
                direction=str(params.get("direction") or "outgoing"),
                content=str(params.get("content") or ""),
                channel=_str_or_none(params.get("channel")),
            )}

        if method == "growth_snapshot":
            today = date.today().isoformat()
            return {
                "goals": self.service.growth_goals(),
                "daily_states": self.service.list_daily_states(limit=int(params.get("limit") or 30)),
                "reviews": self.service.list_reviews(limit=int(params.get("review_limit") or 30)),
                "today_state": self.service.daily_state(today),
                "today_review": self.service.review_for_period("daily", today, today),
            }
        if method == "add_growth_goal":
            return {"goal_id": self.service.add_growth_goal(
                title=str(params.get("title") or ""),
                dimension=str(params.get("dimension") or "科研能力"),
                horizon=str(params.get("horizon") or "近期"),
                target_date=_str_or_none(params.get("target_date")),
                success_metric=_str_or_none(params.get("success_metric")),
                next_action=_str_or_none(params.get("next_action")),
            )}
        if method == "update_growth_goal":
            self.service.update_growth_goal(str(params["goal_id"]), dict(params.get("changes") or {}))
            return {"goal_id": str(params["goal_id"]), "updated": True}
        if method == "upsert_daily_state":
            return {"state_id": self.service.upsert_daily_state(
                mental=int(params.get("mental") or 3),
                physical=int(params.get("physical") or 3),
                sleep=int(params.get("sleep") or 3),
                exercised=bool(params.get("exercised")),
                notes=_str_or_none(params.get("notes")),
            )}
        if method == "create_or_complete_today_review":
            return {"review_id": self.service.create_or_complete_today_review(
                completed=bool(params.get("completed")),
                note=_str_or_none(params.get("note")),
            )}
        if method == "save_structured_review":
            return {"review_id": self.service.save_structured_review(
                period_type=str(params.get("period_type") or "daily"),
                period_start=str(params.get("period_start") or date.today().isoformat()),
                period_end=str(params.get("period_end") or date.today().isoformat()),
                answers=dict(params.get("answers") or {}),
                selected_metric_keys=list(params.get("selected_metric_keys") or []),
                complete=bool(params.get("complete")),
                template_id=_str_or_none(params.get("template_id")),
            )}

        if method == "settings_snapshot":
            keys = [
                "home.visible_cards", "home.custom_countdowns", "growth.goals",
                "appearance.theme", "appearance.density", "reader.panel_width", "notifications.enabled",
                "privacy.ai_network_enabled",
            ]
            return {key: self.service.get_setting(key) for key in keys}
        if method == "set_setting":
            # Translation credentials must never enter the generic settings DB/export.
            if str(params["key"]).lower().startswith(("translation", "baidu")):
                raise TranslationError("invalid_settings")
            self.service.set_setting(str(params["key"]), params.get("value"))
            return {"key": str(params["key"]), "updated": True}
        if method == "service_status":
            return self.service.service_status()
        if method == "home_card_keys":
            return {"keys": self.service.home_card_keys()}
        if method == "save_home_card_keys":
            self.service.save_home_card_keys([str(item) for item in params.get("keys") or []])
            return {"updated": True}

        if method == "point_summary":
            return self.service.point_account_summary()
        if method == "review_search_target":
            return {"period_start": self.service.review_search_date(str(params.get("review_id") or ""))}
        if method == "reward_categories":
            return self.service.list_reward_categories()
        if method == "reward_items/create":
            with self.service.connection_manager.transaction() as connection:
                identity = self.service.points.create_reward_item(
                    user_id=self.service.user_id,
                    name=params.get("name", ""),
                    cost_points=params.get("cost_points"),
                    category_id=_str_or_none(params.get("category_id")),
                    description=_str_or_none(params.get("description")),
                )
                item = self.service.points.get_reward_item(
                    connection, self.service.user_id, identity,
                )
                return {"reward_item_id": identity, "item": item}
        if method == "reward_items/toggle":
            self.service.points.toggle_reward_item(
                user_id=self.service.user_id,
                reward_item_id=str(params.get("reward_item_id") or ""),
                enabled=params.get("enabled"),
            )
            return {"updated": True}
        if method == "reward_items/delete":
            self.service.points.delete_reward_item(
                user_id=self.service.user_id,
                reward_item_id=str(params.get("reward_item_id") or ""),
            )
            return {"deleted": True}
        if method == "point_shop":
            summary = self.service.point_account_summary()
            return {
                "summary": {**_jsonable(summary), "available_display": summary.available_display},
                "items": self.service.list_reward_items(),
                "categories": self.service.list_reward_categories(),
                "redemptions": self.service.list_reward_redemptions(limit=30),
            }
        if method == "redeem_reward":
            return {"redemption_id": self.service.redeem_reward(str(params["reward_item_id"]))}

        if method == "notifications/list":
            return self.service.list_in_app_notifications(params.get("limit", 50))
        if method == "notifications/dismiss":
            return self.service.dismiss_in_app_notification(str(params.get("reminder_id") or ""))
        if method == "ai_providers/list":
            return {"items": self.service.advisor.list_provider_configs(self.service.user_id)}
        if method == "ai_providers/save":
            return self.service.advisor.save_provider_config(
                self.service.user_id,
                provider_config_id=_str_or_none(params.get("provider_config_id")),
                provider_type=str(params.get("provider_type") or ""),
                name=str(params.get("name") or ""),
                model_name=str(params.get("model_name") or ""),
                base_url=None if params.get("base_url") is None else str(params["base_url"]),
                api_key=None if params.get("api_key") is None else str(params["api_key"]),
                timeout_seconds=params.get("timeout_seconds", 60),
                is_default=params.get("is_default") is True,
                is_enabled=params.get("is_enabled", True) is True,
            )
        if method == "ai_providers/delete":
            self.service.advisor.delete_provider_config(
                self.service.user_id, str(params.get("provider_config_id") or ""),
            )
            return {"deleted": True}
        if method == "ai_request":
            confirmed = params.get("confirmed") is True
            if confirmed and self.service.get_setting("privacy.ai_network_enabled") is not True:
                raise ValidationError("请先在“设置与偏好 → 提醒与隐私”中开启允许 AI 网络调用")
            contexts = [
                AiContextItem(
                    entity_type=str(item.get("entity_type") or "manual"),
                    entity_id=_str_or_none(item.get("entity_id")),
                    title=str(item.get("title") or "上下文"),
                    content=str(item.get("content") or ""),
                )
                for item in params.get("context_items") or []
                if isinstance(item, dict)
            ]
            result = self.service.advisor.run_ai_request(
                user_id=self.service.user_id,
                provider_config_id=_str_or_none(params.get("provider_config_id")),
                feature_type=str(params.get("feature_type") or "research_advice"),
                prompt_text=str(params.get("prompt_text") or ""),
                context_items=contexts,
                confirmed=confirmed,
                save_record=confirmed and params.get("save_record", True) is True,
            )
            response = _jsonable(result)
            for field in ("prompt_text", "selected_context_json", "request_params_json"):
                response["preview"].pop(field, None)
            return response
        if method == "literature_translate":
            if not isinstance(params, dict) or set(params) - {
                "selected_text", "literature_id", "target", "target_language", "confirmed"
            }:
                raise TranslationError("invalid_params")
            if "target" in params and "target_language" in params:
                raise TranslationError("invalid_params")
            literature_id = _str_or_none(params.get("literature_id"))
            if not literature_id or not literature_id.strip():
                raise ValueError("翻译请求缺少文献标识")
            item = self.personal.reader.get_literature(literature_id=literature_id)["item"]
            if item["confidentiality_level"] == "confidential":
                from youth_research.application.full_translation_service import CONFIDENTIAL
                raise ValueError(CONFIDENTIAL)
            target = params.get("target", params.get("target_language"))
            if isinstance(target, str):
                target = {"简体中文": "zh", "繁體中文": "cht", "繁体中文": "cht", "英语": "en"}.get(target, target)
            return self.translation.translate(
                params.get("selected_text"),
                confirmed=params.get("confirmed") is True,
                target=target,
            )
        if method == "search":
            return self.service.search(str(params.get("query") or ""), limit=int(params.get("limit") or 30))
        raise ValueError(f"Unsupported bridge method: {method}")

    def _offline_profile_id(self):
        if self.catalog is None:
            return None
        override = os.environ.get("YOUTH_RESEARCH_OFFLINE_PROFILE_ID")
        for item in self.catalog.list():
            profile_id = item["profile_id"]
            if not item.get("available") or profile_id == self.storage.profile_id:
                continue
            if override and profile_id != override:
                continue
            database = Path(item["data_dir"]) / "database" / "youth_research.db"
            try:
                with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='org_settings'").fetchone():
                        row = conn.execute("SELECT value FROM org_settings WHERE key='auth_mode'").fetchone()
                        if row and row[0] == "authenticated":
                            continue
                    return profile_id
            except sqlite3.Error:
                continue
        return None

    def current_session(self) -> dict:
        from youth_research.application.security_bridge import SecurityBridge

        manager = self.service.connection_manager
        if SecurityBridge(manager, manager.path_string).authenticated_mode():
            return {"auth_mode": "authenticated", "session_token": self.session_token,
                    "offline_available": self._offline_profile_id() is not None,
                    "primary_user_id": self.service.user_id,
                    "storage": {"data_dir": str(self.storage.root), "profile_id": self.storage.profile_id}}
        return {"auth_mode": "local", "storage": self.storage.summary(), "user": LocalIdentity(self.service).current(),
                "session_token": self.session_token, "can_manage": self.catalog is not None,
                "source": "catalog" if self.catalog else "external_override", "backend_pid": os.getpid()}

    def open_profile(self, profile_id: str, *, require_local=False) -> dict:
        from youth_research.config.logging_config import configure_logging
        from youth_research.reminder_service.runtime import stop_reminder_worker, worker_is_running, start_reminder_worker
        from youth_research.application.auth_security_service import AuthorizationError
        from youth_research.application.security_bridge import SecurityBridge
        target = self.catalog.get(profile_id)
        if target.profile_id == self.storage.profile_id:
            current = self.current_session()
            if require_local and current["auth_mode"] != "local":
                raise AuthorizationError()
            return current
        old_context = self.context
        old_database = old_context.config.paths.database_path
        was_running = worker_is_running(old_database)
        stopped = False
        try:
            # Construct and validate everything before publishing the new context.
            context = bootstrap_app(target.root)
            service = WorkbenchUiService.from_context(context)
            manager = service.connection_manager
            if require_local and SecurityBridge(manager, manager.path_string).authenticated_mode():
                raise AuthorizationError()
            translation = TranslationService(EncryptedTranslationSettingsStore(target.root / "private" / "baidu-translation.dpapi"),
                                             timeout=BAIDU_REQUEST_TIMEOUT_SECONDS, total_timeout=BAIDU_PAGE_TIMEOUT_SECONDS)
            if was_running:
                stop_reminder_worker(old_database)
                stopped = True
            self.catalog.remember(target)
        except Exception:
            configure_logging(old_context.config)
            if stopped and was_running:
                start_reminder_worker(old_database)
            raise
        self._clear_actor_bridge()
        self.service.life_vault.lock()
        if self._personal is not None:
            self._personal.close()
            self._personal = None
        self.context, self.service, self.translation, self.storage = context, service, translation, target
        self.session_token = str(uuid4())
        return self.current_session()


def main() -> int:
    from youth_research.application.auth_security_service import AuthorizationError

    try:
        bridge = Bridge()
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1
    try:
        for raw_line in sys.stdin:
            line = raw_line.lstrip("\ufeff").strip()
            if not line:
                continue
            request_id: Any = None
            try:
                request = json.loads(line)
                request_id = request.get("id")
                method = str(request.get("method") or "")
                params = request.get("params") or {}
                if not isinstance(params, dict):
                    raise ValueError("params must be an object")
                response = {"id": request_id, "ok": True, "result": _jsonable(bridge.dispatch(method, params))}
            except AuthorizationError as exc:
                response = {"id": request_id, "ok": False, "error": {
                    "type": "AuthorizationError", "code": "authorization_denied", "message": str(exc),
                }}
            except TranslationError as exc:
                # No traceback: chained transport/storage exceptions may contain secrets.
                response = {"id": request_id, "ok": False, "error": {
                    "type": "TranslationError", "code": exc.code, "message": str(exc),
                }}
            except Exception as exc:
                response = {"id": request_id, "ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}
            sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    finally:
        bridge._clear_actor_bridge()
        bridge.service.life_vault.lock()
        if bridge._personal is not None:
            bridge._personal.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
