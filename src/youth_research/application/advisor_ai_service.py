from __future__ import annotations

import http.client
import json
import os
import tempfile
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any, Protocol
from uuid import uuid4

from youth_research.application.task_calendar_service import CreatedTask, ValidationError
from youth_research.application.translation_service import Protector, WindowsDpapiProtector
from youth_research.domain.entities.base import utc_now_iso
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.unit_of_work import UnitOfWork

PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "model_name": "gpt-5-mini"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "model_name": "deepseek-chat"},
    "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model_name": "qwen-plus"},
    "zhipu": {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model_name": "glm-4.5"},
    "openai_compatible": {"base_url": "", "model_name": "openai-compatible-model"},
}

FEATURE_TYPES = {
    "advisor_reply",
    "task_planning",
    "task_breakdown",
    "review_summary",
    "paper_analysis",
    "research_advice",
    "other",
}


@dataclass(frozen=True)
class AiContextItem:
    entity_type: str
    entity_id: str | None
    title: str
    content: str


@dataclass(frozen=True)
class AiRequestPreview:
    provider_config_id: str | None
    feature_type: str
    prompt_text: str
    selected_context_json: str
    redacted_payload_text: str
    request_params_json: str


@dataclass(frozen=True)
class AiCallResult:
    status: str
    response_text: str | None
    error_message: str | None
    record_id: str | None
    duration_ms: int | None
    preview: AiRequestPreview


class AiProviderClient(Protocol):
    def generate(
        self,
        *,
        provider_config: dict[str, Any],
        prompt_text: str,
        redacted_payload_text: str,
        request_params: dict[str, Any],
        timeout_seconds: int,
    ) -> str:
        ...


class EncryptedAiKeyStore:
    def __init__(self, path: Path, *, protector: Protector | None = None) -> None:
        self.path = path
        self.protector = protector if protector is not None else WindowsDpapiProtector()

    def load(self) -> dict[str, str]:
        try:
            blob = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError:
            raise ValidationError("无法读取 AI 密钥存储") from None
        try:
            keys = json.loads(self.protector.unprotect(blob).decode("utf-8"))
            if not isinstance(keys, dict) or not all(isinstance(key, str) for key in keys.values()):
                raise ValueError
            return keys
        except Exception:
            raise ValidationError("无法读取 AI 密钥存储") from None

    def save(self, keys: dict[str, str]) -> None:
        temporary = None
        try:
            blob = self.protector.protect(json.dumps(keys, ensure_ascii=False).encode("utf-8"))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
        except Exception:
            raise ValidationError("无法保存 AI 密钥存储") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass


class AiTransportError(RuntimeError):
    pass


class OpenAiCompatibleAiClient:
    def __init__(self, connection_factory=None) -> None:
        self.connection_factory = connection_factory

    def generate(self, *, provider_config, prompt_text, redacted_payload_text,
                 request_params, timeout_seconds) -> str:
        url = urlsplit(validate_base_url(provider_config["base_url"]))
        factory = self.connection_factory or (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        body = {
            **{key: request_params[key] for key in ("temperature", "max_tokens") if key in request_params},
            "model": provider_config["model_name"],
            "messages": [{"role": "user", "content": redacted_payload_text}],
        }
        connection = None
        try:
            connection = factory(url.hostname, url.port, timeout=timeout_seconds)
            connection.request(
                "POST", url.path.rstrip("/") + "/chat/completions",
                body=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + provider_config["api_key"]},
            )
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise AiTransportError(f"AI 服务返回 HTTP {response.status}")
            try:
                content = json.loads(response.read(4_000_001))["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ValueError
            except (ValueError, KeyError, IndexError, TypeError):
                raise AiTransportError("AI 服务返回了无效响应") from None
            return content.replace(provider_config["api_key"], "[REDACTED_SECRET]")
        except AiTransportError:
            raise
        except TimeoutError:
            raise AiTransportError("AI 请求超时") from None
        except Exception:
            raise AiTransportError("无法连接 AI 服务") from None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass


def validate_base_url(value: str) -> str:
    error = "AI Base URL 必须使用 HTTPS 或本机 HTTP 地址"
    if not value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValidationError(error)
    try:
        url = urlsplit(value)
        _ = url.port
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or chr(92) in value
                or not (value.startswith("https://") or (
                    value.startswith("http://") and url.hostname in {"localhost", "127.0.0.1"}
                ))):
            raise ValueError
    except ValueError:
        raise ValidationError(error) from None
    return value.rstrip("/")


