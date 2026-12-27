import json
from types import SimpleNamespace

import pytest

from youth_research.application.advisor_ai_service import (
    EncryptedAiKeyStore, OpenAiCompatibleAiClient,
)
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.flutter_bridge import Bridge
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database

KEY = "test-provider-secret-1234"


class FakeProtector:
    def protect(self, data):
        return b"fake:" + data[::-1]

    def unprotect(self, data):
        if not data.startswith(b"fake:"):
            raise ValueError(KEY)
        return data[5:][::-1]


@pytest.fixture
def bridge(tmp_path):
    database = tmp_path / "test.db"
    user = initialize_database(database).default_user_id
    bridge = Bridge.__new__(Bridge)
    bridge.service = WorkbenchUiService(
        ConnectionManager(database), user,
        SimpleNamespace(base_dir=tmp_path, projects_dir=tmp_path / "projects",
                        attachments_dir=tmp_path / "attachments", backup_dir=tmp_path / "backup",
                        settings_dir=tmp_path / "settings"),
    )
    bridge.service.advisor.key_store = EncryptedAiKeyStore(
        tmp_path / "private" / "ai-providers.dpapi", protector=FakeProtector(),
    )
    return bridge


def save(bridge, **updates):
    return bridge.dispatch("ai_providers/save", {
        "provider_type": "openai", "name": "Local test", "model_name": "mock-model",
        "is_default": True, **updates,
    })


def test_keys_roundtrip_preserve_delete_and_corruption(bridge):
    item = save(bridge, api_key=KEY)
    key_store = bridge.service.advisor.key_store
    assert key_store.load() == {item["id"]: KEY}
    assert KEY.encode() not in key_store.path.read_bytes()
    with bridge.service.connection_manager.transaction() as conn:
        assert conn.execute("SELECT api_key FROM ai_provider_configs").fetchone()[0] is None
    assert item["api_key_masked"] == "****1234" and item["has_api_key"] is True
    preview = bridge.dispatch("ai_request", {"prompt_text": f"Sensitive value {KEY}"})
    assert KEY not in repr(preview)
    assert "[REDACTED_SECRET]" in preview["preview"]["redacted_payload_text"]
    save(bridge, provider_config_id=item["id"], api_key="", model_name="updated")
    items = bridge.dispatch("ai_providers/list", {})["items"]
    assert KEY not in repr(items)
    assert items[0]["api_key_masked"] == "****1234"
    assert items[0]["model_name"] == "updated"
    bridge.dispatch("ai_providers/delete", {"provider_config_id": item["id"]})
    assert key_store.load() == {}
    assert bridge.dispatch("ai_providers/list", {}) == {"items": []}
    assert save(bridge)["id"] != item["id"]
    with pytest.raises(ValidationError, match="AI 模型配置不存在"):
        bridge.dispatch("ai_providers/delete", {"provider_config_id": "missing"})
    key_store.path.write_bytes(b"corrupt")
    with pytest.raises(ValidationError, match="无法读取 AI 密钥存储") as error:
        bridge.dispatch("ai_providers/list", {})
    assert KEY not in str(error.value)


def test_legacy_provider_key_is_moved_to_encrypted_storage(bridge):
    item = save(bridge)
    with bridge.service.connection_manager.transaction() as conn:
        conn.execute("UPDATE ai_provider_configs SET api_key = ? WHERE id = ?", (KEY, item["id"]))
    listed = bridge.dispatch("ai_providers/list", {})["items"]
    assert listed[0]["api_key_masked"] == "****1234"
    assert KEY not in repr(listed)
    with bridge.service.connection_manager.transaction() as conn:
        assert conn.execute("SELECT api_key FROM ai_provider_configs").fetchone()[0] is None


@pytest.mark.parametrize("updates", [
    {"provider_type": "unknown"}, {"name": " "}, {"model_name": ""},
    {"name": "A" * 81}, {"model_name": "A" * 121},
    {"base_url": "ftp://example.test"}, {"provider_type": "openai_compatible", "base_url": ""},
    {"provider_type": "openai_compatible"}, {"base_url": "http://localhost.example.test"},
    {"base_url": "https://example.test/white space"}, {"base_url": "https://foo@example.test"},
    {"timeout_seconds": 0}, {"timeout_seconds": -5}, {"timeout_seconds": 999},
    {"api_key": KEY + "\n"},
])
def test_provider_validation(bridge, updates):
    with pytest.raises(ValidationError) as error:
        save(bridge, **updates)
    assert KEY not in str(error.value)


