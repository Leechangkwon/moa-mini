"""Static SQLite + FTS5 schema definitions for MOA-Mini Sprint 1."""

from __future__ import annotations

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL,
    dept_code TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    job_title TEXT NOT NULL DEFAULT '',
    allowed_entities_json TEXT NOT NULL,
    allowed_domains_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT,
    password_salt TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    last_login_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    reauth_at TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_items (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    entity_id TEXT,
    sensitivity TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    body_clean TEXT NOT NULL,
    bronze_path TEXT NOT NULL,
    silver_path TEXT NOT NULL,
    lineage_sha256 TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 0,
    is_ir_published INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS item_acl_grants (
    item_id TEXT NOT NULL REFERENCES archive_items(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    granted_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (item_id, user_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS archive_fts USING fts5(
    item_id UNINDEXED,
    title,
    summary,
    body_clean,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS silver_dental_billing (
    entity_id TEXT NOT NULL,
    country_code TEXT NOT NULL,
    currency_code TEXT NOT NULL,
    fx_rate_date TEXT NOT NULL,
    amount_local REAL NOT NULL,
    amount_reporting_usd REAL NOT NULL,
    _lineage_sha256 TEXT NOT NULL,
    paid_date TEXT NOT NULL,
    receipt_no TEXT NOT NULL,
    patient_token TEXT NOT NULL,
    provider_code TEXT NOT NULL,
    covered_amount REAL NOT NULL,
    non_covered_amount REAL NOT NULL,
    total_amount REAL NOT NULL,
    refund_amount REAL NOT NULL,
    PRIMARY KEY (entity_id, paid_date, receipt_no)
);

CREATE TABLE IF NOT EXISTS silver_mso_monthly (
    entity_id TEXT NOT NULL,
    country_code TEXT NOT NULL,
    currency_code TEXT NOT NULL,
    fx_rate_date TEXT NOT NULL,
    amount_local REAL NOT NULL,
    amount_reporting_usd REAL NOT NULL,
    _lineage_sha256 TEXT NOT NULL,
    report_month TEXT NOT NULL,
    revenue REAL NOT NULL,
    direct_cost REAL NOT NULL,
    opex REAL NOT NULL,
    ebitda REAL NOT NULL,
    cash_balance REAL NOT NULL,
    ar_overdue_30d REAL NOT NULL,
    PRIMARY KEY (entity_id, report_month)
);

CREATE TABLE IF NOT EXISTS report_snapshots (
    id TEXT PRIMARY KEY,
    report_type TEXT NOT NULL,
    period TEXT NOT NULL,
    entity_id TEXT,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    sensitivity TEXT NOT NULL,
    kpis_json TEXT NOT NULL,
    html_snapshot TEXT NOT NULL,
    lineage_hashes_json TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 0,
    is_ir_published INTEGER NOT NULL DEFAULT 0,
    locked_at TEXT,
    locked_by TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evolve_signals (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    tag TEXT NOT NULL,
    report_id TEXT,
    domain TEXT NOT NULL,
    author_user_id TEXT NOT NULL,
    note TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evolve_proposals (
    id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL REFERENCES evolve_signals(id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    sql_text TEXT NOT NULL,
    modified_kpis_json TEXT NOT NULL,
    before_metrics_json TEXT NOT NULL,
    after_metrics_json TEXT NOT NULL,
    eval_passed INTEGER NOT NULL DEFAULT 0,
    eval_scorecard_json TEXT NOT NULL,
    status TEXT NOT NULL,
    strikes INTEGER NOT NULL DEFAULT 0,
    decision_note TEXT,
    decided_by TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evolve_memories (
    id TEXT PRIMARY KEY,
    memory_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    key TEXT NOT NULL,
    content TEXT NOT NULL,
    source_proposal_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    decision_code TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL DEFAULT '',
    entry_hash TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS connector_cursors (
    connector_name TEXT PRIMARY KEY,
    cursor_value TEXT,
    last_synced_at TEXT,
    items_synced INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS messenger_otp_challenges (
    code_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messenger_identities (
    channel TEXT NOT NULL,
    external_user_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    display_label TEXT NOT NULL DEFAULT '',
    bound_at TEXT NOT NULL,
    PRIMARY KEY (channel, external_user_id)
);

CREATE TABLE IF NOT EXISTS jandi_topics (
    topic_id TEXT PRIMARY KEY,
    topic_name TEXT NOT NULL,
    max_sensitivity TEXT NOT NULL,
    allowed_entity_id TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messenger_events (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    direction TEXT NOT NULL,
    topic_id TEXT,
    external_user_id TEXT,
    user_id TEXT,
    command TEXT,
    request_text TEXT NOT NULL,
    response_text TEXT NOT NULL,
    decision_code TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_auth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    scopes_json TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    scopes_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invite_tokens (
    token_hash TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    allowed_entities_json TEXT NOT NULL,
    allowed_domains_json TEXT NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 1,
    used_count INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS totp_secrets (
    user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    secret_b32 TEXT NOT NULL,
    last_used_step INTEGER NOT NULL DEFAULT -1,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_departments (
    dept_code TEXT PRIMARY KEY,
    dept_name TEXT NOT NULL,
    domain TEXT NOT NULL,
    default_entity_id TEXT,
    default_sensitivity TEXT NOT NULL,
    notion_root_id TEXT,
    notion_root_label TEXT NOT NULL DEFAULT '',
    exclude_keywords_json TEXT NOT NULL DEFAULT '[]',
    last_collected_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_registry (
    canonical_key TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    external_id TEXT NOT NULL,
    owner_dept_code TEXT NOT NULL REFERENCES collector_departments(dept_code),
    archive_item_id TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    source_edited_at TEXT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    first_collected_at TEXT NOT NULL,
    last_collected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_runs (
    id TEXT PRIMARY KEY,
    dept_code TEXT NOT NULL REFERENCES collector_departments(dept_code),
    source_mode TEXT NOT NULL,
    actor_user_id TEXT NOT NULL,
    total_seen INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    skipped_unchanged INTEGER NOT NULL DEFAULT 0,
    skipped_cross_dept INTEGER NOT NULL DEFAULT 0,
    skipped_duplicate_content INTEGER NOT NULL DEFAULT 0,
    skipped_security INTEGER NOT NULL DEFAULT 0,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_connections (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    connection_label TEXT NOT NULL,
    dept_code TEXT NOT NULL DEFAULT '',
    account_hint TEXT NOT NULL DEFAULT '',
    root_resource_id TEXT NOT NULL DEFAULT '',
    root_resource_label TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL DEFAULT '{}',
    has_secret INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    last_tested_at TEXT,
    last_synced_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notion_oauth_states (
    state_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    dept_code TEXT NOT NULL,
    connection_label TEXT NOT NULL,
    root_resource_id TEXT NOT NULL DEFAULT '',
    root_resource_label TEXT NOT NULL DEFAULT '',
    max_pages INTEGER NOT NULL DEFAULT 30,
    return_host TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telegram_chats (
    chat_key TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    thread_id TEXT NOT NULL DEFAULT '',
    chat_title TEXT NOT NULL,
    chat_type TEXT NOT NULL DEFAULT 'supergroup',
    dept_code TEXT REFERENCES collector_departments(dept_code),
    pseudonymize_speakers INTEGER NOT NULL DEFAULT 0,
    source_conn_id TEXT NOT NULL DEFAULT '',
    message_count INTEGER NOT NULL DEFAULT 0,
    last_message_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telegram_messages (
    chat_key TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    msg_date TEXT NOT NULL,
    msg_ts TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    sender_username TEXT NOT NULL DEFAULT '',
    reply_to_message_id INTEGER,
    text_clean TEXT NOT NULL,
    media_label TEXT NOT NULL DEFAULT '',
    links_json TEXT NOT NULL DEFAULT '[]',
    is_decision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (chat_key, message_id)
);

CREATE TABLE IF NOT EXISTS market_categories (
    category_code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 100,
    is_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_datasets (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    dataset_kind TEXT NOT NULL,
    category_code TEXT NOT NULL DEFAULT 'clinical_billing',
    source_channel TEXT NOT NULL DEFAULT 'CSV·원장',
    refresh_cycle TEXT NOT NULL DEFAULT '일별',
    tags_json TEXT NOT NULL DEFAULT '[]',
    lifecycle_status TEXT NOT NULL DEFAULT 'active',
    domain TEXT NOT NULL,
    entity_id TEXT,
    sensitivity TEXT NOT NULL,
    contract_id TEXT NOT NULL DEFAULT '',
    source_config_json TEXT NOT NULL DEFAULT '{}',
    owner_dept_code TEXT NOT NULL DEFAULT '',
    row_or_doc_count INTEGER NOT NULL DEFAULT 0,
    dq_pass_rate REAL NOT NULL DEFAULT 100.0,
    last_ingested_at TEXT,
    lineage_sha256 TEXT NOT NULL DEFAULT '',
    file_ext TEXT NOT NULL DEFAULT '',
    bronze_rel_path TEXT NOT NULL DEFAULT '',
    is_trashed INTEGER NOT NULL DEFAULT 0,
    trashed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_user_pins (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    dataset_id TEXT NOT NULL REFERENCES market_datasets(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, dataset_id)
);

CREATE TABLE IF NOT EXISTS market_recent_views (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    dataset_id TEXT NOT NULL REFERENCES market_datasets(id) ON DELETE CASCADE,
    view_count INTEGER NOT NULL DEFAULT 1,
    last_viewed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, dataset_id)
);

CREATE TABLE IF NOT EXISTS market_custom_rows (
    dataset_id TEXT NOT NULL REFERENCES market_datasets(id) ON DELETE CASCADE,
    row_index INTEGER NOT NULL,
    entity_id TEXT NOT NULL DEFAULT 'GLOBAL',
    period_key TEXT NOT NULL DEFAULT '',
    primary_amount REAL NOT NULL DEFAULT 0.0,
    row_json TEXT NOT NULL,
    _lineage_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (dataset_id, row_index)
);

CREATE TABLE IF NOT EXISTS market_ingest_runs (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES market_datasets(id) ON DELETE CASCADE,
    actor_user_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    rows_accepted INTEGER NOT NULL DEFAULT 0,
    rows_rejected INTEGER NOT NULL DEFAULT 0,
    phi_redactions INTEGER NOT NULL DEFAULT 0,
    dq_passed INTEGER NOT NULL DEFAULT 0,
    dq_failed INTEGER NOT NULL DEFAULT 0,
    lineage_sha256 TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_dataset_grants (
    dataset_id TEXT NOT NULL REFERENCES market_datasets(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    granted_by TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (dataset_id, user_id)
);

CREATE TABLE IF NOT EXISTS archive_nodes (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES archive_nodes(id) ON DELETE CASCADE,
    node_kind TEXT NOT NULL,
    name TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    owner_user_id TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'restricted',
    dept_code TEXT NOT NULL DEFAULT '',
    sensitivity TEXT NOT NULL DEFAULT 'L3_INTERNAL',
    mime_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    current_version INTEGER NOT NULL DEFAULT 1,
    is_locked INTEGER NOT NULL DEFAULT 0,
    lineage_sha256 TEXT NOT NULL DEFAULT '',
    file_ext TEXT NOT NULL DEFAULT '',
    bronze_rel_path TEXT NOT NULL DEFAULT '',
    is_trashed INTEGER NOT NULL DEFAULT 0,
    trashed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    content_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS archive_node_permissions (
    node_id TEXT NOT NULL REFERENCES archive_nodes(id) ON DELETE CASCADE,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    access_level TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    expires_at TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (node_id, subject_type, subject_id)
);

CREATE TABLE IF NOT EXISTS archive_node_revisions (
    id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES archive_nodes(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    is_original INTEGER NOT NULL DEFAULT 0,
    snapshot_json TEXT NOT NULL,
    edited_by TEXT NOT NULL,
    change_note TEXT NOT NULL DEFAULT '',
    lineage_sha256 TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_node_pins (
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL REFERENCES archive_nodes(id) ON DELETE CASCADE,
    sheet_idx INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, node_id)
);

CREATE TABLE IF NOT EXISTS archive_node_recents (
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL REFERENCES archive_nodes(id) ON DELETE CASCADE,
    last_sheet_idx INTEGER NOT NULL DEFAULT 0,
    viewed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, node_id)
);

CREATE TABLE IF NOT EXISTS archive_node_search_index (
    node_id TEXT PRIMARY KEY REFERENCES archive_nodes(id) ON DELETE CASCADE,
    search_text TEXT NOT NULL DEFAULT '',
    sheet_names_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_smart_index_state (
    node_id TEXT PRIMARY KEY REFERENCES archive_nodes(id) ON DELETE CASCADE,
    indexed_updated_at TEXT NOT NULL,
    block_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS archive_smart_blocks (
    block_id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES archive_nodes(id) ON DELETE CASCADE,
    format_kind TEXT NOT NULL,
    block_title TEXT NOT NULL,
    location_label TEXT NOT NULL,
    sheet_idx INTEGER NOT NULL DEFAULT 0,
    cell_range TEXT NOT NULL DEFAULT '',
    headers_json TEXT NOT NULL DEFAULT '[]',
    row_keys_json TEXT NOT NULL DEFAULT '[]',
    period_tags_json TEXT NOT NULL DEFAULT '[]',
    table_rows_json TEXT NOT NULL DEFAULT '[]',
    excerpt_text TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_smart_blocks_node
    ON archive_smart_blocks(node_id, sheet_idx);

CREATE VIRTUAL TABLE IF NOT EXISTS archive_smart_fts USING fts5(
    block_id UNINDEXED,
    doc_title,
    headers_text,
    row_keys_text,
    body_text,
    tokenize='unicode61'
);

CREATE INDEX IF NOT EXISTS idx_archive_items_scope
    ON archive_items(sensitivity, entity_id, source_type, updated_at);

CREATE INDEX IF NOT EXISTS idx_sessions_user
    ON sessions(user_id, expires_at);

CREATE INDEX IF NOT EXISTS idx_snapshots_type_period
    ON report_snapshots(report_type, period, created_at);

CREATE INDEX IF NOT EXISTS idx_messenger_events_channel_time
    ON messenger_events(channel, created_at);

CREATE INDEX IF NOT EXISTS idx_oauth_tokens_user_exp
    ON oauth_tokens(user_id, expires_at);

CREATE UNIQUE INDEX IF NOT EXISTS idx_collector_dept_notion_root
    ON collector_departments(notion_root_id)
    WHERE notion_root_id IS NOT NULL AND notion_root_id <> '';

CREATE INDEX IF NOT EXISTS idx_collector_reg_content_hash
    ON collector_registry(content_sha256);

CREATE INDEX IF NOT EXISTS idx_collector_reg_dept
    ON collector_registry(owner_dept_code, last_collected_at);

CREATE INDEX IF NOT EXISTS idx_collector_runs_time
    ON collector_runs(created_at DESC);

CREATE INDEX IF NOT EXISTS idx_user_connections_uid
    ON user_connections(user_id, provider, status);

CREATE INDEX IF NOT EXISTS idx_tg_chats_dept
    ON telegram_chats(dept_code, last_message_at);

CREATE INDEX IF NOT EXISTS idx_tg_msgs_chat_date
    ON telegram_messages(chat_key, msg_date, message_id);

CREATE INDEX IF NOT EXISTS idx_market_datasets_kind
    ON market_datasets(dataset_kind, domain, sensitivity);

CREATE INDEX IF NOT EXISTS idx_market_ingest_runs_ds
    ON market_ingest_runs(dataset_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_market_grants_user_exp
    ON market_dataset_grants(user_id, expires_at);

CREATE INDEX IF NOT EXISTS idx_market_recent_user_time
    ON market_recent_views(user_id, last_viewed_at DESC);

CREATE INDEX IF NOT EXISTS idx_market_custom_rows_ent
    ON market_custom_rows(dataset_id, entity_id, period_key);

CREATE INDEX IF NOT EXISTS idx_archive_nodes_parent
    ON archive_nodes(parent_id, node_kind, name);

CREATE INDEX IF NOT EXISTS idx_archive_nodes_owner
    ON archive_nodes(owner_user_id, visibility, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_archive_node_perms_subj
    ON archive_node_permissions(subject_type, subject_id, expires_at);

CREATE INDEX IF NOT EXISTS idx_archive_node_revs_node
    ON archive_node_revisions(node_id, version_no DESC);

CREATE INDEX IF NOT EXISTS idx_archive_node_recents_user
    ON archive_node_recents(user_id, viewed_at DESC);

CREATE TRIGGER IF NOT EXISTS trg_report_snapshots_immutable_update
BEFORE UPDATE ON report_snapshots
WHEN OLD.is_locked = 1
BEGIN
    SELECT RAISE(ABORT, 'locked_snapshot_immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_report_snapshots_immutable_delete
BEFORE DELETE ON report_snapshots
WHEN OLD.is_locked = 1
BEGIN
    SELECT RAISE(ABORT, 'locked_snapshot_immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_archive_items_immutable_update
BEFORE UPDATE ON archive_items
WHEN OLD.is_locked = 1
BEGIN
    SELECT RAISE(ABORT, 'locked_archive_item_immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_archive_items_immutable_delete
BEFORE DELETE ON archive_items
WHEN OLD.is_locked = 1
BEGIN
    SELECT RAISE(ABORT, 'locked_archive_item_immutable');
END;
"""
