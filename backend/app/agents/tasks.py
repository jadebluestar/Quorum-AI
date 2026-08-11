import asyncio
import time
import uuid
from datetime import datetime, timezone

from app.agents.bug_agent import BugAgentV0
from app.agents.context_oracle import ContextOracle
from app.agents.performance_agent import PerformanceAgentV0
from app.agents.quality_agent import CodeQualityAgent
from app.agents.security_agent import SecurityAgentV0
from app.agents.test_coverage_agent import TestCoverageAgent
from app.core.celery_app import celery_app
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, RepositoryPreferences, ReviewJob
from app.orchestrator.graph import Orchestrator
from app.services.draft_cache import delete_draft_pipeline, load_draft_pipeline, store_draft_pipeline
from app.services.github_poster import post_review
from app.services.ingestion import ingest_pull_request
from app.services.patch_validation import is_plausible_patch
from app.services.pytest_collector import collect_test_functions_across_contexts
from app.services.synthesis import DEFAULT_CATEGORY_WEIGHTS
from app.services.test_file_detector import is_test_file
from app.services.token_budget import split_context_by_function

logger = get_logger("quorum.tasks")


def _open_duplicate_key(finding: Finding) -> tuple[str, str, str, int]:
    return (finding.file_path, finding.category, finding.title, finding.line_start)


def _filter_open_duplicates(session, review_job: ReviewJob, findings: list[Finding]) -> list[Finding]:
    """A finding that's identical (same file/category/title/line) to one
    already posted on an earlier push for this same PR, and never
    resolved/merged/dismissed since, would otherwise get re-posted as a
    brand new comment on every subsequent push — e.g. a dependency
    vulnerability that simply hasn't been addressed yet gets re-flagged
    at the same import line on every commit, burying the PR in
    near-identical comments. Filtered-out findings stay in the DB as
    "active" (the dashboard should still count them) but are excluded
    from what gets posted to GitHub — the earlier review_job's comment
    for the same finding is still sitting on the PR and still open.
    """
    if not findings:
        return findings

    still_open = (
        session.query(Finding)
        .join(ReviewJob, Finding.review_job_id == ReviewJob.id)
        .filter(
            ReviewJob.repository_id == review_job.repository_id,
            ReviewJob.pr_number == review_job.pr_number,
            ReviewJob.id != review_job.id,
            Finding.status == "active",
            Finding.github_comment_id.isnot(None),
        )
        .all()
    )
    open_keys = {_open_duplicate_key(f) for f in still_open}

    return [f for f in findings if _open_duplicate_key(f) not in open_keys]


async def _extract_change_intent(review_job) -> str | None:
    """Context Oracle (post-launch): one LLM call per review — not per
    agent, not per chunk — using whatever title/description ingestion
    already captured on this job (app/services/ingestion.py). See
    app/agents/context_oracle.py and prompts.py's apply_change_intent()
    for how the result reaches every specialist agent's system prompt.
    """
    oracle = ContextOracle()
    try:
        return await oracle.extract_change_intent(review_job.pr_title, review_job.pr_description)
    finally:
        if oracle.llm_client is not None:
            await oracle.llm_client.aclose()


@celery_app.task(name="app.agents.run_review_pipeline")
def run_review_pipeline(review_job_id: str, contexts: list[dict], raw_diff: str) -> None:
    """Celery entry point: the Orchestrator (Weekend 9, a LangGraph
    StateGraph — see app/orchestrator/graph.py) runs every specialist agent
    in parallel over the PR's context chunks, findings are persisted, a
    batched GitHub review is posted, and the job is marked completed. Runs
    the async pipeline to completion via asyncio.run since Celery tasks
    themselves are synchronous.
    """
    asyncio.run(_run_review_pipeline(review_job_id, contexts, raw_diff))


