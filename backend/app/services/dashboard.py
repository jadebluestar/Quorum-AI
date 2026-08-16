"""Read-side aggregation queries for the frontend (Weekend 14). Kept
separate from app/routers/api.py — same thin-router/fat-service split as
the rest of this project (e.g. webhook.py delegates to
app/services/ingestion.py) — so these can be unit-tested without spinning
up FastAPI.
"""

import statistics
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.github_client import GithubClient
from app.models.models import ConflictVerdict, Finding, HistoricalPRMetric, Repository, ReviewJob, ReviewSignal
from app.services.severity import SEVERITY_RANK

SPARKLINE_DAYS = 14
ANALYTICS_DAYS = 30
TOP_CATEGORY_COUNT = 5
MERGE_TIME_DAYS = 30


def _recent_review_counts(session: Session, repository_id: uuid.UUID) -> list[int]:
    """One count per day for the last SPARKLINE_DAYS days, oldest first —
    Screen 1's sparkline (TASKS.md W14) reads this directly."""
    since = datetime.now(timezone.utc) - timedelta(days=SPARKLINE_DAYS)
    rows = (
        session.query(func.date(ReviewJob.created_at), func.count())
        .filter(ReviewJob.repository_id == repository_id, ReviewJob.created_at >= since)
        .group_by(func.date(ReviewJob.created_at))
        .all()
    )
    counts_by_day = dict(rows)
    today = datetime.now(timezone.utc).date()
    return [counts_by_day.get(today - timedelta(days=offset), 0) for offset in range(SPARKLINE_DAYS - 1, -1, -1)]


def _acceptance_rate(session: Session, repository_id: uuid.UUID) -> float | None:
    """All-time accept/(accept+reject) from Weekend 13's ReviewSignal rows
    — None (not 0.0) when there's no signal yet, so the UI can render "no
    data" instead of a misleading 0%."""
    rows = (
        session.query(ReviewSignal.signal_type, func.count())
        .filter(ReviewSignal.repository_id == repository_id)
        .group_by(ReviewSignal.signal_type)
        .all()
    )
    counts = dict(rows)
    accept, reject = counts.get("accept", 0), counts.get("reject", 0)
    total = accept + reject
    return round(accept / total, 3) if total else None


def list_repository_summaries(session: Session) -> list[dict]:
    repositories = (
        session.query(Repository).filter(Repository.is_active.is_(True)).order_by(Repository.full_name).all()
    )
    summaries = []
    for repository in repositories:
        last_review = (
            session.query(ReviewJob)
            .filter(ReviewJob.repository_id == repository.id, ReviewJob.is_hidden.is_(False))
            .order_by(ReviewJob.created_at.desc())
            .first()
        )
        last_review_summary = None
        if last_review is not None:
            finding_count = (
                session.query(func.count(Finding.id))
                .filter(Finding.review_job_id == last_review.id, Finding.status == "active")
                .scalar()
            )
            last_review_summary = {
                "review_job_id": str(last_review.id),
                "pr_number": last_review.pr_number,
                "pr_title": last_review.pr_title,
                "status": last_review.status,
                "completed_at": last_review.completed_at.isoformat() if last_review.completed_at else None,
                "finding_count": finding_count,
            }
        summaries.append(
            {
                "id": str(repository.id),
                "full_name": repository.full_name,
                "is_active": repository.is_active,
                "last_review": last_review_summary,
                "recent_review_counts": _recent_review_counts(session, repository.id),
                "acceptance_rate": _acceptance_rate(session, repository.id),
            }
        )
    return summaries


