import asyncio
import uuid

from app.agents.tasks import run_draft_static_pass, run_review_pipeline
from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.models.db import SessionLocal
from app.models.models import Repository
from app.services.historical_metrics import backfill_repository_merge_metrics_by_id
from app.services.ingestion import claim_review_job_for_dispatch, ingest_pull_request
from app.services.priority import classify_queue_priority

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


@celery_app.task(name="app.agents.backfill_open_pull_requests")
def backfill_open_pull_requests(repository_id: str) -> None:
    """Import and review open PRs that already existed when a repository was added."""
    asyncio.run(_backfill_open_pull_requests(repository_id))


async def _backfill_open_pull_requests(repository_id: str) -> None:
    session = SessionLocal()
    github = GithubClient()
    imported = 0
    try:
        repository = session.get(Repository, uuid.UUID(repository_id))
        if repository is None:
            logger.warning("open_pr_backfill_target_repository_not_found", repository_id=repository_id)
            return

        prs = await github.list_pulls(repository.owner, repository.name, state="open", per_page=100)
        for pr in prs:
            review_job, contexts, raw_diff = await ingest_pull_request(
                github,
                session,
                owner=repository.owner,
                repo=repository.name,
                github_repo_id=repository.github_repo_id,
                webhook_secret=settings.github_webhook_secret,
                pr_number=pr["number"],
            )
            imported += 1

            if not contexts:
                continue

            queue_priority = classify_queue_priority(raw_diff)
            review_job.queue_priority = queue_priority
            review_job.latency_breakdown = {"ingest_seconds": 0.0}
            session.commit()

            if not claim_review_job_for_dispatch(session, review_job.id, from_status="queued", to_status="running"):
                continue

            if pr.get("draft", False):
                run_draft_static_pass.apply_async(args=[str(review_job.id), contexts, raw_diff], queue=queue_priority)
            else:
                run_review_pipeline.apply_async(args=[str(review_job.id), contexts, raw_diff], queue=queue_priority)

        logger.info("open_pull_requests_backfilled", repository_id=repository_id, imported=imported)
    except Exception:
        session.rollback()
        logger.exception("open_pull_requests_backfill_failed", repository_id=repository_id)
    finally:
        session.close()
        await github.aclose()
