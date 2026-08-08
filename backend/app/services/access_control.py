"""Per-repository authorization (post-launch). Being logged in (a valid
JWT — app/core/auth.py) proves who you are; it has never proven you're
allowed to see any *particular* repo's findings and conflict debates —
every /api/repositories/{id}/* route accepted any logged-in GitHub
account. This closes that gap by checking the requester's real GitHub
permission on the repo, live, each request — using this deployment's
shared token (Quorum AI is single-tenant and never obtains a per-user
GitHub token, see app/services/repo_registration.py's module docstring),
looked up for the *requesting user's own* GitHub login rather than the
deployment's own identity.
"""

import logging

from app.core.github_client import GithubClient
from app.models.models import Repository

logger = logging.getLogger("quorum.access_control")

_GRANTED_PERMISSIONS = {"admin", "write", "read"}


async def user_can_access_repository(github: GithubClient, repository: Repository, github_login: str) -> bool:
    """True if `github_login` has at least read/pull access to `repository`
    on GitHub itself. Any failure to check (repo the shared token itself
    can't see collaborator data for, a since-deleted repo, a transient
    GitHub error) degrades to "no access" rather than raising — the safe
    default for an authorization check, matching how a 403 here should
    read as "can't confirm you're allowed", not crash the request.
    """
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