def list_repository_pr_history(session: Session, repository_id: uuid.UUID) -> list[dict]:
    """Every distinct PR ever reviewed for this repo — not just the single
    most recent one across the whole repo, which is all
    list_repository_summaries' "last_review" shows. One row per PR
    number, representing its *latest* push (same "one canonical row per
    PR" convention as _conflict_table/_merge_time_over_time — a PR pushed
    to 3 times doesn't produce 3 rows here). Includes hidden rows
    (is_hidden=True) so the frontend can offer an "unhide" affordance;
    the caller decides what to do with that flag rather than this
    function silently dropping them.
    """
    latest_job_per_pr = (
        session.query(ReviewJob.pr_number, func.max(ReviewJob.created_at).label("latest_created_at"))
        .filter(ReviewJob.repository_id == repository_id)
        .group_by(ReviewJob.pr_number)
        .subquery()
    )
    jobs = (
        session.query(ReviewJob)
        .join(
            latest_job_per_pr,
            (ReviewJob.pr_number == latest_job_per_pr.c.pr_number)
            & (ReviewJob.created_at == latest_job_per_pr.c.latest_created_at),
        )
        .filter(ReviewJob.repository_id == repository_id)
        .order_by(ReviewJob.created_at.desc())
        .all()
    )

    history = []
    for job in jobs:
        finding_count = (
            session.query(func.count(Finding.id))
            .filter(Finding.review_job_id == job.id, Finding.status == "active")
            .scalar()
        )
        history.append(
            {
                "review_job_id": str(job.id),
                "pr_number": job.pr_number,
                "pr_title": job.pr_title,
                "status": job.status,
                "completed_at": job.completed_at.isoformat() if job.completed_at else None,
                "pr_merged_at": job.pr_merged_at.isoformat() if job.pr_merged_at else None,
                "finding_count": finding_count,
                "is_hidden": job.is_hidden,
            }
        )
    return history


def set_review_job_hidden(session: Session, review_job: ReviewJob, hidden: bool) -> None:
    review_job.is_hidden = hidden
    session.commit()


def _serialize_finding(finding: Finding) -> dict:
    return {
        "id": str(finding.id),
        "agent_name": finding.agent_name,
        "category": finding.category,
        "severity": finding.severity,
        "confidence": finding.confidence,
        "cvss_score": finding.cvss_score,
        "cwe_id": finding.cwe_id,
        "impact_score": finding.impact_score,
        "file_path": finding.file_path,
        "line_start": finding.line_start,
        "line_end": finding.line_end,
        "title": finding.title,
        "description": finding.description,
        "suggested_diff": finding.suggested_diff,
        "reasoning": finding.reasoning,
        "status": finding.status,
    }


def _serialize_conflict(conflict: ConflictVerdict) -> dict:
    return {
        "id": str(conflict.id),
        "finding_a_id": str(conflict.finding_a_id),
        "finding_b_id": str(conflict.finding_b_id),
        "winning_agent": conflict.winning_agent,
        "confidence": conflict.confidence,
        "trade_off_summary": conflict.trade_off_summary,
        "conditions": conflict.conditions,
        "escalate_to_human": conflict.escalate_to_human,
        "combined_suggestion": conflict.combined_suggestion,
        "debate_log": conflict.debate_log,
        "human_override_choice": conflict.human_override_choice,
        "human_override_patch": conflict.human_override_patch,
        "resolved_by_human_at": conflict.resolved_by_human_at.isoformat() if conflict.resolved_by_human_at else None,
    }


def _acceptance_over_time(session: Session, repository_id: uuid.UUID) -> list[dict]:
    """One point per day for the last ANALYTICS_DAYS days — Screen 3's
    acceptance line chart. `rate` is None (not 0.0) on a day with no
    signals at all, so the frontend can render a gap instead of a
    misleading 0% dip."""
    since = datetime.now(timezone.utc) - timedelta(days=ANALYTICS_DAYS)
    rows = (
        session.query(func.date(ReviewSignal.time), ReviewSignal.signal_type, func.count())
        .filter(ReviewSignal.repository_id == repository_id, ReviewSignal.time >= since)
        .group_by(func.date(ReviewSignal.time), ReviewSignal.signal_type)
        .all()
    )
    counts_by_day: dict = {}
    for day, signal_type, count in rows:
        counts_by_day.setdefault(day, {"accept": 0, "reject": 0})[signal_type] = count

    today = datetime.now(timezone.utc).date()
    points = []
    for offset in range(ANALYTICS_DAYS - 1, -1, -1):
        day = today - timedelta(days=offset)
        day_counts = counts_by_day.get(day, {"accept": 0, "reject": 0})
        total = day_counts["accept"] + day_counts["reject"]
        points.append(
            {
                "date": day.isoformat(),
                "accepted": day_counts["accept"],
                "rejected": day_counts["reject"],
                "rate": round(day_counts["accept"] / total, 3) if total else None,
            }
        )
    return points


def _severity_distribution(session: Session, repository_id: uuid.UUID) -> list[dict]:
    """Active findings by severity, across every review job this repo has
    ever had — Screen 3's severity pie."""
    rows = (
        session.query(Finding.severity, func.count())
        .join(ReviewJob, Finding.review_job_id == ReviewJob.id)
        .filter(ReviewJob.repository_id == repository_id, Finding.status == "active")
        .group_by(Finding.severity)
        .all()
    )
    return [{"severity": severity, "count": count} for severity, count in rows]


