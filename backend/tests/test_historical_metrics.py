"""Historical merge-metrics backfill (post-launch): dispatched once when a
repo is registered, so the merge-time comparison has a real pre-Quorum
baseline — see app/services/historical_metrics.py and
app/services/dashboard.py's _merge_time_over_time.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from app.agents.backfill_tasks import _backfill_historical_merge_metrics
from app.models.db import SessionLocal
from app.models.models import HistoricalPRMetric, Repository, ReviewJob
from app.services.historical_metrics import (
    BACKFILL_DAYS,
    backfill_repository_merge_metrics,
    backfill_repository_merge_metrics_by_id,
    fetch_recently_merged_prs,
)
from app.services.ingestion import enqueue_review_job, parse_github_timestamp, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_099
TEST_OWNER = "quorum-test"
TEST_REPO = "historical-backfill"


def _pr(number: int, *, updated_at: str, merged_at: str | None, created_at: str = "2026-01-01T00:00:00Z") -> dict:
    return {"number": number, "created_at": created_at, "updated_at": updated_at, "merged_at": merged_at}


def _recent_iso(days_ago: float) -> str:
    """An ISO-8601 "Z" timestamp `days_ago` days before *now* — used
    instead of hardcoded calendar dates so these tests stay valid no
    matter when they're actually run against BACKFILL_DAYS' 90-day
    lookback window."""
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class StubGithubClient:
    """Serves pre-built pages of closed PRs, most-recently-updated first —
    same shape github.list_pulls() returns."""

    def __init__(self, pages: list[list[dict]]):
        self.pages = pages
        self.calls: list[int] = []

    async def list_pulls(self, owner, repo, *, state="closed", page=1, per_page=100):
        self.calls.append(page)
        if page > len(self.pages):
            return []
        return self.pages[page - 1]

    async def aclose(self):
        pass


# --- fetch_recently_merged_prs ------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_recently_merged_prs_filters_out_closed_but_not_merged():
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    github = StubGithubClient(
        [[_pr(1, updated_at="2026-02-01T00:00:00Z", merged_at="2026-02-01T00:00:00Z"),
          _pr(2, updated_at="2026-01-30T00:00:00Z", merged_at=None)]]  # closed, never merged
    )

    prs = await fetch_recently_merged_prs(github, "owner", "repo", since)

    assert [p["number"] for p in prs] == [1]


@pytest.mark.asyncio
async def test_fetch_recently_merged_prs_stops_at_the_first_pr_older_than_since():
    since = datetime(2026, 2, 1, tzinfo=timezone.utc)
    github = StubGithubClient(
        [
            [
                _pr(3, updated_at="2026-03-01T00:00:00Z", merged_at="2026-03-01T00:00:00Z"),
                _pr(2, updated_at="2026-01-15T00:00:00Z", merged_at="2026-01-15T00:00:00Z"),  # older than `since`
            ],
            [_pr(1, updated_at="2025-12-01T00:00:00Z", merged_at="2025-12-01T00:00:00Z")],  # would never be reached
        ]
    )

    prs = await fetch_recently_merged_prs(github, "owner", "repo", since)

    assert [p["number"] for p in prs] == [3]
    assert github.calls == [1], "should stop after page 1 without ever fetching page 2"


@pytest.mark.asyncio
async def test_fetch_recently_merged_prs_stops_paginating_on_an_empty_page():
    since = datetime(2020, 1, 1, tzinfo=timezone.utc)
    github = StubGithubClient([[_pr(1, updated_at="2026-01-01T00:00:00Z", merged_at="2026-01-01T00:00:00Z")]])

    prs = await fetch_recently_merged_prs(github, "owner", "repo", since)

    assert [p["number"] for p in prs] == [1]


def test_backfill_days_constant_is_ninety():
    assert BACKFILL_DAYS == 90


# --- backfill_repository_merge_metrics ----------------------------------------


@pytest.fixture
def repository():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    session.close()

    yield repository

    cleanup = SessionLocal()
    cleanup.execute(delete(HistoricalPRMetric).where(HistoricalPRMetric.repository_id == repository.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


@pytest.mark.asyncio
async def test_backfill_updates_an_existing_review_job_instead_of_creating_a_shadow_row(repository):
    session = SessionLocal()
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=42, pr_title="t",
        head_sha="sha-42", base_sha="base",
    )
    session.close()

    opened_at_iso = _recent_iso(10)
    merged_at_iso = _recent_iso(5)
    github = StubGithubClient([[_pr(42, created_at=opened_at_iso, updated_at=merged_at_iso, merged_at=merged_at_iso)]])
    session = SessionLocal()
    try:
        result = await backfill_repository_merge_metrics(session, github, repository)
    finally:
        session.close()

    assert result == {"updated_jobs": 1, "shadow_records": 0}

    session = SessionLocal()
    try:
        refreshed = session.get(ReviewJob, job.id)
        assert refreshed.pr_opened_at == parse_github_timestamp(opened_at_iso)
        assert refreshed.pr_merged_at == parse_github_timestamp(merged_at_iso)
        assert session.query(HistoricalPRMetric).filter_by(repository_id=repository.id).count() == 0
    finally:
        session.close()


@pytest.mark.asyncio
async def test_backfill_creates_a_shadow_row_when_no_review_job_exists(repository):
    opened_at_iso = _recent_iso(20)
    merged_at_iso = _recent_iso(15)
    github = StubGithubClient([[_pr(7, created_at=opened_at_iso, updated_at=merged_at_iso, merged_at=merged_at_iso)]])
    session = SessionLocal()
    try:
        result = await backfill_repository_merge_metrics(session, github, repository)
    finally:
        session.close()

    assert result == {"updated_jobs": 0, "shadow_records": 1}

    session = SessionLocal()
    try:
        row = session.query(HistoricalPRMetric).filter_by(repository_id=repository.id, pr_number=7).one()
        assert row.pr_opened_at == parse_github_timestamp(opened_at_iso)
        assert row.pr_merged_at == parse_github_timestamp(merged_at_iso)
        assert row.has_quorum_review is False
    finally:
        session.close()


@pytest.mark.asyncio
async def test_backfill_is_idempotent_on_a_second_run(repository):
    merged_at_iso = _recent_iso(15)
    github = StubGithubClient([[_pr(7, created_at=_recent_iso(20), updated_at=merged_at_iso, merged_at=merged_at_iso)]])
    session = SessionLocal()
    try:
        await backfill_repository_merge_metrics(session, github, repository)
        await backfill_repository_merge_metrics(session, github, repository)
    finally:
        session.close()

    session = SessionLocal()
    try:
        assert session.query(HistoricalPRMetric).filter_by(repository_id=repository.id).count() == 1
    finally:
        session.close()


@pytest.mark.asyncio
async def test_backfill_by_id_returns_none_for_an_unknown_repository():
    import uuid

    result = await backfill_repository_merge_metrics_by_id(SessionLocal(), StubGithubClient([]), str(uuid.uuid4()))

    assert result is None


# --- Celery task entry point ---------------------------------------------------


@pytest.mark.asyncio
async def test_backfill_task_runs_end_to_end(repository, monkeypatch):
    merged_at_iso = _recent_iso(5)
    github = StubGithubClient([[_pr(9, created_at=_recent_iso(8), updated_at=merged_at_iso, merged_at=merged_at_iso)]])
    monkeypatch.setattr("app.agents.backfill_tasks.GithubClient", lambda: github)

    await _backfill_historical_merge_metrics(str(repository.id))

    session = SessionLocal()
    try:
        assert session.query(HistoricalPRMetric).filter_by(repository_id=repository.id, pr_number=9).count() == 1
    finally:
        session.close()


@pytest.mark.asyncio
async def test_backfill_task_does_not_raise_for_an_unknown_repository(monkeypatch):
    import uuid

    monkeypatch.setattr("app.agents.backfill_tasks.GithubClient", lambda: StubGithubClient([]))

    await _backfill_historical_merge_metrics(str(uuid.uuid4()))
