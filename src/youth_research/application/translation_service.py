"""Opt-in Baidu general translation, independent of the advisor/AI database.

Protocol: https://api.fanyi.baidu.com/doc/23
Settings live in a current-user DPAPI blob outside the managed backup roots.
No document text, credentials, provider error bodies, or request bodies are logged.
Transport, storage protection, and the clock are injectable for offline tests.
"""
from __future__ import annotations

import ctypes
import hashlib
import http.client
import json
import math
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import urlencode


BAIDU_ENDPOINT = "https://fanyi-api.baidu.com/api/trans/vip/translate"
PROVIDER = "baidu"
TEST_SENTENCE = "Hello, world. This is a translation connection test."
TARGET_LANGUAGES = {"zh", "cht", "en", "jp", "kor", "fra", "de", "spa", "ru"}
MAX_TEXT_CHARS = 100_000
MAX_CHUNK_CHARS = 2000
MAX_CHUNK_BYTES = 6000
BAIDU_REQUEST_TIMEOUT_SECONDS = 12.0
BAIDU_PAGE_TIMEOUT_SECONDS = 90.0

# Only these locally authored messages reach the bridge (never error_msg).
ERROR_MESSAGES = {
    "confirmation_required": "请先确认将本次文本发送至百度翻译，可能产生费用。",
    "invalid_settings": "翻译配置无效：请检查 AppID、密钥和目标语言。",
    "not_configured": "请先配置百度翻译 AppID 和密钥。",
    "invalid_text": "请选择有效的文献文本（最多 100000 字符）。",
    "invalid_params": "翻译请求参数无效。",
    "secure_storage_unavailable": "安全存储不可用；需要 Windows 当前用户 DPAPI，未保存明文。",
    "storage_error": "无法读取或保存翻译安全配置，请检查文件权限和 Windows 登录账户。",
    "timeout": "百度翻译请求超时；已停止后续分段，未自动重试。已发送部分可能已计费。",
    "network_error": "无法连接百度翻译，请检查网络；未自动重试。",
    "invalid_response": "百度翻译返回了无效结果；已停止后续分段。",
    "http_error": "百度翻译 HTTP 请求失败；未自动重试。",
    "provider_error": "百度翻译返回了未识别的错误，请检查服务状态。",
    "52001": "百度翻译请求超时（52001），请稍后手动重试。",
    "52002": "百度翻译系统错误（52002），请稍后手动重试。",
    "52003": "百度翻译未授权（52003），请检查 AppID 和通用翻译服务是否开通。",
    "54000": "百度翻译缺少必填参数（54000），请检查配置。",
    "54001": "百度翻译签名错误（54001），请检查 AppID 与密钥是否匹配。",
    "54003": "百度翻译访问频率受限（54003），请稍后手动重试。",
    "54004": "百度翻译余额不足（54004），请检查百度账户余额和用量。",
    "54005": "百度翻译长文本请求频繁（54005），请至少等待 3 秒后手动重试。",
    "58000": "百度翻译客户端 IP 非法（58000），请检查百度控制台 IP 设置。",
    "58001": "百度翻译不支持该语言方向（58001），请调整目标语言。",
    "58002": "百度翻译服务已关闭（58002），请在百度控制台开启。",
    "58003": "百度翻译已封禁此 IP（58003），请检查百度控制台或联系百度支持。",
    "90107": "百度翻译认证未通过或未生效（90107），请检查认证进度。",
    "20003": "百度翻译拒绝了请求内容（20003），请检查所选文本。",
}


class TranslationError(ValueError):
    """Safe error code and message; deliberately excludes remote error details."""

    def __init__(self, code: str) -> None:
        self.code = code if code in ERROR_MESSAGES else "provider_error"
        super().__init__(ERROR_MESSAGES[self.code])


@dataclass(frozen=True)
class _Settings:
    appid: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)
    source: str = "auto"
    target: str = "zh"
    confirm_before_send: bool = True

    def public(self) -> dict[str, Any]:
        return {
            "provider": PROVIDER,
            "appid_masked": "****" + self.appid[-4:] if len(self.appid) > 4 else "****" if self.appid else "",
            "has_appid": bool(self.appid),
            "has_secret": bool(self.secret),
            "source": self.source,
            "target": self.target,
            "configured": bool(self.appid and self.secret),
            "confirm_before_send": self.confirm_before_send,
        }


