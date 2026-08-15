"""Owns all reads/writes to the `users` table (app/models/models.py's
User, app/core/encryption.py for the token itself) — the logged-in
dashboard user's own GitHub OAuth token, stored so per-repo access checks
and the repo-browse picker can use the requesting user's real GitHub
visibility instead of always funneling through the deployment's shared
PAT. See app/routers/auth.py (writes, on every successful login) and
app/services/access_control.py / app/services/repo_registration.py
(reads, via get_user_github_client below).
"""

import logging

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.core.encryption import decrypt_token, encrypt_token
from app.core.github_client import GithubClient
from app.models.models import User

logger = logging.getLogger("quorum.user_store")


def upsert_user_oauth_token(session: Session, *, github_user_id: int, login: str, oauth_token: str) -> User:
    """Encrypts and stores `oauth_token`, replacing any previously stored
    token for this user (a re-login always overwrites — GitHub may have
    issued a new token, and the old one could already be stale/revoked)."""
    encrypted = encrypt_token(oauth_token)
    stmt = (
        pg_insert(User)
        .values(github_user_id=github_user_id, login=login, encrypted_oauth_token=encrypted)
        .on_conflict_do_update(
            index_elements=["github_user_id"],
            set_={"login": login, "encrypted_oauth_token": encrypted, "updated_at": func.now()},
        )
        .returning(User)
    )
    user = session.scalars(stmt).one()
    session.commit()
    return user


async def get_user_github_client(session: Session, github_user_id: int) -> GithubClient | None:
    """A GithubClient authenticated as this dashboard user's own GitHub
    identity, or None if there's nothing usable to build one from — no
    stored token yet (never logged in since the OAuth scope became
    `repo`, e.g. every session that existed before this feature shipped)
    or a token that fails to decrypt (ENCRYPTION_KEY rotated/misconfigured).
    Callers fall back to the deployment's shared PAT in either case; this
    never raises.
    """
    user = session.get(User, github_user_id)
    if user is None:
        return None
    try:
        token = decrypt_token(user.encrypted_oauth_token)
    except Exception:
        logger.warning(
            "failed to decrypt stored oauth token, falling back to the shared PAT",
            exc_info=True,
            extra={"github_user_id": github_user_id},
        )
        return None
    return GithubClient(token=token)
