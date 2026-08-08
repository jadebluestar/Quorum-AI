from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging

from app.core.config import settings

# Celery configures its own root-logger handlers on worker/beat startup,
# which would otherwise clobber (or race with) app.core.logging_config's
# structlog setup — connecting to this signal and doing our own
# configuration inside it is Celery's documented way to take over logging
# entirely instead of layering on top of its default config.
@setup_logging.connect
def _configure_worker_logging(**kwargs) -> None:
    from app.core.logging_config import configure_logging

    configure_logging()


celery_app = Celery(
    "quorum",
    broker=settings.redis_url,
    backend=settings.redis_url,
)
celery_app.conf.task_routes = {
    # Default queue when a caller dispatches without an explicit `queue=`
    # override. Small-diff jobs are routed to "high" instead — see
    # app.services.priority.classify_queue_priority and its call site in
    # app/routers/webhook.py — so they aren't stuck behind a large PR's
    # review. Both queues must be listed in the worker's `-Q` flag
    # (docker-compose.yml) or dispatched-but-unrouted tasks would never be
    # consumed.
    "app.agents.*": {"queue": "normal"},
}
# Weekend 13: the signal collector and Learning Agent are periodic, not
# webhook-triggered — GitHub doesn't push reaction events, so polling on a
# schedule is the only way to observe them (see app/services/signal_collector.py).
celery_app.conf.beat_schedule = {
    "collect-github-signals": {
        "task": "app.agents.collect_github_signals",
        "schedule": 900.0,  # 15 minutes, per TASKS.md W13
    },
    "update-repository-preferences": {
        "task": "app.agents.update_repository_preferences",
        "schedule": crontab(hour=3, minute=0),
    },
}


@celery_app.task(name="app.core.ping")
def ping() -> str:
    """Health-check task, also useful to confirm the worker is consuming."""
    return "pong"


# Imported for their side effect of registering tasks with this Celery app
# — must come after `celery_app` is defined above, since each module
# imports it back.
from app.agents import tasks as _tasks  # noqa: E402,F401
from app.agents import signal_tasks as _signal_tasks  # noqa: E402,F401
from app.agents import learning_tasks as _learning_tasks  # noqa: E402,F401
from app.agents import backfill_tasks as _backfill_tasks  # noqa: E402,F401
from app.agents import override_tasks as _override_tasks  # noqa: E402,F401
