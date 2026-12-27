PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

BEGIN TRANSACTION;

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'disabled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS user_profiles (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE,
    avatar_path TEXT,
    institution TEXT,
    degree_stage TEXT,
    research_direction TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    locale TEXT NOT NULL DEFAULT 'zh-CN',
    bio TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_statuses (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    code TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
    is_terminal INTEGER NOT NULL DEFAULT 0 CHECK (is_terminal IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, code),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS recurrence_rules (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    frequency TEXT NOT NULL
        CHECK (frequency IN ('daily','weekly','monthly','yearly','workdays','custom')),
    interval_value INTEGER NOT NULL DEFAULT 1 CHECK (interval_value >= 1),
    weekdays_json TEXT,
    month_day INTEGER,
    start_date TEXT NOT NULL,
    end_date TEXT,
    occurrence_count INTEGER,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    extra_rule_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    source_type TEXT NOT NULL DEFAULT 'personal'
        CHECK (source_type IN ('personal','advisor','calendar','paper','research','template','other')),
    source_ref_id TEXT,
    parent_task_id TEXT,
    status_id TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'medium'
        CHECK (priority IN ('low','medium','high','urgent')),
    risk_level TEXT NOT NULL DEFAULT 'normal'
        CHECK (risk_level IN ('normal','attention','high','critical')),
    planned_start_at TEXT,
    due_at TEXT,
    completed_at TEXT,
    completion_summary TEXT,
    next_action_required INTEGER NOT NULL DEFAULT 0 CHECK (next_action_required IN (0,1)),
    recurrence_rule_id TEXT,
    is_recurring_instance INTEGER NOT NULL DEFAULT 0 CHECK (is_recurring_instance IN (0,1)),
    recurrence_parent_id TEXT,
    manual_sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (parent_task_id) REFERENCES tasks(id) ON DELETE SET NULL,
    FOREIGN KEY (status_id) REFERENCES task_statuses(id) ON DELETE RESTRICT,
    FOREIGN KEY (recurrence_rule_id) REFERENCES recurrence_rules(id) ON DELETE SET NULL,
    FOREIGN KEY (recurrence_parent_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS task_dependencies (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    predecessor_task_id TEXT NOT NULL,
    successor_task_id TEXT NOT NULL,
    dependency_type TEXT NOT NULL DEFAULT 'finish_to_start'
        CHECK (dependency_type IN ('finish_to_start')),
    is_bypassed INTEGER NOT NULL DEFAULT 0 CHECK (is_bypassed IN (0,1)),
    bypass_reason TEXT,
    bypassed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(predecessor_task_id, successor_task_id),
    CHECK (predecessor_task_id <> successor_task_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (predecessor_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (successor_task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_templates (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    category TEXT,
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, name),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_template_items (
    id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL,
    local_key TEXT NOT NULL,
    parent_local_key TEXT,
    title TEXT NOT NULL,
    description TEXT,
    priority TEXT NOT NULL DEFAULT 'medium'
        CHECK (priority IN ('low','medium','high','urgent')),
    due_offset_days INTEGER,
    predecessor_local_keys_json TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(template_id, local_key),
    FOREIGN KEY (template_id) REFERENCES task_templates(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS calendar_events (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    event_type TEXT NOT NULL DEFAULT 'general'
        CHECK (event_type IN ('general','task_deadline','paper_deadline','advisor','meeting','repayment','other')),
    start_at TEXT NOT NULL,
    end_at TEXT,
    all_day INTEGER NOT NULL DEFAULT 0 CHECK (all_day IN (0,1)),
    location TEXT,
    recurrence_rule_id TEXT,
    recurrence_parent_id TEXT,
    linked_task_id TEXT UNIQUE,
    sync_source TEXT NOT NULL DEFAULT 'manual'
        CHECK (sync_source IN ('manual','task','paper','advisor','finance')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (recurrence_rule_id) REFERENCES recurrence_rules(id) ON DELETE SET NULL,
    FOREIGN KEY (recurrence_parent_id) REFERENCES calendar_events(id) ON DELETE SET NULL,
    FOREIGN KEY (linked_task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS calendar_event_exceptions (
    id TEXT PRIMARY KEY,
    series_event_id TEXT NOT NULL,
    occurrence_start_at TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('modified','cancelled')),
    replacement_event_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(series_event_id, occurrence_start_at),
    FOREIGN KEY (series_event_id) REFERENCES calendar_events(id) ON DELETE CASCADE,
    FOREIGN KEY (replacement_event_id) REFERENCES calendar_events(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    entity_type TEXT NOT NULL
        CHECK (entity_type IN ('task','calendar_event','paper_deadline','advisor_item','debt')),
    entity_id TEXT NOT NULL,
    remind_at TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'windows_notification'
        CHECK (channel IN ('windows_notification')),
    title_template TEXT,
    body_template TEXT,
    is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reminder_logs (
    id TEXT PRIMARY KEY,
    reminder_id TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    sent_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('pending','sent','failed','skipped')),
    notification_key TEXT NOT NULL UNIQUE,
    error_message TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (reminder_id) REFERENCES reminders(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_projects (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    background TEXT,
    research_idea TEXT,
    scientific_questions TEXT,
    objectives TEXT,
    technical_route TEXT,
    current_stage TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('idea','planning','active','paused','completed','archived')),
    planned_start_date TEXT,
    planned_end_date TEXT,
    risks TEXT,
    stage_achievements TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_assets (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_type TEXT NOT NULL
        CHECK (asset_type IN ('experiment','code','data','model','config','figure','document','result','achievement','other')),
    description TEXT,
    source_type TEXT
        CHECK (source_type IN ('local_path','managed_copy','external_link','generated','other')),
    original_path TEXT,
    managed_path TEXT,
    external_url TEXT,
    current_version_label TEXT,
    checksum_sha256 TEXT,
    file_size_bytes INTEGER,
    file_modified_at TEXT,
    verification_status TEXT NOT NULL DEFAULT 'not_checked'
        CHECK (verification_status IN ('normal','missing','changed','inaccessible','not_checked')),
    dependency_notes TEXT,
    data_source TEXT,
    environment_info TEXT,
    reproduction_steps TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS asset_versions (
    id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL,
    version_label TEXT NOT NULL,
    description TEXT,
    original_path TEXT,
    managed_path TEXT,
    checksum_sha256 TEXT,
    file_size_bytes INTEGER,
    file_modified_at TEXT,
    change_notes TEXT,
    created_at TEXT NOT NULL,
    created_by_user_id TEXT NOT NULL,
    UNIQUE(asset_id, version_label),
    FOREIGN KEY (asset_id) REFERENCES research_assets(id) ON DELETE CASCADE,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS asset_dependencies (
    id TEXT PRIMARY KEY,
    source_asset_id TEXT NOT NULL,
    target_asset_id TEXT NOT NULL,
    relation_type TEXT NOT NULL
        CHECK (relation_type IN ('depends_on','generated_from','uses','produces','other')),
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(source_asset_id, target_asset_id, relation_type),
    CHECK (source_asset_id <> target_asset_id),
    FOREIGN KEY (source_asset_id) REFERENCES research_assets(id) ON DELETE CASCADE,
    FOREIGN KEY (target_asset_id) REFERENCES research_assets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS experiment_records (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    objective TEXT,
    hypothesis TEXT,
    environment_info TEXT,
    configuration_json TEXT,
    parameters_json TEXT,
    input_assets_json TEXT,
    output_assets_json TEXT,
    result_summary TEXT,
    started_at TEXT,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned','running','completed','failed','cancelled')),
    reproducible INTEGER NOT NULL DEFAULT 0 CHECK (reproducible IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reproduction_records (
    id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    reproduced_at TEXT NOT NULL,
    environment_info TEXT,
    parameters_json TEXT,
    result_summary TEXT,
    success INTEGER NOT NULL CHECK (success IN (0,1)),
    differences TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (experiment_id) REFERENCES experiment_records(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    working_title TEXT,
    target_journal TEXT,
    alternative_journals TEXT,
    lifecycle_status TEXT NOT NULL DEFAULT 'idea'
        CHECK (lifecycle_status IN ('idea','experiment','writing','submitted','under_review','revision','accepted','published')),
    submission_date TEXT,
    review_round INTEGER NOT NULL DEFAULT 0 CHECK (review_round >= 0),
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS paper_modules (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    module_type TEXT NOT NULL
        CHECK (module_type IN ('abstract','introduction','method','experiment','results','discussion','conclusion','figures','supplementary','submission_materials','revision_materials','other')),
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','waiting_advisor','revising','completed')),
    notes TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(paper_id, module_type, name),
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS paper_status_history (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    old_status TEXT,
    new_status TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    note TEXT,
    review_round INTEGER,
    created_by_user_id TEXT NOT NULL,
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS paper_submission_rounds (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    round_number INTEGER NOT NULL CHECK (round_number >= 1),
    journal_name TEXT NOT NULL,
    submitted_at TEXT,
    decision TEXT
        CHECK (decision IN ('pending','minor_revision','major_revision','reject','accept','withdrawn')),
    decision_at TEXT,
    response_deadline TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(paper_id, round_number),
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS paper_deadlines (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    deadline_type TEXT NOT NULL
        CHECK (deadline_type IN ('submission','revision','proof','conference','internal','other')),
    title TEXT NOT NULL,
    due_at TEXT NOT NULL,
    completed_at TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS project_paper_links (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    relation_note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(project_id, paper_id),
    FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE,
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_project_links (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(task_id, project_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (project_id) REFERENCES research_projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_paper_links (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(task_id, paper_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS advisor_item_types (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    code TEXT NOT NULL,
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, code),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS advisor_items (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    item_type_id TEXT NOT NULL,
    title TEXT NOT NULL,
    advisor_name TEXT,
    source_channel TEXT,
    original_content TEXT,
    context_text TEXT,
    proposed_at TEXT,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open','waiting_reply','in_progress','waiting_feedback','completed','archived')),
    reply_status TEXT NOT NULL DEFAULT 'not_required'
        CHECK (reply_status IN ('not_required','pending','drafted','sent')),
    report_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (item_type_id) REFERENCES advisor_item_types(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS advisor_communications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    advisor_item_id TEXT,
    direction TEXT NOT NULL
        CHECK (direction IN ('incoming','outgoing','note')),
    channel TEXT,
    content TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    selected_as_ai_context INTEGER NOT NULL DEFAULT 0 CHECK (selected_as_ai_context IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (advisor_item_id) REFERENCES advisor_items(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS task_advisor_links (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    advisor_item_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(task_id, advisor_item_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (advisor_item_id) REFERENCES advisor_items(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    account_type TEXT NOT NULL
        CHECK (account_type IN ('bank','wechat','alipay','cash','credit_card','huabei','meituan_monthly','douyin_monthly','other_cash','other_credit')),
    balance_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'CNY',
    is_cash_account INTEGER NOT NULL CHECK (is_cash_account IN (0,1)),
    is_credit_account INTEGER NOT NULL CHECK (is_credit_account IN (0,1)),
    credit_limit_cents INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS transaction_categories (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    transaction_type TEXT NOT NULL
        CHECK (transaction_type IN ('income','expense','transfer','repayment')),
    parent_id TEXT,
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, transaction_type, name),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (parent_id) REFERENCES transaction_categories(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    transaction_type TEXT NOT NULL
        CHECK (transaction_type IN ('income','cash_expense','credit_expense','transfer','credit_repayment','adjustment')),
    account_id TEXT NOT NULL,
    counterparty_account_id TEXT,
    category_id TEXT,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    occurred_at TEXT NOT NULL,
    description TEXT,
    related_transaction_id TEXT,
    affects_budget INTEGER NOT NULL DEFAULT 1 CHECK (affects_budget IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE RESTRICT,
    FOREIGN KEY (counterparty_account_id) REFERENCES accounts(id) ON DELETE RESTRICT,
    FOREIGN KEY (category_id) REFERENCES transaction_categories(id) ON DELETE SET NULL,
    FOREIGN KEY (related_transaction_id) REFERENCES transactions(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS budgets (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    month_key TEXT NOT NULL,
    total_budget_cents INTEGER NOT NULL CHECK (total_budget_cents >= 0),
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, month_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS savings_goals (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    target_cents INTEGER NOT NULL CHECK (target_cents > 0),
    current_cents INTEGER NOT NULL DEFAULT 0 CHECK (current_cents >= 0),
    target_date TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active','completed','paused','cancelled')),
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS debts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    account_id TEXT NOT NULL UNIQUE,
    current_debt_cents INTEGER NOT NULL DEFAULT 0 CHECK (current_debt_cents >= 0),
    due_date TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active','paid','overdue')),
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS point_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE,
    balance_points INTEGER NOT NULL DEFAULT 0,
    lifetime_earned INTEGER NOT NULL DEFAULT 0,
    lifetime_spent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS point_rule_templates (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    stake_points INTEGER NOT NULL DEFAULT 0 CHECK (stake_points >= 0),
    completion_reward INTEGER NOT NULL DEFAULT 0 CHECK (completion_reward >= 0),
    failure_penalty INTEGER NOT NULL DEFAULT 0 CHECK (failure_penalty >= 0),
    overdue_penalty INTEGER NOT NULL DEFAULT 0 CHECK (overdue_penalty >= 0),
    reward_description TEXT,
    penalty_description TEXT,
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS point_bets (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    task_id TEXT NOT NULL UNIQUE,
    stake_points INTEGER NOT NULL DEFAULT 0 CHECK (stake_points >= 0),
    completion_reward INTEGER NOT NULL DEFAULT 0 CHECK (completion_reward >= 0),
    failure_penalty INTEGER NOT NULL DEFAULT 0 CHECK (failure_penalty >= 0),
    overdue_penalty INTEGER NOT NULL DEFAULT 0 CHECK (overdue_penalty >= 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active','won','lost','cancelled')),
    settled_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS point_transactions (
    id TEXT PRIMARY KEY,
    point_account_id TEXT NOT NULL,
    point_bet_id TEXT,
    task_id TEXT,
    transaction_type TEXT NOT NULL
        CHECK (transaction_type IN ('initial','stake','stake_return','reward','failure_penalty','overdue_penalty','manual_adjustment','redemption')),
    points_delta INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    description TEXT,
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (point_account_id) REFERENCES point_accounts(id) ON DELETE CASCADE,
    FOREIGN KEY (point_bet_id) REFERENCES point_bets(id) ON DELETE SET NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS review_templates (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    period_type TEXT NOT NULL
        CHECK (period_type IN ('daily','weekly','monthly')),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, period_type, name),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS review_template_fields (
    id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL,
    field_key TEXT NOT NULL,
    prompt TEXT NOT NULL,
    field_type TEXT NOT NULL
        CHECK (field_type IN ('text','long_text','number','rating','boolean','choice')),
    options_json TEXT,
    is_required INTEGER NOT NULL DEFAULT 0 CHECK (is_required IN (0,1)),
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(template_id, field_key),
    FOREIGN KEY (template_id) REFERENCES review_templates(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS review_records (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    template_id TEXT,
    period_type TEXT NOT NULL
        CHECK (period_type IN ('daily','weekly','monthly')),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    title TEXT NOT NULL,
    answers_json TEXT,
    selected_metrics_json TEXT,
    ai_suggestion TEXT,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','completed')),
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, period_type, period_start, period_end),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (template_id) REFERENCES review_templates(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS daily_state_checkins (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    checkin_date TEXT NOT NULL,
    mental_score INTEGER CHECK (mental_score BETWEEN 1 AND 5),
    physical_score INTEGER CHECK (physical_score BETWEEN 1 AND 5),
    sleep_score INTEGER CHECK (sleep_score BETWEEN 1 AND 5),
    exercised INTEGER CHECK (exercised IN (0,1)),
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, checkin_date),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tag_groups (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, name),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tags (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    group_id TEXT,
    name TEXT NOT NULL,
    color_hex TEXT,
    description TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, name),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (group_id) REFERENCES tag_groups(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS tag_relations (
    id TEXT PRIMARY KEY,
    tag_id TEXT NOT NULL,
    entity_type TEXT NOT NULL
        CHECK (entity_type IN ('task','calendar_event','research_project','research_asset','paper','advisor_item','review_record','attachment')),
    entity_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(tag_id, entity_type, entity_id),
    FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    storage_mode TEXT NOT NULL
        CHECK (storage_mode IN ('reference','managed_copy')),
    original_path TEXT,
    managed_path TEXT,
    mime_type TEXT,
    file_extension TEXT,
    file_size_bytes INTEGER,
    file_modified_at TEXT,
    checksum_sha256 TEXT,
    verification_status TEXT NOT NULL DEFAULT 'not_checked'
        CHECK (verification_status IN ('normal','missing','changed','inaccessible','not_checked')),
    category TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attachment_links (
    id TEXT PRIMARY KEY,
    attachment_id TEXT NOT NULL,
    entity_type TEXT NOT NULL
        CHECK (entity_type IN ('task','calendar_event','research_project','research_asset','experiment','paper','paper_module','advisor_item','advisor_communication','review_record','transaction')),
    entity_id TEXT NOT NULL,
    link_role TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(attachment_id, entity_type, entity_id),
    FOREIGN KEY (attachment_id) REFERENCES attachments(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_provider_configs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    provider_type TEXT NOT NULL
        CHECK (provider_type IN ('openai','deepseek','qwen','zhipu','openai_compatible')),
    name TEXT NOT NULL,
    base_url TEXT,
    model_name TEXT NOT NULL,
    api_key TEXT,
    request_params_json TEXT,
    timeout_seconds INTEGER NOT NULL DEFAULT 60 CHECK (timeout_seconds >= 1),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
    is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, name),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_call_records (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    provider_config_id TEXT,
    feature_type TEXT NOT NULL
        CHECK (feature_type IN ('advisor_reply','task_planning','task_breakdown','review_summary','paper_analysis','research_advice','other')),
    prompt_text TEXT NOT NULL,
    selected_context_json TEXT,
    redacted_payload_text TEXT,
    request_params_json TEXT,
    response_text TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('success','failed','cancelled')),
    error_message TEXT,
    called_at TEXT NOT NULL,
    duration_ms INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (provider_config_id) REFERENCES ai_provider_configs(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS operation_logs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    module_name TEXT NOT NULL,
    action_type TEXT NOT NULL
        CHECK (action_type IN ('create','update','delete','restore','sync','force_start','backup','restore_backup','migration','rollback','other')),
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    before_json TEXT,
    after_json TEXT,
    reason TEXT,
    is_undoable INTEGER NOT NULL DEFAULT 0 CHECK (is_undoable IN (0,1)),
    is_undone INTEGER NOT NULL DEFAULT 0 CHECK (is_undone IN (0,1)),
    related_operation_id TEXT,
    occurred_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (related_operation_id) REFERENCES operation_logs(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS recycle_bin_items (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    display_name TEXT,
    snapshot_json TEXT,
    deleted_at TEXT NOT NULL,
    restored_at TEXT,
    permanently_deleted_at TEXT,
    status TEXT NOT NULL DEFAULT 'in_bin'
        CHECK (status IN ('in_bin','restored','permanently_deleted')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS backup_records (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    backup_type TEXT NOT NULL
        CHECK (backup_type IN ('manual','pre_upgrade','pre_restore','automatic_future')),
    backup_path TEXT NOT NULL,
    manifest_json TEXT,
    checksum_sha256 TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('created','validated','failed','restored')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    error_message TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS migration_records (
    id TEXT PRIMARY KEY,
    from_version TEXT,
    to_version TEXT NOT NULL,
    migration_name TEXT NOT NULL,
    backup_record_id TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('running','success','failed','rolled_back')),
    error_message TEXT,
    FOREIGN KEY (backup_record_id) REFERENCES backup_records(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    setting_key TEXT NOT NULL,
    setting_value_json TEXT,
    scope TEXT NOT NULL DEFAULT 'user'
        CHECK (scope IN ('global','user')),
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, setting_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS service_status (
    id TEXT PRIMARY KEY,
    service_name TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL
        CHECK (status IN ('running','stopped','restart_attempted','failed')),
    process_id INTEGER,
    last_heartbeat_at TEXT,
    last_error TEXT,
    restart_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_user_due
    ON tasks(user_id, is_deleted, due_at);

CREATE INDEX IF NOT EXISTS idx_tasks_user_status
    ON tasks(user_id, is_deleted, status_id);

CREATE INDEX IF NOT EXISTS idx_tasks_parent
    ON tasks(parent_task_id);

CREATE INDEX IF NOT EXISTS idx_calendar_events_user_start
    ON calendar_events(user_id, is_deleted, start_at);

CREATE INDEX IF NOT EXISTS idx_reminders_due
    ON reminders(is_enabled, is_deleted, remind_at);

CREATE INDEX IF NOT EXISTS idx_reminder_logs_status
    ON reminder_logs(status, scheduled_at);

CREATE INDEX IF NOT EXISTS idx_research_assets_project
    ON research_assets(project_id, is_deleted, asset_type);

CREATE INDEX IF NOT EXISTS idx_papers_user_status
    ON papers(user_id, is_deleted, lifecycle_status);

CREATE INDEX IF NOT EXISTS idx_paper_deadlines_due
    ON paper_deadlines(is_deleted, due_at);

CREATE INDEX IF NOT EXISTS idx_advisor_items_user_status
    ON advisor_items(user_id, is_deleted, status);

CREATE INDEX IF NOT EXISTS idx_transactions_user_time
    ON transactions(user_id, is_deleted, occurred_at);

CREATE INDEX IF NOT EXISTS idx_transactions_account_time
    ON transactions(account_id, is_deleted, occurred_at);

CREATE INDEX IF NOT EXISTS idx_debts_due
    ON debts(is_deleted, due_date);

CREATE INDEX IF NOT EXISTS idx_review_records_period
    ON review_records(user_id, period_type, period_start, period_end);

CREATE INDEX IF NOT EXISTS idx_tag_relations_entity
    ON tag_relations(entity_type, entity_id);

CREATE INDEX IF NOT EXISTS idx_attachment_links_entity
    ON attachment_links(entity_type, entity_id);

CREATE INDEX IF NOT EXISTS idx_ai_calls_user_time
    ON ai_call_records(user_id, called_at);

CREATE INDEX IF NOT EXISTS idx_operation_logs_entity
    ON operation_logs(entity_type, entity_id, occurred_at);

CREATE INDEX IF NOT EXISTS idx_recycle_bin_status
    ON recycle_bin_items(user_id, status, deleted_at);

INSERT OR REPLACE INTO schema_meta(key, value, updated_at)
VALUES ('schema_version', '1.0.0', strftime('%Y-%m-%dT%H:%M:%fZ','now'));

COMMIT;