def _merge_settings(previous: _Settings, values: dict[str, Any]) -> _Settings:
    if not isinstance(values, dict) or set(values) - {"appid", "secret", "source", "target", "confirm_before_send"}:
        raise TranslationError("invalid_settings")
    if any(not isinstance(value, str) for key, value in values.items() if key != "confirm_before_send"):
        raise TranslationError("invalid_settings")
    confirm_before_send = values.get("confirm_before_send", previous.confirm_before_send)
    if type(confirm_before_send) is not bool:
        raise TranslationError("invalid_settings")
    appid = values.get("appid", "").strip() or previous.appid
    secret = values.get("secret", "").strip() or previous.secret
    source = values.get("source", previous.source)
    target = values.get("target", previous.target)
    if (appid and not re.fullmatch(r"[0-9]{1,64}", appid)) or source != "auto" or target not in TARGET_LANGUAGES:
        raise TranslationError("invalid_settings")
    if len(secret) > 256 or any(char.isspace() or ord(char) < 32 for char in secret):
        raise TranslationError("invalid_settings")
    try:
        secret.encode("utf-8")
    except UnicodeError:
        raise TranslationError("invalid_settings") from None
    return _Settings(appid, secret, source, target, confirm_before_send)


class Protector(Protocol):
    def protect(self, data: bytes) -> bytes: ...
    def unprotect(self, data: bytes) -> bytes: ...