async def _run_review_pipeline(review_job_id: str, contexts: list[dict], raw_diff: str) -> None:
    session = SessionLocal()
    github = GithubClient()
    task_start = time.monotonic()

    try:
        review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
        if review_job is None:
            logger.error("review job not found", review_job_id=review_job_id)
            return

        repository = session.get(Repository, review_job.repository_id)

        review_job.status = "running"
        session.commit()

        agent_start = time.monotonic()
        # Computed once per job (not per chunk): every specialist agent is a
        # plain per-context BaseAgent, but TestCoverageAgent needs PR-wide
        # visibility (which functions elsewhere in this PR have a matching
        # test) to flag untested functions, so that lookup is precomputed
        # here and handed to it as a frozen set — see TestCoverageAgent's
        # docstring in app/agents/test_coverage_agent.py.
        known_test_names = frozenset(collect_test_functions_across_contexts(contexts, is_test_file))
        preferences = (
            session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none()
        )
        category_weights = preferences.category_weights if preferences else DEFAULT_CATEGORY_WEIGHTS
        severity_thresholds = preferences.severity_thresholds if preferences else None
        change_intent = await _extract_change_intent(review_job)

        orchestrator_result = await Orchestrator().run(
            contexts,
            known_test_names=known_test_names,
            category_weights=category_weights,
            severity_thresholds=severity_thresholds,
            change_intent=change_intent,
        )
        agent_seconds = time.monotonic() - agent_start
        await _persist_and_post(
            review_job, repository, orchestrator_result, raw_diff, session, github,
            agent_seconds=agent_seconds, task_start=task_start,
        )
    except Exception as exc:
        _mark_job_failed(session, review_job_id, exc)
        logger.exception("review_pipeline_task_failed", review_job_id=review_job_id)
    finally:
        session.close()
        await github.aclose()


# --- Draft Detector (post-launch) -------------------------------------------
#
# GitHub PRs opened as (or converted to) a draft skip the LLM stage entirely
# until the author marks them "ready for review": app/routers/webhook.py
# routes a draft opened/synchronize event to run_draft_static_pass below
# instead of the full run_review_pipeline, and a ready_for_review event to
# run_llm_stage_from_draft_cache. Neither an LLM call nor a GitHub post ever
# happens while a PR is a draft — only deterministic static tools (Bandit,
# Semgrep, pylint, radon, jscpd, pytest --collect-only) and the free NVD CVE
# lookup run, and their output is cached in Redis (app/services/draft_cache.py)
# for the ready-for-review task to resume from without recomputing it.

_DRAFT_AGENT_FACTORIES = {
    "bug": lambda known_test_names: BugAgentV0(),
    "security": lambda known_test_names: SecurityAgentV0(),
    "performance": lambda known_test_names: PerformanceAgentV0(),
    "quality": lambda known_test_names: CodeQualityAgent(),
    "test_coverage": lambda known_test_names: TestCoverageAgent(known_test_names=known_test_names),
}


@celery_app.task(name="app.agents.run_draft_static_pass")
def run_draft_static_pass(review_job_id: str, contexts: list[dict], raw_diff: str) -> None:
    """Celery entry point for a draft PR (opened as a draft, or pushed to
    while still a draft): every agent's static-only stage
    (run_draft_stage()) runs now and is cached; no LLM call happens and
    nothing is posted to GitHub. The job is marked "draft" — see
    run_llm_stage_from_draft_cache for what resumes it.
    """
    asyncio.run(_run_draft_static_pass(review_job_id, contexts, raw_diff))