def test_single_default_and_preview_validation(bridge):
    first = save(bridge)
    second = save(bridge, name="Second", timeout_seconds=300)
    items = bridge.dispatch("ai_providers/list", {})["items"]
    assert [row["id"] for row in items if row["is_default"]] == [second["id"]]
    save(bridge, provider_config_id=second["id"], name="Second", is_enabled=False)
    result = bridge.dispatch("ai_request", {"prompt_text": "Offline"})
    assert result["preview"]["provider_config_id"] is None
    with pytest.raises(ValidationError, match="未启用"):
        bridge.dispatch("ai_request", {"prompt_text": "Offline", "provider_config_id": second["id"]})
    save(bridge, provider_config_id=first["id"], timeout_seconds=1)
    assert bridge.dispatch("ai_request", {"prompt_text": "Offline"})["preview"]["provider_config_id"] == first["id"]


def test_offline_preview_and_confirmation_gates(bridge):
    provider = bridge.service.advisor
    params = dict(prompt_text="Contact test@example.test or 13800138000. sk-abcdefghijklmnop")
    preview = provider.preview_ai_request(
        user_id=bridge.service.user_id, provider_config_id=None, feature_type="paper_analysis",
        context_items=[], **params,
    )
    assert preview.provider_config_id is None
    response = bridge.dispatch("ai_request", params)
    assert response["status"] == "cancelled"
    assert "test@example.test" not in repr(response)
    assert "13800138000" not in repr(response)
    assert "sk-abcdefghijklmnop" not in repr(response)
    assert "[REDACTED_EMAIL]" in response["preview"]["redacted_payload_text"]
    with pytest.raises(ValidationError, match="开启允许 AI 网络调用"):
        bridge.dispatch("ai_request", dict(params, confirmed=True))
    bridge.service.set_setting("privacy.ai_network_enabled", True)
    with pytest.raises(ValidationError, match="配置不存在或未启用"):
        bridge.dispatch("ai_request", dict(params, confirmed=True))
    save(bridge)
    with pytest.raises(ValidationError, match="配置 API Key"):
        bridge.dispatch("ai_request", dict(params, confirmed=True))


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, b'{"choices":[{"message":{"content":"Analysis"}}]}', None),
    (None, b"", "超时"),
    (401, KEY.encode(), "HTTP 401"),
    (500, KEY.encode(), "HTTP 500"),
    (200, b"not json", "无效响应"),
])
def test_transport(bridge, status, body, expected):
    configuration = save(bridge, api_key=KEY)
    calls = []

    class Connection:
        def request(self, method, path, *, body, headers):
            calls.append((method, path, json.loads(body), headers))
            if status is None:
                raise TimeoutError(KEY)

        def getresponse(self):
            return SimpleNamespace(status=status, read=lambda limit: body)

        def close(self):
            pass

    client = OpenAiCompatibleAiClient(lambda host, port, timeout: Connection())
    bridge.service.advisor.ai_client = client
    bridge.service.set_setting("privacy.ai_network_enabled", True)
    result = bridge.dispatch("ai_request", {
        "prompt_text": "Study test@example.test", "confirmed": True, "provider_config_id": configuration["id"],
    })
    assert KEY not in repr(result)
    method, path, payload, headers = calls[0]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert payload["model"] == "mock-model"
    assert "[REDACTED_EMAIL]" in payload["messages"][0]["content"]
    assert headers["Authorization"] == "Bearer " + KEY
    if expected:
        assert result["status"] == "failed"
        assert expected in result["error_message"]
    else:
        assert result["response_text"] == "Analysis"


def test_notifications_due_upcoming_deleted_and_dismissed(bridge):
    service = bridge.service
    due = "2000-01-01T00:00:00+00:00"
    future = "2999-01-01T00:00:00+00:00"
    reminders = [("due", due), ("future", future), ("deleted", due)]
    tasks = {name: service.create_task(title=name) for name, _ in reminders}
    with service.connection_manager.transaction() as conn:
        for name, time in reminders:
            conn.execute(
                """INSERT INTO reminders(id, user_id, entity_type, entity_id, remind_at, created_at, updated_at)
                   VALUES (?, ?, 'task', ?, ?, ?, ?)""",
                (name, service.user_id, tasks[name], time, due, due),
            )
        conn.execute("UPDATE tasks SET is_deleted = 1 WHERE id = ?", (tasks["deleted"],))
        conn.execute(
            """INSERT INTO reminder_logs(id, reminder_id, scheduled_at, status, notification_key, created_at)
               VALUES ('log', 'due', ?, 'failed', 'log-key', ?)""", (due, due),
        )
    items = bridge.dispatch("notifications/list", {})["items"]
    assert [(row["title"], row["is_due"], row["status"]) for row in items] == [
        ("due", True, "failed"), ("future", False, "pending"),
    ]
    assert bridge.dispatch("notifications/dismiss", {"reminder_id": "due"}) == {"dismissed": True}
    assert [row["reminder_id"] for row in bridge.dispatch("notifications/list", {})["items"]] == ["future"]
    with pytest.raises(ValidationError, match="提醒记录不存在"):
        bridge.dispatch("notifications/dismiss", {"reminder_id": "missing"})

