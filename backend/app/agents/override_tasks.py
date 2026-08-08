"""Human-override flow (post-launch), the two Celery tasks dispatched from
POST /api/conflicts/{id}/resolve (app/routers/api.py) after
app/services/conflict_override.py has already updated the DB:

1. post_human_override_comment: posts the human's ruling to GitHub as a
   single review comment carrying a ```suggestion``` block, then schedules
   the poll below.
2. poll_human_override_outcome: checks — a few times over about a minute —
   whether that suggestion was actually committed or the conversation
   resolved/went outdated, so the PR doesn't accumulate a stale "Quorum
   flagged this" thread after a human already acted on it. This is a fast
   path for good UX; it is not the only way this gets caught — the existing
   15-minute signal collector (app/services/signal_collector.py) already
   sweeps every posted finding's suggested_diff against the PR's current
   HEAD regardless, which is what the winning finding's suggested_diff now
   equals after the override, so an "applied" signal still lands even if
   this poll windows out first.
"""

import asyncio
import uuid

from app.core.celery_app import celery_app
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.services.diff_position import compute_diff_positions
from app.services.signal_collector import check_apply_suggestion

logger = get_logger("quorum.override_tasks")

POLL_ATTEMPTS = 3
POLL_INTERVAL_SECONDS = 30  # 3 attempts, 30s apart -> checks at t=0s, 30s, 60s

_CHOICE_LABEL = {"left": "Left", "right": "Right", "merged": "Merged"}


def _winning_findings(session, conflict: ConflictVerdict) -> list[Finding]:
    """The finding(s) a human override actually kept — mirrors
    app/services/conflict_override.py's own winners/losers split, derived
    here from the persisted result (a "left"/"right" choice superseded the
    other side; "merged" left both active) rather than re-deriving it."""
    finding_a = session.get(Finding, conflict.finding_a_id)
    finding_b = session.get(Finding, conflict.finding_b_id)
    if conflict.human_override_choice == "left":
        return [finding_a]
    if conflict.human_override_choice == "right":
        return [finding_b]
    return [finding_a, finding_b]


def _anchor_finding(conflict: ConflictVerdict, finding_a: Finding, finding_b: Finding) -> Finding:
    """Which finding's file/line the override comment gets posted against
    — both sides of a conflict spatially overlap by definition (that's
    what made them a conflict, see conflict_detection.py), so either
    location works; "left"/"merged" anchors to A, "right" to B, simply to
    have a deterministic rule."""
    return finding_b if conflict.human_override_choice == "right" else finding_a


@celery_app.task(name="app.agents.post_human_override_comment")
def post_human_override_comment(conflict_id: str, choice: str) -> None:
    asyncio.run(_post_human_override_comment(conflict_id, choice))


async def _post_human_override_comment(conflict_id: str, choice: str) -> None:
    session = SessionLocal()
    github = GithubClient()
    try:
        conflict = session.get(ConflictVerdict, uuid.UUID(conflict_id))
        if conflict is None:
            logger.error("conflict not found", conflict_id=conflict_id)
            return

        review_job = session.get(ReviewJob, conflict.review_job_id)
        repository = session.get(Repository, review_job.repository_id)
        finding_a = session.get(Finding, conflict.finding_a_id)
        finding_b = session.get(Finding, conflict.finding_b_id)
        anchor = _anchor_finding(conflict, finding_a, finding_b)

        label = _CHOICE_LABEL.get(choice, choice.title())
        if conflict.human_override_patch:
            body_parts = [
                f"🧑‍⚖️ **Human Override**: Accepted the {label} patch. Suggestion applied below.",
                f"```suggestion\n{conflict.human_override_patch}\n```",
            ]
        else:
            body_parts = [f"🧑‍⚖️ **Human Override**: Accepted the {label} patch."]
        body = "\n\n".join(body_parts)

        comment_id = await _post_as_review_comment(github, repository, review_job, anchor, body)
        if comment_id is None:
            # The anchor's line isn't part of the current diff anymore
            # (e.g. more commits landed since the original review) — falls
            # back to a plain PR comment so the human's ruling still gets
            # posted somewhere, just without a committable suggestion or a
            # resolvable thread (see github_client.py's create_issue_comment
            # docstring for why those genuinely require an inline review
            # comment, not a plain one).
            response = await github.create_issue_comment(repository.owner, repository.name, review_job.pr_number, body)
            comment_id = response.get("id")

        conflict.human_override_comment_id = comment_id
        session.commit()
        logger.info("human_override_comment_posted", conflict_id=conflict_id, comment_id=comment_id)

        if comment_id is not None:
            poll_human_override_outcome.apply_async(args=[conflict_id])
    except Exception:
        session.rollback()
        logger.exception("human_override_comment_post_failed", conflict_id=conflict_id)
    finally:
        session.close()
        await github.aclose()


