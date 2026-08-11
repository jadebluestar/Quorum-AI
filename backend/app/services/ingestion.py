import logging
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.github_client import GithubClient
from app.models.models import Repository, ReviewJob
from app.services.ast_extractor import extract_functions
from app.services.context_assembler import assemble_context
from app.services.diff_chunker import chunk_diff

logger = logging.getLogger("quorum.ingestion")


def parse_github_timestamp(value: str | None) -> datetime | None:
    """GitHub's REST API returns timestamps as ISO-8601 with a trailing
    "Z" (e.g. "2026-01-01T00:00:00Z") — datetime.fromisoformat doesn't
    accept that suffix on Python <3.11, so it's normalized to the
    "+00:00" form fromisoformat has always accepted. Used for
    pull_request.created_at (app/agents/tasks.py's merge-time metric) and
    .merged_at (app/routers/webhook.py's "closed" handler).
    """
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def upsert_repository(
    session: Session, *, github_repo_id: int, owner: str, name: str, full_name: str, webhook_secret: str
) -> Repository:
    stmt = (
        pg_insert(Repository)
        .values(
            github_repo_id=github_repo_id,
            owner=owner,
            name=name,
            full_name=full_name,
            webhook_secret=webhook_secret,
        )
        .on_conflict_do_update(
            index_elements=["github_repo_id"],
            set_={"owner": owner, "name": name, "full_name": full_name},
        )
        .returning(Repository)
    )
    repository = session.scalars(stmt).one()
    session.commit()
    return repository


def enqueue_review_job(
    session: Session,
    *,
    repository_id,
    pr_number: int,
    pr_title: str | None,
    pr_description: str | None = None,
    pr_opened_at: datetime | None = None,
    head_sha: str,
    base_sha: str,
) -> ReviewJob:
    """Insert a queued ReviewJob, or return the existing one if GitHub
    redelivered a webhook we already queued for this (repository, head_sha).
    """
    stmt = (
        pg_insert(ReviewJob)
        .values(
            repository_id=repository_id,
            pr_number=pr_number,
            pr_title=pr_title,
            pr_description=pr_description,
            pr_opened_at=pr_opened_at,
            head_sha=head_sha,
            base_sha=base_sha,
            status="queued",
        )
        .on_conflict_do_nothing(constraint="uq_review_jobs_repo_head_sha")
        .returning(ReviewJob)
    )
    review_job = session.scalars(stmt).one_or_none()
    session.commit()

    if review_job is None:
        review_job = session.scalars(
            select(ReviewJob).where(
                ReviewJob.repository_id == repository_id, ReviewJob.head_sha == head_sha
            )
        ).one()

    return review_job


def claim_review_job_for_dispatch(session: Session, review_job_id, *, from_status: str, to_status: str) -> bool:
    """Atomically transitions review_jobs.status from from_status to
    to_status; returns whether *this* call performed the transition.

    Dispatch-once guard: GitHub redelivers webhooks on timeout/5xx, and
    two concurrent deliveries for the same head_sha both resolve to the
    same ReviewJob row (enqueue_review_job's own ON CONFLICT DO NOTHING
    already dedupes the *row*) — but without this, both deliveries would
    still independently call a Celery task's apply_async and post two
    duplicate GitHub reviews for the same commit. Only the delivery whose
    UPDATE actually matches WHERE status = from_status wins the race and
    may dispatch; the loser sees rowcount 0 and must not dispatch.
    """
    result = session.execute(
        update(ReviewJob).where(ReviewJob.id == review_job_id, ReviewJob.status == from_status).values(status=to_status)
    )
    session.commit()
    return result.rowcount > 0


async def ingest_pull_request(
    github: GithubClient,
    session: Session,
    *,
    owner: str,
    repo: str,
    github_repo_id: int,
    webhook_secret: str,
    pr_number: int,
) -> tuple[ReviewJob, list[dict], str]:
    """Full ingestion pipeline for one PR: fetch PR + diff + files, chunk the
    diff, extract only the touched functions' AST, assemble a context dict
    per chunk (logged for inspection), and record a queued ReviewJob.

    Returns (review_job, contexts, raw_diff) — raw_diff is threaded through
    to the review-posting stage, which needs the *whole* PR diff (not a
    single chunk) to compute correct GitHub comment positions.
    """
    pr = await github.get_pr(owner, repo, pr_number)
    files = await github.get_pr_files(owner, repo, pr_number)
    raw_diff = await github.get_pr_diff(owner, repo, pr_number)
    head_sha = pr["head"]["sha"]

    chunks = chunk_diff(raw_diff)
    contexts: list[dict] = []

    for chunk in chunks:
        file_meta = next((f for f in files if f["filename"] == chunk.file_path), None)
        if file_meta is None or file_meta.get("status") == "removed" or not chunk.changed_lines:
            continue

        source = await github.get_file_content(owner, repo, chunk.file_path, head_sha)
        line_range = (min(chunk.changed_lines), max(chunk.changed_lines))
        fragments = extract_functions(source, chunk.file_path, [line_range])
        context = assemble_context(chunk, source, fragments)
        contexts.append(context)

        logger.info(
            "assembled context",
            extra={
                "file": chunk.file_path,
                "changed_lines": chunk.changed_lines,
                "functions": [f["name"] for f in context["ast_annotations"]],
            },
        )

    repository = upsert_repository(
        session,
        github_repo_id=github_repo_id,
        owner=owner,
        name=repo,
        full_name=f"{owner}/{repo}",
        webhook_secret=webhook_secret,
    )

    review_job = enqueue_review_job(
        session,
        repository_id=repository.id,
        pr_number=pr_number,
        pr_title=pr.get("title"),
        pr_description=pr.get("body"),
        pr_opened_at=parse_github_timestamp(pr.get("created_at")),
        head_sha=head_sha,
        base_sha=pr["base"]["sha"],
    )

    return review_job, contexts, raw_diff