class WindowsDpapiProtector:
    """Current-user protection, UI forbidden; never falls back to plaintext."""

    def protect(self, data: bytes) -> bytes:
        return self._crypt(data, decrypt=False)

    def unprotect(self, data: bytes) -> bytes:
        return self._crypt(data, decrypt=True)

    @staticmethod
    def _crypt(data: bytes, *, decrypt: bool) -> bytes:
        if os.name != "nt":
            raise TranslationError("secure_storage_unavailable")
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        buffer = ctypes.create_string_buffer(data)
        incoming = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        outgoing = Blob()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        crypt = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
        crypt.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        crypt.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        try:
            # CRYPTPROTECT_UI_FORBIDDEN only; NOT CRYPTPROTECT_LOCAL_MACHINE.
            if not crypt(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
                raise TranslationError("storage_error")
            return ctypes.string_at(outgoing.pbData, outgoing.cbData)
        finally:
            ctypes.memset(buffer, 0, len(buffer))
            if outgoing.pbData:
                ctypes.memset(outgoing.pbData, 0, outgoing.cbData)
                kernel32.LocalFree(outgoing.pbData)


class EncryptedTranslationSettingsStore:
    """Atomic encrypted file storage; all fields, including AppID, are encrypted."""

    def __init__(self, path: Path, *, protector: Protector | None = None) -> None:
        self.path = path
        self._protector = protector if protector is not None else WindowsDpapiProtector()

    def load(self) -> _Settings:
        try:
            with self.path.open("rb") as stream:
                encrypted = stream.read(65537)
            if not encrypted or len(encrypted) > 65536:
                raise TranslationError("storage_error")
            payload = json.loads(self._protector.unprotect(encrypted).decode("utf-8"))
            if not isinstance(payload, dict) or payload.pop("version", None) != 1:
                raise TranslationError("storage_error")
            return _merge_settings(_Settings(), payload)
        except FileNotFoundError:
            return _Settings()
        except Exception:
            raise TranslationError("storage_error") from None

    def save(self, settings: _Settings) -> None:
        temporary: Path | None = None
        try:
            plaintext = json.dumps({"version": 1, "appid": settings.appid, "secret": settings.secret,
                                    "source": settings.source, "target": settings.target,
                                    "confirm_before_send": settings.confirm_before_send}).encode("utf-8")
            encrypted = self._protector.protect(plaintext)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="wb", dir=self.path.parent, prefix=".translation-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except TranslationError:
            raise
        except Exception:
            raise TranslationError("storage_error") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass  # At worst an encrypted temporary file remains.


def baidu_signature(appid: str, q: str, salt: str, secret: str) -> str:
    # This MD5 is required by the provider protocol, not used for password storage.
    return hashlib.md5((appid + q + salt + secret).encode("utf-8"), usedforsecurity=False).hexdigest()


def chunk_text(text: str) -> list[str]:
    """Lossless Unicode chunks, <=2000 code points AND <=6000 UTF-8 bytes.

    Prefer paragraph/word boundaries in the latter half of a chunk. Hard split
    when necessary, never slicing UTF-8 bytes or dropping input characters.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
        raise TranslationError("invalid_text")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise TranslationError("invalid_text") from None
    if "\x00" in text:
        raise TranslationError("invalid_text")
    chunks = []
    start = 0
    while start < len(text):
        end, byte_count = start, 0
        while end < min(start + MAX_CHUNK_CHARS, len(text)):
            size = len(text[end].encode("utf-8"))
            if byte_count + size > MAX_CHUNK_BYTES:
                break
            byte_count += size
            end += 1
        if end < len(text):
            lower = start + (end - start) // 2
            for separator in ("\n", "。", ". ", " "):
                boundary = text.rfind(separator, lower, end)
                if boundary >= lower:
                    end = boundary + len(separator)
                    break
        chunks.append(text[start:end])
        start = end
    return chunks


class Transport(Protocol):
    def __call__(self, url: str, body: bytes, headers: dict[str, str], timeout: float) -> dict[str, Any]: ...


def https_form_transport(url: str, body: bytes, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    """Bound the entire HTTP attempt, not each individual socket operation.

    Socket timeouts alone do not bound DNS or a continuously trickling response.
    A single daemon worker owns the connection; the caller waits only until its
    monotonic deadline and then aborts the socket. Cancellation is checked after
    connect and before every send so a late DNS/TLS completion cannot start a POST.
    An already submitted request may still be processed/billed by Baidu.
    """
    if url != BAIDU_ENDPOINT:
        raise TranslationError("invalid_params")
    deadline = time.monotonic() + timeout
    cancelled, finished = threading.Event(), threading.Event()
    state: dict[str, Any] = {}

    def check_deadline() -> None:
        if cancelled.is_set() or time.monotonic() >= deadline:
            raise TranslationError("timeout")

    class DeadlineConnection(http.client.HTTPSConnection):
        def connect(self) -> None:
            check_deadline()
            super().connect()
            check_deadline()

        def send(self, data: Any) -> None:
            check_deadline()
            if self.sock is None:
                self.connect()
            check_deadline()
            super().send(data)

    def run() -> None:
        connection = None
        try:
            check_deadline()
            connection = DeadlineConnection("fanyi-api.baidu.com", timeout=timeout)
            connection.debuglevel = 0  # Never dump query/AppID/sign, even in debug sessions.
            state["connection"] = connection
            check_deadline()
            connection.request("POST", "/api/trans/vip/translate", body=body, headers=headers)
            # getresponse() may detach connection.sock on a Connection: close reply.
            # Keep a handle so shutdown can still interrupt the response's reader.
            state["socket"] = getattr(connection, "sock", None)
            response = connection.getresponse()
            if response.status == 429:
                raise TranslationError("54003")
            if response.status in (401, 403):
                raise TranslationError("52003")
            if response.status != 200:
                raise TranslationError("http_error")
            payload = response.read(1_048_577)
            if len(payload) > 1_048_576:
                raise TranslationError("invalid_response")
            try:
                result = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeError):
                raise TranslationError("invalid_response") from None
            if not isinstance(result, dict):
                raise TranslationError("invalid_response")
            check_deadline()
            state["result"] = result
        except TranslationError as exc:
            state["error"] = exc.code
        except TimeoutError:
            state["error"] = "timeout"
        except Exception:
            state["error"] = "network_error"  # No exception object or raw server body crosses threads.
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
            finished.set()

    threading.Thread(target=run, name="baidu-translation-http", daemon=True).start()
    if not finished.wait(max(0.0, deadline - time.monotonic())) or time.monotonic() >= deadline:
        cancelled.set()
        connection = state.get("connection")
        active_socket = state.get("socket") or getattr(connection, "sock", None)
        if active_socket is not None:
            try:
                active_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # Do not join the worker or close its buffered response from this thread:
        # DNS / a reader lock could defeat the deadline. The worker owns cleanup.
        raise TranslationError("timeout")
    if "error" in state:
        raise TranslationError(state["error"])
    return state["result"]


class SequentialRateLimiter:
    """Shared by default across service instances in the one bridge process."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last_start: float | None = None

    def call(self, operation: Callable[[float], dict[str, Any]], *, deadline: float,
             timeout: float) -> dict[str, Any]:
        remaining = deadline - self.clock()
        if remaining <= 0 or not self._lock.acquire(timeout=remaining):
            raise TranslationError("timeout")
        try:
            now = self.clock()
            delay = max(0.0, 1.0 - (now - self._last_start)) if self._last_start is not None else 0.0
            if now + delay >= deadline:
                raise TranslationError("timeout")
            if delay:
                self._sleep(delay)
            now = self.clock()
            if now >= deadline:
                raise TranslationError("timeout")
            self._last_start = now  # Failed requests count against QPS, too.
            request_deadline = min(deadline, now + timeout)
            result = operation(request_deadline - now)
            if self.clock() >= request_deadline:
                raise TranslationError("timeout")
            return result
        finally:
            self._lock.release()


_SHARED_LIMITER = SequentialRateLimiter()


class TranslationService:
    def __init__(self, store: EncryptedTranslationSettingsStore, *,
                 transport: Transport = https_form_transport,
                 limiter: SequentialRateLimiter | None = None,
                 salt_factory: Callable[[], str] = lambda: secrets.token_hex(16),
                 timeout: float = BAIDU_REQUEST_TIMEOUT_SECONDS,
                 total_timeout: float = BAIDU_PAGE_TIMEOUT_SECONDS) -> None:
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or
               not math.isfinite(value) or value <= 0 for value in (timeout, total_timeout)):
            raise TranslationError("invalid_params")
        self._store = store
        self._transport = transport
        self._limiter = limiter if limiter is not None else _SHARED_LIMITER
        self._salt_factory = salt_factory
        self._timeout = timeout
        self._total_timeout = total_timeout
        self._settings_lock = threading.RLock()

    def get_settings(self) -> dict[str, Any]:
        with self._settings_lock:
            return self._store.load().public()

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        with self._settings_lock:
            previous = self._store.load()
            settings = _merge_settings(previous, values)
            self._require_credentials(settings)
            # Remembered consent belongs to the existing Baidu configuration.
            # Changing credentials requires a fresh decision on the next send.
            if settings.appid != previous.appid or settings.secret != previous.secret:
                settings = replace(settings, confirm_before_send=True)
            self._store.save(settings)
            return settings.public()

    def test_connection(self, *, confirmed: bool = False,
                        values: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_confirmation(confirmed)
        with self._settings_lock:
            settings = _merge_settings(self._store.load(), {} if values is None else values)
        # Only this fixed public sentence; overrides cannot include a document/query.
        return self._translate(TEST_SENTENCE, settings)

    def translate(self, text: str, *, confirmed: bool = False,
                  target: str | None = None, source: str | None = None) -> dict[str, Any]:
        self._require_confirmation(confirmed)
        with self._settings_lock:
            settings = self._store.load()
        overrides = {key: value for key, value in (("source", source), ("target", target)) if value is not None}
        if overrides:
            settings = _merge_settings(settings, overrides)
        return self._translate(text, settings)

    @staticmethod
    def _require_confirmation(confirmed: bool) -> None:
        if confirmed is not True:
            raise TranslationError("confirmation_required")

    @staticmethod
    def _require_credentials(settings: _Settings) -> None:
        if not settings.appid or not settings.secret:
            raise TranslationError("not_configured")

    def _translate(self, text: str, settings: _Settings) -> dict[str, Any]:
        chunks = chunk_text(text)
        self._require_credentials(settings)
        deadline = self._limiter.clock() + self._total_timeout
        translated: list[str] = []
        for chunk in chunks:
            if not chunk.strip():
                translated.append(chunk)
                continue
            try:
                salt = self._salt_factory()
                form = {"q": chunk, "from": settings.source, "to": settings.target,
                        "appid": settings.appid, "salt": salt,
                        "sign": baidu_signature(settings.appid, chunk, salt, settings.secret)}
                body = urlencode(form, encoding="utf-8", errors="strict").encode("ascii")
                result = self._limiter.call(
                    lambda timeout: self._transport(BAIDU_ENDPOINT, body,
                        {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}, timeout),
                    deadline=deadline, timeout=self._timeout,
                )
                if not isinstance(result, dict):
                    raise TranslationError("invalid_response")
                code = str(result.get("error_code", "52000"))
                if code != "52000":
                    raise TranslationError(code)
                rows = result.get("trans_result")
                if not isinstance(rows, list) or not rows or any(
                    not isinstance(row, dict) or not isinstance(row.get("dst"), str) or not row["dst"].strip()
                    for row in rows
                ):
                    raise TranslationError("invalid_response")
                translated.append("\n".join(row["dst"] for row in rows))
            except TranslationError:
                raise
            except TimeoutError:
                raise TranslationError("timeout") from None
            except Exception:
                # Some HTTP/OS exceptions contain URLs or request data. Never echo them.
                raise TranslationError("network_error") from None
        return {"response_text": "\n".join(translated), "provider": PROVIDER,
                "source": settings.source, "target": settings.target, "chunks": len(chunks)}
