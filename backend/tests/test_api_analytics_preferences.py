import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, RepositoryPreferences, ReviewJob, ReviewSignal
from app.services.ingestion import enqueue_review_job, upsert_repository

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_090
TEST_OWNER = "quorum-test"
TEST_REPO = "api-analytics"


def _auth_headers():
    token = create_access_token(github_user_id=1, login="maintainer", avatar_url=None)
    return {"Authorization": f"Bearer {token}"}


async def _always_allowed(*args, **kwargs) -> bool:
    return True


@pytest.fixture(autouse=True)
def _allow_all_repository_access(monkeypatch):
    """Per-repository access control (post-launch, app/services/access_control.py)
    checks the requester's real GitHub permission on the repo — this repo
    doesn't exist on real GitHub, so every test here stubs that check
    "allowed" and covers the check itself separately in
    tests/test_access_control.py."""
    monkeypatch.setattr("app.routers.api.user_can_access_repository", _always_allowed)


@pytest.fixture
def repo_with_analytics_data():
    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID,
        owner=TEST_OWNER,
        name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}",
        webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=201, pr_title="Analytics fixture", head_sha="a1", base_sha="b1"
    )
    job.status = "completed"
    session.commit()

    quality_finding = Finding(
        review_job_id=job.id, agent_name="quality", category="QUALITY", severity="low", confidence=0.6,
        file_path="a.py", line_start=1, line_end=1, title="q1", description="d", status="active",
    )
    security_finding = Finding(
        review_job_id=job.id, agent_name="security", category="SECURITY", severity="high", confidence=0.9,
        file_path="b.py", line_start=1, line_end=1, title="s1", description="d", status="active",
    )
    session.add_all([quality_finding, security_finding])
    session.commit()
    session.refresh(quality_finding)
    session.refresh(security_finding)

    conflict = ConflictVerdict(
        review_job_id=job.id, finding_a_id=quality_finding.id, finding_b_id=security_finding.id,
        winning_agent="security", confidence=0.8, trade_off_summary="security wins", escalate_to_human=False,
        debate_log=[{}, {}, {}],
    )
    session.add(conflict)
    session.add(ReviewSignal(finding_id=quality_finding.id, repository_id=repository.id, signal_type="reject", reaction_source="reaction"))
    session.add(ReviewSignal(finding_id=security_finding.id, repository_id=repository.id, signal_type="accept", reaction_source="reaction"))
    session.commit()

    session.refresh(repository)
    session.refresh(job)
    session.close()

    yield repository, job

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewSignal).where(ReviewSignal.repository_id == repository.id))
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(RepositoryPreferences).where(RepositoryPreferences.repository_id == repository.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


# --- Analytics -----------------------------------------------------------


def test_analytics_requires_auth(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data
    response = client.get(f"/api/repositories/{repository.id}/analytics")
    assert response.status_code == 401


def test_analytics_returns_severity_distribution_top_categories_and_conflicts(repo_with_analytics_data):
    repository, job = repo_with_analytics_data

    response = client.get(f"/api/repositories/{repository.id}/analytics", headers=_auth_headers())

    assert response.status_code == 200
    body = response.json()
    assert {"severity": "low", "count": 1} in body["severity_distribution"]
    assert {"severity": "high", "count": 1} in body["severity_distribution"]
    categories = {c["category"]: c["count"] for c in body["top_categories"]}
    assert categories == {"QUALITY": 1, "SECURITY": 1}
    assert len(body["conflicts"]) == 1
    assert body["conflicts"][0]["pr_number"] == 201
    assert body["conflicts"][0]["winning_agent"] == "security"
    assert len(body["acceptance_over_time"]) == 30
    today_point = body["acceptance_over_time"][-1]
    assert today_point["accepted"] == 1
    assert today_point["rejected"] == 1
    assert today_point["rate"] == 0.5


@pytest.fixture
def repo_with_two_reviews_of_same_pr():
    """Same PR number, two separate commits/review jobs (e.g. the author
    pushed a fix) — each with its own conflict. Regression fixture for the
    post-launch fix to _conflict_table: before it, both jobs' conflicts
    piled up together and looked like nonsensical duplicates of "the same
    PR" in the Analytics screen."""
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=999_000_091, owner=TEST_OWNER, name="same-pr-twice",
        full_name=f"{TEST_OWNER}/same-pr-twice", webhook_secret="test-secret",
    )
    old_job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=7, pr_title="t", head_sha="old-sha", base_sha="b",
    )
    old_job.status = "completed"
    new_job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=7, pr_title="t", head_sha="new-sha", base_sha="b",
    )
    new_job.status = "completed"
    session.commit()

    def _finding_pair(job):
        a = Finding(
            review_job_id=job.id, agent_name="quality", category="QUALITY", severity="low", confidence=0.6,
            file_path="a.py", line_start=1, line_end=1, title="q", description="d", status="active",
        )
        b = Finding(
            review_job_id=job.id, agent_name="security", category="SECURITY", severity="high", confidence=0.9,
            file_path="a.py", line_start=1, line_end=1, title="s", description="d", status="active",
        )
        session.add_all([a, b])
        session.commit()
        session.refresh(a)
        session.refresh(b)
        return a, b

    old_a, old_b = _finding_pair(old_job)
    session.add(ConflictVerdict(
        review_job_id=old_job.id, finding_a_id=old_a.id, finding_b_id=old_b.id,
        winning_agent="security", confidence=0.8, trade_off_summary="old run", escalate_to_human=False, debate_log=[],
    ))
    new_a, new_b = _finding_pair(new_job)
    session.add(ConflictVerdict(
        review_job_id=new_job.id, finding_a_id=new_a.id, finding_b_id=new_b.id,
        winning_agent="security", confidence=0.8, trade_off_summary="new run", escalate_to_human=False, debate_log=[],
    ))
    session.commit()
    session.refresh(repository)
    session.close()

    yield repository

    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id.in_([old_job.id, new_job.id])))
    cleanup.execute(delete(Finding).where(Finding.review_job_id.in_([old_job.id, new_job.id])))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id.in_([old_job.id, new_job.id])))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == 999_000_091))
    cleanup.commit()
    cleanup.close()


