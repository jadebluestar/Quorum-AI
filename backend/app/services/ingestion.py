import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.github_client import GithubClient
from app.models.models import Repository, ReviewJob
from app.services.ast_extractor import extract_functions
from app.services.context_assembler import assemble_context
from app.services.diff_chunker import chunk_diff

logger = logging.getLogger("quorum.ingestion")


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
        head_sha=head_sha,
        base_sha=pr["base"]["sha"],
    )

    return review_job, contexts, raw_diff
