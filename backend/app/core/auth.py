"""JWT issuance/verification for the frontend's GitHub OAuth login
(Weekend 14, app/routers/auth.py). Deliberately separate from GitHub's own
tokens: `settings.github_token`/webhook signing verify *Quorum AI talking to
GitHub*; this verifies *a browser talking to Quorum AI* after a human proved
their GitHub identity once via OAuth.
"""

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, Request

from app.core.config import settings

JWT_ALGORITHM = "HS256"


def create_access_token(*, github_user_id: int, login: str, avatar_url: str | None) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(github_user_id),
        "login": login,
        "avatar_url": avatar_url,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Raises jwt.PyJWTError (expired, malformed, bad signature, ...) on
    any invalid token — callers translate that to a 401, not this module,
    since a webhook-signature-style silent False here would hide *why*
    a token was rejected during OAuth debugging."""
    return jwt.decode(token, settings.jwt_secret, algorithms=[JWT_ALGORITHM])


def get_current_user(request: Request) -> dict:
    """FastAPI dependency for every protected /api/* route (app/routers/api.py).
    Expects `Authorization: Bearer <jwt>` — the frontend's useAuth hook
    attaches this to every request once a token exists in localStorage.
    """
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")

    token = authorization.removeprefix("Bearer ")
    try:
        payload = decode_access_token(token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    return payload
