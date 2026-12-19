-- MOA-Mini PostgreSQL 16 Production Schema (Apple Silicon Mac mini)
-- Includes pg_trgm + pgvector extensions, 7 global/lineage columns on Silver, and SHA-256 hash-chained audit_logs.

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL,
    allowed_entities_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    allowed_domains_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    expires_at TIMESTAMPTZ,
    password_salt TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    reauth_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS invite_tokens (
    token_hash TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    allowed_entities_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    allowed_domains_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    max_uses INTEGER NOT NULL DEFAULT 1,
    used_count INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ NOT NULL,
    created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS totp_secrets (
    user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    secret_b32 TEXT NOT NULL,
    last_used_step BIGINT NOT NULL DEFAULT -1,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
    search_tsv TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', coalesce(title, '') || ' ' || coalesce(summary, '') || ' ' || coalesce(body_clean, ''))
    ) STORED,
    embedding VECTOR(768),
    bronze_path TEXT NOT NULL,
    silver_path TEXT NOT NULL,
    lineage_sha256 TEXT NOT NULL,
    is_locked BOOLEAN NOT NULL DEFAULT FALSE,
    is_ir_published BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS item_acl_grants (
    item_id TEXT NOT NULL REFERENCES archive_items(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    granted_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (item_id, user_id)
);

CREATE TABLE IF NOT EXISTS silver_dental_billing (
    entity_id TEXT NOT NULL,
    country_code TEXT NOT NULL,
    currency_code TEXT NOT NULL,
    fx_rate_date DATE NOT NULL,
    amount_local DOUBLE PRECISION NOT NULL,
    amount_reporting_usd DOUBLE PRECISION NOT NULL,
    _lineage_sha256 TEXT NOT NULL,
    paid_date DATE NOT NULL,
    receipt_no TEXT NOT NULL,
    patient_token TEXT NOT NULL,
    provider_code TEXT NOT NULL,
    covered_amount DOUBLE PRECISION NOT NULL,
    non_covered_amount DOUBLE PRECISION NOT NULL,
    total_amount DOUBLE PRECISION NOT NULL,
    refund_amount DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (entity_id, paid_date, receipt_no)
);

CREATE TABLE IF NOT EXISTS silver_mso_monthly (
    entity_id TEXT NOT NULL,
    country_code TEXT NOT NULL,
    currency_code TEXT NOT NULL,
    fx_rate_date DATE NOT NULL,
    amount_local DOUBLE PRECISION NOT NULL,
    amount_reporting_usd DOUBLE PRECISION NOT NULL,
    _lineage_sha256 TEXT NOT NULL,
    report_month TEXT NOT NULL,
    revenue DOUBLE PRECISION NOT NULL,
    direct_cost DOUBLE PRECISION NOT NULL,
    opex DOUBLE PRECISION NOT NULL,
    ebitda DOUBLE PRECISION NOT NULL,
    cash_balance DOUBLE PRECISION NOT NULL,
    ar_overdue_30d DOUBLE PRECISION NOT NULL,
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
    kpis_json JSONB NOT NULL,
    html_snapshot TEXT NOT NULL,
    lineage_hashes_json JSONB NOT NULL,
    is_locked BOOLEAN NOT NULL DEFAULT FALSE,
    is_ir_published BOOLEAN NOT NULL DEFAULT FALSE,
    locked_at TIMESTAMPTZ,
    locked_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS evolve_proposals (
    id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL REFERENCES evolve_signals(id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    sql_text TEXT NOT NULL,
    modified_kpis_json JSONB NOT NULL,
    before_metrics_json JSONB NOT NULL,
    after_metrics_json JSONB NOT NULL,
    eval_passed BOOLEAN NOT NULL DEFAULT FALSE,
    eval_scorecard_json JSONB NOT NULL,
    status TEXT NOT NULL,
    strikes INTEGER NOT NULL DEFAULT 0,
    decision_note TEXT,
    decided_by TEXT,
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS evolve_memories (
    id TEXT PRIMARY KEY,
    memory_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    key TEXT NOT NULL,
    content TEXT NOT NULL,
    source_proposal_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id BIGSERIAL PRIMARY KEY,
    actor_user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    decision_code TEXT NOT NULL,
    detail_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    prev_hash TEXT NOT NULL DEFAULT '',
    entry_hash TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS connector_cursors (
    connector_name TEXT PRIMARY KEY,
    cursor_value TEXT,
    last_synced_at TIMESTAMPTZ,
    items_synced INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS messenger_otp_challenges (
    code_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS messenger_identities (
    channel TEXT NOT NULL,
    external_user_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    display_label TEXT NOT NULL DEFAULT '',
    bound_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (channel, external_user_id)
);

CREATE TABLE IF NOT EXISTS jandi_topics (
    topic_id TEXT PRIMARY KEY,
    topic_name TEXT NOT NULL,
    max_sensitivity TEXT NOT NULL,
    allowed_entity_id TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS oauth_auth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    scopes_json JSONB NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    scopes_json JSONB NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_archive_items_scope ON archive_items(sensitivity, entity_id, source_type, updated_at);
CREATE INDEX IF NOT EXISTS idx_archive_items_tsv ON archive_items USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_archive_items_trgm ON archive_items USING GIN (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_snapshots_type_period ON report_snapshots(report_type, period, created_at);
CREATE INDEX IF NOT EXISTS idx_messenger_events_channel_time ON messenger_events(channel, created_at);
CREATE INDEX IF NOT EXISTS idx_oauth_tokens_user_exp ON oauth_tokens(user_id, expires_at);