async def _run_draft_static_pass(review_job_id: str, contexts: list[dict], raw_diff: str) -> None:
    session = SessionLocal()
    agents: dict[str, object] = {}

    try:
        review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
        if review_job is None:
            logger.error("review job not found", review_job_id=review_job_id)
            return

        known_test_names = frozenset(collect_test_functions_across_contexts(contexts, is_test_file))
        agents = {name: factory(known_test_names) for name, factory in _DRAFT_AGENT_FACTORIES.items()}

        per_agent: dict[str, list[dict]] = {}
        draft_finding_count = 0
        for name, agent in agents.items():
            pairs = []
            for context in contexts:
                for sub_context in split_context_by_function(context):
                    try:
                        result = await agent.run_draft_stage(sub_context)
                    except Exception:
                        logger.exception(
                            "agent raised during run_draft_stage(), skipping this chunk",
                            extra={"agent_name": name, "file_path": sub_context.get("file_path")},
                        )
                        continue
                    draft_finding_count += len(result.findings)
                    if result.llm_needed:
                        pairs.append({"context": sub_context, "llm_payload": result.llm_payload})
            per_agent[name] = pairs

        stored = store_draft_pipeline(review_job_id, raw_diff=raw_diff, per_agent=per_agent)
        if stored:
            review_job.status = "draft"
        else:
            # Redis is unreachable — there's nothing to resume from later,
            # so don't silently strand this job in a "draft" state a
            # ready_for_review event could never advance past.
            review_job.status = "failed"
            review_job.error_message = "Draft static pass completed but caching the results failed (Redis unavailable)."
        session.commit()
        logger.info(
            "draft_static_pass_completed",
            review_job_id=review_job_id,
            finding_count=draft_finding_count,
            llm_pending_count=sum(len(pairs) for pairs in per_agent.values()),
            cached=stored,
        )
    except Exception as exc:
        _mark_job_failed(session, review_job_id, exc)
        logger.exception("draft_static_pass_failed", review_job_id=review_job_id)
    finally:
        for agent in agents.values():
            if getattr(agent, "llm_client", None) is not None:
                await agent.llm_client.aclose()
            if getattr(agent, "nvd_client", None) is not None:
                await agent.nvd_client.aclose()
        session.close()


@celery_app.task(name="app.agents.run_llm_stage_from_draft_cache")
def run_llm_stage_from_draft_cache(review_job_id: str) -> None:
    """Celery entry point fired when a draft PR is marked ready for review:
    runs only each agent's LLM stage (run_llm_stage()), fed by the static
    findings cached in run_draft_static_pass instead of recomputing them —
    this is the "instant feedback" half, and the only part of the review
    that costs an LLM call. Conflict detection, resolution, and synthesis
    then run exactly as they would for a normal PR (Orchestrator's graph
    doesn't change — see _make_agent_node's branch on cached_llm_pairs).
    """
    asyncio.run(_run_llm_stage_from_draft_cache(review_job_id))


async def _run_llm_stage_from_draft_cache(review_job_id: str) -> None:
    session = SessionLocal()
    github = GithubClient()
    task_start = time.monotonic()

    try:
        review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
        if review_job is None:
            logger.error("review job not found", review_job_id=review_job_id)
            return
        repository = session.get(Repository, review_job.repository_id)

        cached = load_draft_pipeline(review_job_id)
        if cached is None:
            # Cache expired, was never written (a Redis outage during the
            # draft pass), or this job was somehow never actually a draft —
            # fall back to a full cold-start run rather than fail outright.
            logger.warning(
                "no cached draft pipeline found, falling back to a full run", review_job_id=review_job_id
            )
            await _fallback_full_pipeline(review_job, repository, session, github, task_start)
            return

        review_job.status = "running"
        session.commit()

        agent_start = time.monotonic()
        preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none()
        category_weights = preferences.category_weights if preferences else DEFAULT_CATEGORY_WEIGHTS
        severity_thresholds = preferences.severity_thresholds if preferences else None
        # First LLM call for this PR happens right here (the draft pass
        # itself never calls an LLM) — same as the cold-start path.
        change_intent = await _extract_change_intent(review_job)

        orchestrator_result = await Orchestrator().run(
            contexts=[],
            category_weights=category_weights,
            severity_thresholds=severity_thresholds,
            cached_llm_pairs=cached["per_agent"],
            change_intent=change_intent,
        )
        agent_seconds = time.monotonic() - agent_start
        await _persist_and_post(
            review_job, repository, orchestrator_result, cached["raw_diff"], session, github,
            agent_seconds=agent_seconds, task_start=task_start,
        )
        delete_draft_pipeline(review_job_id)
    except Exception as exc:
        _mark_job_failed(session, review_job_id, exc)
        logger.exception("draft_ready_for_review_task_failed", review_job_id=review_job_id)
    finally:
        session.close()
        await github.aclose()


