"""Default-deny decisions for trusted identity, scope and resource attributes."""

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class DomainScope(StrEnum):
    RESEARCH = "research"
    LIFE = "life"
    SYSTEM = "system"


class VisibilityLevel(StrEnum):
    L0_LIFE_PRIVATE = "L0"
    L1_RESEARCH_PRIVATE = "L1"
    L2_PROJECT_COLLAB = "L2"
    L3_ADVISOR_READING = "L3"
    L4_SUBMISSION_CANDIDATE = "L4"
    L5_ARCHIVED_READONLY = "L5"
    L6_SECURITY_METADATA = "L6"


class ConfidentialityLevel(StrEnum):
    INTERNAL = "internal"
    RESTRICTED = "restricted"
    CONFIDENTIAL = "confidential"


class UserRole(StrEnum):
    STUDENT = "student"
    ADVISOR = "advisor"
    DEPARTMENT_HEAD = "department_head"
    ADMIN = "admin"
    AUDITOR = "auditor"


class Action(StrEnum):
    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    SHARE = "share"
    SUBMIT = "submit"
    REVIEW = "review"
    APPROVE_ARCHIVE = "approve_archive"
    EXPORT = "export"
    DOWNLOAD = "download"
    REVOKE = "revoke"
    PUBLISH = "publish"


class ProjectRole(StrEnum):
    VIEWER = "viewer"
    CONTRIBUTOR = "contributor"
    MANAGER = "manager"


