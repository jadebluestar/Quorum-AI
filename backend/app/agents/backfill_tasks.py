import asyncio

from app.core.celery_app import celery_app
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.models.db import SessionLocal
from app.services.historical_metrics import backfill_repository_merge_metrics_by_id

logger = get_logger("quorum.backfill_tasks")


@celery_app.task(name="app.agents.backfill_historical_merge_metrics")
def backfill_historical_merge_metrics(repository_id: str) -> None:
    """One-time entry point, dispatched right after a repo is registered
    (app/services/repo_registration.py): backfills up to 90 days of this
    repo's already-merged PRs so the merge-time comparison
    (app/services/dashboard.py) has a real pre-Quorum baseline from day
    one, instead of only accumulating data going forward.
    """
    asyncio.run(_backfill_historical_merge_metrics(repository_id))


async def _backfill_historical_merge_metrics(repository_id: str) -> None:
    session = SessionLocal()
    github = GithubClient()
    try:
        result = await backfill_repository_merge_metrics_by_id(session, github, repository_id)
        if result is None:
            logger.warning("backfill_target_repository_not_found", repository_id=repository_id)
            return
        logger.info("historical_merge_metrics_backfilled", repository_id=repository_id, **result)
    except Exception:
        session.rollback()
        logger.exception("historical_merge_metrics_backfill_failed", repository_id=repository_id)
    finally:
        session.close()
        await github.aclose()
