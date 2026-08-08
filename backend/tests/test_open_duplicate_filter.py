"""_filter_open_duplicates (post-launch): every push re-runs the full
static+LLM pipeline and re-detects findings that are still present (e.g. a
vulnerable dependency that was never upgraded) — without this filter,
those get re-posted as a brand new GitHub comment on every single push,
burying the PR in near-duplicate comments for issues nobody's fixed yet.
"""

import pytest
from sqlalchemy import delete

from app.agents.tasks import _filter_open_duplicates
from app.models.db import SessionLocal
from app.models.models import Finding, Repository, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_180
TEST_OWNER = "quorum-test"
TEST_REPO = "open-duplicate-filter"


@pytest.fixture
def repo_with_two_pushes():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    old_job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t", head_sha="old-sha", base_sha="b",
    )
    new_job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t", head_sha="new-sha", base_sha="b",
    )
    session.commit()
    session.refresh(old_job)
    session.refresh(new_job)
    session.close()

    yield repository, old_job, new_job

    # Deletes everything tied to this repository, not just old_job/new_job
    # — a test that adds a third review_job (e.g. the different-PR test
    # below) shouldn't need its own cleanup, and a prior test's failed
    # assertion shouldn't leave orphaned rows that break the next run's
    # repository delete via FK violation.
    cleanup = SessionLocal()
    job_ids = [
        row[0] for row in cleanup.query(ReviewJob.id).filter(ReviewJob.repository_id == repository.id).all()
    ]
    cleanup.execute(delete(Finding).where(Finding.review_job_id.in_(job_ids)))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id.in_(job_ids)))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def _finding(job_id, **overrides):
    defaults = dict(
        review_job_id=job_id, agent_name="security", category="SECURITY", severity="high", confidence=0.9,
        file_path="app.py", line_start=20, line_end=20, title="CVE-2019-7164 in sqlalchemy", description="d",
        status="active", github_comment_id=None,
    )
    defaults.update(overrides)
    return Finding(**defaults)


def test_a_finding_still_open_from_an_earlier_push_is_filtered_out(repo_with_two_pushes):
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()
    old_finding = _finding(old_job.id, github_comment_id=555)
    session.add(old_finding)
    session.commit()

    new_finding = _finding(new_job.id)
    session.add(new_finding)
    session.commit()
    new_job = session.get(ReviewJob, new_job.id)

    result = _filter_open_duplicates(session, new_job, [new_finding])

    assert result == []
    session.close()


def test_a_genuinely_new_finding_is_not_filtered(repo_with_two_pushes):
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()
    old_finding = _finding(old_job.id, github_comment_id=555, title="CVE-2019-7164 in sqlalchemy")
    session.add(old_finding)
    session.commit()

    new_finding = _finding(new_job.id, title="CVE-2024-24811 in sqlalchemy")
    session.add(new_finding)
    session.commit()
    new_job = session.get(ReviewJob, new_job.id)

    result = _filter_open_duplicates(session, new_job, [new_finding])

    assert result == [new_finding]
    session.close()


def test_a_finding_at_a_different_line_is_not_filtered(repo_with_two_pushes):
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()
    old_finding = _finding(old_job.id, github_comment_id=555, line_start=20, line_end=20, title="untested changed function")
    session.add(old_finding)
    session.commit()

    new_finding = _finding(new_job.id, line_start=88, line_end=88, title="untested changed function")
    session.add(new_finding)
    session.commit()
    new_job = session.get(ReviewJob, new_job.id)

    result = _filter_open_duplicates(session, new_job, [new_finding])

    assert result == [new_finding]
    session.close()


def test_an_unposted_prior_finding_does_not_suppress_a_repost(repo_with_two_pushes):
    """If the prior review_job's matching finding never actually got a
    GitHub comment (github_comment_id is None — e.g. it fell outside the
    diff that time), there's no existing open thread to defer to, so this
    push's finding should still get posted."""
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()
    old_finding = _finding(old_job.id, github_comment_id=None)
    session.add(old_finding)
    session.commit()

    new_finding = _finding(new_job.id)
    session.add(new_finding)
    session.commit()
    new_job = session.get(ReviewJob, new_job.id)

    result = _filter_open_duplicates(session, new_job, [new_finding])

    assert result == [new_finding]
    session.close()


def test_a_resolved_prior_finding_does_not_suppress_a_repost(repo_with_two_pushes):
    """If the earlier finding was fixed/merged/superseded since, it's not
    "still open" anymore — a fresh detection of the same issue (e.g. a
    regression) should be posted again, not silently swallowed."""
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()
    old_finding = _finding(old_job.id, github_comment_id=555, status="resolved")
    session.add(old_finding)
    session.commit()

    new_finding = _finding(new_job.id)
    session.add(new_finding)
    session.commit()
    new_job = session.get(ReviewJob, new_job.id)

    result = _filter_open_duplicates(session, new_job, [new_finding])

    assert result == [new_finding]
    session.close()


def test_a_finding_on_a_different_pr_does_not_suppress_a_repost(repo_with_two_pushes):
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()
    other_pr_job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=2, pr_title="t", head_sha="other-sha", base_sha="b",
    )
    session.commit()
    other_pr_finding = _finding(other_pr_job.id, github_comment_id=555)
    session.add(other_pr_finding)
    session.commit()

    new_finding = _finding(new_job.id)
    session.add(new_finding)
    session.commit()
    new_job = session.get(ReviewJob, new_job.id)

    result = _filter_open_duplicates(session, new_job, [new_finding])

    assert result == [new_finding]
    session.close()


def test_empty_input_returns_empty_without_querying(repo_with_two_pushes):
    repository, old_job, new_job = repo_with_two_pushes
    session = SessionLocal()

    new_job = session.get(ReviewJob, new_job.id)
    assert _filter_open_duplicates(session, new_job, []) == []
    session.close()
