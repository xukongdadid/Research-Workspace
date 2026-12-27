"""Additive upgrade: legacy versions remain metadata-only; legacy budgets keep all funds."""
from __future__ import annotations

revision = '011'
down_revision = '010'
schema_version = '1.10.0'
name = 'personal_workbench'


def upgrade(conn):
    columns = {
        'asset_versions': [('snapshot_path', 'TEXT'), ('snapshot_status', "TEXT NOT NULL DEFAULT 'metadata_only'")],
        'research_assets': [('tags_json', "TEXT NOT NULL DEFAULT '[]'")],
        'budgets': [('fund_scope', "TEXT NOT NULL DEFAULT 'all'")],
        'transactions': [('refund_of', 'TEXT REFERENCES transactions(id)'), ('import_batch_id', 'TEXT'),
                         ('external_source', 'TEXT'), ('external_id', 'TEXT'), ('reconciled_at', 'TEXT')],
        'reading_notes': [('source_json', 'TEXT')],
        'literature_files': [('index_status', "TEXT NOT NULL DEFAULT 'not_indexed'"), ('indexed_checksum', 'TEXT')],
        'experiment_records': [('code_commit', 'TEXT'), ('environment_json', 'TEXT')],
    }
    for table, additions in columns.items():
        existing = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
        for column, definition in additions:
            if column not in existing:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
    statements = [
        "CREATE TABLE archive_preferences(key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE TABLE reader_drafts(user_id TEXT NOT NULL REFERENCES users(id), literature_id TEXT NOT NULL REFERENCES literature_items(id), project_key TEXT NOT NULL DEFAULT '', note_key TEXT NOT NULL DEFAULT '', payload_json TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL, PRIMARY KEY(user_id,literature_id,project_key,note_key))",
        "CREATE TABLE project_stage_states(project_id TEXT NOT NULL REFERENCES research_projects(id), stage TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('not_started','in_progress','completed','needs_review')), notes TEXT, updated_at TEXT NOT NULL, PRIMARY KEY(project_id,stage))",
        "CREATE TABLE category_budgets(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), month_key TEXT NOT NULL, category_id TEXT NOT NULL REFERENCES transaction_categories(id), fund_scope TEXT NOT NULL CHECK(fund_scope IN ('personal','research_group','all')), amount_cents INTEGER NOT NULL CHECK(amount_cents>=0), updated_at TEXT NOT NULL, UNIQUE(user_id,month_key,category_id,fund_scope))",
        "CREATE TABLE finance_import_batches(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), source TEXT NOT NULL, created_at TEXT NOT NULL, undone_at TEXT)",
        "CREATE TABLE transaction_splits(id TEXT PRIMARY KEY, transaction_id TEXT NOT NULL REFERENCES transactions(id), category_id TEXT NOT NULL REFERENCES transaction_categories(id), amount_cents INTEGER NOT NULL CHECK(amount_cents>0))",
        "CREATE TABLE finance_schedules(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), name TEXT NOT NULL, payload_json TEXT NOT NULL, frequency TEXT NOT NULL CHECK(frequency IN ('daily','weekly','monthly','yearly')), next_date TEXT NOT NULL, anchor_day INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL)",
        "CREATE TABLE finance_occurrences(id TEXT PRIMARY KEY, schedule_id TEXT NOT NULL REFERENCES finance_schedules(id), due_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','skipped')), transaction_id TEXT REFERENCES transactions(id), UNIQUE(schedule_id,due_date))",
        "CREATE TABLE reconciliations(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), account_id TEXT NOT NULL REFERENCES accounts(id), actual_cents INTEGER NOT NULL, ledger_cents INTEGER NOT NULL, created_at TEXT NOT NULL, notes TEXT)",
        "CREATE TABLE experiment_asset_versions(experiment_id TEXT NOT NULL REFERENCES experiment_records(id), version_id TEXT NOT NULL REFERENCES asset_versions(id), role TEXT NOT NULL CHECK(role IN ('data','code','config','output','environment')), PRIMARY KEY(experiment_id,version_id,role))",
        "CREATE TABLE asset_paper_uses(id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES research_assets(id), version_id TEXT NOT NULL REFERENCES asset_versions(id), paper_id TEXT NOT NULL REFERENCES papers(id), location TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE reading_bookmarks(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), literature_id TEXT NOT NULL REFERENCES literature_items(id), page_index INTEGER NOT NULL CHECK(page_index>=0), label TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(user_id,literature_id,page_index))",
        "CREATE TABLE evidence_questions(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), project_id TEXT REFERENCES research_projects(id), title TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE question_notes(question_id TEXT NOT NULL REFERENCES evidence_questions(id), note_id TEXT NOT NULL REFERENCES reading_notes(id), PRIMARY KEY(question_id,note_id))",
        "CREATE TABLE operation_receipts(user_id TEXT NOT NULL REFERENCES users(id), operation_id TEXT NOT NULL, request_hash TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(user_id,operation_id))",
        "CREATE TABLE background_jobs(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), kind TEXT NOT NULL, status TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, message TEXT, result_json TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE UNIQUE INDEX transaction_external_identity ON transactions(user_id,external_source,external_id) WHERE external_id IS NOT NULL AND is_deleted=0",
        "CREATE INDEX transaction_account_date ON transactions(user_id,account_id,occurred_at DESC) WHERE is_deleted=0",
        "CREATE INDEX draft_updated ON reader_drafts(user_id,updated_at DESC)",
    ]
    for sql in statements:
        conn.execute(sql)
    # The index is derived data. Trigrams provide literal Chinese and Latin
    # substring search; short queries keep the service's LIKE fallback.
    conn.execute('DROP TABLE research_search_fts')
    conn.execute("CREATE VIRTUAL TABLE research_search_fts USING fts5(entity_type UNINDEXED,entity_id UNINDEXED,parent_id UNINDEXED,page_index UNINDEXED,title,body,tokenize='trigram')")
    conn.execute("INSERT INTO research_search_fts SELECT 'pdf_page',p.id,f.literature_id,p.page_index,'',p.plain_text FROM literature_page_text p JOIN literature_files f ON f.id=p.literature_file_id")
    conn.execute("INSERT INTO research_search_fts SELECT 'note',id,literature_id,0,title,markdown_text FROM reading_notes WHERE is_deleted=0")
    conn.execute("INSERT INTO research_search_fts SELECT 'annotation',id,literature_id,page_index,'',COALESCE(selected_text,'')||' '||COALESCE(comment_text,'') FROM pdf_annotations WHERE is_deleted=0")
    for table, kind, title, body, page in [
        ('reading_notes','note','new.title',"new.markdown_text||' '||COALESCE(json_extract(new.source_json,'$.quote'),'')","COALESCE(json_extract(new.source_json,'$.page_index'),0)"),
        ('pdf_annotations','annotation',"''","COALESCE(new.selected_text,'')||' '||COALESCE(new.comment_text,'')",'new.page_index'),
    ]:
        for event in ('INSERT','UPDATE'):
            conn.execute(f'''CREATE TRIGGER {table}_search_{event.lower()} AFTER {event} ON {table} BEGIN
                DELETE FROM research_search_fts WHERE entity_type='{kind}' AND entity_id=new.id;
                INSERT INTO research_search_fts SELECT '{kind}',new.id,new.literature_id,{page},{title},{body} WHERE new.is_deleted=0;
                END''')
        conn.execute(f"CREATE TRIGGER {table}_search_delete AFTER DELETE ON {table} BEGIN DELETE FROM research_search_fts WHERE entity_type='{kind}' AND entity_id=old.id; END")
    conn.execute("INSERT INTO archive_preferences VALUES ('timezone','\"Asia/Shanghai\"',datetime('now'))")
    conn.execute("INSERT INTO schema_meta(key,value,updated_at) VALUES ('schema_version',?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (schema_version,))


def downgrade(conn):
    raise RuntimeError('此升级包含草稿和文件快照；请使用升级前备份恢复，避免丢失新增资料。')
