import time

from fastapi import APIRouter, Header, HTTPException, Request

from app.agents.tasks import run_draft_static_pass, run_llm_stage_from_draft_cache, run_review_pipeline
from app.core.config import settings
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.core.security import verify_github_signature
from app.models.db import SessionLocal
from app.models.models import Repository, ReviewJob
from app.services.ingestion import claim_review_job_for_dispatch, ingest_pull_request, parse_github_timestamp
from app.services.priority import classify_queue_priority

logger = get_logger("quorum.webhook")

router = APIRouter(prefix="/webhook", tags=["webhook"])

_INGESTABLE_ACTIONS = {"opened", "synchronize", "reopened"}
# Draft Detector (post-launch): GitHub fires this action when a draft PR's
# author clicks "Ready for review" — it's the trigger to resume the LLM
# stage from whatever run_draft_static_pass already cached, see
# _handle_ready_for_review below.
_READY_FOR_REVIEW_ACTION = "ready_for_review"
# Merge-time metric (post-launch): GitHub fires "closed" both when a PR is
# merged and when it's abandoned unmerged — pull_request.merged is what
# actually distinguishes them, checked in _handle_pull_request_closed.
_CLOSED_ACTION = "closed"


def _is_ingestable_pull_request_event(event: str | None, payload: dict) -> bool:
    repository = payload.get("repository") or {}
    action = payload.get("action")
    return (
        event == "pull_request"
        and (action in _INGESTABLE_ACTIONS or action == _READY_FOR_REVIEW_ACTION)
        and payload.get("pull_request") is not None
        and repository.get("id") is not None
    )


def _is_pull_request_closed_event(event: str | None, payload: dict) -> bool:
    repository = payload.get("repository") or {}
    return (
        event == "pull_request"
        and payload.get("action") == _CLOSED_ACTION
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

    # GitHub sends a "ping" when a webhook is first created or updated.
    # It may not contain a JSON request body, so acknowledge it before
    # attempting to decode the payload.
    if x_github_event == "ping":
        logger.info("github_webhook_ping_received", delivery_id=x_github_delivery)
        return {"status": "received", "event": "ping"}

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
            if payload.get("action") == _READY_FOR_REVIEW_ACTION:
                await _handle_ready_for_review(session, github_client, repository, pull_request)
            else:
                await _handle_new_or_updated_pull_request(session, github_client, repository, pull_request)
        except Exception:
            # Ingestion failures shouldn't make GitHub think signature
            # validation failed and start redelivering; log and move on.
            logger.exception("ingestion_pipeline_failed")
        finally:
            session.close()
            await github_client.aclose()
    elif _is_pull_request_closed_event(x_github_event, payload):
        session = SessionLocal()
        try:
            _handle_pull_request_closed(session, payload["repository"], payload["pull_request"])
        except Exception:
            logger.exception("pull_request_closed_handling_failed")
        finally:
            session.close()

    return {"status": "received", "event": x_github_event}


async def _handle_new_or_updated_pull_request(session, github_client, repository: dict, pull_request: dict) -> None:
    """A PR was opened, pushed to, or reopened — the existing full-pipeline
    path, with one branch added (Draft Detector, post-launch): a PR
    currently in GitHub's draft state runs the static-only pass instead of
    the full pipeline, deferring the LLM call/GitHub post until it's
    marked ready for review.
    """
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
    if not contexts:
        return

    # Dispatch-once guard (see claim_review_job_for_dispatch's docstring):
    # a redelivered webhook for this same head_sha reaches this point with
    # the same review_job row every time. Only the delivery that wins this
    # atomic queued->running claim may hand the job to Celery — a losing
    # delivery has nothing left to do, since the winner is already going
    # to process this exact row.
    if not claim_review_job_for_dispatch(session, review_job.id, from_status="queued", to_status="running"):
        logger.info("review_pipeline_dispatch_already_claimed", review_job_id=str(review_job.id))
        return

    if pull_request.get("draft", False):
        run_draft_static_pass.apply_async(args=[str(review_job.id), contexts, raw_diff], queue=queue_priority)
    else:
        run_review_pipeline.apply_async(args=[str(review_job.id), contexts, raw_diff], queue=queue_priority)


async def _handle_ready_for_review(session, github_client, repository: dict, pull_request: dict) -> None:
    """Draft Detector (post-launch): a PR just left draft status. If its
    static pass was already cached for this exact commit (the common case
    — see run_draft_static_pass/run_draft_stage), resume straight into the
    LLM stage without re-fetching anything from GitHub — that's the whole
    "instant feedback" point of this feature. If not (cache expired, or
    this deployment never saw the PR while it was a draft), fall back to
    treating it exactly like a brand-new PR.
    """
    repository_row = session.query(Repository).filter_by(github_repo_id=repository["id"]).one_or_none()
    review_job = None
    if repository_row is not None:
        review_job = (
            session.query(ReviewJob)
            .filter_by(repository_id=repository_row.id, head_sha=pull_request["head"]["sha"])
            .one_or_none()
        )

    if review_job is not None and review_job.status == "draft":
        # Same dispatch-once guard as _handle_new_or_updated_pull_request:
        # GitHub can redeliver this ready_for_review event too.
        if claim_review_job_for_dispatch(session, review_job.id, from_status="draft", to_status="running"):
            run_llm_stage_from_draft_cache.apply_async(args=[str(review_job.id)], queue=review_job.queue_priority)
        else:
            logger.info("review_pipeline_dispatch_already_claimed", review_job_id=str(review_job.id))
        return

    await _handle_new_or_updated_pull_request(session, github_client, repository, pull_request)


def _handle_pull_request_closed(session, repository: dict, pull_request: dict) -> None:
    """Merge-time metric (post-launch): when a PR is actually merged (not
    just closed — an abandoned PR has no meaningful "time to merge"),
    records when on every review_job row Quorum AI has for this PR (one
    per reviewed commit). See app/services/dashboard.py's merge-time
    comparison, which reads this back out grouped by whether a review was
    actually posted for that PR.
    """
    if not pull_request.get("merged"):
        return

    merged_at = parse_github_timestamp(pull_request.get("merged_at"))
    if merged_at is None:
        return

    repository_row = session.query(Repository).filter_by(github_repo_id=repository["id"]).one_or_none()
    if repository_row is None:
        return

    review_jobs = (
        session.query(ReviewJob).filter_by(repository_id=repository_row.id, pr_number=pull_request["number"]).all()
    )
    for review_job in review_jobs:
        review_job.pr_merged_at = merged_at
    session.commit()

    logger.info(
        "pull_request_merged",
        repo=repository.get("full_name"),
        pr_number=pull_request["number"],
        review_job_count=len(review_jobs),
    )
