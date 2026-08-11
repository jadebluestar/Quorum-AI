import pytest
from sqlalchemy import delete

from app.agents.learning_agent import (
    MIN_SIGNALS_FOR_THRESHOLD_ADAPTATION,
    MIN_SIGNALS_FOR_WEIGHT_UPDATE,
    compute_ema_weight,
    run_nightly_learning_update,
    update_repository_preferences,
)
from app.models.db import SessionLocal
from app.models.models import Finding, Repository, RepositoryPreferences, ReviewJob, ReviewSignal
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_070
TEST_OWNER = "quorum-test"
TEST_REPO = "learning-agent"


def test_compute_ema_weight_all_accept_pulls_weight_up():
    new_weight = compute_ema_weight(old_weight=1.0, acceptance_rate=1.0, alpha=0.3)
    assert new_weight > 1.0  # target 1.5, EMA'd toward it from 1.0


def test_compute_ema_weight_all_reject_pulls_weight_down():
    new_weight = compute_ema_weight(old_weight=1.0, acceptance_rate=0.0, alpha=0.3)
    assert new_weight < 1.0  # target 0.5, EMA'd toward it from 1.0


def test_compute_ema_weight_clamped_to_bounds():
    assert compute_ema_weight(old_weight=0.15, acceptance_rate=0.0, alpha=1.0) >= 0.1
    assert compute_ema_weight(old_weight=1.95, acceptance_rate=1.0, alpha=1.0) <= 2.0


@pytest.fixture
def repo_with_preferences():
    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID,
        owner=TEST_OWNER,
        name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}",
        webhook_secret="test-secret",
    )
    preferences = RepositoryPreferences(repository_id=repository.id)
    session.add(preferences)
    session.commit()
    session.refresh(repository)
    session.refresh(preferences)
    session.close()

    yield repository, preferences

    cleanup = SessionLocal()
    job_ids = [row.id for row in cleanup.query(ReviewJob.id).filter_by(repository_id=repository.id).all()]
    for job_id in job_ids:
        finding_ids = [row.id for row in cleanup.query(Finding.id).filter_by(review_job_id=job_id).all()]
        for finding_id in finding_ids:
            cleanup.execute(delete(ReviewSignal).where(ReviewSignal.finding_id == finding_id))
        cleanup.execute(delete(Finding).where(Finding.review_job_id == job_id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
    cleanup.execute(delete(RepositoryPreferences).where(RepositoryPreferences.repository_id == repository.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def _make_finding(session, job_id, category, severity="medium", **overrides):
    finding = Finding(
        review_job_id=job_id,
        agent_name=category.lower(),
        category=category,
        severity=severity,
        confidence=0.7,
        file_path="a.py",
        line_start=1,
        line_end=1,
        title=f"{category} finding",
        description="d",
        **overrides,
    )
    session.add(finding)
    session.flush()
    return finding


def _add_signals(session, repository_id, finding_id, accept: int, reject: int):
    for _ in range(accept):
        session.add(ReviewSignal(finding_id=finding_id, repository_id=repository_id, signal_type="accept", reaction_source="reaction"))
    for _ in range(reject):
        session.add(ReviewSignal(finding_id=finding_id, repository_id=repository_id, signal_type="reject", reaction_source="reaction"))


def test_update_repository_preferences_simulated_30_signals_perf_drops_security_unchanged(repo_with_preferences):
    repository, preferences = repo_with_preferences
    session = SessionLocal()
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="sim", head_sha="sha-sim", base_sha="base"
    )

    perf_finding = _make_finding(session, job.id, "PERFORMANCE")
    # 30 signals total, heavily rejected: PERFORMANCE findings this repo
    # keeps saying no to.
    _add_signals(session, repository.id, perf_finding.id, accept=3, reject=27)
    session.commit()

    preferences_row = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one()
    changed = update_repository_preferences(session, repository, preferences_row)
    session.commit()

    assert changed
    assert preferences_row.category_weights["PERFORMANCE"] < 1.0
    # SECURITY got zero signals -> untouched, still the schema default.
    assert preferences_row.category_weights["SECURITY"] == 1.0
    session.close()


def test_update_repository_preferences_weights_a_human_override_more_than_plain_reactions(repo_with_preferences):
    """Audit fix: a maintainer's explicit override ruling should carry
    more influence over a category's weight than an equal number of
    anonymous reactions — enough to flip which direction the weight moves
    even when outnumbered on raw signal count."""
    repository, preferences = repo_with_preferences
    session = SessionLocal()
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=5, pr_title="mixed signals", head_sha="sha-mixed", base_sha="base"
    )
    security_finding = _make_finding(session, job.id, "SECURITY")
    session.flush()
    # 5 raw signals (>= MIN_SIGNALS_FOR_WEIGHT_UPDATE): 3 plain-weight
    # rejects (reaction) and 2 human_override accepts (3x weight each).
    # Unweighted, accepts are outnumbered 2-to-3 (40% acceptance -> weight
    # would drop). Weighted, accept=2*3=6 vs reject=3*1=3 -> 67%
    # acceptance -> weight should rise instead.
    _add_signals(session, repository.id, security_finding.id, accept=0, reject=3)
    for _ in range(2):
        session.add(
            ReviewSignal(
                finding_id=security_finding.id, repository_id=repository.id, signal_type="accept",
                reaction_source="human_override",
            )
        )
    session.commit()

    preferences_row = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one()
    changed = update_repository_preferences(session, repository, preferences_row)
    session.commit()

    assert changed
    assert preferences_row.category_weights["SECURITY"] > 1.0, (
        "2 override accepts (3x weight) should outweigh 3 plain rejects even though outnumbered on raw count"
    )
    session.close()


def test_update_repository_preferences_skips_categories_below_signal_minimum(repo_with_preferences):
    repository, preferences = repo_with_preferences
    session = SessionLocal()
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=2, pr_title="sparse", head_sha="sha-sparse", base_sha="base"
    )
    finding = _make_finding(session, job.id, "BUG")
    assert MIN_SIGNALS_FOR_WEIGHT_UPDATE > 1
    _add_signals(session, repository.id, finding.id, accept=0, reject=1)  # below the minimum
    session.commit()

    preferences_row = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one()
    update_repository_preferences(session, repository, preferences_row)
    session.commit()

    assert preferences_row.category_weights["BUG"] == 1.0
    session.close()


def test_update_repository_preferences_raises_severity_threshold_on_high_reject_rate(repo_with_preferences):
    repository, preferences = repo_with_preferences
    session = SessionLocal()
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=3, pr_title="noisy quality", head_sha="sha-quality", base_sha="base"
    )
    assert MIN_SIGNALS_FOR_THRESHOLD_ADAPTATION <= 10
    for _ in range(9):
        finding = _make_finding(session, job.id, "QUALITY", severity="low")
        session.flush()
        _add_signals(session, repository.id, finding.id, accept=0, reject=1)
    finding = _make_finding(session, job.id, "QUALITY", severity="low")
    session.flush()
    _add_signals(session, repository.id, finding.id, accept=1, reject=0)  # 9/10 reject = 90% > 80% threshold
    session.commit()

    preferences_row = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one()
    changed = update_repository_preferences(session, repository, preferences_row)
    session.commit()

    assert changed
    assert preferences_row.severity_thresholds["QUALITY"] == "medium"
    session.close()


