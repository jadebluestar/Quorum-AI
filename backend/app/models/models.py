import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.models.db import Base


class Repository(Base):
    """Mirrors the `repositories` table from scripts/init.sql."""

    __tablename__ = "repositories"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    github_repo_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    owner: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    full_name: Mapped[str] = mapped_column(String, unique=True)
    installation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    webhook_secret: Mapped[str] = mapped_column(Text)
    default_branch: Mapped[str] = mapped_column(String, default="main")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ReviewJob(Base):
    """Mirrors the `review_jobs` table from scripts/init.sql."""

    __tablename__ = "review_jobs"
    __table_args__ = (
        UniqueConstraint("repository_id", "head_sha", name="uq_review_jobs_repo_head_sha"),
        CheckConstraint(
            "status IN ('queued','draft','running','completed','failed')", name="review_jobs_status_check"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("repositories.id"))
    pr_number: Mapped[int] = mapped_column(Integer)
    pr_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Context Oracle (post-launch): the PR's own description, read once per
    # review by app/agents/context_oracle.py to extract a short "change
    # intent" — see ARCHITECTURE.md and prompts.py's apply_change_intent().
    pr_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    head_sha: Mapped[str] = mapped_column(String)
    base_sha: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="queued")
    queue_priority: Mapped[str] = mapped_column(String, default="normal")
    latency_breakdown: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Merge-time metric (post-launch) — see scripts/init.sql's comment on
    # these same two columns for why pr_opened_at isn't just created_at.
    pr_opened_at: Mapped[datetime | None] = mapped_column(nullable=True)
    pr_merged_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # PR history (post-launch): a user-initiated soft-delete — "hide this
    # PR's review from history" — not a hard delete, so it stays reversible
    # and nothing downstream that references a Finding/ConflictVerdict by
    # id ever dangles. Excluded from list_repository_summaries' "last
    # review" and the PR history list (app/services/dashboard.py); a
    # direct link to /reviews/{id} still works regardless — hiding only
    # affects listings, not direct access.
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)


class Finding(Base):
    """Mirrors the `findings` table from scripts/init.sql."""

    __tablename__ = "findings"
    __table_args__ = (
        CheckConstraint(
            "category IN ('BUG','SECURITY','PERFORMANCE','QUALITY','TEST','CONFLICT')",
            name="findings_category_check",
        ),
        CheckConstraint("severity IN ('low','medium','high','critical')", name="findings_severity_check"),
        CheckConstraint(
            "status IN ('active','merged','superseded','escalated','below_threshold','resolved','outdated')",
            name="findings_status_check",
        ),
        # Audit fix: both filtered/grouped-by constantly — dashboard.py
        # filters status=="active" on every review-detail/analytics load,
        # learning_agent.py groups by category on every nightly run — and
        # findings grows unboundedly with every review, so these were real
        # sequential-scan risk at scale, not just theoretical.
        Index("idx_findings_status", "status"),
        Index("idx_findings_category", "category"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    review_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("review_jobs.id"))
    agent_name: Mapped[str] = mapped_column(String)
    category: Mapped[str] = mapped_column(String)
    severity: Mapped[str] = mapped_column(String)
    confidence: Mapped[float] = mapped_column(Float)
    cvss_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    cwe_id: Mapped[str | None] = mapped_column(String, nullable=True)
    impact_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    complexity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    file_path: Mapped[str] = mapped_column(Text)
    line_start: Mapped[int] = mapped_column(Integer)
    line_end: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    suggested_diff: Mapped[str | None] = mapped_column(Text, nullable=True)
    reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String, default="active")
    github_comment_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ConflictVerdict(Base):
    """Mirrors the `conflict_verdicts` table from scripts/init.sql. One row
    per resolved conflict (Weekend 10) — see app/agents/conflict_resolver.py
    for the 3-turn debate that produces these fields.
    """

    __tablename__ = "conflict_verdicts"
    __table_args__ = (
        CheckConstraint(
            "human_override_choice IN ('left','right','merged')", name="conflict_verdicts_human_override_choice_check"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    review_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("review_jobs.id"))
    finding_a_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("findings.id"))
    finding_b_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("findings.id"))
    winning_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float)
    trade_off_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    conditions: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalate_to_human: Mapped[bool] = mapped_column(Boolean, default=False)
    combined_suggestion: Mapped[str | None] = mapped_column(Text, nullable=True)
    debate_log: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # Human-override flow (post-launch) — see scripts/init.sql's comment on
    # these same columns; app/services/conflict_override.py sets all four
    # together, in one request, never independently.
    human_override_choice: Mapped[str | None] = mapped_column(Text, nullable=True)
    human_override_patch: Mapped[str | None] = mapped_column(Text, nullable=True)
    human_override_comment_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resolved_by_human_at: Mapped[datetime | None] = mapped_column(nullable=True)