def _top_categories(session: Session, repository_id: uuid.UUID) -> list[dict]:
    rows = (
        session.query(Finding.category, func.count())
        .join(ReviewJob, Finding.review_job_id == ReviewJob.id)
        .filter(ReviewJob.repository_id == repository_id, Finding.status == "active")
        .group_by(Finding.category)
        .order_by(func.count().desc())
        .limit(TOP_CATEGORY_COUNT)
        .all()
    )
    return [{"category": category, "count": count} for category, count in rows]


def _conflict_table(session: Session, repository_id: uuid.UUID) -> list[dict]:
    """Latest review per PR number only — a PR that's been pushed to
    several times otherwise piles up every past commit's conflicts here
    forever, which reads as nonsensical repeats of "the same PR" once a
    repo has more than one review job for it (post-launch fix)."""
    latest_job_per_pr = (
        session.query(ReviewJob.pr_number, func.max(ReviewJob.created_at).label("latest_created_at"))
        .filter(ReviewJob.repository_id == repository_id)
        .group_by(ReviewJob.pr_number)
        .subquery()
    )
    rows = (
        session.query(ConflictVerdict, ReviewJob.pr_number)
        .join(ReviewJob, ConflictVerdict.review_job_id == ReviewJob.id)
        .join(
            latest_job_per_pr,
            (ReviewJob.pr_number == latest_job_per_pr.c.pr_number)
            & (ReviewJob.created_at == latest_job_per_pr.c.latest_created_at),
        )
        .filter(ReviewJob.repository_id == repository_id)
        .order_by(ConflictVerdict.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": str(conflict.id),
            "review_job_id": str(conflict.review_job_id),
            "pr_number": pr_number,
            "winning_agent": conflict.winning_agent,
            "confidence": conflict.confidence,
            "escalate_to_human": conflict.escalate_to_human,
            "trade_off_summary": conflict.trade_off_summary,
            "created_at": conflict.created_at.isoformat() if conflict.created_at else None,
        }
        for conflict, pr_number in rows
    ]


def _merge_time_over_time(session: Session, repository_id: uuid.UUID, days: int = MERGE_TIME_DAYS) -> list[dict]:
    """CEO's metric (post-launch): average hours from PR open to merge,
    split by whether Quorum AI actually posted a review on that PR —
    "reviewed" (posted_finding_count > 0 in latency_breakdown) vs.
    "not reviewed" (Quorum ran and found nothing to post, was never
    installed yet, or never saw the PR at all). One point per day,
    bucketed by merge date; a day with no merges in a bucket is None
    there (same "gap, not a misleading 0" convention as
    _acceptance_over_time), not 0 hours.

    Two sources, merged in Python rather than a single SQL UNION — they
    don't share a column shape (HistoricalPRMetric has no
    latency_breakdown to derive "reviewed" from; every row in it is
    "not reviewed" by construction, see app/services/historical_metrics.py)
    so forcing one query across both would need to fake columns on one
    side for no real benefit:

    - `review_jobs`: PRs Quorum actually ingested (at least one commit
      reviewed). Uses each PR's *latest* row (same "one canonical row per
      PR" convention as _conflict_table) since pr_merged_at is written
      onto every row for that PR by the webhook's "closed" handler and
      would otherwise double-count a PR pushed to more than once.
    - `historical_pr_metrics`: PRs that merged before Quorum AI ever saw
      them — the pre-Quorum baseline, backfilled once per repo
      (app/agents/backfill_tasks.py). A pr_number present in both (rare:
      backfilled, then a *later* commit on that same PR did get a real
      review) defers to the real review_jobs data, never double-counted.
    """
    since = datetime.now(timezone.utc) - timedelta(days=days)
    latest_job_per_pr = (
        session.query(ReviewJob.pr_number, func.max(ReviewJob.created_at).label("latest_created_at"))
        .filter(ReviewJob.repository_id == repository_id)
        .group_by(ReviewJob.pr_number)
        .subquery()
    )
    merged_jobs = (
        session.query(ReviewJob)
        .join(
            latest_job_per_pr,
            (ReviewJob.pr_number == latest_job_per_pr.c.pr_number)
            & (ReviewJob.created_at == latest_job_per_pr.c.latest_created_at),
        )
        .filter(
            ReviewJob.repository_id == repository_id,
            ReviewJob.pr_opened_at.isnot(None),
            ReviewJob.pr_merged_at.isnot(None),
            ReviewJob.pr_merged_at >= since,
        )
        .all()
    )

    hours_by_day: dict = {}
    reviewed_pr_numbers: set[int] = set()
    for job in merged_jobs:
        reviewed_pr_numbers.add(job.pr_number)
        day = job.pr_merged_at.date()
        hours = (job.pr_merged_at - job.pr_opened_at).total_seconds() / 3600
        posted_count = (job.latency_breakdown or {}).get("posted_finding_count", 0)
        bucket = hours_by_day.setdefault(day, {"reviewed": [], "not_reviewed": []})
        bucket["reviewed" if posted_count else "not_reviewed"].append(hours)

    historical_rows = (
        session.query(HistoricalPRMetric)
        .filter(HistoricalPRMetric.repository_id == repository_id, HistoricalPRMetric.pr_merged_at >= since)
        .all()
    )
    for row in historical_rows:
        if row.pr_number in reviewed_pr_numbers:
            continue
        day = row.pr_merged_at.date()
        hours = (row.pr_merged_at - row.pr_opened_at).total_seconds() / 3600
        hours_by_day.setdefault(day, {"reviewed": [], "not_reviewed": []})["not_reviewed"].append(hours)

    today = datetime.now(timezone.utc).date()
    points = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        bucket = hours_by_day.get(day, {"reviewed": [], "not_reviewed": []})
        points.append(
            {
                "date": day.isoformat(),
                "reviewed_avg_hours": round(statistics.mean(bucket["reviewed"]), 2) if bucket["reviewed"] else None,
                "not_reviewed_avg_hours": (
                    round(statistics.mean(bucket["not_reviewed"]), 2) if bucket["not_reviewed"] else None
                ),
            }
        )
    return points


