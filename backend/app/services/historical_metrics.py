"""Historical merge-metrics backfill (post-launch): dispatched once, right
after a repo is first registered (app/services/repo_registration.py), so
the merge-time comparison (app/services/dashboard.py) has a real
pre-Quorum baseline instead of only ever comparing PRs Quorum happened to
be installed in time to see.

For every PR merged in the last BACKFILL_DAYS:
  - If a `review_jobs` row already exists for it (Quorum reviewed at least
    one of its commits), its pr_opened_at/pr_merged_at are backfilled —
    covering the case where the repo was registered *while* the PR was
    still open, so ingestion's own timestamp capture (app/services/ingestion.py)
    never saw the eventual merge.
  - If not, a "shadow" row is written to `historical_pr_metrics` instead —
    a PR Quorum never saw at all, which is exactly the pre-Quorum data
    point the comparison needs.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.github_client import GithubClient
from app.models.models import HistoricalPRMetric, Repository, ReviewJob
from app.services.ingestion import parse_github_timestamp

logger = logging.getLogger("quorum.historical_metrics")

BACKFILL_DAYS = 90
MAX_PAGES = 10


async def fetch_recently_merged_prs(
    github: GithubClient, owner: str, repo: str, since: datetime, max_pages: int = MAX_PAGES
) -> list[dict]:
    """Every merged PR with `updated_at >= since`, walking pages of
    most-recently-updated-first closed PRs and stopping the moment one
    falls outside the window — see GithubClient.list_pulls()'s docstring
    for why that's a safe place to stop rather than a page limit alone.
    """
    merged: list[dict] = []
    for page in range(1, max_pages + 1):
        prs = await github.list_pulls(owner, repo, state="closed", page=page)
        if not prs:
            break
        for pr in prs:
            updated_at = parse_github_timestamp(pr.get("updated_at"))
            if updated_at is not None and updated_at < since:
                return merged
            if pr.get("merged_at"):
                merged.append(pr)
    return merged


async def backfill_repository_merge_metrics(session: Session, github: GithubClient, repository: Repository) -> dict:
    """Returns {"updated_jobs": N, "shadow_records": N} for logging —
    idempotent: safe to run more than once for the same repo (an existing
    review_jobs row's timestamps are just overwritten with the same
    GitHub-sourced values, and historical_pr_metrics has a unique
    constraint on (repository_id, pr_number) that's an upsert here, not a
    duplicate insert).
    """
    since = datetime.now(timezone.utc) - timedelta(days=BACKFILL_DAYS)
    merged_prs = await fetch_recently_merged_prs(github, repository.owner, repository.name, since)

    updated_jobs = 0
    shadow_records = 0

    for pr in merged_prs:
        pr_number = pr["number"]
        opened_at = parse_github_timestamp(pr.get("created_at"))
        merged_at = parse_github_timestamp(pr.get("merged_at"))
        if opened_at is None or merged_at is None:
            continue

        review_jobs = session.query(ReviewJob).filter_by(repository_id=repository.id, pr_number=pr_number).all()
        if review_jobs:
            for review_job in review_jobs:
                review_job.pr_opened_at = opened_at
                review_job.pr_merged_at = merged_at
            updated_jobs += 1
        else:
            stmt = (
                pg_insert(HistoricalPRMetric)
                .values(
                    repository_id=repository.id,
                    pr_number=pr_number,
                    pr_opened_at=opened_at,
                    pr_merged_at=merged_at,
                    has_quorum_review=False,
                )
                .on_conflict_do_update(
                    constraint="uq_historical_pr_metrics_repo_pr",
                    set_={"pr_opened_at": opened_at, "pr_merged_at": merged_at},
                )
            )
            session.execute(stmt)
            shadow_records += 1

    session.commit()
    return {"updated_jobs": updated_jobs, "shadow_records": shadow_records}


async def backfill_repository_merge_metrics_by_id(session: Session, github: GithubClient, repository_id: str) -> dict | None:
    """Entry point for the Celery task (app/agents/backfill_tasks.py) —
    takes a repository_id string (as arrives from Celery's args) rather
    than a Repository object. None if the repo no longer exists."""
    repository = session.get(Repository, uuid.UUID(repository_id))
    if repository is None:
        return None
    return await backfill_repository_merge_metrics(session, github, repository)
