import asyncio

from app.core.celery_app import celery_app
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.models.db import SessionLocal
from app.services.signal_collector import collect_new_signals

logger = get_logger("quorum.signal_tasks")


@celery_app.task(name="app.agents.collect_github_signals")
def collect_github_signals() -> None:
    """Celery Beat entry point (every 15 min — see celery_app.py's
    beat_schedule): polls GitHub for new reactions/dismissals/applied
    suggestions on every recently-completed review job's posted findings.
    """
    asyncio.run(_collect_github_signals())


async def _collect_github_signals() -> None:
    session = SessionLocal()
    github = GithubClient()
    try:
        new_signal_count = await collect_new_signals(session, github)
        logger.info("signal_collection_completed", new_signal_count=new_signal_count)
    except Exception:
        session.rollback()
        logger.exception("signal_collection_failed")
    finally:
        session.close()
        await github.aclose()