class ReviewSignal(Base):
    """Mirrors the `review_signals` TimescaleDB hypertable from
    scripts/init.sql. Populated by Weekend 13's signal collector
    (app/services/signal_collector.py) from GitHub reactions/dismissals on
    posted findings, and read (aggregated) by the Learning Agent
    (app/agents/learning_agent.py) to adapt `repository_preferences`.

    The primary key is `(id, "time")`, not just `id` — a TimescaleDB
    hypertable partitions on its time column, so that column must be part
    of every unique constraint including the primary key; SQLAlchemy needs
    both columns listed as `primary_key=True` to match.
    """

    __tablename__ = "review_signals"
    __table_args__ = (
        CheckConstraint("signal_type IN ('accept','reject')", name="review_signals_signal_type_check"),
        CheckConstraint(
            "reaction_source IN ('reaction','dismissed','apply_suggestion','human_override')",
            name="review_signals_reaction_source_check",
        ),
        # Audit fix: joined/filtered on finding_id in signal_collector.py's
        # per-finding dedup check and learning_agent.py's per-repo
        # aggregation, on every 15-minute poll and every nightly run, with
        # no index backing it.
        Index("idx_review_signals_finding", "finding_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    time: Mapped[datetime] = mapped_column("time", primary_key=True, server_default=func.now())
    finding_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("findings.id"))
    repository_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("repositories.id"))
    signal_type: Mapped[str] = mapped_column(String)
    reaction_source: Mapped[str] = mapped_column(String)


class RepositoryPreferences(Base):
    """Mirrors the `repository_preferences` table from scripts/init.sql.
    One row per repo; `category_weights` is read by the Synthesis Agent
    (Weekend 11) to re-rank findings and EMA-updated by the Learning Agent
    (Weekend 13) — this weekend only reads it, with the schema's own
    default (all weights 1.0) applying to any repo without a row yet.
    """

    __tablename__ = "repository_preferences"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("repositories.id"), unique=True)
    category_weights: Mapped[dict] = mapped_column(
        JSONB, default=lambda: {"BUG": 1.0, "SECURITY": 1.0, "PERFORMANCE": 1.0, "QUALITY": 1.0, "TEST": 1.0}
    )
    severity_thresholds: Mapped[dict] = mapped_column(
        JSONB,
        default=lambda: {"BUG": "low", "SECURITY": "low", "PERFORMANCE": "low", "QUALITY": "low", "TEST": "low"},
    )
    preference_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class HistoricalPRMetric(Base):
    """Mirrors the `historical_pr_metrics` table from scripts/init.sql — a
    "shadow" row per merged PR that has no matching review_jobs row (it
    merged before this repo was registered with Quorum AI). See
    app/services/historical_metrics.py for what populates it and
    app/services/dashboard.py for how it's merged into the merge-time
    comparison.
    """

    __tablename__ = "historical_pr_metrics"
    __table_args__ = (UniqueConstraint("repository_id", "pr_number", name="uq_historical_pr_metrics_repo_pr"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("repositories.id"))
    pr_number: Mapped[int] = mapped_column(Integer)
    pr_opened_at: Mapped[datetime] = mapped_column(nullable=False)
    pr_merged_at: Mapped[datetime] = mapped_column(nullable=False)
    has_quorum_review: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class User(Base):
    """Mirrors the `users` table from scripts/init.sql. Stores the logged-in
    dashboard user's own GitHub OAuth token (encrypted at rest, see
    app/core/encryption.py) — added so per-repo access checks and the
    repo-browse picker (app/services/access_control.py,
    app/services/repo_registration.py) can use the *requesting user's own*
    GitHub visibility instead of always funneling through the deployment's
    shared PAT (app/services/user_store.py owns all reads/writes to this
    table). Keyed by the stable numeric GitHub user id, not login — a login
    can be renamed, matching Repository's own github_repo_id convention.
    """

    __tablename__ = "users"

    github_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    login: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_oauth_token: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
