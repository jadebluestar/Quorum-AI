import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token
from app.core.config import settings
from app.main import app
from app.models.db import SessionLocal
from app.models.models import Repository, User
from app.services.ingestion import upsert_repository
from app.services.user_store import upsert_user_oauth_token

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_100
TEST_OWNER = "quorum-test"
TEST_REPO = "already-registered"


def _auth_headers():
    token = create_access_token(github_user_id=1, login="maintainer", avatar_url=None)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def already_registered_repo():
    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID,
        owner=TEST_OWNER,
        name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}",
        webhook_secret="test-secret",
    )
    session.close()

    yield repository

    cleanup = SessionLocal()
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


# --- GET /api/github/repos -------------------------------------------------


def test_list_github_repos_requires_auth():
    response = client.get("/api/github/repos")
    assert response.status_code == 401


def test_list_github_repos_flags_already_registered(already_registered_repo, monkeypatch):
    async def fake_list_user_repos(self, max_pages=5):
        return [
            {"id": TEST_GITHUB_REPO_ID, "owner": {"login": TEST_OWNER}, "name": TEST_REPO, "full_name": f"{TEST_OWNER}/{TEST_REPO}", "private": False},
            {"id": 999_999_999, "owner": {"login": TEST_OWNER}, "name": "new-repo", "full_name": f"{TEST_OWNER}/new-repo", "private": True},
        ]

    monkeypatch.setattr("app.core.github_client.GithubClient.list_user_repos", fake_list_user_repos)

    response = client.get("/api/github/repos", headers=_auth_headers())

    assert response.status_code == 200
    by_id = {r["github_repo_id"]: r for r in response.json()}
    assert by_id[TEST_GITHUB_REPO_ID]["already_registered"] is True
    assert by_id[999_999_999]["already_registered"] is False
    assert by_id[999_999_999]["full_name"] == f"{TEST_OWNER}/new-repo"


def test_list_github_repos_uses_the_requesting_users_own_token_when_stored(monkeypatch):
    """The actual point of the fix: the picker shows what *this* user can
    see on GitHub, not just whatever the deployment's shared PAT can see —
    a different token identity returns a different repo list here to
    prove which one actually got used."""
    session = SessionLocal()
    upsert_user_oauth_token(session, github_user_id=1, login="maintainer", oauth_token="maintainers-own-token")
    session.close()

    async def fake_list_user_repos(self, max_pages=5):
        if self.token == "maintainers-own-token":
            return [{"id": 42, "owner": {"login": "maintainer"}, "name": "private-thing", "full_name": "maintainer/private-thing", "private": True}]
        return [{"id": 43, "owner": {"login": "pat-owner"}, "name": "pat-visible-thing", "full_name": "pat-owner/pat-visible-thing", "private": False}]

    monkeypatch.setattr("app.core.github_client.GithubClient.list_user_repos", fake_list_user_repos)

    response = client.get("/api/github/repos", headers=_auth_headers())

    assert response.status_code == 200
    full_names = {r["full_name"] for r in response.json()}
    assert full_names == {"maintainer/private-thing"}

    cleanup = SessionLocal()
    cleanup.execute(delete(User).where(User.github_user_id == 1))
    cleanup.commit()
    cleanup.close()


# --- POST /api/repositories -------------------------------------------------

NEW_REPO_BODY = {
    "github_repo_id": 999_000_101,
    "owner": TEST_OWNER,
    "name": "brand-new",
    "full_name": f"{TEST_OWNER}/brand-new",
}


@pytest.fixture(autouse=False)
def cleanup_new_repo():
    yield
    cleanup = SessionLocal()
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == NEW_REPO_BODY["github_repo_id"]))
    cleanup.commit()
    cleanup.close()


class StubTaskDispatcher:
    def __init__(self):
        self.calls = []

    def apply_async(self, args=None, queue=None, **kwargs):
        self.calls.append({"args": args, "queue": queue})


