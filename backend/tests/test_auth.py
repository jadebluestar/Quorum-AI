"""Weekend 14's GitHub OAuth login flow. The token-exchange and user-info
calls (GET/POST to github.com and api.github.com) are stubbed via
respx-free monkeypatching of httpx.AsyncClient — same "no live GitHub
token/network dependency" stance as every other GitHub-facing test in this
project (e.g. test_github_client_backoff.py).
"""

import time

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token, decode_access_token
from app.core.config import settings
from app.core.encryption import decrypt_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import User

client = TestClient(app)


def test_login_redirects_to_github_authorize_url():
    response = client.get("/auth/github/login", follow_redirects=False)

    assert response.status_code in (302, 307)
    location = response.headers["location"]
    assert location.startswith("https://github.com/login/oauth/authorize")
    assert "client_id=" in location
    # `repo` (not the original read:user) — see app/routers/auth.py's
    # module docstring for why this needs to be broad enough to read
    # private-repo collaborator permissions on the user's own behalf.
    assert "scope=repo" in location


class _StubAsyncClient:
    """Stands in for httpx.AsyncClient inside the callback route: first
    call is the token exchange (POST), second is the user-info fetch (GET)."""

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def post(self, url, **kwargs):
        import httpx

        return httpx.Response(200, json={"access_token": "gh-oauth-token-abc"}, request=httpx.Request("POST", url))

    async def get(self, url, **kwargs):
        import httpx

        return httpx.Response(
            200,
            json={"id": 4242, "login": "octocat", "avatar_url": "https://example.com/a.png"},
            request=httpx.Request("GET", url),
        )


class _StubAsyncClientTokenExchangeFails:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def post(self, url, **kwargs):
        import httpx

        return httpx.Response(
            200,
            json={"error": "bad_verification_code", "error_description": "expired"},
            request=httpx.Request("POST", url),
        )

    async def get(self, url, **kwargs):
        raise AssertionError("should never fetch user info without an access token")


@pytest.fixture
def cleanup_stub_user():
    yield
    cleanup = SessionLocal()
    cleanup.execute(delete(User).where(User.github_user_id == 4242))
    cleanup.commit()
    cleanup.close()


def test_callback_issues_jwt_and_redirects_to_frontend(monkeypatch, cleanup_stub_user):
    monkeypatch.setattr("app.routers.auth.httpx.AsyncClient", _StubAsyncClient)

    response = client.get("/auth/github/callback?code=valid-code", follow_redirects=False)

    assert response.status_code in (302, 307)
    location = response.headers["location"]
    assert location.startswith(f"{settings.frontend_url}/login/callback?token=")
    token = location.split("token=", 1)[1]
    payload = decode_access_token(token)
    assert payload["login"] == "octocat"
    assert payload["sub"] == "4242"


def test_callback_stores_the_users_own_oauth_token_encrypted(monkeypatch, cleanup_stub_user):
    """The actual point of the OAuth-scope change: the real GitHub token
    from the exchange (not the Quorum JWT) is persisted, encrypted at
    rest, so app/services/access_control.py and
    app/services/repo_registration.py can act as this user later."""
    monkeypatch.setattr("app.routers.auth.httpx.AsyncClient", _StubAsyncClient)

    client.get("/auth/github/callback?code=valid-code", follow_redirects=False)

    session = SessionLocal()
    user = session.get(User, 4242)
    assert user is not None
    assert user.login == "octocat"
    assert user.encrypted_oauth_token != "gh-oauth-token-abc", "must not be stored in plaintext"
    assert decrypt_token(user.encrypted_oauth_token) == "gh-oauth-token-abc"
    session.close()


def test_callback_overwrites_a_stale_token_on_relogin(monkeypatch, cleanup_stub_user):
    monkeypatch.setattr("app.routers.auth.httpx.AsyncClient", _StubAsyncClient)
    client.get("/auth/github/callback?code=first-login", follow_redirects=False)

    class _StubAsyncClientSecondToken(_StubAsyncClient):
        async def post(self, url, **kwargs):
            import httpx

            return httpx.Response(200, json={"access_token": "gh-oauth-token-refreshed"}, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.routers.auth.httpx.AsyncClient", _StubAsyncClientSecondToken)
    client.get("/auth/github/callback?code=second-login", follow_redirects=False)

    session = SessionLocal()
    user = session.get(User, 4242)
    assert decrypt_token(user.encrypted_oauth_token) == "gh-oauth-token-refreshed"
    session.close()


def test_callback_returns_401_when_token_exchange_fails(monkeypatch):
    monkeypatch.setattr("app.routers.auth.httpx.AsyncClient", _StubAsyncClientTokenExchangeFails)

    response = client.get("/auth/github/callback?code=bad-code", follow_redirects=False)

    assert response.status_code == 401


def test_me_returns_user_info_for_a_valid_token():
    token = create_access_token(github_user_id=99, login="alice", avatar_url=None)

    response = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"github_user_id": 99, "login": "alice", "avatar_url": None}


def test_me_rejects_missing_token():
    response = client.get("/auth/me")
    assert response.status_code == 401


def test_me_rejects_invalid_token():
    response = client.get("/auth/me", headers={"Authorization": "Bearer not-a-real-jwt"})
    assert response.status_code == 401


def test_me_rejects_expired_token():
    expired = jwt.encode(
        {"sub": "1", "login": "bob", "avatar_url": None, "iat": time.time() - 120, "exp": time.time() - 60},
        settings.jwt_secret,
        algorithm="HS256",
    )

    response = client.get("/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401


def test_me_rejects_token_signed_with_a_different_secret():
    forged = jwt.encode(
        {"sub": "1", "login": "eve", "avatar_url": None, "iat": time.time(), "exp": time.time() + 60},
        "not-the-real-secret",
        algorithm="HS256",
    )

    response = client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert response.status_code == 401