class AdvisorAiService:
    def __init__(self, connection_manager: ConnectionManager, ai_client: AiProviderClient | None = None,
                 *, key_store: EncryptedAiKeyStore | None = None, life_vault=None) -> None:
        self.life_vault = life_vault
        self.connection_manager = connection_manager
        self.ai_client = ai_client if ai_client is not None else OpenAiCompatibleAiClient()
        self.key_store = key_store if key_store is not None else EncryptedAiKeyStore(
            Path(connection_manager.database_path).parent / "private" / "ai-providers.dpapi"
        )

    def create_advisor_item_type(
        self,
        *,
        user_id: str,
        code: str,
        name: str,
        sort_order: int = 100,
    ) -> str:
        self._require_text(code, "导师事项类型 code 不能为空")
        self._require_text(name, "导师事项类型名称不能为空")
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            type_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO advisor_item_types(
                    id, user_id, name, code, is_system, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (type_id, user_id, name, code, sort_order, now, now),
            )
            return type_id

    def create_advisor_item(
        self,
        *,
        user_id: str,
        title: str,
        item_type_code: str | None = None,
        item_type_id: str | None = None,
        advisor_name: str | None = None,
        source_channel: str | None = None,
        original_content: str | None = None,
        context_text: str | None = None,
        source_evidence_text: str | None = None,
        proposed_at: str | None = None,
        status: str = "open",
        project_ids: list[str] | None = None,
        paper_ids: list[str] | None = None,
    ) -> str:
        self._require_text(title, "导师事项标题不能为空")
        with self.connection_manager.transaction() as conn:
            from .resource_ownership import require_owned

            for kind, identities in (("research_project", project_ids), ("paper", paper_ids)):
                for identity in identities or ():
                    require_owned(conn, user_id, kind, identity)
            resolved_type_id = self._resolve_advisor_type_id(conn, user_id, item_type_id, item_type_code)
            now = utc_now_iso()
            item_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO advisor_items(
                    id, user_id, item_type_id, title, advisor_name, source_channel,
                    original_content, context_text, source_evidence_text, proposed_at,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    user_id,
                    resolved_type_id,
                    title,
                    advisor_name,
                    source_channel,
                    original_content,
                    context_text,
                    source_evidence_text,
                    proposed_at,
                    status,
                    now,
                    now,
                ),
            )
            for project_id in project_ids or []:
                self._insert_unique_link(conn, "advisor_project_links", item_id, "project_id", project_id)
            for paper_id in paper_ids or []:
                self._insert_unique_link(conn, "advisor_paper_links", item_id, "paper_id", paper_id)
            self._log(conn, user_id, "advisor", "create", "advisor_item", item_id)
            return item_id

    def add_communication(
        self,
        *,
        user_id: str,
        advisor_item_id: str,
        direction: str,
        content: str,
        occurred_at: str,
        channel: str | None = None,
        selected_as_ai_context: bool = False,
    ) -> str:
        from .life_vault_service import guard_private_write

        with self.connection_manager.transaction() as conn:
            guard_private_write(conn, self.life_vault, user_id, "advisor_item", advisor_item_id)
            if direction not in {"incoming", "outgoing", "note"}:
                raise ValidationError("沟通方向无效")
            self._require_text(content, "沟通内容不能为空")
            self._require_advisor_item(conn, user_id, advisor_item_id)
            now = utc_now_iso()
            communication_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO advisor_communications(
                    id, user_id, advisor_item_id, direction, channel, content,
                    occurred_at, selected_as_ai_context, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    communication_id,
                    user_id,
                    advisor_item_id,
                    direction,
                    channel,
                    content,
                    occurred_at,
                    int(selected_as_ai_context),
                    now,
                    now,
                ),
            )
            return communication_id

    def link_project(self, *, advisor_item_id: str, project_id: str,
                  user_id: str | None = None) -> str:
        from .resource_ownership import require_owned

        with self.connection_manager.transaction() as conn:
            if user_id is not None:
                require_owned(conn, user_id, "advisor_item", advisor_item_id, vault=self.life_vault)
                require_owned(conn, user_id, "research_project", project_id, vault=self.life_vault)
            return self._insert_unique_link(conn, "advisor_project_links", advisor_item_id, "project_id", project_id)

    def link_paper(self, *, advisor_item_id: str, paper_id: str,
                  user_id: str | None = None) -> str:
        from .resource_ownership import require_owned

        with self.connection_manager.transaction() as conn:
            if user_id is not None:
                require_owned(conn, user_id, "advisor_item", advisor_item_id, vault=self.life_vault)
                require_owned(conn, user_id, "paper", paper_id, vault=self.life_vault)
            return self._insert_unique_link(conn, "advisor_paper_links", advisor_item_id, "paper_id", paper_id)

    def create_task_from_advisor_item(
        self,
        *,
        user_id: str,
        advisor_item_id: str,
        title: str | None = None,
        description: str | None = None,
        due_at: str | None = None,
        priority: str = "high",
        create_calendar_event: bool = False,
    ) -> CreatedTask:
        with UnitOfWork(self.connection_manager) as uow:
            if uow.conn is None:
                raise RuntimeError("UnitOfWork connection is not available")
            from .life_vault_service import guard_private_write

            guard_private_write(uow.conn, self.life_vault, user_id, "advisor_item", advisor_item_id)
            item = self._require_advisor_item(uow.conn, user_id, advisor_item_id)
            status = self._task_status_by_code(uow.conn, user_id, "not_started")
            task_id = uow.tasks.create_task(
                user_id=user_id,
                title=title or item["title"],
                description=description or item["original_content"],
                source_type="advisor",
                source_ref_id=advisor_item_id,
                status_id=status["id"],
                priority=priority,
                due_at=due_at,
            )
            uow.conn.execute(
                "INSERT INTO task_advisor_links(id, task_id, advisor_item_id, created_at) VALUES (?, ?, ?, ?)",
                (str(uuid4()), task_id, advisor_item_id, utc_now_iso()),
            )
            self._copy_advisor_links_to_task(uow.conn, advisor_item_id, task_id)
            event_id = None
            if create_calendar_event and due_at:
                event_id = uow.calendar_events.create_event(
                    user_id=user_id,
                    title=title or item["title"],
                    start_at=due_at,
                    event_type="advisor",
                    linked_task_id=task_id,
                    sync_source="advisor",
                )
            uow.conn.execute(
                """
                UPDATE advisor_items
                SET status = 'in_progress', updated_at = ?, version = version + 1
                WHERE id = ? AND is_deleted = 0
                """,
                (utc_now_iso(), advisor_item_id),
            )
            self._log(uow.conn, user_id, "advisor", "sync", "advisor_item", advisor_item_id)
            return CreatedTask(task_id=task_id, calendar_event_id=event_id)

    def create_provider_config(
        self,
        *,
        user_id: str,
        provider_type: str,
        name: str,
        model_name: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1000,
        timeout_seconds: int = 60,
        extra_params: dict[str, Any] | None = None,
        is_default: bool = False,
    ) -> str:
        defaults = PROVIDER_DEFAULTS.get(provider_type, {})
        return self.save_provider_config(
            user_id, provider_type=provider_type, name=name,
            model_name=model_name or defaults.get("model_name", ""), base_url=base_url,
            api_key=api_key, timeout_seconds=timeout_seconds, is_default=is_default,
            _request_params={"temperature": temperature, "max_tokens": max_tokens, **(extra_params or {})},
        )["id"]

    @staticmethod
    def _provider_metadata(row, keys: dict[str, str]) -> dict[str, Any]:
        data = dict(row)
        data.pop("api_key", None)
        data.pop("request_params_json", None)
        key = keys.get(data["id"], "")
        data.update(has_api_key=bool(key), api_key_masked="****" + (key[-4:] if len(key) > 4 else "") if key else "",
                    is_default=bool(data["is_default"]), is_enabled=bool(data["is_enabled"]))
        return data

    def _provider_keys(self, conn, user_id: str) -> dict[str, str]:
        keys = self.key_store.load()
        legacy = conn.execute(
            """SELECT id, api_key, is_deleted FROM ai_provider_configs
               WHERE user_id = ? AND api_key IS NOT NULL AND api_key != ''""", (user_id,),
        ).fetchall()
        pending = {
            row["id"]: row["api_key"] for row in legacy
            if not row["is_deleted"] and row["id"] not in keys
        }
        if pending:
            keys.update(pending)
            self.key_store.save(keys)
        if legacy:
            conn.execute("UPDATE ai_provider_configs SET api_key = NULL WHERE user_id = ?", (user_id,))
        return keys

    def list_provider_configs(self, user_id: str) -> list[dict[str, Any]]:
        with self.connection_manager.transaction() as conn:
            rows = conn.execute(
                """SELECT * FROM ai_provider_configs WHERE user_id = ? AND is_deleted = 0
                   ORDER BY is_default DESC, name, id""", (user_id,),
            ).fetchall()
            keys = self._provider_keys(conn, user_id)
            return [self._provider_metadata(row, keys) for row in rows]

    def save_provider_config(
        self, user_id: str, *, provider_config_id: str | None = None, provider_type: str,
        name: str, base_url: str | None = None, model_name: str, api_key: str | None = None,
        timeout_seconds: int = 60, is_default: bool = False, is_enabled: bool = True,
        _request_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if provider_type not in PROVIDER_DEFAULTS:
            raise ValidationError("AI Provider 类型无效")
        name, model_name = name.strip(), model_name.strip()
        if not 1 <= len(name) <= 80 or not 1 <= len(model_name) <= 120:
            raise ValidationError("请填写有效的 AI 配置名称与模型名称")
        try:
            timeout = int(timeout_seconds)
            if isinstance(timeout_seconds, bool) or not 1 <= timeout <= 300:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise ValidationError("AI 超时必须在 1 到 300 秒之间") from None
        base_url = validate_base_url(PROVIDER_DEFAULTS[provider_type]["base_url"] if base_url is None else base_url)
        if api_key and any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in api_key):
            raise ValidationError("API Key 不能包含控制字符")
        config_id = provider_config_id if provider_config_id is not None else str(uuid4())
        now = utc_now_iso()
        with self.connection_manager.transaction() as conn:
            keys = self._provider_keys(conn, user_id)
            duplicate = conn.execute(
                """SELECT id, is_deleted FROM ai_provider_configs
                   WHERE user_id = ? AND name = ? AND id != ?""", (user_id, name, config_id),
            ).fetchone()
            if duplicate is not None:
                if not duplicate["is_deleted"]:
                    raise ValidationError("AI 模型配置名称已存在")
                conn.execute("UPDATE ai_provider_configs SET name = ? WHERE id = ?",
                             (str(uuid4()), duplicate["id"]))
            if is_default:
                conn.execute(
                    """UPDATE ai_provider_configs SET is_default = 0, updated_at = ?, version = version + 1
                       WHERE user_id = ? AND is_deleted = 0 AND is_default = 1 AND id != ?""",
                    (now, user_id, config_id),
                )
            values = (provider_type, name, base_url, model_name, timeout, int(is_default), int(is_enabled), now)
            if provider_config_id is not None:
                updated = conn.execute(
                    """UPDATE ai_provider_configs SET provider_type = ?, name = ?, base_url = ?, model_name = ?,
                       timeout_seconds = ?, is_default = ?, is_enabled = ?, updated_at = ?, api_key = NULL,
                       version = version + 1 WHERE id = ? AND user_id = ? AND is_deleted = 0""",
                    (*values, config_id, user_id),
                )
                if updated.rowcount != 1:
                    raise ValidationError("AI 模型配置不存在")
            else:
                conn.execute(
                    """INSERT INTO ai_provider_configs(provider_type, name, base_url, model_name, timeout_seconds,
                       is_default, is_enabled, updated_at, id, user_id, created_at, request_params_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*values, config_id, user_id, now, json.dumps(_request_params or {})),
                )
            row = conn.execute("SELECT * FROM ai_provider_configs WHERE id = ?", (config_id,)).fetchone()
            if api_key:
                keys[config_id] = api_key
                self.key_store.save(keys)
            return self._provider_metadata(row, keys)

    def delete_provider_config(self, user_id: str, provider_config_id: str) -> None:
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            updated = conn.execute(
                """UPDATE ai_provider_configs SET is_deleted = 1, deleted_at = ?, updated_at = ?,
                   is_default = 0, is_enabled = 0, api_key = NULL, version = version + 1
                   WHERE id = ? AND user_id = ? AND is_deleted = 0""",
                (now, now, provider_config_id, user_id),
            )
            if updated.rowcount != 1:
                raise ValidationError("AI 模型配置不存在")
            keys = self.key_store.load()
            if provider_config_id in keys:
                del keys[provider_config_id]
                self.key_store.save(keys)

    def build_advisor_context(
        self,
        *,
        user_id: str,
        advisor_item_id: str,
        communication_ids: list[str] | None = None,
        include_item: bool = True,
    ) -> list[AiContextItem]:
        with self.connection_manager.transaction() as conn:
            contexts: list[AiContextItem] = []
            item = self._require_advisor_item(conn, user_id, advisor_item_id)
            if include_item:
                contexts.append(
                    AiContextItem(
                        entity_type="advisor_item",
                        entity_id=advisor_item_id,
                        title=item["title"],
                        content="\n".join(
                            part
                            for part in [item["original_content"], item["context_text"], item["source_evidence_text"]]
                            if part
                        ),
                    )
                )
            if communication_ids:
                placeholders = ", ".join("?" for _ in communication_ids)
                rows = conn.execute(
                    f"""
                    SELECT * FROM advisor_communications
                    WHERE user_id = ? AND advisor_item_id = ? AND id IN ({placeholders}) AND is_deleted = 0
                    ORDER BY occurred_at, created_at
                    """,
                    [user_id, advisor_item_id, *communication_ids],
                ).fetchall()
                found_ids = {row["id"] for row in rows}
                missing = set(communication_ids) - found_ids
                if missing:
                    raise ValidationError("选择的导师沟通记录不存在")
                for row in rows:
                    contexts.append(
                        AiContextItem(
                            entity_type="advisor_communication",
                            entity_id=row["id"],
                            title=f"{row['direction']} via {row['channel'] or 'unknown'}",
                            content=row["content"],
                        )
                    )
            return contexts

    def preview_ai_request(
        self,
        *,
        user_id: str,
        provider_config_id: str | None,
        feature_type: str,
        prompt_text: str,
        context_items: list[AiContextItem],
        request_params: dict[str, Any] | None = None,
    ) -> AiRequestPreview:
        self._require_text(prompt_text, "AI 提示词不能为空")
        if feature_type not in FEATURE_TYPES:
            raise ValidationError("AI 功能类型无效")
        provider = self._provider_config(user_id, provider_config_id, allow_missing_default=True)
        params = self._merged_request_params(provider or {}, request_params)
        context_payload = [item.__dict__ for item in context_items]
        selected_context_json = json.dumps(context_payload, ensure_ascii=False, sort_keys=True)
        payload = self._compose_payload(prompt_text, context_items)
        with self.connection_manager.transaction() as conn:
            ids = conn.execute(
                "SELECT id FROM ai_provider_configs WHERE user_id = ? AND is_deleted = 0", (user_id,),
            ).fetchall()
            keys = self._provider_keys(conn, user_id) if ids else {}
        for row in ids:
            key = keys.get(row["id"])
            if key:
                payload = payload.replace(key, "[REDACTED_SECRET]")
        return AiRequestPreview(
            provider_config_id=provider["id"] if provider else None,
            feature_type=feature_type,
            prompt_text=prompt_text,
            selected_context_json=selected_context_json,
            redacted_payload_text=redact_sensitive_text(payload),
            request_params_json=json.dumps(params, ensure_ascii=False, sort_keys=True),
        )

    def run_ai_request(
        self,
        *,
        user_id: str,
        provider_config_id: str | None,
        feature_type: str,
        prompt_text: str,
        context_items: list[AiContextItem],
        confirmed: bool,
        save_record: bool,
        request_params: dict[str, Any] | None = None,
    ) -> AiCallResult:
        preview = self.preview_ai_request(
            user_id=user_id,
            provider_config_id=provider_config_id,
            feature_type=feature_type,
            prompt_text=prompt_text,
            context_items=context_items,
            request_params=request_params,
        )
        if not confirmed:
            result = AiCallResult(
                status="cancelled",
                response_text=None,
                error_message="用户取消 AI 调用",
                record_id=None,
                duration_ms=None,
                preview=preview,
            )
            if save_record:
                record_id = self._save_ai_call(user_id, preview, "cancelled", None, result.error_message, None)
                result = AiCallResult("cancelled", None, result.error_message, record_id, None, preview)
            return result

        if preview.provider_config_id is None:
            raise ValidationError("AI Provider 配置不存在或未启用")
        with self.connection_manager.transaction() as conn:
            provider = self._provider_config(user_id, preview.provider_config_id)
            key = self._provider_keys(conn, user_id).get(provider["id"])
        if not key:
            raise ValidationError("请先为当前 AI 模型配置 API Key")
        provider["api_key"] = key
        params = json.loads(preview.request_params_json)
        started = time.perf_counter()
        status = "success"
        response_text = None
        error_message = None
        try:
            response_text = self.ai_client.generate(
                provider_config=provider,
                prompt_text=prompt_text,
                redacted_payload_text=preview.redacted_payload_text.replace(key, "[REDACTED_SECRET]"),
                request_params=params,
                timeout_seconds=int(provider["timeout_seconds"]),
            )
            response_text = response_text.replace(key, "[REDACTED_SECRET]")
        except AiTransportError as exc:
            status = "failed"
            error_message = str(exc).replace(key, "[REDACTED_SECRET]")
        except TimeoutError:
            status = "failed"
            error_message = "AI 请求超时"
        except Exception:
            status = "failed"
            error_message = "AI 请求失败"
        duration_ms = int((time.perf_counter() - started) * 1000)
        record_id = None
        if save_record:
            record_id = self._save_ai_call(user_id, preview, status, response_text, error_message, duration_ms)
        return AiCallResult(status, response_text, error_message, record_id, duration_ms, preview)

    def _provider_config(self, user_id: str, provider_config_id: str | None, *,
                         allow_missing_default: bool = False) -> dict[str, Any] | None:
        with self.connection_manager.transaction() as conn:
            if provider_config_id is None:
                row = conn.execute(
                    """
                    SELECT * FROM ai_provider_configs
                    WHERE user_id = ? AND is_default = 1 AND is_enabled = 1 AND is_deleted = 0
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (user_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM ai_provider_configs
                    WHERE id = ? AND user_id = ? AND is_enabled = 1 AND is_deleted = 0
                    """,
                    (provider_config_id, user_id),
                ).fetchone()
            if row is None:
                if allow_missing_default and provider_config_id is None:
                    return None
                raise ValidationError("AI Provider 配置不存在或未启用")
            provider = dict(row)
            provider.pop("api_key", None)
            return provider

    def _save_ai_call(
        self,
        user_id: str,
        preview: AiRequestPreview,
        status: str,
        response_text: str | None,
        error_message: str | None,
        duration_ms: int | None,
    ) -> str:
        with self.connection_manager.transaction() as conn:
            now = utc_now_iso()
            record_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO ai_call_records(
                    id, user_id, provider_config_id, feature_type, prompt_text,
                    selected_context_json, redacted_payload_text, request_params_json,
                    response_text, status, error_message, called_at, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    user_id,
                    preview.provider_config_id,
                    preview.feature_type,
                    preview.prompt_text,
                    preview.selected_context_json,
                    preview.redacted_payload_text,
                    preview.request_params_json,
                    response_text,
                    status,
                    error_message,
                    now,
                    duration_ms,
                    now,
                ),
            )
            return record_id

    def _resolve_advisor_type_id(
        self,
        conn,
        user_id: str,
        item_type_id: str | None,
        item_type_code: str | None,
    ) -> str:
        if item_type_id:
            row = conn.execute(
                "SELECT id FROM advisor_item_types WHERE id = ? AND user_id = ? AND is_deleted = 0",
                (item_type_id, user_id),
            ).fetchone()
        else:
            code = item_type_code or "task_assignment"
            row = conn.execute(
                "SELECT id FROM advisor_item_types WHERE user_id = ? AND code = ? AND is_deleted = 0",
                (user_id, code),
            ).fetchone()
        if row is None:
            raise ValidationError("导师事项类型不存在")
        return row["id"]

    def _require_advisor_item(self, conn, user_id: str, advisor_item_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM advisor_items WHERE id = ? AND user_id = ? AND is_deleted = 0",
            (advisor_item_id, user_id),
        ).fetchone()
        if row is None:
            raise ValidationError("导师事项不存在")
        return dict(row)

    def _task_status_by_code(self, conn, user_id: str, code: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM task_statuses WHERE user_id = ? AND code = ? AND is_deleted = 0",
            (user_id, code),
        ).fetchone()
        if row is None:
            raise ValidationError(f"任务状态不存在：{code}")
        return dict(row)

    def _insert_unique_link(
        self,
        conn,
        table_name: str,
        advisor_item_id: str,
        target_column: str,
        target_id: str,
    ) -> str:
        link_id = str(uuid4())
        conn.execute(
            f"""
            INSERT OR IGNORE INTO {table_name}(id, advisor_item_id, {target_column}, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (link_id, advisor_item_id, target_id, utc_now_iso()),
        )
        row = conn.execute(
            f"SELECT id FROM {table_name} WHERE advisor_item_id = ? AND {target_column} = ?",
            (advisor_item_id, target_id),
        ).fetchone()
        return row["id"]

    def _copy_advisor_links_to_task(self, conn, advisor_item_id: str, task_id: str) -> None:
        now = utc_now_iso()
        project_rows = conn.execute(
            "SELECT project_id FROM advisor_project_links WHERE advisor_item_id = ?",
            (advisor_item_id,),
        ).fetchall()
        for row in project_rows:
            conn.execute(
                "INSERT OR IGNORE INTO task_project_links(id, task_id, project_id, created_at) VALUES (?, ?, ?, ?)",
                (str(uuid4()), task_id, row["project_id"], now),
            )
        paper_rows = conn.execute(
            "SELECT paper_id FROM advisor_paper_links WHERE advisor_item_id = ?",
            (advisor_item_id,),
        ).fetchall()
        for row in paper_rows:
            conn.execute(
                "INSERT OR IGNORE INTO task_paper_links(id, task_id, paper_id, created_at) VALUES (?, ?, ?, ?)",
                (str(uuid4()), task_id, row["paper_id"], now),
            )

    def _merged_request_params(
        self,
        provider: dict[str, Any],
        overrides: dict[str, Any] | None,
    ) -> dict[str, Any]:
        raw = provider.get("request_params_json") or "{}"
        params = json.loads(raw)
        if overrides:
            params.update(overrides)
        return params

    def _compose_payload(self, prompt_text: str, context_items: list[AiContextItem]) -> str:
        sections = ["用户提示：", prompt_text]
        if context_items:
            sections.append("\n用户选择的上下文：")
            for item in context_items:
                sections.append(f"[{item.entity_type}] {item.title}\n{item.content}")
        return "\n".join(sections)

    def _log(
        self,
        conn,
        user_id: str,
        module: str,
        action: str,
        entity_type: str,
        entity_id: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO operation_logs(
                id, user_id, module_name, action_type, entity_type, entity_id, is_undoable, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (str(uuid4()), user_id, module, action, entity_type, entity_id, utc_now_iso()),
        )

    def _require_text(self, value: str, message: str) -> None:
        if not value or not value.strip():
            raise ValidationError(message)


_REDACTION_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,;]+"), r"\1=[REDACTED_SECRET]"),
    (re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]+"), "Bearer [REDACTED_SECRET]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"(?<!\d)\d{17}[0-9Xx](?!\d)"), "[REDACTED_ID]"),
]


def redact_sensitive_text(text: str) -> str:
    redacted = text
    for pattern, replacement in _REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted
