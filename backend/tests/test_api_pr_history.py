"""PR history (post-launch): the Overview page's "last review" only ever
shows the single most recent review across a whole repo — a second PR
made an earlier, unmerged PR's review look like it had vanished. This
covers the real fix: a per-repo history listing every distinct PR ever
reviewed (app/services/dashboard.py's list_repository_pr_history), plus a
reversible hide/unhide action (is_hidden) rather than a real delete.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import Finding, Repository, ReviewJob
from app.services.dashboard import list_repository_pr_history, set_review_job_hidden
from app.services.ingestion import enqueue_review_job, upsert_repository

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_190
TEST_OWNER = "quorum-test"
TEST_REPO = "pr-history"


def _auth_headers():
    token = create_access_token(github_user_id=1, login="maintainer", avatar_url=None)
    return {"Authorization": f"Bearer {token}"}


async def _always_allowed(*args, **kwargs) -> bool:
    return True


@pytest.fixture(autouse=True)
def _allow_all_repository_access(monkeypatch):
    monkeypatch.setattr("app.routers.api.user_can_access_repository", _always_allowed)


@pytest.fixture
def repo_with_two_prs():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    # PR #1: older, never merged, with 2 findings.
    pr1 = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="Older PR", head_sha="sha-1", base_sha="base",
    )
    pr1.status = "completed"
    session.commit()
    session.add_all([
        Finding(
            review_job_id=pr1.id, agent_name="quality", category="QUALITY", severity="low", confidence=0.6,
            file_path="a.py", line_start=1, line_end=1, title="f1", description="d", status="active",
        ),
        Finding(
            review_job_id=pr1.id, agent_name="quality", category="QUALITY", severity="low", confidence=0.6,
            file_path="a.py", line_start=2, line_end=2, title="f2", description="d", status="active",
        ),
    ])
    session.commit()

    # PR #2: newer, no findings.
    pr2 = enqueue_review_job(
        session, repository_id=repository.id, pr_number=2, pr_title="Newer PR", head_sha="sha-2", base_sha="base",
    )
    pr2.status = "completed"
    session.commit()

    session.refresh(repository)
    session.refresh(pr1)
    session.refresh(pr2)
    session.close()

    yield repository, pr1, pr2

    cleanup = SessionLocal()
    cleanup.execute(delete(Finding).where(Finding.review_job_id.in_([pr1.id, pr2.id])))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


# --- list_repository_pr_history (unit) ---------------------------------------


def test_pr_history_includes_every_distinct_pr_not_just_the_latest(repo_with_two_prs):
    repository, pr1, pr2 = repo_with_two_prs
    session = SessionLocal()

    history = list_repository_pr_history(session, repository.id)

    pr_numbers = {row["pr_number"] for row in history}
    assert pr_numbers == {1, 2}, "an older, unmerged PR must not disappear once a newer one is reviewed"
    session.close()


def test_pr_history_reports_correct_finding_counts_and_merge_state(repo_with_two_prs):
    repository, pr1, pr2 = repo_with_two_prs
    session = SessionLocal()

    history = {row["pr_number"]: row for row in list_repository_pr_history(session, repository.id)}

    assert history[1]["finding_count"] == 2
    assert history[1]["pr_merged_at"] is None
    assert history[2]["finding_count"] == 0
    assert history[1]["is_hidden"] is False
    session.close()


def test_pr_history_includes_hidden_rows_with_the_flag_set(repo_with_two_prs):
    repository, pr1, pr2 = repo_with_two_prs
    session = SessionLocal()
    job = session.get(ReviewJob, pr1.id)
    set_review_job_hidden(session, job, True)

    history = {row["pr_number"]: row for row in list_repository_pr_history(session, repository.id)}

    assert history[1]["is_hidden"] is True
    assert 1 in history, "hiding removes it from listings the caller filters, not from this function's own output"
    session.close()


# --- HTTP-level ---------------------------------------------------------------


def test_pr_history_requires_auth(repo_with_two_prs):
    repository, _, _ = repo_with_two_prs
    response = client.get(f"/api/repositories/{repository.id}/reviews")
    assert response.status_code == 401


def test_pr_history_endpoint_returns_both_prs(repo_with_two_prs):
    repository, _, _ = repo_with_two_prs

    response = client.get(f"/api/repositories/{repository.id}/reviews", headers=_auth_headers())

    assert response.status_code == 200
    pr_numbers = {row["pr_number"] for row in response.json()}
    assert pr_numbers == {1, 2}


def test_overview_last_review_shows_the_newer_pr_but_history_endpoint_still_has_both(repo_with_two_prs):
    """The actual bug this feature fixes: Overview's summary intentionally
    shows only the latest PR — that's fine and unchanged — as long as the
    dedicated history endpoint still has everything."""
    repository, pr1, pr2 = repo_with_two_prs

    overview = client.get("/api/repositories", headers=_auth_headers()).json()
    this_repo = next(r for r in overview if r["id"] == str(repository.id))
    assert this_repo["last_review"]["pr_number"] == 2

    history = client.get(f"/api/repositories/{repository.id}/reviews", headers=_auth_headers()).json()
    assert {row["pr_number"] for row in history} == {1, 2}


def test_put_visibility_hides_a_pr_and_it_disappears_from_the_overviews_last_review(repo_with_two_prs):
    repository, pr1, pr2 = repo_with_two_prs

    response = client.put(
        f"/api/repositories/{repository.id}/reviews/{pr2.id}/visibility",
        headers=_auth_headers(),
        json={"hidden": True},
    )
    assert response.status_code == 200
    assert response.json()["is_hidden"] is True

    overview = client.get("/api/repositories", headers=_auth_headers()).json()
    this_repo = next(r for r in overview if r["id"] == str(repository.id))
    assert this_repo["last_review"]["pr_number"] == 1, "hidden PR #2 should be skipped in favor of the next one"


def test_put_visibility_is_reversible(repo_with_two_prs):
    repository, pr1, pr2 = repo_with_two_prs
    client.put(
        f"/api/repositories/{repository.id}/reviews/{pr1.id}/visibility", headers=_auth_headers(), json={"hidden": True}
    )

    response = client.put(
        f"/api/repositories/{repository.id}/reviews/{pr1.id}/visibility", headers=_auth_headers(), json={"hidden": False}
    )

    assert response.status_code == 200
    assert response.json()["is_hidden"] is False


def test_put_visibility_404s_for_a_review_job_belonging_to_a_different_repository(repo_with_two_prs):
    repository, pr1, _ = repo_with_two_prs
    other_repo = upsert_repository(
        SessionLocal(), github_repo_id=999_000_191, owner=TEST_OWNER, name="other-repo",
        full_name=f"{TEST_OWNER}/other-repo", webhook_secret="test-secret",
    )

    response = client.put(
        f"/api/repositories/{other_repo.id}/reviews/{pr1.id}/visibility",
        headers=_auth_headers(),
        json={"hidden": True},
    )

    assert response.status_code == 404

    cleanup = SessionLocal()
    cleanup.execute(delete(Repository).where(Repository.id == other_repo.id))
    cleanup.commit()
    cleanup.close()


def test_put_visibility_404s_for_an_unknown_review_job(repo_with_two_prs):
    repository, _, _ = repo_with_two_prs

    response = client.put(
        f"/api/repositories/{repository.id}/reviews/00000000-0000-0000-0000-000000000000/visibility",
        headers=_auth_headers(),
        json={"hidden": True},
    )

    assert response.status_code == 404
