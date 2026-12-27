"""Offline checks for an explicitly selected submission scope."""
import hashlib
import json
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.traceability_json import ASSET_JSON_FIELDS, EXPERIMENT_JSON_FIELDS, parse_fields
from youth_research.domain.entities.base import utc_now_iso
from youth_research.domain.security_policy import has_value, missing_asset_metadata

RULES = {
    "R1_metadata_completeness": "元数据完整性",
    "R2_file_integrity_acyclic": "文件完整性与循环依赖",
    "R3_experiment_traceability": "实验可追溯性",
    "R4_secrets_privacy_scan": "密钥与隐私扫描",
    "R5_path_portability": "路径可移植性",
    "R6_license_and_access": "许可证与访问范围",
    "R7_package_completeness": "提交包完整性",
    "R8_scope_confirmation": "提交范围确认",
}
SAFE_HASH_KEYS = {"commit_sha", "checksum_sha256", "sha256", "file_checksum_sha256", "environment_hash", "code_commit"}
SAFE_ID_KEYS = {
    "id", "user_id", "project_id", "paper_id", "asset_id", "version_id", "experiment_id",
    "literature_id", "run_id", "operation_id", "created_by_user_id", "source_asset_id",
    "target_asset_id", "depends_on_asset_id", "attachment_id", "asset_version_id", "parent_id", "owner_id",
}
_UUID_SUB_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
SENSITIVE_KEYS = {
    "key", "appid", "app_id", "api_key", "apikey", "secret", "secret_key", "token",
    "access_token", "refresh_token", "password", "passwd", "pwd", "private_key",
    "credential",
}
SENSITIVE_SUFFIXES = ("key", "secret", "token", "password", "passwd", "pwd", "credential", "appid")
# The structured-table schema uses primary_key to document a column name.
KEY_PATTERN = "|".join(sorted(SENSITIVE_KEYS)) + r"|(?!primary_key\b)[\w-]+_(?:" + "|".join(SENSITIVE_SUFFIXES) + ")"
SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{4,}|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{12,}|https?://[^/\s?#]+@|"
    r"(?:-----)?BEGIN [A-Z0-9 ]*PRIVATE KEY(?:-----)?|Bearer\s+[\w.-]{8,}|xox[baprs]-[\w-]{8,}|"
    rf"""(?<![A-Za-z0-9_])(?:{KEY_PATTERN}|x-auth-token|x-api-key|authorization|api[ -]key|secret[ -]key|access[ -]token|client[ -]secret|baidu[ -](?:api[ -])?(?:key|secret))["']?\s*[:=]\s*["']?(?!\s*(?:\*{3}|\[REDACTED\])(?=["'\s,;&}}]|$))[^\s"',;}}&*]+|"""
    # Exclude word-like identifiers with a zero-padded numeric suffix.
    r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]{32}(?![A-Za-z0-9]))(?![A-Za-z0-9]{0,24}[A-Za-z]{8,32}0{5,32}\d*(?![A-Za-z0-9]))"
    r"(?=[A-Za-z0-9]{0,31}[0-9])[A-Za-z0-9]{32}(?![A-Za-z0-9])",
    re.IGNORECASE,
)
PRIVACY = re.compile(
    r"life[_ -]private|生活私密|身份证|"
    r"(?<!\d)\d{6}[\s-]?\d{4}[\s-]?\d{2}[\s-]?\d{2}[\s-]?\d{3}[\dX](?!\d)|"
    r"(?<!\d)(?:(?:\+?86|0086)[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)|"
    r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:^|[/\\])(?:life|private_diary)(?:[/\\]|$)",
    re.IGNORECASE,
)
LOCAL_PATH = re.compile(r"[A-Z]:[\\/]+Users[\\/]+|/(?:Users|home)/", re.IGNORECASE)
HTTP_URL = re.compile(r"""https?://[^\s"'<>\\]+""", re.IGNORECASE)
HARD = {2, 4, 7}
MAX_JSON_UNWRAPS = 5