class ResourceState(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PENDING = "pending"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class AssetType:
    label: str
    required_metadata: tuple[str, ...]


CANONICAL_ASSET_TYPES = MappingProxyType({
    "experiment_record": AssetType(
        "实验/仿真记录",
        ("goal", "hypothesis", "plan", "inputs_outputs", "parameters", "status", "conclusion", "logs"),
    ),
    "text_data": AssetType(
        "文本数据",
        ("source", "collected_at", "authorization", "desensitization_level", "encoding", "delimiter", "field_dictionary", "missing_value_policy", "unit", "record_count"),
    ),
    "structured_table": AssetType(
        "表格/结构化数据",
        ("schema_doc", "primary_key", "record_count", "quality_report"),
    ),
    "simulation_code": AssetType(
        "仿真源代码",
        ("language_version", "dependencies", "os_env", "compiler", "solver", "io_spec", "gpu_parallel", "no_server_exec", "entry_command", "commit_sha", "license"),
    ),
    "analysis_code": AssetType(
        "分析代码",
        ("repo_snapshot", "commit_sha", "dependencies", "parameters", "io_links"),
    ),
    "config_params": AssetType(
        "配置与参数",
        ("runtime_config", "parameter_set", "secrets_stripped"),
    ),
    "environment_def": AssetType(
        "环境定义",
        ("os", "dependency_lock", "environment_hash"),
    ),
    "model": AssetType(
        "模型",
        ("format", "version", "training_data_version", "license", "checksum_sha256"),
    ),
    "result_output": AssetType(
        "结果与输出",
        ("experiment_version_id", "logs", "checksum_sha256"),
    ),
    "figure": AssetType(
        "图表",
        ("editable_source", "caption", "paper_location"),
    ),
    "document": AssetType(
        "文档",
        ("author", "version", "confidentiality", "status"),
    ),
    "achievement": AssetType(
        "成果",
        ("proof_material", "contributors", "project_link", "license"),
    ),
    "external_resource": AssetType(
        "外部资源登记",
        ("source", "version", "license", "fetched_at", "snapshot_note"),
    ),
    "other": AssetType(
        "其他",
        ("classification_reason",),
    ),
})

LEGACY_ASSET_TYPE_MAP = MappingProxyType({
    "experiment": "experiment_record",
    "data": "structured_table",
    "code": "simulation_code",
    "config": "config_params",
    "model": "model",
    "result": "result_output",
    "figure": "figure",
    "document": "document",
    "achievement": "achievement",
    "other": "other",
})

DENIED = "无权访问此内容或内容不存在"


@dataclass(frozen=True)
class AccessSubject:
    user_id: str
    role: UserRole
    life_unlocked: bool = False
    project_membership: ProjectRole | None = None
    project_id: str | None = None
    membership_active: bool = False
    in_org_scope: bool = False
    in_guidance_scope: bool = False
    valid_grant: bool = False


@dataclass(frozen=True)
class AccessResource:
    owner_id: str
    domain: DomainScope
    visibility: VisibilityLevel
    confidentiality: ConfidentialityLevel = ConfidentialityLevel.INTERNAL
    project_id: str | None = None
    state: ResourceState = ResourceState.DRAFT
    allow_fulltext: bool = False
    metadata_only: bool = False
    private_content: bool = False
    rejecting: bool = False
    review_reason: str = ""


_PRIVATE_ACTIONS = frozenset({Action.READ, Action.CREATE, Action.UPDATE, Action.DELETE})
_PROJECT_ACTIONS = {
    ProjectRole.VIEWER: frozenset({Action.READ}),
    ProjectRole.CONTRIBUTOR: frozenset({Action.READ, Action.CREATE}),
    ProjectRole.MANAGER: _PRIVATE_ACTIONS | {
        Action.SHARE, Action.SUBMIT, Action.REVOKE, Action.EXPORT, Action.DOWNLOAD,
    },
}
_SUPERVISORS = frozenset({UserRole.ADVISOR, UserRole.DEPARTMENT_HEAD})


def authorize_access(
    subject: AccessSubject, resource: AccessResource, action: Action,
) -> tuple[bool, str]:
    """Evaluate one action. Scope and grants must already be validated for this resource."""
    if _is_allowed(subject, resource, action):
        return True, ""
    return False, DENIED


def _is_allowed(subject: AccessSubject, resource: AccessResource, action: Action) -> bool:
    if not isinstance(subject.role, UserRole) or not isinstance(
        resource.confidentiality, ConfidentialityLevel
    ):
        return False
    level = resource.visibility
    owner = bool(subject.user_id) and subject.user_id == resource.owner_id
    if resource.domain == DomainScope.LIFE or level == VisibilityLevel.L0_LIFE_PRIVATE:
        return (
            resource.domain == DomainScope.LIFE and level == VisibilityLevel.L0_LIFE_PRIVATE
            and owner and subject.life_unlocked is True and action in _PRIVATE_ACTIONS
        )
    if level == VisibilityLevel.L6_SECURITY_METADATA:
        return (
            resource.domain == DomainScope.SYSTEM and subject.in_org_scope
            and subject.role in {UserRole.ADMIN, UserRole.AUDITOR}
            and resource.metadata_only and not resource.allow_fulltext
            and not resource.private_content and action == Action.READ
        )
    if resource.domain != DomainScope.RESEARCH or subject.role in {UserRole.ADMIN, UserRole.AUDITOR}:
        return False

    member = (
        bool(resource.project_id) and subject.project_id == resource.project_id
        and subject.membership_active and subject.project_membership in _PROJECT_ACTIONS
    )
    supervised = subject.role in _SUPERVISORS and (
        subject.in_org_scope or subject.in_guidance_scope
    )
    if level == VisibilityLevel.L5_ARCHIVED_READONLY:
        if resource.state != ResourceState.ARCHIVED or not (owner or member or subject.valid_grant):
            return False
        if action == Action.READ:
            return owner or member or (
                subject.valid_grant and resource.confidentiality != ConfidentialityLevel.CONFIDENTIAL
            )
        return (
            action in {Action.DOWNLOAD, Action.EXPORT} and subject.valid_grant
            and resource.confidentiality != ConfidentialityLevel.CONFIDENTIAL
        )
    if level == VisibilityLevel.L4_SUBMISSION_CANDIDATE:
        if resource.state != ResourceState.PENDING:
            return False
        if owner:
            return action in {Action.READ, Action.REVOKE}
        if supervised or (member and subject.role in _SUPERVISORS):
            has_reason = isinstance(resource.review_reason, str) and bool(resource.review_reason.strip())
            return action in {Action.READ, Action.APPROVE_ARCHIVE} or (
                action == Action.REVIEW and (not resource.rejecting or has_reason)
            )
        return False
    if resource.state not in {ResourceState.DRAFT, ResourceState.ACTIVE}:
        return False
    if level == VisibilityLevel.L1_RESEARCH_PRIVATE:
        return owner and action in _PRIVATE_ACTIONS | {
            Action.SHARE, Action.SUBMIT, Action.EXPORT, Action.DOWNLOAD,
        }
    if level == VisibilityLevel.L2_PROJECT_COLLAB:
        if not member:
            return False
        return action in _PROJECT_ACTIONS[subject.project_membership] or (
            owner and subject.project_membership == ProjectRole.CONTRIBUTOR
            and action in {Action.UPDATE, Action.EXPORT, Action.DOWNLOAD}
        )
    if level == VisibilityLevel.L3_ADVISOR_READING:
        if owner:
            return action in {Action.READ, Action.EXPORT}
        return (
            supervised and action == Action.READ
            and not resource.allow_fulltext and not resource.private_content
        )
    return False

ASSET_TYPE_SCHEMAS = MappingProxyType({
    key: {
        "label": value.label,
        "group": next(group for group, keys in {
            "实验与数据": ("experiment_record", "text_data", "structured_table"),
            "代码与环境": ("simulation_code", "analysis_code", "config_params", "environment_def", "model"),
            "结果与成果": ("result_output", "figure", "document", "achievement"),
            "其他资源": ("external_resource", "other"),
        }.items() if key in keys),
        "description": f"登记{value.label}及其复现所需信息",
        "required_metadata": value.required_metadata,
        "optional_metadata": (
            "access_scope", "external_dependency_source", "external_dependency_version",
            *(("snapshot_inability_reason",) if key == "external_resource" else ()),
        ),
    }
    for key, value in CANONICAL_ASSET_TYPES.items()
})


def canonical_asset_type(value):
    canonical = LEGACY_ASSET_TYPE_MAP.get(value, value)
    if canonical not in ASSET_TYPE_SCHEMAS:
        raise ValueError("请选择有效的资产类型")
    return canonical


def has_value(value):
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().casefold() not in {"不适用", "n/a"}
    return value is not None and value not in ([], {})


def missing_asset_metadata(asset_type, metadata, na_reasons, classification_reason=""):
    return [
        field for field in ASSET_TYPE_SCHEMAS[canonical_asset_type(asset_type)]["required_metadata"]
        if (
            not has_value(classification_reason) if field == "classification_reason"
            else not has_value(metadata.get(field)) and not (
                isinstance(na_reasons.get(field), str) and has_value(na_reasons[field])
            )
        )
    ]


def validate_ownership_classification(
    ownership, visibility_level, confidentiality_level, data_classification, project_id=None,
):
    if ownership not in {"personal", "project"} or visibility_level not in {"L1", "L2"}:
        raise ValueError("资产归属或可见级别无效")
    if confidentiality_level not in set(ConfidentialityLevel):
        raise ValueError("保密级别无效")
    if data_classification not in {"public_reference", "research_internal", "restricted", "confidential"}:
        raise ValueError("科研资产的数据分类无效")
    if (ownership == "project" or visibility_level == "L2") and not project_id:
        raise ValueError("项目资产必须关联项目")
    if visibility_level == "L2" and ownership != "project":
        raise ValueError("项目协作可见级别要求项目归属")