def get_repository_analytics(session: Session, repository_id: uuid.UUID) -> dict | None:
    repository = session.get(Repository, repository_id)
    if repository is None:
        return None
    return {
        "repository_id": str(repository.id),
        "full_name": repository.full_name,
        "acceptance_over_time": _acceptance_over_time(session, repository_id),
        "merge_time_over_time": _merge_time_over_time(session, repository_id),
        "severity_distribution": _severity_distribution(session, repository_id),
        "top_categories": _top_categories(session, repository_id),
        "conflicts": _conflict_table(session, repository_id),
    }


async def get_review_detail(session: Session, github: GithubClient, review_job_id: uuid.UUID) -> dict | None:
    """None if no such review job exists — the caller (app/routers/api.py)
    turns that into a 404. The raw diff is fetched live from GitHub rather
    than persisted (app/services/ingestion.py never stores it either, see
    its own docstring) — a failure fetching it degrades to an empty diff
    rather than failing the whole response, since findings/conflicts are
    the more essential payload for this screen.
    """
    review_job = session.get(ReviewJob, review_job_id)
    if review_job is None:
        return None
    repository = session.get(Repository, review_job.repository_id)

    # Every status, not just "active": a resolved conflict's two
    # participants become "superseded" (loser) or "escalated" (both, on
    # escalation) — never both "active" — so filtering here would mean
    # ConflictBanner's findingsById lookup (frontend/src/pages/PRReviewDetail.tsx)
    # never finds both sides of a single conflict, and no banner ever
    # renders. The frontend filters to "active" for the plain finding-card
    # list itself; this endpoint hands back everything so conflict lookups
    # always resolve regardless of how the conflict was resolved.
    findings = session.query(Finding).filter(Finding.review_job_id == review_job.id).all()
    findings.sort(key=lambda f: SEVERITY_RANK.get(f.severity, 0), reverse=True)
    conflicts = session.query(ConflictVerdict).filter(ConflictVerdict.review_job_id == review_job.id).all()

    raw_diff = ""
    try:
        raw_diff = await github.get_pr_diff(repository.owner, repository.name, review_job.pr_number)
    except Exception:
        pass

    return {
        "id": str(review_job.id),
        "repository": {
            "id": str(repository.id),
            "owner": repository.owner,
            "name": repository.name,
            "full_name": repository.full_name,
        },
        "pr_number": review_job.pr_number,
        "pr_title": review_job.pr_title,
        "status": review_job.status,
        "head_sha": review_job.head_sha,
        "base_sha": review_job.base_sha,
        "queue_priority": review_job.queue_priority,
        "latency_breakdown": review_job.latency_breakdown,
        "raw_diff": raw_diff,
        "findings": [_serialize_finding(f) for f in findings],
        "conflicts": [_serialize_conflict(c) for c in conflicts],
    }
