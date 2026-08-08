import time

from fastapi import APIRouter, Header, HTTPException, Request

from app.agents.tasks import run_review_pipeline
from app.core.config import settings
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.core.security import verify_github_signature
from app.models.db import SessionLocal
from app.services.ingestion import ingest_pull_request
from app.services.priority import classify_queue_priority

logger = get_logger("quorum.webhook")

router = APIRouter(prefix="/webhook", tags=["webhook"])

_INGESTABLE_ACTIONS = {"opened", "synchronize", "reopened"}


def _is_ingestable_pull_request_event(event: str | None, payload: dict) -> bool:
    repository = payload.get("repository") or {}
    return (
        event == "pull_request"
        and payload.get("action") in _INGESTABLE_ACTIONS
        and payload.get("pull_request") is not None
        and repository.get("id") is not None
    )


@router.post("/github")
async def github_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None),
    x_github_event: str | None = Header(default=None),
    x_github_delivery: str | None = Header(default=None),
):
    raw_body = await request.body()

    if not verify_github_signature(raw_body, x_hub_signature_256, settings.github_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    payload = await request.json()
    logger.info(
        "github_webhook_received",
        # "event" itself collides with structlog's own reserved kwarg for
        # the log message — this is GitHub's X-GitHub-Event header value.
        github_event=x_github_event,
        delivery_id=x_github_delivery,
        action=payload.get("action"),
        repo=payload.get("repository", {}).get("full_name"),
    )

    if _is_ingestable_pull_request_event(x_github_event, payload):
        repository = payload["repository"]
        pull_request = payload["pull_request"]
        github_client = GithubClient()
        session = SessionLocal()
        try:
            ingest_start = time.monotonic()
            review_job, contexts, raw_diff = await ingest_pull_request(
                github_client,
                session,
                owner=repository["owner"]["login"],
                repo=repository["name"],
                github_repo_id=repository["id"],
                webhook_secret=settings.github_webhook_secret,
                pr_number=pull_request["number"],
            )
            ingest_seconds = time.monotonic() - ingest_start

            queue_priority = classify_queue_priority(raw_diff)
            review_job.queue_priority = queue_priority
            review_job.latency_breakdown = {"ingest_seconds": round(ingest_seconds, 3)}
            session.commit()

            logger.info(
                "stage_completed",
                review_job_id=str(review_job.id),
                stage="ingest",
                duration_ms=round(ingest_seconds * 1000),
                finding_count=len(contexts),
                queue_priority=queue_priority,
            )
            if contexts:
                run_review_pipeline.apply_async(
                    args=[str(review_job.id), contexts, raw_diff], queue=queue_priority
                )
        except Exception:
            # Ingestion failures shouldn't make GitHub think signature
            # validation failed and start redelivering; log and move on.
            logger.exception("ingestion_pipeline_failed")
        finally:
            session.close()
            await github_client.aclose()

    return {"status": "received", "event": x_github_event}
