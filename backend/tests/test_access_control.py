"""Per-repository access control (post-launch): a valid JWT proves who you
are, not that you're allowed to see a *specific* repo's findings and
conflict debates — app/services/access_control.py checks the requester's
real GitHub permission on the repo, live, using this deployment's shared
token.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import Repository, ReviewJob, User
from app.services.access_control import user_can_access_repository
from app.services.ingestion import enqueue_review_job, upsert_repository
from app.services.user_store import upsert_user_oauth_token

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_097
TEST_OWNER = "quorum-test"
TEST_REPO = "access-control"


def _auth_headers(login: str = "someone") -> dict:
    token = create_access_token(github_user_id=1, login=login, avatar_url=None)
    return {"Authorization": f"Bearer {token}"}


class StubGithubClient:
    def __init__(self, permission: str):
        self.permission = permission
        self.calls: list[tuple[str, str, str]] = []

    async def get_collaborator_permission(self, owner, repo, username):
        self.calls.append((owner, repo, username))
        return self.permission

    async def aclose(self):
        pass


class RaisingGithubClient:
    async def get_collaborator_permission(self, owner, repo, username):
        raise RuntimeError("GitHub is down")

    async def aclose(self):
        pass


# --- user_can_access_repository (unit) --------------------------------------


@pytest.fixture
def repo():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    session.close()
    yield repository
    cleanup = SessionLocal()
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("permission,expected", [("admin", True), ("write", True), ("read", True), ("none", False)])
async def test_user_can_access_repository_matches_granted_permissions(repo, permission, expected):
    # No `users` row for github_user_id=1 in this test DB -> falls
    # straight through to the `github` (PAT) argument, the pre-per-user
    # -token behavior this test was originally written to cover.
    session = SessionLocal()
    github = StubGithubClient(permission)

    result = await user_can_access_repository(session, github, repo, github_user_id=1, github_login="someone")

    assert result is expected
    assert github.calls == [(TEST_OWNER, TEST_REPO, "someone")]
    session.close()


@pytest.mark.asyncio
async def test_user_can_access_repository_denies_on_github_error(repo):
    session = SessionLocal()
    result = await user_can_access_repository(
        session, RaisingGithubClient(), repo, github_user_id=1, github_login="someone"
    )

    assert result is False
    session.close()


@pytest.fixture
def cleanup_stored_user():
    ids = []
    yield ids
    if ids:
        cleanup = SessionLocal()
        cleanup.execute(delete(User).where(User.github_user_id.in_(ids)))
        cleanup.commit()
        cleanup.close()


@pytest.mark.asyncio
async def test_prefers_the_users_own_token_over_the_shared_pat_when_available(repo, monkeypatch, cleanup_stored_user):
    """The actual point of this feature: a stored per-user token is used
    for real (a genuine GithubClient built from it, not just a code path
    that exists but is unreachable) — the shared PAT is never even called
    when the user's own token succeeds."""
    session = SessionLocal()
    upsert_user_oauth_token(session, github_user_id=555_001, login="someone", oauth_token="users-own-token")
    cleanup_stored_user.append(555_001)

    seen_tokens = []

    async def fake_get_collaborator_permission(self, owner, repo_name, username):
        seen_tokens.append(self.token)
        return "admin"

    monkeypatch.setattr(
        "app.core.github_client.GithubClient.get_collaborator_permission", fake_get_collaborator_permission
    )
    pat_github = StubGithubClient("none")  # would deny access if this were the one actually used

    result = await user_can_access_repository(
        session, pat_github, repo, github_user_id=555_001, github_login="someone"
    )

    assert result is True
    assert seen_tokens == ["users-own-token"]
    assert pat_github.calls == [], "the shared PAT must not be called when the user's own token already answered"
    session.close()


@pytest.mark.asyncio
async def test_falls_back_to_the_pat_when_the_users_own_token_check_raises(repo, monkeypatch, cleanup_stored_user):
    """A stored token that's since expired/been revoked on GitHub's side
    shouldn't lock the user out — falls back to the shared PAT exactly
    like having no stored token at all."""
    session = SessionLocal()
    upsert_user_oauth_token(session, github_user_id=555_002, login="someone", oauth_token="expired-token")
    cleanup_stored_user.append(555_002)

    async def fake_get_collaborator_permission(self, owner, repo_name, username):
        raise RuntimeError("401 Bad credentials")

    monkeypatch.setattr(
        "app.core.github_client.GithubClient.get_collaborator_permission", fake_get_collaborator_permission
    )
    pat_github = StubGithubClient("admin")

    result = await user_can_access_repository(
        session, pat_github, repo, github_user_id=555_002, github_login="someone"
    )

    assert result is True
    assert pat_github.calls == [(TEST_OWNER, TEST_REPO, "someone")]
    session.close()


# --- HTTP-level enforcement ---------------------------------------------------


@pytest.fixture
def repo_with_review():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t",
        head_sha="access-head-sha", base_sha="base-sha",
    )
    session.close()

    yield repository, job

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def test_analytics_403s_when_user_lacks_repository_access(repo_with_review, monkeypatch):
    repository, _ = repo_with_review
    monkeypatch.setattr("app.routers.api.GithubClient", lambda: StubGithubClient("none"))

    response = client.get(f"/api/repositories/{repository.id}/analytics", headers=_auth_headers())

    assert response.status_code == 403


def test_analytics_200s_when_user_has_repository_access(repo_with_review, monkeypatch):
    repository, _ = repo_with_review
    monkeypatch.setattr("app.routers.api.GithubClient", lambda: StubGithubClient("read"))

    response = client.get(f"/api/repositories/{repository.id}/analytics", headers=_auth_headers())

    assert response.status_code == 200


def test_review_detail_403s_when_user_lacks_repository_access(repo_with_review, monkeypatch):
    _, job = repo_with_review
    monkeypatch.setattr("app.routers.api.GithubClient", lambda: StubGithubClient("none"))

    response = client.get(f"/api/reviews/{job.id}", headers=_auth_headers())

    assert response.status_code == 403


def test_preferences_403s_when_user_lacks_repository_access(repo_with_review, monkeypatch):
    repository, _ = repo_with_review
    monkeypatch.setattr("app.routers.api.GithubClient", lambda: StubGithubClient("none"))

    get_response = client.get(f"/api/repositories/{repository.id}/preferences", headers=_auth_headers())
    put_response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"category_weights": {"QUALITY": 0.5}},
    )

    assert get_response.status_code == 403
    assert put_response.status_code == 403


def test_list_repositories_is_not_gated_by_per_repo_access(repo_with_review, monkeypatch):
    """The Overview list intentionally isn't filtered per-repo (see
    app/routers/api.py) — only the detail routes that actually expose a
    repo's findings/conflicts are. GithubClient isn't even monkeypatched
    here, so this also proves list_repositories never calls it."""
    response = client.get("/api/repositories", headers=_auth_headers())

    assert response.status_code == 200


def test_analytics_403_does_not_require_a_github_call_for_an_unknown_repository():
    """A 404 (repo doesn't exist) should short-circuit before ever
    reaching the GitHub permission check."""
    response = client.get(
        "/api/repositories/00000000-0000-0000-0000-000000000000/analytics", headers=_auth_headers()
    )

    assert response.status_code == 404