@pytest.fixture(autouse=True)
def _stub_backfill_dispatch(monkeypatch):
    """register_repository() dispatches backfill_historical_merge_metrics
    (post-launch) on every successful registration — stubbed here so
    tests never attempt a real Celery/Redis connection (unreachable from
    host-run pytest, see backend/.env's comment on REDIS_URL). One
    dedicated test below asserts the dispatch itself; every other test in
    this file just needs it to be a no-op."""
    dispatcher = StubTaskDispatcher()
    monkeypatch.setattr("app.services.repo_registration.backfill_historical_merge_metrics", dispatcher)
    monkeypatch.setattr("app.services.repo_registration.backfill_open_pull_requests", dispatcher)
    return dispatcher


def test_add_repository_requires_auth():
    response = client.post("/api/repositories", json=NEW_REPO_BODY)
    assert response.status_code == 401


def test_add_repository_skips_webhook_when_backend_url_is_localhost(cleanup_new_repo, monkeypatch):
    monkeypatch.setattr(settings, "backend_url", "http://localhost:8000")

    response = client.post("/api/repositories", headers=_auth_headers(), json=NEW_REPO_BODY)

    assert response.status_code == 200
    body = response.json()
    assert body["repository"]["full_name"] == NEW_REPO_BODY["full_name"]
    assert body["webhook_created"] is False
    assert "localhost" in body["webhook_warning"]
    assert body["webhook_error"] is None

    session = SessionLocal()
    assert session.query(Repository).filter_by(github_repo_id=NEW_REPO_BODY["github_repo_id"]).one_or_none() is not None
    session.close()


def test_add_repository_creates_webhook_when_backend_url_is_public(cleanup_new_repo, monkeypatch):
    monkeypatch.setattr(settings, "backend_url", "https://review.example.com")
    created_with = {}

    async def fake_create_webhook(self, owner, repo, webhook_url, secret):
        created_with["owner"] = owner
        created_with["repo"] = repo
        created_with["webhook_url"] = webhook_url
        return {"id": 1}

    monkeypatch.setattr("app.core.github_client.GithubClient.create_webhook", fake_create_webhook)

    response = client.post("/api/repositories", headers=_auth_headers(), json=NEW_REPO_BODY)

    assert response.status_code == 200
    body = response.json()
    assert body["webhook_created"] is True
    assert body["webhook_warning"] is None
    assert body["webhook_error"] is None
    assert created_with["webhook_url"] == "https://review.example.com/webhook/github"


def test_add_repository_degrades_gracefully_when_webhook_creation_fails(cleanup_new_repo, monkeypatch):
    monkeypatch.setattr(settings, "backend_url", "https://review.example.com")

    async def failing_create_webhook(self, owner, repo, webhook_url, secret):
        raise RuntimeError("403 Forbidden: token lacks Webhooks: Read and write")

    monkeypatch.setattr("app.core.github_client.GithubClient.create_webhook", failing_create_webhook)

    response = client.post("/api/repositories", headers=_auth_headers(), json=NEW_REPO_BODY)

    assert response.status_code == 200
    body = response.json()
    assert body["webhook_created"] is False
    assert "403" in body["webhook_error"]
    # the repo itself is still registered even though the webhook failed
    assert body["repository"]["full_name"] == NEW_REPO_BODY["full_name"]


def test_add_repository_is_idempotent_via_upsert(cleanup_new_repo, monkeypatch):
    monkeypatch.setattr(settings, "backend_url", "http://localhost:8000")

    first = client.post("/api/repositories", headers=_auth_headers(), json=NEW_REPO_BODY)
    second = client.post("/api/repositories", headers=_auth_headers(), json=NEW_REPO_BODY)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["repository"]["id"] == second.json()["repository"]["id"]

    session = SessionLocal()
    count = session.query(Repository).filter_by(github_repo_id=NEW_REPO_BODY["github_repo_id"]).count()
    assert count == 1
    session.close()


def test_add_repository_dispatches_historical_and_open_pr_backfills(cleanup_new_repo, monkeypatch, _stub_backfill_dispatch):
    monkeypatch.setattr(settings, "backend_url", "http://localhost:8000")

    response = client.post("/api/repositories", headers=_auth_headers(), json=NEW_REPO_BODY)

    assert response.status_code == 200
    repository_id = response.json()["repository"]["id"]
    assert len(_stub_backfill_dispatch.calls) == 2
    assert all(call["args"] == [repository_id] for call in _stub_backfill_dispatch.calls)
