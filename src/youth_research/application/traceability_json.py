"""Parse stored traceability JSON without exposing malformed input."""
import json

ASSET_JSON_FIELDS = ("type_metadata_json", "na_reasons_json")
EXPERIMENT_JSON_FIELDS = ("parameters_json", "environment_json", "configuration_json", "na_reasons_json")


def parse_json(value, *, object_only=False):
    if value is None:
        return None, False
    try:
        data = json.loads(value)
    except (ValueError, TypeError, RecursionError):
        return None, True
    if object_only and not isinstance(data, dict):
        return None, True
    return data, False


def parse_fields(row, fields):
    values, malformed = {}, []
    for field in fields:
        values[field], invalid = parse_json(
            row[field], object_only=field in (*ASSET_JSON_FIELDS, "environment_json", "parameters_json"),
        )
        if invalid:
            malformed.append(field)
    return values, malformed