async def _fallback_full_pipeline(review_job, repository, session, github, task_start: float) -> None:
    """Draft Detector fallback: re-ingest and run the normal full pipeline
    from scratch, the same as if this PR had never been a draft. Reuses
    the already-open session/github/review_job rather than dispatching a
    fresh Celery task, since we're already inside one."""
    _, contexts, raw_diff = await ingest_pull_request(
        github, session,
        owner=repository.owner, repo=repository.name,
        github_repo_id=repository.github_repo_id, webhook_secret=repository.webhook_secret,
        pr_number=review_job.pr_number,
    )
    review_job.status = "running"
    session.commit()

    agent_start = time.monotonic()
    known_test_names = frozenset(collect_test_functions_across_contexts(contexts, is_test_file))
    preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none()
    category_weights = preferences.category_weights if preferences else DEFAULT_CATEGORY_WEIGHTS
    severity_thresholds = preferences.severity_thresholds if preferences else None
    change_intent = await _extract_change_intent(review_job)

    orchestrator_result = await Orchestrator().run(
        contexts, known_test_names=known_test_names,
        category_weights=category_weights, severity_thresholds=severity_thresholds,
        change_intent=change_intent,
    )
    agent_seconds = time.monotonic() - agent_start
    await _persist_and_post(
        review_job, repository, orchestrator_result, raw_diff, session, github,
        agent_seconds=agent_seconds, task_start=task_start,
    )


def _mark_job_failed(session, review_job_id: str, exc: Exception) -> None:
    session.rollback()
    review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
    if review_job is not None:
        review_job.status = "failed"
        review_job.error_message = str(exc)[:2000]
        session.commit()


