"""GitHub reaction/dismissal/apply-suggestion polling -> `ReviewSignal`
rows (Weekend 13). Runs on a Celery Beat schedule (app/agents/signal_tasks.py,
every 15 min) rather than a webhook, because GitHub doesn't push reaction
events to a PR-review webhook the way it does PR/push events.

Three real, REST-visible signals, per `Finding`:

- **Reaction** (thumbs up/down on the finding's own posted comment): the
  primary signal. GitHub's reaction objects have no timestamp/id this
  schema tracks, so new signals are inferred by diffing the currently
  fetched count against how many 'reaction'-sourced signal rows already
  exist for that finding — a reaction someone later removes never un-counts
  (the schema is append-only), but that matches "signals accumulate,
  they're not a live vote tally" being the intended read of this table.
- **Dismissed**: GitHub's REST API has no per-comment "resolved" flag
  (that's GraphQL-only, `reviewThreads.isResolved`) — the finest-grained
  reject signal available over REST is the *whole review* being dismissed.
  Quorum AI posts exactly one review per job, so a dismissal is recorded as a
  reject for every finding still posted in it.
- **Apply-suggestion**: a heuristic, not a GitHub API field — if a finding
  has a `suggested_diff` and the PR's current HEAD (once it has moved past
  the reviewed commit) has that exact text at the finding's line range, the
  suggestion is treated as applied. A manual identical edit would also
  count; documented as an acceptable false-positive given there's no GitHub
  event for "clicked commit suggestion" over REST either.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.core.github_client import GithubClient
from app.models.models import Finding, Repository, ReviewJob, ReviewSignal

logger = logging.getLogger("quorum.signals")

REACTION_TO_SIGNAL_TYPE = {"+1": "accept", "-1": "reject"}

# [designed] how far back to keep polling a completed review job for new
# reactions — without a cutoff this task would poll every review job ever
# posted, forever, most of which will never get another reaction.
SIGNAL_POLL_WINDOW = timedelta(days=14)


def _has_signal(session: Session, finding_id, reaction_source: str) -> bool:
    return (
        session.query(ReviewSignal)
        .filter_by(finding_id=finding_id, reaction_source=reaction_source)
        .first()
        is not None
    )


def _sync_reaction_signals(session: Session, finding: Finding, repository_id, signal_type: str, fetched_count: int) -> int:
    """Inserts however many new 'reaction' signal rows are needed to bring
    this finding's recorded count up to `fetched_count` — see module
    docstring for why this is a monotonic append, not a live sync."""
    if fetched_count <= 0:
        return 0
    existing = (
        session.query(ReviewSignal)
        .filter_by(finding_id=finding.id, signal_type=signal_type, reaction_source="reaction")
        .count()
    )
    delta = fetched_count - existing
    if delta <= 0:
        return 0
    for _ in range(delta):
        session.add(
            ReviewSignal(
                finding_id=finding.id, repository_id=repository_id, signal_type=signal_type, reaction_source="reaction"
            )
        )
    return delta


async def _check_apply_suggestion(
    session: Session, github: GithubClient, repository: Repository, review_job: ReviewJob, finding: Finding
) -> int:
    if not finding.suggested_diff or _has_signal(session, finding.id, "apply_suggestion"):
        return 0

    try:
        pr = await github.get_pr(repository.owner, repository.name, review_job.pr_number)
        current_head_sha = pr["head"]["sha"]
        if current_head_sha == review_job.head_sha:
            return 0  # no commits since the reviewed one; nothing could have applied the suggestion yet
        content = await github.get_file_content(repository.owner, repository.name, finding.file_path, current_head_sha)
    except Exception:
        logger.warning(
            "failed to check suggestion application", exc_info=True, extra={"finding_id": str(finding.id)}
        )
        return 0

    lines = content.splitlines()
    start, end = finding.line_start - 1, finding.line_end
    if start < 0 or end > len(lines):
        return 0
    current_snippet = "\n".join(lines[start:end]).strip()
    if current_snippet != finding.suggested_diff.strip():
        return 0

    session.add(
        ReviewSignal(
            finding_id=finding.id, repository_id=repository.id, signal_type="accept", reaction_source="apply_suggestion"
        )
    )
    return 1


async def collect_signals_for_review_job(
    session: Session, github: GithubClient, review_job: ReviewJob, repository: Repository
) -> int:
    """Polls one completed review job's posted findings for new signals.
    Returns the number of new `ReviewSignal` rows inserted. Does not commit
    — the caller owns the transaction boundary (see collect_new_signals)."""
    findings = (
        session.query(Finding)
        .filter(Finding.review_job_id == review_job.id, Finding.github_comment_id.isnot(None))
        .all()
    )
    if not findings:
        return 0

    new_signal_count = 0

    try:
        all_comments = await github.list_review_comments(repository.owner, repository.name, review_job.pr_number)
    except Exception:
        logger.warning(
            "failed to list review comments during signal collection",
            exc_info=True,
            extra={"review_job_id": str(review_job.id)},
        )
        all_comments = []

    posted_comment_ids = {f.github_comment_id for f in findings}
    review_id = next(
        (c.get("pull_request_review_id") for c in all_comments if c.get("id") in posted_comment_ids), None
    )

    dismissed = False
    if review_id is not None:
        try:
            review = await github.get_review(repository.owner, repository.name, review_job.pr_number, review_id)
            dismissed = review.get("state") == "DISMISSED"
        except Exception:
            logger.warning(
                "failed to fetch review state during signal collection",
                exc_info=True,
                extra={"review_job_id": str(review_job.id)},
            )

    for finding in findings:
        if dismissed:
            if not _has_signal(session, finding.id, "dismissed"):
                session.add(
                    ReviewSignal(
                        finding_id=finding.id, repository_id=repository.id, signal_type="reject", reaction_source="dismissed"
                    )
                )
                new_signal_count += 1
            continue

        try:
            reactions = await github.list_comment_reactions(repository.owner, repository.name, finding.github_comment_id)
        except Exception:
            logger.warning(
                "failed to fetch comment reactions", exc_info=True, extra={"finding_id": str(finding.id)}
            )
            reactions = None

        if reactions is not None:
            accept_count = sum(1 for r in reactions if r.get("content") == "+1")
            reject_count = sum(1 for r in reactions if r.get("content") == "-1")
            new_signal_count += _sync_reaction_signals(session, finding, repository.id, "accept", accept_count)
            new_signal_count += _sync_reaction_signals(session, finding, repository.id, "reject", reject_count)

        new_signal_count += await _check_apply_suggestion(session, github, repository, review_job, finding)

    return new_signal_count


async def collect_new_signals(session: Session, github: GithubClient) -> int:
    """Entry point for the Celery Beat task (app/agents/signal_tasks.py,
    every 15 min): polls every completed review job within
    SIGNAL_POLL_WINDOW for new reaction/dismissal/apply-suggestion signals.
    """
    cutoff = datetime.now(timezone.utc) - SIGNAL_POLL_WINDOW
    review_jobs = (
        session.query(ReviewJob)
        .filter(ReviewJob.status == "completed", ReviewJob.completed_at.isnot(None), ReviewJob.completed_at >= cutoff)
        .all()
    )

    total = 0
    for review_job in review_jobs:
        repository = session.get(Repository, review_job.repository_id)
        if repository is None:
            continue
        total += await collect_signals_for_review_job(session, github, review_job, repository)

    session.commit()
    return total
