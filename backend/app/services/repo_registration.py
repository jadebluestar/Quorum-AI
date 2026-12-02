"""Browse-and-add-a-repo (post-launch): lets a logged-in dashboard user see
which of their real GitHub repos are reachable, and register one without
dropping into a shell — closing the gap where the only way to connect a
new repo was a manual DB insert + manual webhook setup (see
LOCAL_SETUP.md step 3e).

list_available_repos prefers the requesting user's own GitHub OAuth token
(app/services/user_store.py) — the repos *they* can see, which is what
the picker should show — falling back to the deployment's shared
GITHUB_TOKEN only when there's no stored user token yet (see
app/services/access_control.py's module docstring for the same
fallback rationale). register_repository below is unchanged: registering
a repo and creating its webhook stay on the shared PAT deliberately —
those are deployment-level, write-heavy operations, not a per-user read,
and Quorum AI remains single-tenant per deployment (one PAT, one webhook
secret) for that part.
"""

import logging

from sqlalchemy.orm import Session

from app.agents.backfill_tasks import backfill_historical_merge_metrics, backfill_open_pull_requests
from app.core.config import settings
from app.core.github_client import GithubClient
from app.models.models import Repository
from app.services.ingestion import upsert_repository
from app.services.user_store import get_user_github_client

logger = logging.getLogger("quorum.repo_registration")

LOCALHOST_PREFIXES = ("http://localhost", "http://127.0.0.1")


async def list_available_repos(session: Session, github: GithubClient, *, github_user_id: int) -> list[dict]:
    """Every repo the requesting user's own GitHub token can see (falling
    back to the deployment's shared token if they have none stored yet),
    cross-referenced against ones already registered — so the picker can
    grey out / label repos that don't need adding again."""
    user_github = await get_user_github_client(session, github_user_id)
    listing_client = user_github or github
    try:
        repos = await listing_client.list_user_repos()
    finally:
        if user_github is not None:
            await user_github.aclose()

    registered_ids = {
        github_repo_id for (github_repo_id,) in session.query(Repository.github_repo_id).all()
    }
    return [
        {
            "github_repo_id": repo["id"],
            "owner": repo["owner"]["login"],
            "name": repo["name"],
            "full_name": repo["full_name"],
            "private": repo["private"],
            "already_registered": repo["id"] in registered_ids,
        }
        for repo in repos
    ]


async def register_repository(
    session: Session, github: GithubClient, *, github_repo_id: int, owner: str, name: str, full_name: str
) -> dict:
    """Registers the repo and attempts to auto-create its webhook.
    Webhook creation is best-effort: a 403 (token lacks the "Webhooks:
    Read and write" permission a "Pull requests: Read and write"-only
    fine-grained PAT won't have) or a still-localhost BACKEND_URL (GitHub
    can't deliver to it) both degrade to "registered, no webhook" rather
    than failing the whole request — the repo still shows up in the
    dashboard, and LOCAL_SETUP.md's manual webhook steps remain available
    as a fallback.
    """
    repository = upsert_repository(
        session,
        github_repo_id=github_repo_id,
        owner=owner,
        name=name,
        full_name=full_name,
        webhook_secret=settings.github_webhook_secret,
    )

    webhook_created = False
    webhook_error: str | None = None
    webhook_warning: str | None = None

    if settings.backend_url.startswith(LOCALHOST_PREFIXES):
        webhook_warning = (
            f"BACKEND_URL is still {settings.backend_url} — GitHub can't deliver a webhook there. "
            "Set BACKEND_URL to a public URL (e.g. your ngrok tunnel) and re-add this repo, or "
            "register the webhook manually (see LOCAL_SETUP.md step 3e)."
        )
    else:
        try:
            await github.create_webhook(
                owner, name, f"{settings.backend_url}/webhook/github", settings.github_webhook_secret
            )
            webhook_created = True
        except Exception as exc:
            logger.warning(
                "auto webhook creation failed, repo registered without one",
                exc_info=True,
                extra={"full_name": full_name},
            )
            webhook_error = str(exc)

    # Historical merge-metrics backfill (post-launch, best-effort): a
    # Redis/Celery outage here shouldn't fail registration itself — the
    # repo still works, it just starts the merge-time comparison with no
    # pre-Quorum baseline instead of a 90-day one.
    try:
        backfill_historical_merge_metrics.apply_async(args=[str(repository.id)])
        backfill_open_pull_requests.apply_async(args=[str(repository.id)])
    except Exception:
        logger.warning(
            "failed to dispatch repository backfills",
            exc_info=True,
        )

    return {
        "repository": {
            "id": str(repository.id),
            "full_name": repository.full_name,
            "is_active": repository.is_active,
        },
        "webhook_created": webhook_created,
        "webhook_error": webhook_error,
        "webhook_warning": webhook_warning,
    }
