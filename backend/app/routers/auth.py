from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.core.auth import create_access_token, get_current_user
from app.core.config import settings
from app.core.logging_config import get_logger
from app.models.db import get_session
from app.services.user_store import upsert_user_oauth_token

logger = get_logger("quorum.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

# A GitHub *OAuth App* (login/identity) — a different GitHub concept from
# the GitHub App/GITHUB_TOKEN used elsewhere in this codebase to read PRs
# and post reviews. `repo` (not the original read:user) so the token this
# callback stores (see below) can actually read the user's own repos and
# collaborator permissions on GitHub's behalf, not just their identity —
# see app/services/access_control.py and app/services/repo_registration.py
# for what that unlocks. GitHub's classic OAuth scopes don't offer a
# narrower "read-only, private repos included" option; `repo` is the
# minimum that covers private-repo collaborator-permission checks.
GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"


def _callback_url() -> str:
    return f"{settings.backend_url}/auth/github/callback"


@router.get("/github/login")
async def github_login():
    """Redirects the browser to GitHub's OAuth consent screen. This is a
    real HTTP redirect (not a fetch/XHR) on purpose — the useAuth hook's
    login() does `window.location.href = ...` to here, because OAuth's
    redirect dance needs the browser's own address bar and cookies, which
    an XHR response can't drive.
    """
    params = {
        "client_id": settings.github_oauth_client_id,
        "redirect_uri": _callback_url(),
        "scope": "repo",
    }
    return RedirectResponse(f"{GITHUB_AUTHORIZE_URL}?{urlencode(params)}")


@router.get("/github/callback")
async def github_callback(code: str = Query(...), session=Depends(get_session)):
    async with httpx.AsyncClient(timeout=15.0) as client:
        token_response = await client.post(
            GITHUB_TOKEN_URL,
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.github_oauth_client_id,
                "client_secret": settings.github_oauth_client_secret,
                "code": code,
                "redirect_uri": _callback_url(),
            },
        )
        token_response.raise_for_status()
        token_payload = token_response.json()
        github_access_token = token_payload.get("access_token")
        if not github_access_token:
            logger.warning(
                "github_oauth_token_exchange_failed", detail=token_payload.get("error_description")
            )
            raise HTTPException(status_code=401, detail="GitHub OAuth token exchange failed")

        user_response = await client.get(
            GITHUB_USER_URL,
            headers={"Authorization": f"Bearer {github_access_token}", "Accept": "application/vnd.github+json"},
        )
        user_response.raise_for_status()
        github_user = user_response.json()

    # Stored encrypted (app/core/encryption.py) so app/services/access_control.py
    # and app/services/repo_registration.py can act as this user on GitHub
    # instead of always falling back to the deployment's shared PAT.
    upsert_user_oauth_token(
        session, github_user_id=github_user["id"], login=github_user["login"], oauth_token=github_access_token
    )

    jwt_token = create_access_token(
        github_user_id=github_user["id"], login=github_user["login"], avatar_url=github_user.get("avatar_url")
    )
    logger.info("user_authenticated", github_login=github_user["login"])

    # The frontend's /login/callback route reads ?token= and stores it in
    # localStorage — see app/core/auth.py's docstring for why a JWT, not a
    # GitHub token, is what the frontend ever holds.
    return RedirectResponse(f"{settings.frontend_url}/login/callback?token={jwt_token}")


@router.get("/me")
async def get_me(user: dict = Depends(get_current_user)):
    return {"github_user_id": int(user["sub"]), "login": user["login"], "avatar_url": user.get("avatar_url")}