def private_submission_scope(conn, *, user_id, scope, project_id=None, paper_id=None, private=None):
    from youth_research.application.life_vault_service import private_entity_ids, private_search_entities

    if private is None:
        private = private_search_entities(conn, private_entity_ids(conn, user_id))
    if (any(row["data_classification"] == "life_private"
            or _private_path(row["original_path"]) or _private_path(row["managed_path"])
            for row in scope["assets"])
            or any(_private_path(row["snapshot_path"]) for row in scope["versions"])):
        return True
    targets = {("research_asset", row["id"]) for row in scope["assets"]}
    targets.update(("asset_version", row["id"]) for row in scope["versions"])
    targets.update(("experiment", row["id"]) for row in scope["experiments"])
    targets.update(("paper", str(row["paper_id"])) for row in scope.get("paper_uses", []))
    project_ids = ({project_id} if project_id is not None else set())
    project_ids.update(row["project_id"] for row in scope["assets"] if row["project_id"])
    if paper_id is not None:
        targets.add(("paper", paper_id))
        project_ids.update(row[0] for row in conn.execute(
            "SELECT project_id FROM project_paper_links WHERE paper_id=?", (paper_id,)))
    targets.update(("research_project", identity) for identity in project_ids)
    if targets & private:
        return True
    for identity in project_ids:
        targets.update(("literature_item", row[0]) for row in conn.execute(
            "SELECT literature_id FROM literature_project_links WHERE project_id=?", (identity,),
        ))
    if targets & private:
        return True
    note_rows = conn.execute(
        "SELECT n.id,n.project_id,n.literature_id,q.project_id AS question_project_id "
        "FROM reading_notes n LEFT JOIN question_notes qn ON qn.note_id=n.id "
        "LEFT JOIN evidence_questions q ON q.id=qn.question_id "
        "WHERE n.user_id=? AND n.is_deleted=0", (user_id,),
    )
    for row in note_rows:
        if (row["project_id"] in project_ids or row["question_project_id"] in project_ids
                or ("literature_item", row["literature_id"]) in targets):
            targets.add(("reading_note", row["id"]))
    if targets & private:
        return True
    for row in conn.execute(
        "SELECT a.id,a.original_path,a.managed_path,l.entity_type,l.entity_id "
        "FROM attachments a JOIN attachment_links l ON l.attachment_id=a.id "
        "WHERE a.user_id=? AND a.is_deleted=0", (user_id,),
    ):
        if (row["entity_type"], row["entity_id"]) in targets and (
            ("attachment", row["id"]) in private
            or any(_private_path(row[key]) for key in ("original_path", "managed_path"))
        ):
            return True
    return False


def _private_path(path):
    if not path:
        return False
    parts = str(path).replace(chr(92), "/").casefold().split("/")
    return (bool({"life", "private_diary"} & set(parts))
            or (parts[-2:-1] == ["private"]
                and parts[-1] in {"life-vault.key.json", "baidu-translation.dpapi"}))


def _sensitive_key(key):
    key = key.casefold()
    return key in SENSITIVE_KEYS or (
        key != "primary_key" and key.endswith(tuple("_" + suffix for suffix in SENSITIVE_SUFFIXES))
    )


def _credential_value(value):
    if isinstance(value, str):
        return value.strip().casefold() not in {"", "***", "[redacted]"}
    return value is not None and value not in ({}, [])


def _safe_field(key, value):
    if not isinstance(value, str):
        return False
    key = key.lower()
    if key in SAFE_HASH_KEYS:
        if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
            return True
        return bool(re.fullmatch(r"[0-9a-fA-F]{7,64}", value)) and not PRIVACY.search(value)
    if (key in SAFE_ID_KEYS or key.endswith("_id")) and _UUID_SUB_RE.fullmatch(value):
        return True
    if key in SAFE_ID_KEYS:
        return bool(re.fullmatch(r"[0-9a-fA-F-]{8,64}", value)) and not PRIVACY.search(value)
    return False


def _decode_nested(value):
    if not value.lstrip().startswith(("{", "[", '"')):
        return value
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        return value


def _plain_text(value):
    # Escaped quotes can also occur in prose containing a JSON fragment.
    value = re.sub(r"""\\+(?=["'])""", "", value)
    return HTTP_URL.sub(lambda match: unquote(match[0]), value)


_UUID_DIRECTORY = re.compile(
    r"(?<=[/\\])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=[/\\])",
    re.IGNORECASE,
)