def test_analytics_conflicts_only_shows_latest_review_per_pr(repo_with_two_reviews_of_same_pr):
    repository = repo_with_two_reviews_of_same_pr

    response = client.get(f"/api/repositories/{repository.id}/analytics", headers=_auth_headers())

    assert response.status_code == 200
    conflicts = response.json()["conflicts"]
    assert len(conflicts) == 1
    assert conflicts[0]["trade_off_summary"] == "new run"


def test_analytics_404s_for_unknown_repository():
    response = client.get(
        "/api/repositories/00000000-0000-0000-0000-000000000000/analytics", headers=_auth_headers()
    )
    assert response.status_code == 404


# --- Preferences -----------------------------------------------------------


def test_get_preferences_requires_auth(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data
    response = client.get(f"/api/repositories/{repository.id}/preferences")
    assert response.status_code == 401


def test_get_preferences_returns_defaults_when_no_row_exists_yet(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data

    response = client.get(f"/api/repositories/{repository.id}/preferences", headers=_auth_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["category_weights"] == {"BUG": 1.0, "SECURITY": 1.0, "PERFORMANCE": 1.0, "QUALITY": 1.0, "TEST": 1.0}
    assert body["preference_summary"] is None


def test_put_preferences_updates_category_weight(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data

    response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"category_weights": {"QUALITY": 0.2}},
    )

    assert response.status_code == 200
    assert response.json()["category_weights"]["QUALITY"] == 0.2
    # untouched categories keep their existing value
    assert response.json()["category_weights"]["SECURITY"] == 1.0


def test_put_preferences_rejects_out_of_range_weight(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data

    response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"category_weights": {"QUALITY": 5.0}},
    )

    assert response.status_code == 422


def test_put_preferences_rejects_unknown_category(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data

    response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"category_weights": {"NOT_A_CATEGORY": 1.0}},
    )

    assert response.status_code == 422


def test_put_preferences_rejects_unknown_severity(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data

    response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"severity_thresholds": {"QUALITY": "not-a-severity"}},
    )

    assert response.status_code == 422


def test_put_preferences_updates_summary_text(repo_with_analytics_data):
    repository, _ = repo_with_analytics_data

    response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"preference_summary": "This team cares most about security."},
    )

    assert response.status_code == 200
    assert response.json()["preference_summary"] == "This team cares most about security."


def test_put_preferences_404s_for_unknown_repository():
    response = client.put(
        "/api/repositories/00000000-0000-0000-0000-000000000000/preferences",
        headers=_auth_headers(),
        json={"category_weights": {"QUALITY": 0.5}},
    )
    assert response.status_code == 404


# --- Metrics -----------------------------------------------------------


def test_metrics_endpoint_is_unauthenticated_and_exposes_expected_series(repo_with_analytics_data):
    response = client.get("/metrics")

    assert response.status_code == 200
    assert "quorum_review_jobs_total" in response.text
    assert "quorum_findings_total" in response.text
    assert "quorum_conflicts_total" in response.text
    assert 'quorum_review_jobs_total{status="completed"}' in response.text
