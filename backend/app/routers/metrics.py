"""Prometheus /metrics (Weekend 15). Deliberately DB-backed rather than
in-process counters: `run_review_pipeline` executes in the Celery worker
process, not the FastAPI process that serves this endpoint, so in-process
`Counter`/`Histogram` objects here would never see worker-side increments
without prometheus_client's multiprocess mode (a shared-directory setup
that adds real operational complexity). Since every metric asked for here
(job count, latency, finding count, conflict count) is already a fact
sitting in Postgres, querying it fresh on every scrape is simpler and
exactly as correct — Prometheus scrapes every ~15s by default, not
sub-second, so a query-per-scrape has no real cost at this project's scale.
"""

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Gauge, Histogram, generate_latest
from sqlalchemy import func

from app.models.db import get_session
from app.models.models import ConflictVerdict, Finding, ReviewJob

router = APIRouter(tags=["metrics"])

LATENCY_BUCKETS = (1, 5, 10, 20, 30, 45, 60, 90, 120, 180)
RECENT_JOBS_FOR_LATENCY = 500


@router.get("/metrics")
async def metrics(session=Depends(get_session)):
    registry = CollectorRegistry()

    job_count = Gauge("quorum_review_jobs_total", "Review jobs by status", ["status"], registry=registry)
    for status, count in session.query(ReviewJob.status, func.count()).group_by(ReviewJob.status).all():
        job_count.labels(status=status).set(count)

    latency = Histogram(
        "quorum_review_job_latency_seconds",
        "Total review job latency (ingest through posting), most recent jobs",
        buckets=LATENCY_BUCKETS,
        registry=registry,
    )
    recent_completed = (
        session.query(ReviewJob.latency_breakdown)
        .filter(ReviewJob.status == "completed", ReviewJob.latency_breakdown.isnot(None))
        .order_by(ReviewJob.completed_at.desc())
        .limit(RECENT_JOBS_FOR_LATENCY)
        .all()
    )
    for (breakdown,) in recent_completed:
        total_seconds = (breakdown or {}).get("total_seconds")
        if total_seconds is not None:
            latency.observe(total_seconds)

    finding_count = Gauge(
        "quorum_findings_total", "Active findings by category", ["category"], registry=registry
    )
    for category, count in (
        session.query(Finding.category, func.count()).filter(Finding.status == "active").group_by(Finding.category).all()
    ):
        finding_count.labels(category=category).set(count)

    conflict_count = Gauge("quorum_conflicts_total", "Resolved conflicts, all repositories", registry=registry)
    conflict_count.set(session.query(func.count(ConflictVerdict.id)).scalar())

    return Response(content=generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
