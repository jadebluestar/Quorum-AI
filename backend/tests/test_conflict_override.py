"""Human-override flow (post-launch): a maintainer's ruling on a conflict
the judge escalated instead of confidently resolving it. See
app/services/conflict_override.py.
"""

import uuid

import pytest
from sqlalchemy import delete

from app.agents.learning_agent import compute_ema_weight
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob, ReviewSignal
from app.services.conflict_override import ConflictOverrideError, apply_human_override
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_150
TEST_OWNER = "quorum-test"
TEST_REPO = "conflict-override"


@pytest.fixture
def escalated_conflict():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t", head_sha="sha-1", base_sha="base",
    )
    finding_a = Finding(
        review_job_id=job.id, agent_name="security", category="SECURITY", severity="high", confidence=0.7,
        file_path="a.py", line_start=10, line_end=10, title="a", description="d", status="escalated",
        suggested_diff="left original suggestion",
    )
    finding_b = Finding(
        review_job_id=job.id, agent_name="performance", category="PERFORMANCE", severity="medium", confidence=0.6,
        file_path="a.py", line_start=10, line_end=10, title="b", description="d", status="escalated",
        suggested_diff="right original suggestion",
    )
    session.add_all([finding_a, finding_b])
    session.commit()
    session.refresh(finding_a)
    session.refresh(finding_b)

    conflict = ConflictVerdict(
        review_job_id=job.id, finding_a_id=finding_a.id, finding_b_id=finding_b.id,
        winning_agent=None, confidence=0.3, trade_off_summary="unclear", escalate_to_human=True,
        combined_suggestion="combined fix text",
        debate_log=[
            {"finding_a_patch": "defend A patch", "finding_b_patch": "defend B patch"},
            {"finding_a_patch": "rebut A patch", "finding_b_patch": "rebut B patch"},
            {},
        ],
    )
    session.add(conflict)
    session.commit()
    session.refresh(conflict)
    session.close()

    yield repository, conflict, finding_a, finding_b

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewSignal).where(ReviewSignal.repository_id == repository.id))
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def test_left_choice_keeps_finding_a_active_and_supersedes_finding_b(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    updated = apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)

    finding_a = session.get(Finding, finding_a.id)
    finding_b = session.get(Finding, finding_b.id)
    assert finding_a.status == "active"
    assert finding_b.status == "superseded"
    # no explicit patch_override -> falls back to the latest ("rebut") debate patch
    assert finding_a.suggested_diff == "rebut A patch"
    assert updated.human_override_choice == "left"
    assert updated.human_override_patch == "rebut A patch"
    assert updated.resolved_by_human_at is not None
    session.close()


def test_right_choice_keeps_finding_b_active_and_supersedes_finding_a(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    apply_human_override(session, conflict, repository.id, choice="right", patch_override=None)

    finding_a = session.get(Finding, finding_a.id)
    finding_b = session.get(Finding, finding_b.id)
    assert finding_b.status == "active"
    assert finding_a.status == "superseded"
    assert finding_b.suggested_diff == "rebut B patch"
    session.close()


def test_explicit_patch_override_wins_over_debate_log_patch(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    apply_human_override(session, conflict, repository.id, choice="left", patch_override="hand-typed override")

    finding_a = session.get(Finding, finding_a.id)
    assert finding_a.suggested_diff == "hand-typed override"
    session.close()


def test_merged_choice_keeps_both_findings_active_with_combined_suggestion(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    apply_human_override(session, conflict, repository.id, choice="merged", patch_override=None)

    finding_a = session.get(Finding, finding_a.id)
    finding_b = session.get(Finding, finding_b.id)
    assert finding_a.status == "active"
    assert finding_b.status == "active"
    assert finding_a.suggested_diff == "combined fix text"
    assert finding_b.suggested_diff == "combined fix text"
    session.close()


def test_merged_choice_falls_back_to_naive_concatenation_without_combined_suggestion(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)
    conflict.combined_suggestion = None
    session.commit()

    apply_human_override(session, conflict, repository.id, choice="merged", patch_override=None)

    finding_a = session.get(Finding, finding_a.id)
    assert "left original suggestion" in finding_a.suggested_diff
    assert "right original suggestion" in finding_a.suggested_diff
    session.close()


def test_raises_for_a_conflict_that_was_not_escalated(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)
    conflict.escalate_to_human = False
    session.commit()

    with pytest.raises(ConflictOverrideError):
        apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)
    session.close()


def test_raises_for_a_conflict_already_overridden(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)
    apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)

    with pytest.raises(ConflictOverrideError):
        apply_human_override(session, conflict, repository.id, choice="right", patch_override=None)
    session.close()


def test_raises_for_an_unknown_choice(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    with pytest.raises(ConflictOverrideError):
        apply_human_override(session, conflict, repository.id, choice="top", patch_override=None)
    session.close()


def test_raises_for_an_implausible_explicit_patch_override(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    with pytest.raises(ConflictOverrideError):
        apply_human_override(
            session, conflict, repository.id, choice="left", patch_override="def f(x:\n    unbalanced("
        )
    session.close()


def test_falls_back_past_a_garbled_auto_derived_patch_without_raising(escalated_conflict):
    """An implausible *auto-derived* candidate (a malformed debate turn,
    not something the human typed) must not block the override — it's
    skipped in favor of the next candidate, same as if it were absent."""
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)
    conflict.debate_log = [
        {"finding_a_patch": "defend A patch", "finding_b_patch": "defend B patch"},
        {"finding_a_patch": "def f(x:\n    garbled(", "finding_b_patch": "rebut B patch"},
        {},
    ]
    session.commit()

    updated = apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)

    # the garbled rebut-turn patch is skipped; falls back to finding_a's
    # own suggested_diff (set by the escalated_conflict fixture)
    assert updated.human_override_patch == "left original suggestion"
    session.close()


def test_left_choice_writes_accept_signal_for_winner_and_reject_for_loser(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)

    signals = session.query(ReviewSignal).filter_by(repository_id=repository.id).all()
    assert len(signals) == 2
    by_finding = {s.finding_id: s for s in signals}
    assert by_finding[finding_a.id].signal_type == "accept"
    assert by_finding[finding_a.id].reaction_source == "human_override"
    assert by_finding[finding_b.id].signal_type == "reject"
    assert by_finding[finding_b.id].reaction_source == "human_override"
    session.close()


def test_merged_choice_writes_an_accept_signal_for_both_findings(escalated_conflict):
    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)

    apply_human_override(session, conflict, repository.id, choice="merged", patch_override=None)

    signals = session.query(ReviewSignal).filter_by(repository_id=repository.id).all()
    assert len(signals) == 2
    assert all(s.signal_type == "accept" and s.reaction_source == "human_override" for s in signals)
    session.close()