async def _persist_and_post(
    review_job, repository, orchestrator_result, raw_diff, session, github, *, agent_seconds: float, task_start: float
) -> None:
    """Shared tail of the review pipeline: persist findings/conflicts, mark
    statuses, post to GitHub, and mark the job completed. Used by both the
    cold-start pipeline (_run_review_pipeline) and the Draft Detector's
    resume-from-cache pipeline (_run_llm_stage_from_draft_cache /
    _fallback_full_pipeline) so this logic exists exactly once. Does not
    set the job to "running" or handle exceptions — callers own that
    around their own additional pre-work (ingestion vs. cache loading).
    """
    review_job_id = str(review_job.id)
    all_findings = orchestrator_result["findings"]
    conflicts = orchestrator_result["conflicts"]
    resolved_conflicts = orchestrator_result["resolved_conflicts"]
    synthesis_result = orchestrator_result["synthesis_result"]
    per_agent_seconds = orchestrator_result["per_agent_seconds"]
    stage_seconds = orchestrator_result["stage_seconds"]
    # The 5 agent nodes run in parallel, so wall-clock time for that stage
    # is bounded by the slowest one, not their sum — this is what the
    # "agents<50s" budget (ARCHITECTURE.md §5k) means.
    agents_wall_seconds = max(per_agent_seconds.values(), default=0.0)
    conflict_seconds = stage_seconds.get("conflict_detection", 0.0) + stage_seconds.get("conflict_resolution", 0.0)
    synthesis_seconds = stage_seconds.get("synthesis", 0.0)

    logger.info(
        "stage_completed",
        review_job_id=review_job_id,
        stage="agents",
        duration_ms=round(agents_wall_seconds * 1000),
        finding_count=len(all_findings),
    )
    logger.info(
        "stage_completed",
        review_job_id=review_job_id,
        stage="conflict",
        duration_ms=round(conflict_seconds * 1000),
        finding_count=len(conflicts),
    )
    logger.info(
        "stage_completed",
        review_job_id=review_job_id,
        stage="synthesis",
        duration_ms=round(synthesis_seconds * 1000),
        finding_count=len(synthesis_result.posting_order),
    )

    finding_rows = [
        Finding(
            review_job_id=review_job.id,
            agent_name=f.agent_name,
            category=f.category,
            severity=f.severity,
            confidence=f.confidence,
            cvss_score=f.cvss_score,
            cwe_id=f.cwe_id,
            impact_score=f.impact_score,
            complexity_score=f.complexity_score,
            file_path=f.file_path,
            line_start=f.line_start,
            line_end=f.line_end,
            title=f.title,
            description=f.description,
            suggested_diff=f.suggested_diff,
            reasoning=f.reasoning,
        )
        for f in all_findings
    ]
    session.add_all(finding_rows)
    session.flush()

    # ConflictVerdict rows need real Finding ids, so this can only happen
    # after the flush above — finding_rows and all_findings share the same
    # order/indices, which is how ResolvedConflict's finding_a_index/
    # finding_b_index (assigned back in the Orchestrator, before any DB id
    # existed) line up with actual rows here.
    for resolved in resolved_conflicts:
        finding_a_row = finding_rows[resolved.finding_a_index]
        finding_b_row = finding_rows[resolved.finding_b_index]
        verdict = resolved.verdict

        if verdict.escalate_to_human:
            finding_a_row.status = "escalated"
            finding_b_row.status = "escalated"
            surviving_rows = [finding_a_row, finding_b_row]
        elif verdict.winning_agent:
            losing_row = finding_b_row if verdict.winning_agent == finding_a_row.agent_name else finding_a_row
            winning_row = finding_a_row if losing_row is finding_b_row else finding_b_row
            losing_row.status = "superseded"
            surviving_rows = [winning_row]
        else:
            # a resolved-but-no-clear-winner verdict (e.g. a combined
            # suggestion) leaves both findings "active" — neither is wrong.
            surviving_rows = [finding_a_row, finding_b_row]

        # The debate's own adjudicated patch (post-launch "Nitrous"
        # upgrade) is a battle-tested fix — the Rebut turn scrutinized it,
        # and the Judge may have picked the *other* side's patch or merged
        # both — strictly better than whichever side's own solo
        # suggested_diff was proposed before the debate even started. It
        # replaces that on whichever finding(s) actually survive to be
        # posted; github_poster.py already renders Finding.suggested_diff
        # as a GitHub ```suggestion``` block, so no posting-side change is
        # needed beyond setting this field.
        # Audit fix: an LLM-composed combined_suggestion gets posted
        # verbatim inside a GitHub ```suggestion``` block — a garbled or
        # truncated one (unbalanced brackets, an embedded ``` marker that
        # would break the surrounding fence) is worse than no suggestion
        # at all, so an implausible one is discarded rather than applied;
        # the finding still posts, just without a one-click fix.
        if verdict.combined_suggestion and is_plausible_patch(verdict.combined_suggestion):
            for row in surviving_rows:
                row.suggested_diff = verdict.combined_suggestion
        elif verdict.combined_suggestion:
            logger.warning(
                "debate produced an implausible combined_suggestion, not applying it",
                review_job_id=str(review_job.id),
            )

        session.add(
            ConflictVerdict(
                review_job_id=review_job.id,
                finding_a_id=finding_a_row.id,
                finding_b_id=finding_b_row.id,
                winning_agent=verdict.winning_agent,
                confidence=verdict.confidence,
                trade_off_summary=verdict.trade_off_summary,
                conditions=verdict.conditions,
                escalate_to_human=verdict.escalate_to_human,
                combined_suggestion=verdict.combined_suggestion,
                debate_log=verdict.debate_log,
            )
        )

    # Synthesis (Weekend 11): the losing side of each duplicate group is
    # marked "merged" (its content is redundant with the surviving
    # "primary" finding, kept in the DB for audit but not posted).
    for group in synthesis_result.duplicate_groups:
        for duplicate_index in group.duplicate_indices:
            finding_rows[duplicate_index].status = "merged"
    # A finding that cleared dedup/conflicts but didn't meet this repo's
    # (preferences-adapted) severity floor for its category is marked
    # "below_threshold" rather than left "active" — otherwise the
    # dashboard would keep showing it as a current issue even though the
    # repo's own preferences said not to surface it (post-launch fix).
    for below_threshold_index in synthesis_result.below_threshold_indices:
        finding_rows[below_threshold_index].status = "below_threshold"

    # Commit before posting to GitHub, not after (audit fix): posting is a
    # real, externally-visible side effect that can't be rolled back. The
    # previous ordering flushed-but-didn't-commit these rows, called
    # GitHub, and committed only at the very end — so any failure between
    # a successful GitHub post and that final commit (a DB hiccup, pool
    # exhaustion) rolled back the *entire* Finding/ConflictVerdict batch,
    # leaving a live, visible GitHub review with zero record of it ever
    # existing in the DB. Committing here means the worst a later failure
    # can do is leave github_comment_id unlinked and the job's own status
    # stuck at "running" instead of "completed" — a narrower, already
    # partially-mitigated gap (see _link_comment_ids' own docstring),
    # never a vanished review.
    session.commit()

    # What actually gets posted: Synthesis's posting_order is already
    # deduped, ranked by severity/impact, and category-weighted; it also
    # excludes conflict-losers (see Orchestrator._losing_conflict_indices).
    # github_poster.py's own MAX_FINDINGS_PER_REVIEW=20 slice then takes
    # the best 20 of this properly-ordered list, not an arbitrary 20.
    findings_to_post = [finding_rows[i] for i in synthesis_result.posting_order]
    findings_to_post = _filter_open_duplicates(session, review_job, findings_to_post)

    posting_start = time.monotonic()
    if findings_to_post:
        await post_review(
            github,
            owner=repository.owner,
            repo=repository.name,
            pr_number=review_job.pr_number,
            commit_sha=review_job.head_sha,
            raw_diff=raw_diff,
            findings=findings_to_post,
        )
    posting_seconds = time.monotonic() - posting_start
    logger.info(
        "stage_completed",
        review_job_id=review_job_id,
        stage="posting",
        duration_ms=round(posting_seconds * 1000),
        finding_count=len(findings_to_post),
    )

    latency_breakdown = dict(review_job.latency_breakdown or {})
    latency_breakdown.update(
        {
            "agent_seconds": round(agent_seconds, 3),
            "agents_wall_seconds": round(agents_wall_seconds, 3),
            "per_agent_seconds": {name: round(seconds, 3) for name, seconds in per_agent_seconds.items()},
            "conflict_seconds": round(conflict_seconds, 3),
            "synthesis_seconds": round(synthesis_seconds, 3),
            "conflict_count": len(conflicts),
            "escalated_conflict_count": sum(1 for rc in resolved_conflicts if rc.verdict.escalate_to_human),
            "duplicate_count": sum(len(g.duplicate_indices) for g in synthesis_result.duplicate_groups),
            "posted_finding_count": len(findings_to_post),
            "posting_seconds": round(posting_seconds, 3),
            "total_seconds": round(time.monotonic() - task_start, 3),
        }
    )

    review_job.status = "completed"
    review_job.completed_at = datetime.now(timezone.utc)
    review_job.latency_breakdown = latency_breakdown
    session.commit()
    logger.info(
        "review_job_completed",
        review_job_id=review_job_id,
        stage="complete",
        duration_ms=round(latency_breakdown["total_seconds"] * 1000),
        finding_count=len(finding_rows),
        posted_finding_count=len(findings_to_post),
    )
