"""Human-override flow (post-launch): a maintainer's ruling on a conflict
the judge escalated (escalate_to_human=True — see app/agents/conflict_resolver.py)
instead of confidently picking a side on its own. See app/routers/api.py's
POST /api/conflicts/{id}/resolve and app/agents/override_tasks.py for what
happens after the DB is updated (posting the ruling to GitHub, and later
polling whether it was actually committed).
"""

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.models import ConflictVerdict, Finding, ReviewSignal

logger = logging.getLogger("quorum.conflict_override")

VALID_CHOICES = {"left", "right", "merged"}


class ConflictOverrideError(Exception):
    """Raised for a request that can't be applied — the router translates
    this to a 4xx, not a 500."""


def _latest_patch(conflict: ConflictVerdict, key: str) -> str | None:
    """The most recent debate turn that actually included this patch key —
    rebut (turn 2) refines defend's (turn 1) proposal, same precedence the
    judge prompt itself uses when it was live (see prompts.py's
    build_conflict_judge_prompt)."""
    for turn in reversed(conflict.debate_log or []):
        if turn.get(key):
            return turn[key]
    return None


def _naive_merge(finding_a: Finding, finding_b: Finding) -> str:
    """Fallback when there's no combined_suggestion and the human didn't
    supply their own patch_override for a "merged" choice — a plain
    concatenation, not a real merge, just something non-empty to post
    rather than nothing. The frontend pre-fills the DiffEditor with this
    same text so a human picking "Merge Both" is expected to review/edit
    it before submitting, not treat it as an automatic merge."""
    parts = [p for p in (finding_a.suggested_diff, finding_b.suggested_diff) if p]
    return "\n".join(parts)


def apply_human_override(
    session: Session,
    conflict: ConflictVerdict,
    repository_id,
    *,
    choice: str,
    patch_override: str | None,
) -> ConflictVerdict:
    """Updates the conflict_verdicts row, sets the survivor(s)' Finding
    status/suggested_diff the same way an automated resolution would
    (app/agents/tasks.py's _persist_and_post — deliberately the same
    pattern, just triggered by a human instead of the judge), and records
    the choice as real ReviewSignal rows (reaction_source="human_override")
    — this is what makes it reach the nightly EMA weight update
    (app/agents/learning_agent.py) with zero changes to that module: it
    already aggregates every ReviewSignal row by category, regardless of
    which mechanism produced it.
    """
    if choice not in VALID_CHOICES:
        raise ConflictOverrideError(f"Unknown choice {choice!r} — must be one of {sorted(VALID_CHOICES)}.")
    if not conflict.escalate_to_human:
        raise ConflictOverrideError("This conflict was already resolved automatically — nothing to override.")
    if conflict.human_override_choice is not None:
        raise ConflictOverrideError("This conflict already has a human ruling.")

    finding_a = session.get(Finding, conflict.finding_a_id)
    finding_b = session.get(Finding, conflict.finding_b_id)

    if choice == "left":
        chosen_patch = patch_override or _latest_patch(conflict, "finding_a_patch") or finding_a.suggested_diff or ""
        winners, losers = [finding_a], [finding_b]
    elif choice == "right":
        chosen_patch = patch_override or _latest_patch(conflict, "finding_b_patch") or finding_b.suggested_diff or ""
        winners, losers = [finding_b], [finding_a]
    else:  # merged
        chosen_patch = patch_override or conflict.combined_suggestion or _naive_merge(finding_a, finding_b)
        winners, losers = [finding_a, finding_b], []

    for loser in losers:
        loser.status = "superseded"
    for winner in winners:
        winner.status = "active"
        if chosen_patch:
            winner.suggested_diff = chosen_patch

    conflict.human_override_choice = choice
    conflict.human_override_patch = chosen_patch
    conflict.resolved_by_human_at = datetime.now(timezone.utc)

    for winner in winners:
        session.add(
            ReviewSignal(
                finding_id=winner.id, repository_id=repository_id, signal_type="accept",
                reaction_source="human_override",
            )
        )
    for loser in losers:
        session.add(
            ReviewSignal(
                finding_id=loser.id, repository_id=repository_id, signal_type="reject",
                reaction_source="human_override",
            )
        )

    session.commit()
    logger.info(
        "conflict_human_override_applied",
        extra={"conflict_id": str(conflict.id), "choice": choice, "winner_count": len(winners)},
    )
    return conflict