def test_override_signals_are_visible_to_the_same_learning_loop_aggregation_as_reactions(escalated_conflict):
    """A human override reaches the nightly EMA weight update through the
    same ReviewSignal aggregation reactions and apply-suggestion signals
    use — app/agents/learning_agent.py's _category_signal_counts reads
    every ReviewSignal row regardless of reaction_source. It does, however,
    weight a human_override signal 3x a plain reaction's weight (see
    SIGNAL_WEIGHT_BY_SOURCE) — a maintainer's explicit ruling is stronger
    evidence than one anonymous 👍/👎.
    """
    from app.agents.learning_agent import SIGNAL_WEIGHT_BY_SOURCE, _category_signal_counts

    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    conflict = session.get(ConflictVerdict, conflict.id)
    apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)

    from datetime import datetime, timedelta, timezone

    counts = _category_signal_counts(session, repository.id, datetime.now(timezone.utc) - timedelta(days=1))

    override_weight = SIGNAL_WEIGHT_BY_SOURCE["human_override"]
    assert counts["SECURITY"].accept == override_weight  # finding_a's category, weighted
    assert counts["PERFORMANCE"].reject == override_weight  # finding_b's category, weighted
    # the minimum-sample-size guard counts raw events, not weighted ones —
    # one override is one event, not "3 signals"
    assert counts["SECURITY"].event_count == 1
    assert counts["PERFORMANCE"].event_count == 1
    # sanity check this actually moves the EMA weight, same formula the
    # nightly task uses
    new_weight = compute_ema_weight(1.0, counts["PERFORMANCE"].acceptance_rate)
    assert new_weight < 1.0, "a rejected category's weight should nudge down"
    session.close()


def test_a_human_override_outweighs_several_plain_reactions_in_the_same_category(escalated_conflict):
    """The actual behavior the audit asked for: if a human overrides in
    favor of a category that a handful of anonymous reactions had been
    rejecting, the override's weight should be able to swing the
    acceptance rate the other way — not get diluted to a rounding error
    by the reactions."""
    from app.agents.learning_agent import _category_signal_counts

    repository, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()

    # Two plain "reject" reactions on finding_a's category before the
    # override — without weighting, 1 accept vs 2 reject would still be a
    # minority-accept acceptance rate.
    session.add(ReviewSignal(finding_id=finding_a.id, repository_id=repository.id, signal_type="reject", reaction_source="reaction"))
    session.add(ReviewSignal(finding_id=finding_a.id, repository_id=repository.id, signal_type="reject", reaction_source="reaction"))
    session.commit()

    conflict = session.get(ConflictVerdict, conflict.id)
    apply_human_override(session, conflict, repository.id, choice="left", patch_override=None)

    from datetime import datetime, timedelta, timezone

    counts = _category_signal_counts(session, repository.id, datetime.now(timezone.utc) - timedelta(days=1))

    # 3.0 (weighted override accept) vs 2.0 (two plain-weight rejects) ->
    # acceptance rate tips toward "accept" despite being outnumbered 1-to-2
    # on raw event count.
    assert counts["SECURITY"].acceptance_rate > 0.5
    assert counts["SECURITY"].event_count == 3
    session.close()
