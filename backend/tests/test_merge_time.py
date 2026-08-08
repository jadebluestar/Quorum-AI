"""Merge-time metric (post-launch): average hours from PR open to merge,
split by whether Quorum AI actually posted a review — app/routers/webhook.py's
"closed" handler records pr_merged_at when a PR is actually merged;
app/services/dashboard.py's _merge_time_over_time reads it back out.
"""

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import delete

from app.core.config import settings
from app.main import app
from app.models.db import SessionLocal
from app.models.models import HistoricalPRMetric, Repository, ReviewJob
from app.routers.webhook import _handle_pull_request_closed
from app.services.dashboard import _merge_time_over_time
from app.services.ingestion import enqueue_review_job, parse_github_timestamp, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_098
TEST_OWNER = "quorum-test"
TEST_REPO = "merge-time"


# --- parse_github_timestamp ---------------------------------------------------


def test_parse_github_timestamp_handles_z_suffix():
    result = parse_github_timestamp("2026-01-15T10:30:00Z")

    assert result == datetime(2026, 1, 15, 10, 30, 0, tzinfo=timezone.utc)


def test_parse_github_timestamp_returns_none_for_missing_value():
    assert parse_github_timestamp(None) is None
    assert parse_github_timestamp("") is None


# --- _handle_pull_request_closed ----------------------------------------------


@pytest.fixture
def repo_with_jobs():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    job1 = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t",
        pr_opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        head_sha="sha-1", base_sha="base",
    )
    job2 = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t",
        pr_opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        head_sha="sha-2", base_sha="base",
    )
    session.close()

    yield repository, job1, job2

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def _repository_payload() -> dict:
    return {"id": TEST_GITHUB_REPO_ID, "name": TEST_REPO, "owner": {"login": TEST_OWNER}, "full_name": f"{TEST_OWNER}/{TEST_REPO}"}


def test_closed_handler_sets_merged_at_on_every_job_for_that_pr_when_merged(repo_with_jobs):
    repository, job1, job2 = repo_with_jobs
    session = SessionLocal()
    try:
        _handle_pull_request_closed(
            session, _repository_payload(),
            {"number": 1, "merged": True, "merged_at": "2026-01-03T00:00:00Z"},
        )
    finally:
        session.close()

    session = SessionLocal()
    try:
        refreshed_job1 = session.get(ReviewJob, job1.id)
        refreshed_job2 = session.get(ReviewJob, job2.id)
        assert refreshed_job1.pr_merged_at == datetime(2026, 1, 3, tzinfo=timezone.utc)
        assert refreshed_job2.pr_merged_at == datetime(2026, 1, 3, tzinfo=timezone.utc)
    finally:
        session.close()


def test_closed_handler_ignores_a_pr_that_was_closed_without_merging(repo_with_jobs):
    repository, job1, job2 = repo_with_jobs
    session = SessionLocal()
    try:
        _handle_pull_request_closed(
            session, _repository_payload(), {"number": 1, "merged": False, "merged_at": None}
        )
    finally:
        session.close()

    session = SessionLocal()
    try:
        assert session.get(ReviewJob, job1.id).pr_merged_at is None
        assert session.get(ReviewJob, job2.id).pr_merged_at is None
    finally:
        session.close()


def test_closed_handler_is_a_noop_for_an_unregistered_repository():
    session = SessionLocal()
    try:
        # Should not raise even though this repo was never registered.
        _handle_pull_request_closed(
            session, {"id": 999_999_999, "name": "ghost", "owner": {"login": "nobody"}, "full_name": "nobody/ghost"},
            {"number": 1, "merged": True, "merged_at": "2026-01-03T00:00:00Z"},
        )
    finally:
        session.close()


# --- Webhook HTTP-level -------------------------------------------------------


def _sign(body: bytes) -> str:
    digest = hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@pytest.mark.asyncio
async def test_webhook_closed_and_merged_updates_the_review_job(repo_with_jobs):
    repository, job1, job2 = repo_with_jobs
    body = json.dumps(
        {
            "action": "closed",
            "repository": _repository_payload(),
            "pull_request": {"number": 1, "merged": True, "merged_at": "2026-01-04T12:00:00Z"},
        }
    ).encode()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhook/github", content=body,
            headers={"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
        )

    assert response.status_code == 200

    session = SessionLocal()
    try:
        assert session.get(ReviewJob, job1.id).pr_merged_at == datetime(2026, 1, 4, 12, 0, tzinfo=timezone.utc)
    finally:
        session.close()


# --- dashboard._merge_time_over_time ------------------------------------------


@pytest.fixture
def repo_for_analytics():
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


def _make_merged_job(session, repository_id, *, pr_number, head_sha, opened_at, merged_at, posted_count):
    job = enqueue_review_job(
        session, repository_id=repository_id, pr_number=pr_number, pr_title="t",
        pr_opened_at=opened_at, head_sha=head_sha, base_sha="base",
    )
    job.pr_merged_at = merged_at
    job.latency_breakdown = {"posted_finding_count": posted_count}
    session.commit()
    return job


