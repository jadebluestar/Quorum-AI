import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob, ReviewSignal
from app.services.ingestion import enqueue_review_job, upsert_repository

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_080
TEST_OWNER = "quorum-test"
TEST_REPO = "api-dashboard"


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
def repo_with_review():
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
        session,
        repository_id=repository.id,
        pr_number=101,
        pr_title="Add caching layer",
        head_sha="dash-head-sha",
        base_sha="dash-base-sha",
    )
    job.status = "completed"
    session.commit()

    finding = Finding(
        review_job_id=job.id,
        agent_name="security",
        category="SECURITY",
        severity="high",
        confidence=0.85,
        cvss_score=7.5,
        file_path="app.py",
        line_start=10,
        line_end=12,
        title="Hardcoded secret",
        description="A secret is hardcoded in source.",
        status="active",
    )
    session.add(finding)
    session.commit()
    session.refresh(finding)

    conflict = ConflictVerdict(
        review_job_id=job.id,
        finding_a_id=finding.id,
        finding_b_id=finding.id,
        winning_agent="security",
        confidence=0.7,
        trade_off_summary="stub trade-off",
        escalate_to_human=False,
        debate_log=[{"turn": 1}, {"turn": 2}, {"turn": 3}],
    )
    session.add(conflict)
    session.add(ReviewSignal(finding_id=finding.id, repository_id=repository.id, signal_type="accept", reaction_source="reaction"))
    session.commit()

    session.refresh(job)
    session.refresh(repository)
    session.close()

    yield repository, job, finding

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewSignal).where(ReviewSignal.repository_id == repository.id))
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def test_list_repositories_requires_auth():
    response = client.get("/api/repositories")
    assert response.status_code == 401


def test_list_repositories_includes_last_review_sparkline_and_acceptance(repo_with_review):
    repository, job, finding = repo_with_review

    response = client.get("/api/repositories", headers=_auth_headers())

    assert response.status_code == 200
    body = response.json()
    match = next(r for r in body if r["id"] == str(repository.id))
    assert match["full_name"] == f"{TEST_OWNER}/{TEST_REPO}"
    assert match["last_review"]["pr_number"] == 101
    assert match["last_review"]["finding_count"] == 1
    assert len(match["recent_review_counts"]) == 14
    assert sum(match["recent_review_counts"]) >= 1
    assert match["acceptance_rate"] == 1.0


def test_get_review_detail_requires_auth(repo_with_review):
    _, job, _ = repo_with_review
    response = client.get(f"/api/reviews/{job.id}")
    assert response.status_code == 401


