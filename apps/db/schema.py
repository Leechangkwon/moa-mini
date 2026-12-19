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
"""