def test_merge_time_over_time_splits_reviewed_vs_not_reviewed(repo_for_analytics):
    repository = repo_for_analytics
    session = SessionLocal()
    now = datetime.now(timezone.utc)
    merged_at = now - timedelta(hours=1)
    _make_merged_job(
        session, repository.id, pr_number=1, head_sha="sha-a",
        opened_at=merged_at - timedelta(hours=4), merged_at=merged_at, posted_count=2,
    )
    _make_merged_job(
        session, repository.id, pr_number=2, head_sha="sha-b",
        opened_at=merged_at - timedelta(hours=10), merged_at=merged_at, posted_count=0,
    )
    session.close()

    session = SessionLocal()
    try:
        points = _merge_time_over_time(session, repository.id, days=1)
    finally:
        session.close()

    assert len(points) == 1
    assert points[0]["reviewed_avg_hours"] == 4.0
    assert points[0]["not_reviewed_avg_hours"] == 10.0


def test_merge_time_over_time_uses_latest_job_per_pr_only(repo_for_analytics):
    """A PR pushed to twice gets two review_jobs rows, both stamped with
    the same pr_merged_at by the webhook handler — only the latest
    (by created_at) should count, so the PR isn't double-counted."""
    repository = repo_for_analytics
    session = SessionLocal()
    now = datetime.now(timezone.utc)
    merged_at = now - timedelta(hours=1)
    old_job = _make_merged_job(
        session, repository.id, pr_number=1, head_sha="sha-old",
        opened_at=merged_at - timedelta(hours=100), merged_at=merged_at, posted_count=1,
    )
    new_job = _make_merged_job(
        session, repository.id, pr_number=1, head_sha="sha-new",
        opened_at=merged_at - timedelta(hours=2), merged_at=merged_at, posted_count=1,
    )
    session.close()
    assert new_job.created_at >= old_job.created_at

    session = SessionLocal()
    try:
        points = _merge_time_over_time(session, repository.id, days=1)
    finally:
        session.close()

    assert points[0]["reviewed_avg_hours"] == 2.0, "only the latest job's (shorter) open-to-merge window should count"


def test_merge_time_over_time_is_none_for_days_with_no_merges(repo_for_analytics):
    points = _merge_time_over_time(SessionLocal(), repo_for_analytics.id, days=5)

    assert len(points) == 5
    assert all(p["reviewed_avg_hours"] is None and p["not_reviewed_avg_hours"] is None for p in points)


def test_merge_time_over_time_excludes_prs_never_merged(repo_for_analytics):
    repository = repo_for_analytics
    session = SessionLocal()
    enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t",
        pr_opened_at=datetime.now(timezone.utc), head_sha="sha-unmerged", base_sha="base",
    )
    session.close()

    session = SessionLocal()
    try:
        points = _merge_time_over_time(session, repository.id, days=1)
    finally:
        session.close()

    assert points[0]["reviewed_avg_hours"] is None
    assert points[0]["not_reviewed_avg_hours"] is None


def test_merge_time_over_time_counts_historical_shadow_rows_as_not_reviewed(repo_for_analytics):
    """Pre-Quorum baseline (post-launch backfill,
    app/services/historical_metrics.py): a historical_pr_metrics row has
    no latency_breakdown at all — it's counted as "not reviewed" purely
    by existing in that table, never in the "reviewed" bucket."""
    repository = repo_for_analytics
    now = datetime.now(timezone.utc)
    merged_at = now - timedelta(hours=1)
    session = SessionLocal()
    session.add(
        HistoricalPRMetric(
            repository_id=repository.id, pr_number=99,
            pr_opened_at=merged_at - timedelta(hours=6), pr_merged_at=merged_at, has_quorum_review=False,
        )
    )
    session.commit()
    session.close()

    session = SessionLocal()
    try:
        points = _merge_time_over_time(session, repository.id, days=1)
    finally:
        session.close()

    assert points[0]["reviewed_avg_hours"] is None
    assert points[0]["not_reviewed_avg_hours"] == 6.0


def test_merge_time_over_time_prefers_real_review_job_over_historical_shadow_for_the_same_pr(repo_for_analytics):
    """Rare overlap: a PR got a historical shadow row from the backfill,
    then *later* actually got a real review (e.g. reopened and pushed to
    again). The real review_jobs data should win, not be double-counted
    alongside the shadow row."""
    repository = repo_for_analytics
    now = datetime.now(timezone.utc)
    merged_at = now - timedelta(hours=1)

    session = SessionLocal()
    _make_merged_job(
        session, repository.id, pr_number=5, head_sha="sha-real",
        opened_at=merged_at - timedelta(hours=2), merged_at=merged_at, posted_count=3,
    )
    session.add(
        HistoricalPRMetric(
            repository_id=repository.id, pr_number=5,
            pr_opened_at=merged_at - timedelta(hours=50), pr_merged_at=merged_at, has_quorum_review=False,
        )
    )
    session.commit()
    session.close()

    session = SessionLocal()
    try:
        points = _merge_time_over_time(session, repository.id, days=1)
    finally:
        session.close()

    assert points[0]["reviewed_avg_hours"] == 2.0, "the real review_jobs data (2h) should win, not the shadow row's 50h"
    assert points[0]["not_reviewed_avg_hours"] is None