def test_get_review_detail_returns_findings_and_conflicts(repo_with_review, monkeypatch):
    async def fake_get_pr_diff(self, owner, repo, pr_number):
        return "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-old\n+new\n"

    monkeypatch.setattr("app.core.github_client.GithubClient.get_pr_diff", fake_get_pr_diff)
    _, job, finding = repo_with_review

    response = client.get(f"/api/reviews/{job.id}", headers=_auth_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["pr_number"] == 101
    assert body["raw_diff"].startswith("--- a/app.py")
    assert len(body["findings"]) == 1
    assert body["findings"][0]["id"] == str(finding.id)
    assert len(body["conflicts"]) == 1
    assert body["conflicts"][0]["debate_log"] == [{"turn": 1}, {"turn": 2}, {"turn": 3}]


def test_get_review_detail_degrades_to_empty_diff_when_github_call_fails(repo_with_review, monkeypatch):
    async def failing_get_pr_diff(self, owner, repo, pr_number):
        raise RuntimeError("no network")

    monkeypatch.setattr("app.core.github_client.GithubClient.get_pr_diff", failing_get_pr_diff)
    _, job, _ = repo_with_review

    response = client.get(f"/api/reviews/{job.id}", headers=_auth_headers())

    assert response.status_code == 200
    assert response.json()["raw_diff"] == ""


def test_get_review_detail_404s_for_unknown_review_job():
    response = client.get("/api/reviews/00000000-0000-0000-0000-000000000000", headers=_auth_headers())
    assert response.status_code == 404


def test_get_review_detail_404s_for_malformed_id():
    response = client.get("/api/reviews/not-a-uuid", headers=_auth_headers())
    assert response.status_code == 404


# --- Regression: conflict participants aren't always "active" -------------
# A resolved (non-escalated) conflict marks its loser "superseded"; an
# escalated one marks *both* sides "escalated" — a conflict's two findings
# are never both "active" after resolution. get_review_detail must still
# return every status so the frontend's conflict-banner lookup (which needs
# both finding_a_id and finding_b_id present) always resolves. Found via a
# real PR run — see ARCHITECTURE.md §5p.


@pytest.fixture
def repo_with_resolved_and_escalated_conflicts():
    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID + 1,
        owner=TEST_OWNER,
        name="conflict-visibility",
        full_name=f"{TEST_OWNER}/conflict-visibility",
        webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=102, pr_title="t", head_sha="conflict-sha", base_sha="base"
    )
    job.status = "completed"
    session.commit()

    winner = Finding(
        review_job_id=job.id, agent_name="security", category="SECURITY", severity="high", confidence=0.9,
        file_path="a.py", line_start=1, line_end=1, title="winner", description="d", status="active",
    )
    loser = Finding(
        review_job_id=job.id, agent_name="quality", category="QUALITY", severity="low", confidence=0.6,
        file_path="a.py", line_start=1, line_end=1, title="loser", description="d", status="superseded",
    )
    escalated_a = Finding(
        review_job_id=job.id, agent_name="performance", category="PERFORMANCE", severity="medium", confidence=0.6,
        file_path="b.py", line_start=1, line_end=1, title="escalated-a", description="d", status="escalated",
    )
    escalated_b = Finding(
        review_job_id=job.id, agent_name="test_coverage", category="TEST", severity="medium", confidence=0.5,
        file_path="b.py", line_start=1, line_end=1, title="escalated-b", description="d", status="escalated",
    )
    session.add_all([winner, loser, escalated_a, escalated_b])
    session.commit()
    for f in (winner, loser, escalated_a, escalated_b):
        session.refresh(f)

    resolved_conflict = ConflictVerdict(
        review_job_id=job.id, finding_a_id=winner.id, finding_b_id=loser.id,
        winning_agent="security", confidence=0.8, trade_off_summary="security wins", escalate_to_human=False,
        debate_log=[{}, {}, {}],
    )
    escalated_conflict = ConflictVerdict(
        review_job_id=job.id, finding_a_id=escalated_a.id, finding_b_id=escalated_b.id,
        winning_agent=None, confidence=0.4, trade_off_summary="unclear", escalate_to_human=True,
        debate_log=[{}, {}, {}],
    )
    session.add_all([resolved_conflict, escalated_conflict])
    session.commit()
    session.refresh(job)
    session.close()

    yield job

    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID + 1))
    cleanup.commit()
    cleanup.close()


def test_review_detail_includes_superseded_and_escalated_findings_for_conflict_lookup(
    repo_with_resolved_and_escalated_conflicts, monkeypatch
):
    async def fake_get_pr_diff(self, owner, repo, pr_number):
        return ""

    monkeypatch.setattr("app.core.github_client.GithubClient.get_pr_diff", fake_get_pr_diff)
    job = repo_with_resolved_and_escalated_conflicts

    response = client.get(f"/api/reviews/{job.id}", headers=_auth_headers())

    assert response.status_code == 200
    body = response.json()
    statuses = sorted(f["status"] for f in body["findings"])
    assert statuses == ["active", "escalated", "escalated", "superseded"]

    # The actual bug: both sides of every conflict must be resolvable from
    # the findings array the frontend receives, regardless of status.
    findings_by_id = {f["id"]: f for f in body["findings"]}
    for conflict in body["conflicts"]:
        assert conflict["finding_a_id"] in findings_by_id
        assert conflict["finding_b_id"] in findings_by_id
