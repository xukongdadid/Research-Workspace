"""Owner-scoped life backups, recovery drills, and client-encrypted sync."""

import base64
import binascii
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from uuid import uuid4

from youth_research.application import research_backup
from youth_research.application.auth_security_service import AuthorizationError
from youth_research.application.life_vault_service import LIFE_TABLES, _atomic_write
from youth_research.application.resource_ownership import import_archive_root
from youth_research.application.selective_migration import SelectiveMigration
from youth_research.application.org_rbac_service import AuthorizationPolicy
from youth_research.application.task_calendar_service import ValidationError


# Client ciphertext must contain at least one 16-byte sealed payload block.
# The detached GCM authentication tag is validated separately.
MIN_ENVELOPE_BYTES = 16


class MigrationBackupE2eeService(SelectiveMigration):
    ROUTES = {
        "migration/preview": "migration_preview",
        "migration/execute": "migration_execute",
        "migration/report": "migration_report",
        "ops/backup_create": "backup_create",
        "ops/recovery_drill": "recovery_drill",
        "ops/drill_reports": "drill_reports",
        "life_sync/status": "status",
        "life_sync/set_consent": "set_consent",
        "life_sync/push_envelope": "push_envelope",
        "life_sync/pull_envelopes": "pull_envelopes",
    }

    def __init__(self, auth, vault_for_session=None, archive_root=None):
        self.auth = auth
        self.vault_for_session = vault_for_session
        self.archive_root = Path(archive_root) if archive_root else import_archive_root(auth.db)

    def dispatch(self, route, token, actor, params, request_id):
        if route == "ops/backup_create":
            # The actor vault may use a separate connection manager for this archive.
            with self.auth.db.read_connection() as conn:
                session = self._require_owner(conn, token, actor, params)
            result = self.backup_create(session, **params)
            with self.auth.db.transaction() as conn:
                self.auth._audit(conn, actor, route, request_id)
            return result
        with self.auth.db.transaction() as conn:
            session = self._require_owner(conn, token, actor, params)
            result = getattr(self, self.ROUTES[route])(conn, session, **params)
            self.auth._audit(conn, actor, route, request_id)
            return result

    def _require_owner(self, conn, token, actor, params):
        session, _, _ = self.auth._session(conn, token)
        for key in ("owner_id", "user_id"):
            if params.pop(key, actor) != actor:
                raise AuthorizationError()
        if session["user_id"] != actor:
            raise AuthorizationError()
        policy = AuthorizationPolicy(self.auth)
        domain = params.get("domain", "life_local")
        if domain == "research_server":
            policy.require_admin(conn, actor)
        elif domain == "research_local":
            policy.require_local_research_export(conn, actor)
        else:
            policy.require_content(conn, actor, domain="life", owner_id=actor)
        return session

    def status(self, conn, session):
        actor = session["user_id"]
        row = conn.execute("""
            SELECT consent_enabled, unrecoverable_ack, e2ee_key_fingerprint
            FROM life_sync_consent_records WHERE user_id=?
            ORDER BY rowid DESC LIMIT 1
        """, (actor,)).fetchone()
        return {
            "consent_enabled": bool(row and row["consent_enabled"]),
            "unrecoverable_ack": bool(row and row["unrecoverable_ack"]),
            "e2ee_key_fingerprint": row["e2ee_key_fingerprint"] if row else "",
            "envelope_count": conn.execute(
                "SELECT count(*) FROM e2ee_life_envelopes WHERE user_id=?", (actor,),
            ).fetchone()[0],
        }

    def _life_vault(self, session, domain):
        if domain != "life_local":
            raise ValidationError("Unsupported backup domain")
        vault = self.vault_for_session(session["id"]) if self.vault_for_session else None
        if vault is None or vault.user_id != session["user_id"]:
            raise AuthorizationError()
        return vault

    def backup_create(self, session, domain, passphrase):
        if not isinstance(passphrase, str) or not passphrase:
            raise ValidationError("A backup passphrase is required")
        if domain in {"research_server", "research_local"}:
            actor = session["user_id"]
            backup_id = str(uuid4())
            path = self.archive_root / "backups" / f"{backup_id}.dwsresearch"
            raw = research_backup.create(self.auth.db, self.archive_root, domain, actor, passphrase)
            with self.auth.db.transaction() as conn:
                policy = AuthorizationPolicy(self.auth)
                if domain == "research_server":
                    policy.require_admin(conn, actor)
                else:
                    policy.require_local_research_export(conn, actor)
                path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(path, raw)
                try:
                    conn.execute("""
                        INSERT INTO backup_records
                        (id,user_id,backup_type,backup_path,manifest_json,checksum_sha256,created_at,domain_scope,status)
                        VALUES (?,?,'manual',?,?,?,?,'research','created')
                    """, (backup_id, actor, str(path), json.dumps({"domain": domain}),
                          sha256(raw).hexdigest(), self.auth.stamp()))
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
            return {"backup_id": backup_id, "domain": domain}
        vault = self._life_vault(session, domain)
        result = vault.create_life_backup(passphrase=passphrase)
        with self.auth.db.read_connection() as conn:
            record = conn.execute(
                "SELECT id FROM backup_records WHERE user_id=? AND backup_path=? AND domain_scope='life'",
                (session["user_id"], result["path"]),
            ).fetchone()
        return {"backup_id": record["id"], "domain": domain}

    def recovery_drill(self, conn, session, domain, backup_id, passphrase):
        research = domain in {"research_server", "research_local"}
        vault = None if research else self._life_vault(session, domain)
        if not isinstance(passphrase, str) or not passphrase:
            raise ValidationError("A backup passphrase is required")
        actor = session["user_id"]
        backup = conn.execute(
            "SELECT backup_path,checksum_sha256 FROM backup_records "
            "WHERE id=? AND user_id=? AND domain_scope=? "
            "AND (?=0 OR CASE WHEN json_valid(manifest_json) "
            "THEN json_extract(manifest_json, '$.domain') END=?)",
            (backup_id, actor, "research" if research else "life", research, domain),
        ).fetchone()
        if backup is None:
            raise AuthorizationError()
        path = Path(backup["backup_path"])
        try:
            raw = path.read_bytes()
        except OSError:
            raw = b""
        digest = sha256(raw).hexdigest()
        life_owners = {
            owner for table in LIFE_TABLES
            if "user_id" in {column[1] for column in conn.execute(f'PRAGMA table_info("{table}")')}
            for owner, in conn.execute(f'SELECT DISTINCT user_id FROM "{table}" WHERE user_id IS NOT NULL')
        } if domain == "research_server" else ()
        report = (research_backup.verify(raw, domain, passphrase, self.auth, actor, life_owners=life_owners)
                  if research else vault.verify_life_backup(BytesIO(raw), passphrase))
        if not raw:
            report["files_mismatch"] = max(1, report["files_mismatch"])
        if digest != backup["checksum_sha256"]:
            report["archive_checksum_ok"] = False
            report["status"] = "failed"
        else:
            report["archive_checksum_ok"] = True
        report.update(id=str(uuid4()), domain=domain, backup_id=backup_id,
                      created_at=self.auth.stamp())
        conn.execute("""
            INSERT INTO backup_drill_reports
            (id,actor_id,domain,backup_path,backup_sha256,db_integrity_ok,foreign_key_ok,
             files_checked,files_mismatch,rbac_smoke_ok,app_version,schema_version,status,
             report_json,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (report["id"], actor, domain, str(path), digest,
              *(report[key] for key in ("db_integrity_ok", "foreign_key_ok", "files_checked",
                                        "files_mismatch", "rbac_smoke_ok", "app_version",
                                        "schema_version", "status")),
              json.dumps(report), report["created_at"]))
        return report

    def drill_reports(self, conn, session, domain="life_local"):
        if domain not in {"life_local", "research_server", "research_local"}:
            raise ValidationError("Unsupported backup domain")
        return {"reports": [json.loads(row[0]) for row in conn.execute(
            "SELECT report_json FROM backup_drill_reports WHERE actor_id=? AND domain=? "
            "ORDER BY created_at DESC, rowid DESC", (session["user_id"], domain),
        )]}

    def set_consent(self, conn, session, consent_enabled, reauth_token, *,
                    unrecoverable_ack=False, e2ee_key_fingerprint=""):
        if type(consent_enabled) is not bool or type(unrecoverable_ack) is not bool:
            raise ValidationError("Consent and acknowledgement must be explicit booleans")
        if consent_enabled:
            if (not unrecoverable_ack or not isinstance(e2ee_key_fingerprint, str)
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", e2ee_key_fingerprint)):
                raise ValidationError("Acknowledgement and SHA-256 key fingerprint are required")
            vault = self.vault_for_session(session["id"]) if self.vault_for_session else None
            if vault is None or vault.user_id != session["user_id"] or vault.require_unlocked() is None:
                raise AuthorizationError()
        else:
            unrecoverable_ack = False
            e2ee_key_fingerprint = ""
        self.auth.consume_reauth(conn, session, reauth_token, "life_sync/set_consent")
        conn.execute("""
            INSERT INTO life_sync_consent_records
            (id,user_id,consent_enabled,unrecoverable_ack,e2ee_key_fingerprint,created_at)
            VALUES (?,?,?,?,?,?)
        """, (str(uuid4()), session["user_id"], consent_enabled, unrecoverable_ack,
              e2ee_key_fingerprint.lower(), self.auth.stamp()))
        return self.status(conn, session)

    @staticmethod
    def _cipher_bytes(value, minimum, maximum):
        if not isinstance(value, str) or len(value) > ((maximum + 2) // 3) * 4:
            raise ValidationError("Invalid ciphertext field")
        try:
            data = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise ValidationError("Invalid ciphertext encoding") from None
        if not minimum <= len(data) <= maximum or base64.b64encode(data).decode("ascii") != value:
            raise ValidationError("Invalid ciphertext field")
        return data

    def push_envelope(self, conn, session, envelope_type, cipher_nonce_b64, cipher_blob_b64,
                      auth_tag_b64, *, aad_json="{}"):
        consent = self.status(conn, session)
        if not consent["consent_enabled"]:
            raise AuthorizationError()
        if envelope_type not in ("life_record", "life_attachment", "life_snapshot") or aad_json != "{}":
            raise ValidationError("Unsupported envelope metadata")
        self._cipher_bytes(cipher_nonce_b64, 12, 12)
        payload = self._cipher_bytes(cipher_blob_b64, MIN_ENVELOPE_BYTES, 8 * 1024 * 1024)
        self._cipher_bytes(auth_tag_b64, 16, 16)
        # Best-effort screening. The server cannot authenticate ciphertext without
        # the client key. Unrecognized legacy encodings rely on the client AEAD contract.
        if len(set(payload)) <= 1 or all(byte < 32 or byte == 127 for byte in payload):
            raise ValidationError("Plaintext is forbidden in life envelopes")
        encodings = ["utf-8"]
        if payload.startswith((b"\xff\xfe", b"\xfe\xff")):
            encodings.append("utf-16")
        if payload.count(0) >= len(payload) // 4 or payload.startswith((b"{\x00", b"[\x00", b"\x00{", b"\x00[")):
            encodings.extend(("utf-16-le", "utf-16-be"))
        for encoding in encodings:
            try:
                decoded = payload.decode(encoding).lstrip("\ufeff")
            except UnicodeDecodeError:
                continue
            text = decoded.strip()
            printable_text = all(char.isprintable() or unicodedata.category(char) == "Cc"
                                 for char in decoded)
            json_text = text.startswith(("{", "[")) and text.endswith(("}", "]"))
            if printable_text or json_text:
                raise ValidationError("Plaintext is forbidden in life envelopes")
        fingerprint = consent["e2ee_key_fingerprint"]
        if conn.execute("""SELECT 1 FROM e2ee_life_envelopes
            WHERE user_id=? AND e2ee_key_fingerprint IN (?, '') AND cipher_nonce_b64=?""",
            (session["user_id"], fingerprint, cipher_nonce_b64),
        ).fetchone():
            raise ValidationError("Duplicate AES-GCM nonce")
        envelope_id = str(uuid4())
        try:
            conn.execute("""
                INSERT INTO e2ee_life_envelopes
                (id,user_id,envelope_type,cipher_nonce_b64,cipher_blob_b64,auth_tag_b64,
                 updated_at,e2ee_key_fingerprint)
                VALUES (?,?,?,?,?,?,?,?)
            """, (envelope_id, session["user_id"], envelope_type, cipher_nonce_b64,
                  cipher_blob_b64, auth_tag_b64, self.auth.stamp(), fingerprint))
        except sqlite3.IntegrityError as exc:
            if "e2ee_life_envelopes.cipher_nonce_b64" not in str(exc):
                raise
            raise ValidationError("Duplicate AES-GCM nonce") from None
        return {"id": envelope_id, "version": 1}

    def pull_envelopes(self, conn, session):
        if not self.status(conn, session)["consent_enabled"]:
            raise AuthorizationError()
        return [dict(row) for row in conn.execute(
            "SELECT * FROM e2ee_life_envelopes WHERE user_id=? ORDER BY rowid",
            (session["user_id"],),
        )]