def _scan_text(value, depth=0):
    if isinstance(value, dict):
        for key, item in value.items():
            if _sensitive_key(key) and _credential_value(item):
                yield None  # A credential was identified by its key.
            yield key
            if not _safe_field(key, item) and (not _sensitive_key(key) or _credential_value(item)):
                if key in {"managed_path", "snapshot_path"} and isinstance(item, str):
                    item = _UUID_DIRECTORY.sub("<uuid>", item)
                yield from _scan_text(item, depth)
    elif isinstance(value, list):
        for item in value:
            yield from _scan_text(item, depth)
    elif isinstance(value, str):
        decoded = _decode_nested(value) if depth < MAX_JSON_UNWRAPS else value
        if decoded != value:
            yield from _scan_text(decoded, depth + 1)
        elif not _UUID_SUB_RE.fullmatch(value.strip()):
            yield _plain_text(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield str(value)


def _contains_secret(value):
    return any(text is None or SECRET.search(text) for text in _scan_text(value))


def _contains_privacy(value):
    return any(text is not None and PRIVACY.search(_UUID_SUB_RE.sub("<uuid>", text)) for text in _scan_text(value))


def masked_label(value):
    return "***" if value and (_contains_secret(value) or _contains_privacy(value)) else value


def local_path(value):
    return LOCAL_PATH.search(HTTP_URL.sub("", value).replace(chr(92) * 2, chr(92)))


def _safe_url(match):
    try:
        url = urlsplit(match[0])
        return url._replace(netloc=url.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()
    except ValueError:
        return "***"


def _redact_value(value, depth=0):
    if isinstance(value, dict):
        return _redact_dict(value, depth)
    if isinstance(value, list):
        return [_redact_value(item, depth) for item in value]
    if isinstance(value, str):
        decoded = _decode_nested(value) if depth < MAX_JSON_UNWRAPS else value
        if decoded != value:
            redacted = _redact_value(decoded, depth + 1)
            return value if redacted == decoded else json.dumps(redacted, ensure_ascii=False)
        cleaned = HTTP_URL.sub(_safe_url, value)
        return "***" if local_path(cleaned) or _contains_secret(cleaned) or _contains_privacy(cleaned) else cleaned
    if isinstance(value, (int, float)) and not isinstance(value, bool) and PRIVACY.search(str(value)):
        return "***"
    return value


def _redact_dict(values, depth=0):
    return {
        _redact_value(key, depth): value if _safe_field(key, value)
        else "***" if _sensitive_key(key) and _credential_value(value)
        else _redact_value(value, depth)
        for key, value in values.items()
    }


def verified_file(path, checksum):
    if not path or not checksum:
        return False
    try:
        with Path(path).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == checksum
    except OSError:
        return False


MAX_SCAN_BYTES = 8 * 1024 * 1024
SCAN_CHUNK_BYTES = 64 * 1024
SCAN_LIMIT_NOTICE = "文件体积超过自动扫描上限，请人工确认无敏感凭据"

UNSCANNED_DOCUMENT = "二进制或受保护文档无法自动完成纯文本秘密扫描，请人工复核"


MAX_PDF_PAGES = 16
MAX_PDF_CHARS = 128 * 1024
MAX_PDF_METADATA_FIELDS = 64
MAX_PDF_METADATA_CHARS = 32 * 1024
MAX_PDF_CONTENT_BYTES = 512 * 1024


def _pdf_content(stream, remaining):
    from zlib import decompressobj

    raw = stream._data
    filters = stream.get("/Filter")
    if remaining < 0:
        raise ValueError("PDF content exceeds scan limits")
    if filters is None and len(raw) <= remaining:
        return raw
    if filters == "/FlateDecode" and not stream.get("/DecodeParms"):
        decoder = decompressobj()
        decoded = decoder.decompress(raw, remaining + 1)
        if len(decoded) <= remaining and decoder.eof:
            return decoded
    raise ValueError("Unsupported or oversized PDF content stream")


def _pdf_pages(reader):
    # PdfReader.pages flattens the entire tree before returning the first page.
    stack = [(iter([reader.root_object["/Pages"]]), None)]
    visited = 0
    while stack:
        children, inherited_resources = stack[-1]
        node = next(children, None)
        if node is None:
            stack.pop()
            continue
        visited += 1
        if visited > 128 or len(stack) > 32:
            raise ValueError("PDF page tree exceeds scan limits")
        node = node.get_object()
        resources = node.get("/Resources", inherited_resources)
        if node.get("/Type") == "/Page":
            yield node, resources
        else:
            stack.append((iter(node["/Kids"]), resources))


def _scan_pdf(path):
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, ContentStream, DecodedStreamObject

    secret = privacy = incomplete = False
    metadata_budget = MAX_PDF_METADATA_CHARS
    text_budget = MAX_PDF_CHARS
    content_budget = MAX_PDF_CONTENT_BYTES

    def inspect(text):
        nonlocal secret, privacy
        secret |= _contains_secret(text)
        privacy |= _contains_privacy(text)

    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream, strict=True)
            if reader.is_encrypted:
                return False, False, True
            root = reader.root_object
            names = root.get("/Names")
            incomplete = "/Metadata" in root or "/AcroForm" in root
            if names is not None:
                incomplete |= "/EmbeddedFiles" in names.get_object()
            # Inspect every string-valued document info field, including custom keys.
            metadata = reader.metadata or {}
            for index, key in enumerate(metadata):
                if index == MAX_PDF_METADATA_FIELDS:
                    incomplete = True
                    break
                value = metadata[key]
                if isinstance(value, str):
                    inspect(value[:metadata_budget])
                    incomplete |= len(value) > metadata_budget
                    metadata_budget = max(0, metadata_budget - len(value))
                else:
                    incomplete = True
            for index, (page, resources) in enumerate(_pdf_pages(reader)):
                if index == MAX_PDF_PAGES:
                    incomplete = True
                    break
                incomplete |= "/Annots" in page
                contents = page.get("/Contents")
                if contents is None:
                    continue
                contents = contents.get_object()
                streams = contents if isinstance(contents, ArrayObject) else [contents]
                combined = bytearray()
                for part in streams:
                    data = _pdf_content(part.get_object(), content_budget - 1)
                    content_budget -= len(data) + 1
                    combined.extend(data)
                    combined.extend(b"\n")
                bounded = DecodedStreamObject()
                bounded.set_data(bytes(combined))
                # Inspect literal text operands without expanding forms or font streams.
                # Documents using such encodings require manual review as well.
                resources = resources.get_object() if resources else {}
                incomplete |= bool(resources.get("/XObject") or resources.get("/Font"))
                pieces = []
                for operands, operator in ContentStream(bounded, reader).operations:
                    if operator not in {b"Tj", b"TJ", b"'", b'"'}:
                        continue
                    values = operands[0] if operator == b"TJ" else operands[-1:]
                    for value in values:
                        if isinstance(value, str):
                            pieces.append(value[:text_budget])
                            incomplete |= len(value) > text_budget
                            text_budget = max(0, text_budget - len(value))
                        elif isinstance(value, bytes):
                            incomplete = True
                inspect("".join(pieces))
                inspect("\n".join(pieces))
    except Exception:
        # Malformed and unsupported PDFs still require explicit manual review.
        incomplete = True
    return secret, privacy, incomplete


def scan_file(path, *, file_name=None):
    if not path:
        return False, False, False
    path = Path(path)
    is_pdf = Path(file_name or path).suffix.lower() == ".pdf"
    try:
        if path.stat().st_size > MAX_SCAN_BYTES:
            return False, False, SCAN_LIMIT_NOTICE
        if is_pdf:
            return _scan_pdf(path)
        data = bytearray()
        with path.open("rb") as stream:
            while chunk := stream.read(SCAN_CHUNK_BYTES):
                if len(data) + len(chunk) > MAX_SCAN_BYTES:
                    return False, False, SCAN_LIMIT_NOTICE
                data.extend(chunk)
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            content = data.decode("utf-16")
        elif b"\0" in data:
            even, odd = data[::2], data[1::2]
            if odd.count(0) > len(odd) / 2 and not even.count(0):
                content = data.decode("utf-16-le")
            elif even.count(0) > len(even) / 2 and not odd.count(0):
                content = data.decode("utf-16-be")
            else:
                # CJK text can outweigh the ASCII portion of BOM-less UTF-16.
                # Scan both byte orders before deferring binary classification.
                for encoding in ("utf-16-le", "utf-16-be"):
                    try:
                        candidate = data.decode(encoding)
                    except UnicodeError:
                        continue
                    secret, privacy = _contains_secret(candidate), _contains_privacy(candidate)
                    if secret or privacy:
                        return secret, privacy, False
                return False, False, True
        else:
            content = data.decode("utf-8-sig")
        if any(ord(char) < 32 and char not in "\t\r\n\f" for char in content):
            secret, privacy = _contains_secret(content), _contains_privacy(content)
            return secret, privacy, not (secret or privacy)
    except (OSError, UnicodeError):
        return False, False, True
    secret, privacy = _contains_secret(content), _contains_privacy(content)
    return secret, privacy, False


def row_text(*rows):
    return "\n".join(
        text for row in rows
        for text in _scan_text(row) if text is not None
    )


def masked_filename(path):
    if not path:
        return None
    return Path(masked_label(path).replace(chr(92), "/")).name


class PreSubmissionCheckService:
    def __init__(self, research):
        self.research = research
        self.manager = research.manager
        self.user = research.user

    def run_check(self, project_id, asset_ids=None, paper_id=None, confirmed=False):
        from .life_vault_service import private_entity_ids, private_search_entities, references_private_ids

        hashes = {}
        scans = {}

        def integrity(path, checksum):
            key = (path, checksum)
            if key not in hashes:
                hashes[key] = verified_file(path, checksum)
            return hashes[key]

        def recoverable(version):
            return version["snapshot_status"] == "available" and integrity(
                version["snapshot_path"], version["checksum_sha256"],
            )

        with self.manager.read_connection() as conn:
            initial_private = private_search_entities(conn, private_entity_ids(conn, self.user))
            private = initial_private.copy()
            project = self.research._owned(conn, "research_projects", project_id)
            unresolved, package = self.research.submission_scope(
                conn, project_id=project_id, paper_id=paper_id, asset_ids=asset_ids, recoverable=recoverable,
            )
            target = self.research._owned(conn, "papers", paper_id) if paper_id is not None else project
            hidden_project = ("research_project", project_id) in private
            hidden_paper = ("paper", paper_id) in private
            private_scope = private_submission_scope(
                conn, user_id=self.user, scope=package, project_id=project_id, paper_id=paper_id, private=private,
            )
            private.update(
                ("research_asset", row["id"]) for row in package["assets"]
                if any(_private_path(row[key]) for key in ("original_path", "managed_path"))
            )
            private.update(
                ("asset_version", row["id"]) for row in package["versions"]
                if _private_path(row["snapshot_path"]) or ("research_asset", row["asset_id"]) in private
            )
            private_ids = {identity for _, identity in private}
            for kind, rows in package.items():
                package[kind] = [
                    row for row in rows
                    if not references_private_ids(row.values(), private_ids)
                ]
            visible_versions = {row["id"] for row in package["versions"]}
            visible_experiments = {row["id"] for row in package["experiments"]}
            package["bindings"] = [
                row for row in package["bindings"]
                if row["version_id"] in visible_versions and row["experiment_id"] in visible_experiments
            ]
            names = {}
            for row in conn.execute("""
                SELECT a.id,a.name,v.version_label FROM research_assets a
                JOIN asset_versions v ON v.asset_id=a.id
                WHERE a.user_id=? AND a.project_id=? AND a.is_deleted=0
            """, (self.user, project_id)):
                if ("research_asset", row["id"]) in private:
                    continue
                key = (row["name"].strip().casefold(), row["version_label"].casefold())
                names.setdefault(key, set()).add(row["id"])
        unresolved_ids = {asset["id"] for asset in unresolved}
        scope_target = ("paper", paper_id) if paper_id is not None else ("research_project", project_id)
        selected = [row["id"] for row in package["assets"]]
        findings = {index: [] for index in range(1, 9)}
        if private_scope:
            findings[4].append(("failed", "F30: Submission scope contains private data", None))
        scope = []
        assets_by_id = {row["id"]: row for row in package["assets"]}
        versions_by_asset = {identity: [] for identity in selected}
        for version in package["versions"]:
            identity = version["asset_id"]
            if identity not in versions_by_asset:
                continue
            versions_by_asset[identity].append(version)
            key = (assets_by_id[identity]["name"].strip().casefold(), version["version_label"].casefold())
            names.setdefault(key, set()).add(identity)
        for asset in package["assets"]:
            identity = asset["id"]
            asset_target = ("research_asset", identity)
            pinned = paper_id is not None
            scoped_versions = versions_by_asset[identity]
            values, malformed = parse_fields(asset, ASSET_JSON_FIELDS)
            metadata = values["type_metadata_json"] or {}
            reasons = values["na_reasons_json"] or {}
            if malformed:
                findings[1].append(("failed", "元数据 JSON 格式损坏", asset_target))
            kind = asset["canonical_asset_type"]
            missing = missing_asset_metadata(kind, metadata, reasons, asset["classification_reason"])
            if missing or not scoped_versions or any(
                not all(has_value(v[k]) for k in ("change_notes", "created_by_user_id", "version_label"))
                for v in scoped_versions
            ):
                findings[1].append(("failed", "缺少必填元数据或版本变更说明", asset_target))
            path = asset["managed_path"] or asset["original_path"]
            valid_file = not pinned and integrity(path, asset["checksum_sha256"])
            snapshots = [v for v in scoped_versions if recoverable(v)]
            snapshot = bool(scoped_versions) and len(snapshots) == len(scoped_versions)
            if pinned:
                valid_file = snapshot
            duplicate = any(
                len(names.get((asset["name"].strip().casefold(), v["version_label"].casefold()), ())) > 1
                for v in scoped_versions
            )
            recorded = [v for v in scoped_versions if v["snapshot_path"]]
            broken = any(not integrity(v["snapshot_path"], v["checksum_sha256"]) for v in recorded)
            unresolved_name = _redact_value(asset["name"]) if pinned and identity in unresolved_ids else None
            if unresolved_name:
                findings[2].append(("failed", f"Missing recoverable version: {unresolved_name}", asset_target))
            if duplicate or broken or (asset["source_type"] != "external_link" and (not valid_file or not snapshot)):
                findings[2].append(("failed", "文件缺失、校验失败或名称版本冲突", asset_target))
            rows = (asset, *scoped_versions)
            metadata_secret = any(_contains_secret(row) for row in rows)
            privacy = any(_contains_privacy(row) for row in rows)
            scan_keys = {(v["snapshot_path"], v["checksum_sha256"], v["original_path"] or asset["original_path"])
                         for v in scoped_versions}
            if not pinned:
                scan_keys.add((path, asset["checksum_sha256"], asset["original_path"]))
            has_file_secret = False
            for key in scan_keys:
                if key not in scans:
                    scans[key] = scan_file(key[0], file_name=key[2])
                file_secret, file_privacy, unscanned = scans[key]
                has_file_secret |= file_secret
                privacy |= file_privacy
                if unscanned:
                    note = UNSCANNED_DOCUMENT if unscanned is True else unscanned
                    findings[4].append(("needs_confirm", note, asset_target))
            if has_file_secret:
                findings[4].append(("failed", "在文件内容中检测到敏感凭据，请清理后重试检查", asset_target))
            if metadata_secret:
                findings[4].append(("failed", "在资产描述或元数据中检测到敏感凭据，请清理后重试检查", asset_target))
            if not (has_file_secret or metadata_secret) and (privacy or asset["data_classification"] == "life_private"):
                findings[4].append(("needs_confirm", "检测到隐私信息 ***", asset_target))
            source = metadata.get("external_dependency_source")
            dependency_version = metadata.get("external_dependency_version")
            portable = (
                isinstance(source, str) and has_value(source) and not local_path(source)
                and isinstance(dependency_version, str) and has_value(dependency_version)
                and not local_path(dependency_version)
            )
            free_text_path = local_path(row_text(
                {key: value for key, value in asset.items() if key not in {"original_path", "managed_path"}},
                *({key: value for key, value in version.items() if key not in {"snapshot_path", "original_path", "managed_path"}}
                  for version in scoped_versions),
            ))
            original_path = LOCAL_PATH.search(asset["original_path"] or "") and not (
                snapshot or (asset["managed_path"] and valid_file)
            )
            if (free_text_path or original_path) and not portable:
                findings[5].append(("needs_confirm", "发现本机绝对路径", asset_target))
            license_required = kind in {"simulation_code", "analysis_code", "model", "external_resource", "achievement"}
            licensed = any(has_value(value) for value in (
                asset["license_info"], metadata.get("license"), reasons.get("license"), reasons.get("license_info"),
            ))
            access_required = (
                asset["confidentiality_level"] != "internal"
                or asset["data_classification"] in {"restricted", "confidential"}
            )
            if (license_required and not licensed) or (
                access_required and not has_value(metadata.get("access_scope"))
            ):
                findings[6].append(("failed", "缺少许可证或受控访问范围", asset_target))
            external_exception = (
                kind == "external_resource" and asset["source_type"] == "external_link"
                and not path and not recorded and has_value(metadata.get("snapshot_inability_reason"))
            )
            if unresolved_name:
                findings[7].append(("failed", f"Missing recoverable version: {unresolved_name}", asset_target))
            if broken or (not external_exception and (not snapshot or (bool(path) and not valid_file))):
                findings[7].append(("failed", "提交文件缺失、已变化或没有可恢复快照", asset_target))

            scope_path = scoped_versions[0]["snapshot_path"] if pinned and scoped_versions else path if not pinned else None
            scope.append({
                "asset_id": identity,
                "name": _redact_value(asset["name"]),
                "version_ids": [v["id"] for v in scoped_versions],
                "versions": [
                    {"id": v["id"], "label": _redact_value(v["version_label"]),
                     "file": masked_filename(v["snapshot_path"])}
                    for v in scoped_versions
                ],
                "version_label": " / ".join(_redact_value(v["version_label"]) for v in scoped_versions),
                "file": masked_filename(scope_path),
                "metadata_fields": sorted(_redact_value(k) for k in metadata),
                "metadata": _redact_dict(metadata),
                "na_reasons": _redact_dict(reasons),
                "canonical_asset_type": kind,
                "secondary_type": _redact_value(asset["secondary_type"]),
                "ownership": asset["ownership"],
                "data_classification": masked_label(asset["data_classification"]),
                "license_info": _redact_value(asset["license_info"]),
                "classification_reason": _redact_value(asset["classification_reason"]),
                "external_url": _redact_value(asset["external_url"]),
                "visibility_level": asset["visibility_level"],
                "confidentiality_level": asset["confidentiality_level"],
            })
        graph = TopologicalSorter()
        for row in package["dependencies"]:
            graph.add(row["source_asset_id"], row["target_asset_id"])
        try:
            graph.prepare()
        except CycleError:
            findings[2].append(("failed", "存在循环依赖", None))
        versions_by_id = {row["id"]: row for row in package["versions"]}
        for experiment in package["experiments"]:
            identity = experiment["id"]
            experiment_target = ("experiment", identity)
            values, malformed = parse_fields(experiment, EXPERIMENT_JSON_FIELDS)
            reasons = values["na_reasons_json"] or {}
            present = {
                binding["role"] for binding in package["bindings"]
                if binding["experiment_id"] == identity and recoverable(versions_by_id[binding["version_id"]])
            }
            missing = [role for role in ("data", "code", "config", "environment", "output") if role not in present]
            if malformed:
                findings[3].append(("failed", "实验参数或环境 JSON 格式损坏", experiment_target))
            if not has_value(values["parameters_json"]):
                missing.append("parameters")
            if any(not isinstance(reasons.get(key), str) or not has_value(reasons[key]) for key in missing):
                findings[3].append(("failed", "实验缺少可恢复绑定或参数", experiment_target))
            if local_path(row_text(experiment)):
                findings[5].append(("needs_confirm", "发现实验记录中的本机绝对路径", experiment_target))
        other_rows = [
            (scope_target, target),
            *((("experiment", row["id"]), row) for row in package["experiments"]),
            *((("experiment", row["experiment_id"]), row) for row in package["bindings"]),
            *((("research_asset", row["asset_id"]), row) for row in package["paper_uses"]),
            *((("research_asset", row["source_asset_id"]), row) for row in package["dependencies"]),
        ]
        for origin, row in other_rows:
            if origin in private:
                continue
            if _contains_secret(row):
                findings[4].append(("failed", "在资产描述或元数据中检测到敏感凭据，请清理后重试检查", origin))
            elif _contains_privacy(row):
                findings[4].append(("needs_confirm", "检测到隐私信息 ***", origin))
        if not selected:
            findings[7].append(("failed", "提交范围没有资产", None))
        if confirmed is not True:
            findings[8].append(("needs_confirm", "请确认资产、版本、元数据与可见范围", None))
        def scope_label(value):
            return None if references_private_ids((value,), private_ids) else _redact_value(value)

        summary = {
            "project_id": None if hidden_project else project_id,
            "project_name": None if hidden_project else scope_label(project["name"]),
            "paper_id": None if hidden_paper else paper_id,
            "paper_title": scope_label(target["title"]) if paper_id is not None and not hidden_paper else None,
            "assets": scope,
            "experiment_ids": [row["id"] for row in package["experiments"]],
            "experiments": [
                _redact_dict({"id": row["id"], "code_commit": row["code_commit"]})
                for row in package["experiments"]
            ],
            "bindings": _redact_value(package["bindings"]),
        }
        run_id, now = str(uuid4()), utc_now_iso()
        with self.manager.transaction() as conn:
            self.research._owned(conn, "research_projects", project_id)
            if paper_id is not None:
                self.research._owned(conn, "papers", paper_id)
            current_private = private_search_entities(conn, private_entity_ids(conn, self.user))
            if current_private - initial_private:
                raise ValidationError("F30: Submission scope changed during the check")
            conn.execute("INSERT INTO pre_submission_check_runs VALUES (?,?,?,?,?,?,?,?,?)",
                         (run_id, self.user, project_id, paper_id, json.dumps(selected), "checking",
                          json.dumps(summary, ensure_ascii=False), now, now))
            for index, (code, title) in enumerate(RULES.items(), 1):
                entries = findings[index]
                status = "failed" if any(entry[0] == "failed" for entry in entries) else "needs_confirm" if entries else "passed"
                details = "；".join(dict.fromkeys(entry[1] for entry in entries))
                targets = [origin for _, _, origin in entries if origin]
                target_type, target_id = next(
                    (origin for origin in targets if origin[0] == "experiment"),
                    targets[0] if targets else (None, None),
                )
                conn.execute("""INSERT INTO pre_submission_check_items
                    (id,run_id,rule_code,rule_title,status,detail_text,target_entity_type,target_entity_id,
                     acknowledged,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (str(uuid4()), run_id, code, title, status, details,
                     target_type, target_id,
                     int(index == 8 and confirmed is True), now, now))
            return self._result(conn, run_id, new_summary=summary)

    def _result(self, conn, run_id, *, new_summary=None):
        from .life_vault_service import private_check_run_ids, private_entity_ids, private_search_entities

        if new_summary is None:
            private = private_search_entities(conn, private_entity_ids(conn, self.user))
            if private_check_run_ids(conn, {identity for _, identity in private}, run_id=run_id):
                raise ValidationError("F30: Submission scope contains private data")
        items = [dict(row) for row in conn.execute(
            "SELECT * FROM pre_submission_check_items WHERE run_id=? ORDER BY rule_code", (run_id,))]
        statuses = {item["status"] for item in items}
        status = next((value for value in ("failed", "needs_confirm", "exception") if value in statuses), "passed")
        conn.execute("UPDATE pre_submission_check_runs SET status=?,updated_at=? WHERE id=?", (status, utc_now_iso(), run_id))
        run = dict(conn.execute("SELECT * FROM pre_submission_check_runs WHERE id=?", (run_id,)).fetchone())
        summary = new_summary if new_summary is not None else json.loads(run["summary_json"])
        return dict(run, run_id=run_id, items=items, summary=summary,
                    project_id=summary["project_id"], paper_id=summary["paper_id"])

    def confirm_or_register_exception(self, run_id, rule_code, action, exception_reason=None):
        if not isinstance(rule_code, str) or rule_code not in RULES:
            raise ValidationError("无效的检查规则编号")
        with self.manager.transaction() as conn:
            item = conn.execute("""SELECT i.* FROM pre_submission_check_items i
                JOIN pre_submission_check_runs r ON r.id=i.run_id
                WHERE r.user_id=? AND i.run_id=? AND i.rule_code=?""", (self.user, run_id, rule_code)).fetchone()
            if not item:
                raise ValidationError("Check item unavailable")
            project_id, paper_id = conn.execute(
                "SELECT project_id, paper_id FROM pre_submission_check_runs WHERE id=?", (run_id,),
            ).fetchone()
            self.research._owned(conn, "research_projects", project_id)
            if paper_id is not None:
                self.research._owned(conn, "papers", paper_id)
            index = list(RULES).index(rule_code) + 1
            if exception_reason is not None and (
                not isinstance(exception_reason, str) or _contains_secret(exception_reason) or _contains_privacy(exception_reason)
            ):
                raise ValidationError("Exception text contains masked credentials or private information (***)")
            if action == "confirm" and item["status"] == "needs_confirm":
                if index == 4 and not has_value(exception_reason):
                    raise ValidationError("R4 confirmation requires a reason")
                status, reason = "passed", exception_reason.strip() if index == 4 else None
            elif (action in {"exception", "register_exception"} and index not in HARD and index != 8
                  and item["status"] in {"failed", "needs_confirm"} and has_value(exception_reason)):
                status, reason = "exception", exception_reason.strip()
            else:
                raise ValidationError("Action unavailable for this check item")
            conn.execute("""UPDATE pre_submission_check_items SET status=?, exception_reason=?,
                acknowledged=1, updated_at=? WHERE id=?""", (status, reason, utc_now_iso(), item["id"]))
            return self._result(conn, run_id)
