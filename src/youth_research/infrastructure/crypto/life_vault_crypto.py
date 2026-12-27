"""Windows CNG authenticated encryption for life vault containers and keys."""

import ctypes as c
import hashlib
import json
import os
from base64 import b64decode, b64encode

from youth_research.domain.task_errors import ValidationError

MAGIC = b"DWSLV1\x00\x01"
NONCE_SIZE = 12
TAG_SIZE = 16


class LifeVaultCryptoError(ValidationError):
    pass


class _AuthInfo(c.Structure):
    _fields_ = [
        ("size", c.c_uint32), ("version", c.c_uint32),
        ("nonce", c.c_void_p), ("nonce_size", c.c_uint32),
        ("aad", c.c_void_p), ("aad_size", c.c_uint32),
        ("tag", c.c_void_p), ("tag_size", c.c_uint32),
        ("mac_context", c.c_void_p), ("mac_size", c.c_uint32),
        ("aad_processed", c.c_uint32), ("data_processed", c.c_uint64),
        ("flags", c.c_uint32),
    ]


def _crypt(key, data, aad, nonce, tag, *, decrypt):
    if len(key) != 32 or len(nonce) != NONCE_SIZE or len(tag) != TAG_SIZE:
        raise LifeVaultCryptoError("Invalid vault encryption parameters")
    if os.name != "nt":
        raise LifeVaultCryptoError("Windows CNG is required")
    dll = c.WinDLL("bcrypt")
    pointer, length, wide = c.c_void_p, c.c_uint32, c.c_wchar_p

    def bind(name, *types):
        function = getattr(dll, "BCrypt" + name)
        function.argtypes = types
        function.restype = c.c_int32
        return function

    def check(status):
        if status:
            raise LifeVaultCryptoError("Vault encryption or authentication failed")

    open_provider = bind("OpenAlgorithmProvider", pointer, wide, wide, length)
    set_property = bind("SetProperty", pointer, wide, pointer, length, length)
    generate_key = bind("GenerateSymmetricKey", pointer, pointer, pointer, length, pointer, length, length)
    destroy_key = bind("DestroyKey", pointer)
    close_provider = bind("CloseAlgorithmProvider", pointer, length)
    transform = bind("Decrypt" if decrypt else "Encrypt",
                     pointer, pointer, length, pointer, pointer, length,
                     pointer, length, pointer, length)
    algorithm, handle = pointer(), pointer()
    check(open_provider(c.byref(algorithm), "AES", None, 0))
    try:
        mode = c.create_unicode_buffer("ChainingModeGCM")
        check(set_property(algorithm, "ChainingMode", mode, c.sizeof(mode), 0))
        check(generate_key(algorithm, c.byref(handle), None, 0, key, len(key), 0))
        nonce_buffer = c.create_string_buffer(nonce)
        aad_buffer = c.create_string_buffer(aad)
        tag_buffer = c.create_string_buffer(tag)
        info = _AuthInfo(
            c.sizeof(_AuthInfo), 1, c.addressof(nonce_buffer), len(nonce),
            c.addressof(aad_buffer) if aad else None, len(aad),
            c.addressof(tag_buffer), TAG_SIZE,
        )
        output = c.create_string_buffer(max(1, len(data)))
        written = length()
        try:
            check(transform(handle, data, len(data), c.byref(info), None, 0,
                            output, len(output), c.byref(written), 0))
            return output.raw[:written.value], tag_buffer.raw[:TAG_SIZE]
        finally:
            c.memset(output, 0, len(output))
    finally:
        if handle:
            destroy_key(handle)
        close_provider(algorithm, 0)


def encrypt_aes_gcm(key: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    ciphertext, tag = _crypt(key, plaintext, aad, nonce, bytes(TAG_SIZE), decrypt=False)
    return MAGIC + nonce + tag + ciphertext


def decrypt_aes_gcm(key: bytes, blob: bytes, aad: bytes = b"") -> bytes:
    nonce_end = len(MAGIC) + NONCE_SIZE
    tag_end = nonce_end + TAG_SIZE
    if len(blob) < tag_end or not blob.startswith(MAGIC):
        raise LifeVaultCryptoError("Invalid vault container")
    plaintext, _ = _crypt(key, blob[tag_end:], aad, blob[len(MAGIC):nonce_end],
                         blob[nonce_end:tag_end], decrypt=True)
    return plaintext


def derive_kek(secret: str, salt: bytes, iterations: int = 310000) -> bytes:
    if not isinstance(secret, str):
        raise LifeVaultCryptoError("Credential must be a string")
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations, dklen=32)


def generate_recovery_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    symbols = "".join(alphabet[value & 31] for value in os.urandom(16))
    return "DWS-" + "-".join(symbols[i:i + 4] for i in range(0, 16, 4))


def _dpapi():
    from youth_research.application.translation_service import WindowsDpapiProtector

    return WindowsDpapiProtector()


def wrap_key_store(dek: bytes, passphrase: str, recovery_code: str, *,
                   aad: bytes = b"", local_binding: bool = True,
                   passphrase_salt: bytes | None = None) -> bytes:
    slots = {}
    for name, secret in (("passphrase", passphrase), ("recovery", recovery_code)):
        salt = passphrase_salt if name == "passphrase" and passphrase_salt is not None else os.urandom(16)
        wrapped = encrypt_aes_gcm(derive_kek(secret, salt), dek, aad + name.encode("ascii"))
        slots[name] = b64encode(salt + wrapped).decode("ascii")
    return encode_key_store_slots(slots, local_binding=local_binding)


def key_store_slots(envelope: bytes) -> dict:
    slots = json.loads(envelope)
    if "dpapi" in slots:
        inner = _dpapi().unprotect(b64decode(slots["dpapi"], validate=True))
        slots = json.loads(inner)
    return {name: slots[name] for name in ("passphrase", "recovery")}


def encode_key_store_slots(slots: dict, *, local_binding: bool = True) -> bytes:
    inner = json.dumps(slots).encode("utf-8")
    if local_binding:
        protected = _dpapi().protect(inner)
        return json.dumps({"dpapi": b64encode(protected).decode("ascii")}).encode("utf-8")
    return inner


def unwrap_key_store(envelope: bytes, credential: str, *, recovery: bool = False,
                     aad: bytes = b"") -> bytes:
    name = "recovery" if recovery else "passphrase"
    try:
        slots = json.loads(envelope)
        if "dpapi" in slots:
            inner = _dpapi().unprotect(b64decode(slots["dpapi"], validate=True))
            slots = json.loads(inner)
        slot = b64decode(slots[name], validate=True)
        dek = decrypt_aes_gcm(derive_kek(credential, slot[:16]), slot[16:], aad + name.encode("ascii"))
        if len(dek) != 32:
            raise LifeVaultCryptoError("Invalid wrapped vault key")
        return dek
    except (ValueError, KeyError, TypeError, RuntimeError) as error:
        raise LifeVaultCryptoError("Vault credential or key store is invalid") from error
