from app.agents.learning_agent import run_nightly_learning_update
from app.core.celery_app import celery_app
from app.core.logging_config import get_logger
from app.models.db import SessionLocal

logger = get_logger("quorum.learning_tasks")


@celery_app.task(name="app.agents.update_repository_preferences")
def update_repository_preferences_task() -> None:
    """Celery Beat entry point (nightly at 3am — see celery_app.py's
    beat_schedule): EMA-updates category_weights and adapts
    severity_thresholds for every active repository from its accumulated
    ReviewSignal rows. Pure DB work, no GitHub/LLM calls, so unlike the
    review pipeline and signal collector tasks this doesn't need asyncio.
    """
    session = SessionLocal()
    try:
        updated_count = run_nightly_learning_update(session)
        logger.info("learning_update_completed", updated_repository_count=updated_count)
    except Exception:
        session.rollback()
        logger.exception("learning_update_failed")
    finally:
        session.close()
