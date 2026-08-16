-- Quorum AI database schema
-- 8 tables: repositories, review_jobs, findings, conflict_verdicts,
-- review_signals (Timescale hypertable), repository_preferences,
-- historical_pr_metrics, users.
-- Schema is an original design (no upstream "Section 7" spec was supplied) --
-- see ARCHITECTURE.md "Design decisions & assumptions" for rationale.

CREATE EXTENSION IF NOT EXISTS timescaledb;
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
    pr_description     TEXT,
    head_sha           TEXT NOT NULL,
    base_sha           TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'queued'
                       CHECK (status IN ('queued','draft','running','completed','failed')),
    queue_priority     TEXT NOT NULL DEFAULT 'normal'
                       CHECK (queue_priority IN ('high','normal')),
    latency_breakdown  JSONB,
    error_message      TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at       TIMESTAMPTZ,
    -- Merge-time metric (post-launch): pr_opened_at is GitHub's own
    -- pull_request.created_at (captured at ingestion, not this row's own
    -- created_at — those can differ, e.g. a draft PR opened days before
    -- its first real review). pr_merged_at is set by the webhook's
    -- "closed" handler only when the PR was actually merged, not just
    -- closed. See app/services/dashboard.py's merge-time comparison.
    pr_opened_at       TIMESTAMPTZ,
    pr_merged_at       TIMESTAMPTZ,
    -- PR history (post-launch): a user-initiated soft-delete ("hide this
    -- PR's review from history") — not a hard delete, stays reversible.
    -- See app/services/dashboard.py's list_repository_pr_history.
    is_hidden          BOOLEAN NOT NULL DEFAULT FALSE,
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
    status            TEXT NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active','merged','superseded','escalated','below_threshold','resolved','outdated')),
    github_comment_id BIGINT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_findings_review_job ON findings(review_job_id);
CREATE INDEX idx_findings_file_path ON findings(file_path);
-- Audit fix: both filtered/grouped-by constantly (dashboard.py filters
-- status=='active' on every load; learning_agent.py groups by category on
-- every nightly run), on a table that grows unboundedly with every review.
CREATE INDEX idx_findings_status ON findings(status);
CREATE INDEX idx_findings_category ON findings(category);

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
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Human-override flow (post-launch): a maintainer's ruling on an
    -- escalated conflict (escalate_to_human=TRUE) that the judge couldn't
    -- confidently resolve on its own. See
    -- app/services/conflict_override.py — set together, in one request,
    -- never independently.
    human_override_choice     TEXT CHECK (human_override_choice IN ('left','right','merged')),
    human_override_patch      TEXT,
    human_override_comment_id BIGINT,
    resolved_by_human_at      TIMESTAMPTZ
);
CREATE INDEX idx_conflict_verdicts_review_job ON conflict_verdicts(review_job_id);

-- 5. review_signals (Timescale hypertable) -----------------------------------
CREATE TABLE review_signals (
    id               UUID DEFAULT uuid_generate_v4(),
    "time"           TIMESTAMPTZ NOT NULL DEFAULT now(),
    finding_id       UUID NOT NULL REFERENCES findings(id),
    repository_id    UUID NOT NULL REFERENCES repositories(id),
    signal_type      TEXT NOT NULL CHECK (signal_type IN ('accept','reject')),
    -- 'human_override' (post-launch): a maintainer's explicit pick between
    -- two conflicting findings' patches is a stronger, more direct signal
    -- than a 👍/👎 — recorded as a real ReviewSignal (not a separate
    -- mechanism) so it feeds the *same* nightly EMA weight computation
    -- (app/agents/learning_agent.py) with zero changes to that logic.
    reaction_source  TEXT NOT NULL CHECK (reaction_source IN ('reaction','dismissed','apply_suggestion','human_override')),
    PRIMARY KEY (id, "time")
);
SELECT create_hypertable('review_signals', 'time');
CREATE INDEX idx_review_signals_repository ON review_signals(repository_id, "time" DESC);
-- Audit fix: joined/filtered by finding_id on every 15-minute signal poll
-- (signal_collector.py's per-finding dedup check) and every nightly
-- learning run (learning_agent.py's per-repo aggregation), unindexed.
CREATE INDEX idx_review_signals_finding ON review_signals(finding_id);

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

-- 7. historical_pr_metrics ---------------------------------------------------
-- Post-launch: a "shadow" row per merged PR that has no matching
-- review_jobs row — i.e. it merged before this repo was registered with
-- Quorum AI, or before any webhook for it ever arrived. Populated once by
-- backfill_historical_merge_metrics (app/services/historical_metrics.py),
-- dispatched right after a repo is first registered. Exists purely to give
-- the merge-time comparison (app/services/dashboard.py) a real pre-Quorum
-- baseline instead of only ever comparing PRs Quorum happened to see.
CREATE TABLE historical_pr_metrics (
    id                UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id     UUID NOT NULL REFERENCES repositories(id),
    pr_number         INT NOT NULL,
    pr_opened_at      TIMESTAMPTZ NOT NULL,
    pr_merged_at      TIMESTAMPTZ NOT NULL,
    has_quorum_review BOOLEAN NOT NULL DEFAULT FALSE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repository_id, pr_number)
);
CREATE INDEX idx_historical_pr_metrics_repository ON historical_pr_metrics(repository_id);

-- 8. users ---------------------------------------------------------------
-- Per-user-token access checks (post-launch): the logged-in dashboard
-- user's own GitHub OAuth token, encrypted at rest (app/core/encryption.py),
-- so repo-visibility checks and the repo-browse picker can use the
-- requesting user's real GitHub permissions instead of only ever seeing
-- what the deployment's shared PAT can. Keyed by the stable numeric
-- GitHub user id, not login. See app/services/user_store.py.
CREATE TABLE users (
    github_user_id        BIGINT PRIMARY KEY,
    login                 TEXT NOT NULL,
    encrypted_oauth_token TEXT NOT NULL,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
