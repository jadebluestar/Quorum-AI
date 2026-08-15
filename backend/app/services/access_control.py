"""Per-repository authorization (post-launch). Being logged in (a valid
JWT — app/core/auth.py) proves who you are; it has never proven you're
allowed to see any *particular* repo's findings and conflict debates —
every /api/repositories/{id}/* route accepted any logged-in GitHub
account. This closes that gap by checking the requester's real GitHub
permission on the repo, live, each request.

Prefers the requesting user's own GitHub OAuth token (app/services/user_store.py)
over the deployment's shared PAT — a per-user token sees exactly what that
person can actually see on GitHub (including private repos the shared PAT
was never given access to), and spreads API calls across each user's own
rate limit instead of funneling everyone through one shared bucket. Falls
back to the shared PAT when there's no stored user token yet (any session
that logged in before this existed) or the stored token fails — this is
what keeps existing sessions working without forcing an immediate
re-login.
"""

import logging

from sqlalchemy.orm import Session

from app.core.github_client import GithubClient
from app.models.models import Repository
from app.services.user_store import get_user_github_client

logger = logging.getLogger("quorum.access_control")

_GRANTED_PERMISSIONS = {"admin", "write", "read"}


async def user_can_access_repository(
    session: Session, github: GithubClient, repository: Repository, *, github_user_id: int, github_login: str
) -> bool:
    """True if `github_login` has at least read/pull access to `repository`
    on GitHub itself. Tries the requesting user's own OAuth token first,
    then `github` (the deployment's shared PAT, passed in by the caller).
    Any failure to check on either path degrades to "no access" rather
    than raising — the safe default for an authorization check, matching
    how a 403 here should read as "can't confirm you're allowed", not
    crash the request.
    """
    user_github = await get_user_github_client(session, github_user_id)
    if user_github is not None:
        try:
            permission = await user_github.get_collaborator_permission(repository.owner, repository.name, github_login)
            return permission in _GRANTED_PERMISSIONS
        except Exception:
            logger.warning(
                "per-user oauth permission check failed, falling back to the shared PAT",
                exc_info=True,
                extra={"repository": repository.full_name, "github_login": github_login},
            )
        finally:
            await user_github.aclose()

    try:
        permission = await github.get_collaborator_permission(repository.owner, repository.name, github_login)
    except Exception:
        logger.warning(
            "collaborator permission check failed, denying access",
            exc_info=True,
            extra={"repository": repository.full_name, "github_login": github_login},
        )
        return False
    return permission in _GRANTED_PERMISSIONS