async def _post_as_review_comment(github, repository, review_job, anchor: Finding, body: str) -> int | None:
    """A review with exactly one inline comment — visually and practically
    just "a comment", but technically a review, which is what makes the
    suggestion block committable and the thread resolvable (see
    github_client.py's create_issue_comment docstring). Returns the
    posted comment's real id, or None if the anchor's line isn't part of
    the current diff at all (caller falls back to a plain comment)."""
    raw_diff = await github.get_pr_diff(repository.owner, repository.name, review_job.pr_number)
    positions_by_file = compute_diff_positions(raw_diff)
    file_positions = positions_by_file.get(anchor.file_path, {})
    position = file_positions.get(anchor.line_end) or file_positions.get(anchor.line_start)
    if position is None:
        return None

    response = await github.create_review(
        repository.owner, repository.name, review_job.pr_number,
        commit_id=review_job.head_sha, body="", event="COMMENT",
        comments=[{"path": anchor.file_path, "position": position, "body": body}],
    )
    review_id = response.get("id")

    all_comments = await github.list_review_comments(repository.owner, repository.name, review_job.pr_number)
    for comment in all_comments:
        if comment.get("pull_request_review_id") == review_id and comment.get("body") == body:
            return comment.get("id")
    return None


@celery_app.task(name="app.agents.poll_human_override_outcome")
def poll_human_override_outcome(conflict_id: str) -> None:
    asyncio.run(_poll_human_override_outcome(conflict_id))


async def _poll_human_override_outcome(conflict_id: str) -> None:
    session = SessionLocal()
    github = GithubClient()
    try:
        conflict = session.get(ConflictVerdict, uuid.UUID(conflict_id))
        if conflict is None or conflict.human_override_comment_id is None:
            return

        review_job = session.get(ReviewJob, conflict.review_job_id)
        repository = session.get(Repository, review_job.repository_id)
        winners = _winning_findings(session, conflict)

        for attempt in range(POLL_ATTEMPTS):
            if attempt > 0:
                await asyncio.sleep(POLL_INTERVAL_SECONDS)

            outcome = await _check_override_outcome(session, github, repository, review_job, conflict, winners)
            session.commit()
            if outcome is not None:
                logger.info("human_override_outcome_detected", conflict_id=conflict_id, outcome=outcome)
                return

        logger.info("human_override_outcome_not_yet_known", conflict_id=conflict_id)
    except Exception:
        session.rollback()
        logger.exception("human_override_poll_failed", conflict_id=conflict_id)
    finally:
        session.close()
        await github.aclose()


async def _check_override_outcome(session, github, repository, review_job, conflict, winners: list[Finding]) -> str | None:
    """One poll attempt. Returns "applied" | "resolved" | "outdated" the
    moment any of them is detected, or None to keep polling. Applied is
    checked first — actually committing the suggestion is a stronger
    signal than the thread merely being marked resolved (a human can
    resolve a thread without applying the fix, e.g. because they fixed it
    a different way)."""
    applied = False
    for winner in winners:
        if await check_apply_suggestion(session, github, repository, review_job, winner):
            applied = True

    if applied:
        for winner in winners:
            winner.status = "resolved"
        await _resolve_thread_if_needed(github, repository, review_job, conflict)
        return "applied"

    try:
        all_comments = await github.list_review_comments(repository.owner, repository.name, review_job.pr_number)
    except Exception:
        logger.warning("failed to list review comments during override poll", exc_info=True)
        return None

    node_id = next((c.get("node_id") for c in all_comments if c.get("id") == conflict.human_override_comment_id), None)
    if node_id is None:
        return None  # posted as a plain issue comment (no diff anchor) — no thread to check

    try:
        thread = await github.get_review_thread_for_comment(node_id)
    except Exception:
        logger.warning("failed to fetch review thread during override poll", exc_info=True)
        return None
    if thread is None:
        return None

    if thread.get("isResolved"):
        for winner in winners:
            winner.status = "resolved"
        return "resolved"

    if thread.get("isOutdated"):
        for winner in winners:
            winner.status = "outdated"
        return "outdated"

    return None


async def _resolve_thread_if_needed(github, repository, review_job, conflict) -> None:
    try:
        all_comments = await github.list_review_comments(repository.owner, repository.name, review_job.pr_number)
        node_id = next(
            (c.get("node_id") for c in all_comments if c.get("id") == conflict.human_override_comment_id), None
        )
        if node_id is None:
            return
        thread = await github.get_review_thread_for_comment(node_id)
        if thread is not None and not thread.get("isResolved"):
            await github.resolve_review_thread(thread["id"])
    except Exception:
        logger.warning("failed to resolve GitHub thread after suggestion was applied", exc_info=True)
