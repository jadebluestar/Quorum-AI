"""Browse-and-add-a-repo (post-launch): lets a logged-in dashboard user see
which of their real GitHub repos this deployment's token can reach, and
register one without dropping into a shell — closing the gap where the
only way to connect a new repo was a manual DB insert + manual webhook
setup (see LOCAL_SETUP.md step 3e). See ARCHITECTURE.md §5p for why this
uses the deployment's own shared GITHUB_TOKEN rather than a per-user OAuth
token: Quorum AI is single-tenant per deployment (one PAT, one webhook
secret), not a multi-tenant SaaS with per-user GitHub identities, and the
existing GitHub OAuth login (Weekend 14) only ever requests `read:user`
scope — never persists a token that could list a user's repos anyway.
"""

import logging

from sqlalchemy.orm import Session

from app.agents.backfill_tasks import backfill_historical_merge_metrics
from app.core.config import settings
from app.core.github_client import GithubClient
from app.models.models import Repository
from app.services.ingestion import upsert_repository

logger = logging.getLogger("quorum.repo_registration")

LOCALHOST_PREFIXES = ("http://localhost", "http://127.0.0.1")


async def list_available_repos(session: Session, github: GithubClient) -> list[dict]:
    """Every repo the deployment's token can see, cross-referenced against
    ones already registered — so the picker can grey out / label repos
    that don't need adding again."""
    repos = await github.list_user_repos()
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
    except Exception:
        logger.warning(
            "failed to dispatch historical merge-metrics backfill", exc_info=True, extra={"full_name": full_name}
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
