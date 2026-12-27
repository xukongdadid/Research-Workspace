"""Controlled assets and local submission check history."""
import re

from types import MappingProxyType

CANONICAL_ASSET_TYPES_015 = (
    "experiment_record",
    "text_data",
    "structured_table",
    "simulation_code",
    "analysis_code",
    "config_params",
    "environment_def",
    "model",
    "result_output",
    "figure",
    "document",
    "achievement",
    "external_resource",
    "other",
)
LEGACY_MAP_015 = MappingProxyType({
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

revision = "015"
down_revision = "014"
schema_version = "1.15.0"
name = "assets_traceability"
rebuilds_tables = True

LEVELS = "TEXT NOT NULL DEFAULT 'internal' CHECK({} IN ('internal','restricted','confidential'))"
ASSET_COLUMNS = {
    "secondary_type": "TEXT NOT NULL DEFAULT ''",
    "ownership": "TEXT NOT NULL DEFAULT 'personal' CHECK(ownership IN ('personal','project'))",
    "visibility_level": "TEXT NOT NULL DEFAULT 'L1' CHECK(visibility_level IN ('L1','L2'))",
    "confidentiality_level": LEVELS.format("confidentiality_level"),
    "data_classification": "TEXT NOT NULL DEFAULT 'research_internal' CHECK(data_classification IN ('public_reference','research_internal','restricted','confidential','life_private'))",
    "type_metadata_json": "TEXT NOT NULL DEFAULT '{}'",
    "na_reasons_json": "TEXT NOT NULL DEFAULT '{}'",
    "license_info": "TEXT NOT NULL DEFAULT ''",
    "classification_reason": "TEXT NOT NULL DEFAULT ''",
}
TRACE_COLUMNS = dict.fromkeys(
    ("random_seed", "run_log_path", "run_log_excerpt", "failure_reason", "responsible_person", "device_info"),
    "TEXT",
)
TRACE_COLUMNS["na_reasons_json"] = "TEXT NOT NULL DEFAULT '{}'"
LEGACY = tuple(LEGACY_MAP_015)
STATUSES = "'checking','passed','failed','needs_confirm','exception'"


def _rebuild(conn, *, upgrade):
    if conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("Migration 015 requires foreign keys disabled before BEGIN")
    table = "research_assets"
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
    schema_objects = list(conn.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL",
        (table,),
    ))
    columns = [row[1] for row in conn.execute("PRAGMA table_info(research_assets)")]
    if not upgrade:
        for column in ("canonical_asset_type", *ASSET_COLUMNS):
            conn.execute(f"ALTER TABLE research_assets DROP COLUMN {column}")
        columns = [c for c in columns if c not in ASSET_COLUMNS]
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
    types = tuple(dict.fromkeys((*LEGACY, *CANONICAL_ASSET_TYPES_015))) if upgrade else LEGACY
    sql = re.sub(r"asset_type IN \([^)]*\)", f"asset_type IN {types}", sql, count=1)
    sql = re.sub(r'(?i)(CREATE TABLE (?:IF NOT EXISTS )?)"?research_assets"?', r"\g<1>research_assets_new", sql, count=1)
    conn.execute(sql)
    names = ", ".join(columns)
    reverse = {
        "experiment_record": "experiment", "text_data": "data", "structured_table": "data",
        "simulation_code": "code", "analysis_code": "code", "config_params": "config",
        "environment_def": "config", "result_output": "result", "external_resource": "other",
    }
    mapping = " ".join(f"WHEN '{key}' THEN '{value}'" for key, value in reverse.items())
    values = ", ".join(
        f"CASE asset_type {mapping} ELSE asset_type END" if c == "asset_type" and not upgrade else c
        for c in columns
    )
    conn.execute(f"INSERT INTO research_assets_new ({names}) SELECT {values} FROM research_assets")
    conn.execute("DROP TABLE research_assets")
    conn.execute("ALTER TABLE research_assets_new RENAME TO research_assets")
    for (statement,) in schema_objects:
        conn.execute(statement)


def upgrade(conn):
    _rebuild(conn, upgrade=True)
    mapping = " ".join(f"WHEN '{key}' THEN '{value}'" for key, value in LEGACY_MAP_015.items())
    conn.execute(f"""ALTER TABLE research_assets ADD COLUMN canonical_asset_type TEXT
        GENERATED ALWAYS AS (CASE asset_type {mapping} ELSE asset_type END) VIRTUAL""")
    for table, columns in (
        ("research_assets", ASSET_COLUMNS), ("experiment_records", TRACE_COLUMNS),
        ("research_projects", {"default_confidentiality_level": LEVELS.format("default_confidentiality_level")}),
    ):
        for column, definition in columns.items():
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.execute(f"""CREATE TABLE pre_submission_check_runs (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
        project_id TEXT NOT NULL REFERENCES research_projects(id), paper_id TEXT REFERENCES papers(id),
        asset_ids_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ({STATUSES})),
        summary_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute(f"""CREATE TABLE pre_submission_check_items (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES pre_submission_check_runs(id) ON DELETE CASCADE,
        rule_code TEXT NOT NULL, rule_title TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ({STATUSES})),
        detail_text TEXT NOT NULL, target_entity_type TEXT, target_entity_id TEXT, exception_reason TEXT,
        acknowledged INTEGER NOT NULL DEFAULT 0 CHECK(acknowledged IN (0,1)),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(run_id, rule_code)
    )""")


def downgrade(conn):
    conn.execute("DROP TABLE pre_submission_check_items")
    conn.execute("DROP TABLE pre_submission_check_runs")
    _rebuild(conn, upgrade=False)
    for column in TRACE_COLUMNS:
        conn.execute(f"ALTER TABLE experiment_records DROP COLUMN {column}")
    conn.execute("ALTER TABLE research_projects DROP COLUMN default_confidentiality_level")
    conn.execute("UPDATE schema_meta SET value='1.14.0' WHERE key='schema_version'")
