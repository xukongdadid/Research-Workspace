"""Shared validation for asset creation and editing."""
import json

from youth_research.application.traceability_json import parse_json

from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.security_policy import (
    canonical_asset_type, has_value, missing_asset_metadata, validate_ownership_classification,
)


def asset_fields(
    *, asset_type, project_id, default_confidentiality="internal", existing=None,
    enforce_schema=True, type_metadata=None, na_reasons=None, **changes,
):
    previous = existing or {}
    fields = {
        "secondary_type": "", "ownership": "personal", "visibility_level": "L1",
        "confidentiality_level": default_confidentiality, "data_classification": "research_internal",
        "license_info": "", "classification_reason": "",
    }
    unknown = changes.keys() - fields.keys()
    if unknown:
        raise ValidationError("Unknown asset fields")
    for key, default in fields.items():
        fields[key] = changes.get(key, previous.get(key, default))
    if fields["confidentiality_level"] is None:
        fields["confidentiality_level"] = default_confidentiality
    if any(not isinstance(value, str) for value in fields.values()):
        raise ValidationError("Expected text asset controls")
    metadata = parse_json(previous.get("type_metadata_json", "{}"), object_only=True)[0] if type_metadata is None else type_metadata
    reasons = parse_json(previous.get("na_reasons_json", "{}"), object_only=True)[0] if na_reasons is None else na_reasons
    if not isinstance(metadata, dict) or not isinstance(reasons, dict):
        raise ValidationError("Expected metadata and N/A reasons objects")
    if "classification_reason" not in changes and type_metadata is not None:
        fields["classification_reason"] = metadata.get("classification_reason", fields["classification_reason"])
    if not isinstance(fields["classification_reason"], str):
        raise ValidationError("Expected text classification reason")
    if any(not isinstance(reason, str) for reason in reasons.values()):
        raise ValidationError("Expected text N/A reasons")
    license_value = metadata.get("license")
    if not fields["license_info"].strip() and isinstance(license_value, str) and has_value(license_value):
        fields["license_info"] = license_value.strip()
    try:
        canonical_asset_type(asset_type)
        validate_ownership_classification(
            fields["ownership"], fields["visibility_level"], fields["confidentiality_level"],
            fields["data_classification"], project_id,
        )
        if enforce_schema or type_metadata is not None or na_reasons is not None:
            missing = missing_asset_metadata(asset_type, metadata, reasons, fields["classification_reason"])
            if missing:
                raise ValueError("Missing required metadata: " + ", ".join(missing))
    except ValueError as error:
        raise ValidationError(str(error)) from error
    return dict(fields, asset_type=asset_type, type_metadata_json=json.dumps(metadata, ensure_ascii=False),
                na_reasons_json=json.dumps(reasons, ensure_ascii=False))
