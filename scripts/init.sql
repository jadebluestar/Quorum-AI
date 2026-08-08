-- Quorum AI database schema
-- 6 core tables: repositories, review_jobs, findings, conflict_verdicts,
-- review_signals (Timescale hypertable), repository_preferences.
-- Schema is an original design (no upstream "Section 7" spec was supplied) --
-- see ARCHITECTURE.md "Design decisions & assumptions" for rationale.

CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 1. repositories --------------------------------------------------------
CREATE TABLE repositories (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    github_repo_id  BIGINT UNIQUE NOT NULL,
    owner           TEXT NOT NULL,
    name            TEXT NOT NULL,
    full_name       TEXT UNIQUE NOT NULL,
    installation_id BIGINT,
    webhook_secret  TEXT NOT NULL,
    default_branch  TEXT NOT NULL DEFAULT 'main',
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. review_jobs ----------------------------------------------------------
CREATE TABLE review_jobs (
    id                 UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id      UUID NOT NULL REFERENCES repositories(id),
    pr_number          INT NOT NULL,
    pr_title           TEXT,
    head_sha           TEXT NOT NULL,
    base_sha           TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'queued'
                       CHECK (status IN ('queued','running','completed','failed')),
    queue_priority     TEXT NOT NULL DEFAULT 'normal'
                       CHECK (queue_priority IN ('high','normal')),
    latency_breakdown  JSONB,
    error_message      TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at       TIMESTAMPTZ,
    -- GitHub redelivers webhooks on timeout/failure; this constraint lets an
    -- upsert make redelivery a no-op instead of double-queuing a review.
    UNIQUE (repository_id, head_sha)
);
CREATE INDEX idx_review_jobs_repository ON review_jobs(repository_id);
CREATE INDEX idx_review_jobs_status ON review_jobs(status);

-- 3. findings ---------------------------------------------------------------
CREATE TABLE findings (
    id                UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    review_job_id     UUID NOT NULL REFERENCES review_jobs(id),
    agent_name        TEXT NOT NULL,
    category          TEXT NOT NULL
                      CHECK (category IN ('BUG','SECURITY','PERFORMANCE','QUALITY','TEST','CONFLICT')),
    severity          TEXT NOT NULL CHECK (severity IN ('low','medium','high','critical')),
    confidence        FLOAT NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    cvss_score        FLOAT,
    cwe_id            TEXT,
    impact_score      FLOAT,
    complexity_score  FLOAT,
    file_path         TEXT NOT NULL,
    line_start        INT NOT NULL,
    line_end          INT NOT NULL,
    title             TEXT NOT NULL,
    description       TEXT NOT NULL,
    suggested_diff    TEXT,
    reasoning         TEXT,
    embedding         VECTOR(384),
    status            TEXT NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active','merged','superseded','escalated','below_threshold')),
    github_comment_id BIGINT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_findings_review_job ON findings(review_job_id);
CREATE INDEX idx_findings_file_path ON findings(file_path);

-- 4. conflict_verdicts ------------------------------------------------------
CREATE TABLE conflict_verdicts (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    review_job_id       UUID NOT NULL REFERENCES review_jobs(id),
    finding_a_id        UUID NOT NULL REFERENCES findings(id),
    finding_b_id        UUID NOT NULL REFERENCES findings(id),
    winning_agent       TEXT,
    confidence          FLOAT NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    trade_off_summary   TEXT,
    conditions          TEXT,
    escalate_to_human   BOOLEAN NOT NULL DEFAULT FALSE,
    combined_suggestion TEXT,
    debate_log          JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_conflict_verdicts_review_job ON conflict_verdicts(review_job_id);

-- 5. review_signals (Timescale hypertable) -----------------------------------
CREATE TABLE review_signals (
    id               UUID DEFAULT uuid_generate_v4(),
    "time"           TIMESTAMPTZ NOT NULL DEFAULT now(),
    finding_id       UUID NOT NULL REFERENCES findings(id),
    repository_id    UUID NOT NULL REFERENCES repositories(id),
    signal_type      TEXT NOT NULL CHECK (signal_type IN ('accept','reject')),
    reaction_source  TEXT NOT NULL CHECK (reaction_source IN ('reaction','dismissed','apply_suggestion')),
    PRIMARY KEY (id, "time")
);
SELECT create_hypertable('review_signals', 'time');
CREATE INDEX idx_review_signals_repository ON review_signals(repository_id, "time" DESC);

-- 6. repository_preferences ---------------------------------------------------
CREATE TABLE repository_preferences (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id       UUID NOT NULL UNIQUE REFERENCES repositories(id),
    category_weights    JSONB NOT NULL DEFAULT
        '{"BUG":1.0,"SECURITY":1.0,"PERFORMANCE":1.0,"QUALITY":1.0,"TEST":1.0}',
    severity_thresholds JSONB NOT NULL DEFAULT
        '{"BUG":"low","SECURITY":"low","PERFORMANCE":"low","QUALITY":"low","TEST":"low"}',
    preference_summary  TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
