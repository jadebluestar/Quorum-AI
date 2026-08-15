import pytest
from sqlalchemy import delete

from app.core.encryption import decrypt_token
from app.models.db import SessionLocal
from app.models.models import User
from app.services.user_store import get_user_github_client, upsert_user_oauth_token

TEST_GITHUB_USER_ID = 999_555_001


@pytest.fixture
def cleanup_user():
    yield
    cleanup = SessionLocal()
    cleanup.execute(delete(User).where(User.github_user_id == TEST_GITHUB_USER_ID))
    cleanup.commit()
    cleanup.close()


def test_upsert_stores_the_token_encrypted(cleanup_user):
    session = SessionLocal()

    user = upsert_user_oauth_token(
        session, github_user_id=TEST_GITHUB_USER_ID, login="alice", oauth_token="gh-token-1"
    )

    assert user.login == "alice"
    assert user.encrypted_oauth_token != "gh-token-1"
    assert decrypt_token(user.encrypted_oauth_token) == "gh-token-1"
    session.close()


def test_upsert_overwrites_an_existing_row_for_the_same_user(cleanup_user):
    session = SessionLocal()
    upsert_user_oauth_token(session, github_user_id=TEST_GITHUB_USER_ID, login="alice", oauth_token="gh-token-1")

    updated = upsert_user_oauth_token(
        session, github_user_id=TEST_GITHUB_USER_ID, login="alice-renamed", oauth_token="gh-token-2"
    )

    assert updated.login == "alice-renamed"
    assert decrypt_token(updated.encrypted_oauth_token) == "gh-token-2"
    all_rows = session.query(User).filter_by(github_user_id=TEST_GITHUB_USER_ID).all()
    assert len(all_rows) == 1, "must update in place, not create a second row"
    session.close()


@pytest.mark.asyncio
async def test_get_user_github_client_returns_none_when_no_row_exists():
    session = SessionLocal()

    client = await get_user_github_client(session, 999_555_999)

    assert client is None
    session.close()


@pytest.mark.asyncio
async def test_get_user_github_client_builds_a_client_with_the_decrypted_token(cleanup_user):
    session = SessionLocal()
    upsert_user_oauth_token(session, github_user_id=TEST_GITHUB_USER_ID, login="alice", oauth_token="gh-token-1")

    client = await get_user_github_client(session, TEST_GITHUB_USER_ID)

    assert client is not None
    assert client.token == "gh-token-1"
    await client.aclose()
    session.close()


@pytest.mark.asyncio
async def test_get_user_github_client_returns_none_on_undecryptable_token(cleanup_user):
    session = SessionLocal()
    user = User(github_user_id=TEST_GITHUB_USER_ID, login="alice", encrypted_oauth_token="not-real-fernet-ciphertext")
    session.add(user)
    session.commit()

    client = await get_user_github_client(session, TEST_GITHUB_USER_ID)

    assert client is None
    session.close()