def test_update_repository_preferences_does_not_lower_an_already_raised_threshold(repo_with_preferences):
    repository, preferences = repo_with_preferences
    session = SessionLocal()
    preferences_row = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one()
    preferences_row.severity_thresholds = {**preferences_row.severity_thresholds, "QUALITY": "critical"}
    session.commit()

    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=4, pr_title="all accepted", head_sha="sha-crit", base_sha="base"
    )
    finding = _make_finding(session, job.id, "QUALITY", severity="critical")
    session.flush()
    _add_signals(session, repository.id, finding.id, accept=10, reject=0)
    session.commit()

    update_repository_preferences(session, repository, preferences_row)
    session.commit()

    assert preferences_row.severity_thresholds["QUALITY"] == "critical", "already at the top of SEVERITY_ORDER"
    session.close()


def test_run_nightly_learning_update_creates_a_preferences_row_when_missing():
    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID + 1,
        owner=TEST_OWNER,
        name="no-prefs-yet",
        full_name=f"{TEST_OWNER}/no-prefs-yet",
        webhook_secret="test-secret",
    )
    session.commit()
    session.close()

    session = SessionLocal()
    try:
        assert session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none() is None
        run_nightly_learning_update(session)
        assert session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none() is not None
    finally:
        cleanup = SessionLocal()
        cleanup.execute(delete(RepositoryPreferences).where(RepositoryPreferences.repository_id == repository.id))
        cleanup.execute(delete(Repository).where(Repository.id == repository.id))
        cleanup.commit()
        cleanup.close()
        session.close()
