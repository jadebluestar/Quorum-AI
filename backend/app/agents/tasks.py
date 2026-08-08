import asyncio
import time
import uuid
from datetime import datetime, timezone

from app.core.celery_app import celery_app
from app.core.embeddings import embed_text
from app.core.github_client import GithubClient
from app.core.logging_config import get_logger
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, RepositoryPreferences, ReviewJob
from app.orchestrator.graph import Orchestrator
from app.services.github_poster import post_review
from app.services.pytest_collector import collect_test_functions_across_contexts
from app.services.synthesis import DEFAULT_CATEGORY_WEIGHTS
from app.services.test_file_detector import is_test_file

logger = get_logger("quorum.tasks")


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

        orchestrator_result = await Orchestrator().run(
            contexts,
            known_test_names=known_test_names,
            category_weights=category_weights,
            severity_thresholds=severity_thresholds,
        )
        all_findings = orchestrator_result["findings"]
        conflicts = orchestrator_result["conflicts"]
        resolved_conflicts = orchestrator_result["resolved_conflicts"]
        synthesis_result = orchestrator_result["synthesis_result"]
        per_agent_seconds = orchestrator_result["per_agent_seconds"]
        stage_seconds = orchestrator_result["stage_seconds"]
        agent_seconds = time.monotonic() - agent_start
        # The 5 agent nodes run in parallel, so wall-clock time for that
        # stage is bounded by the slowest one, not their sum — this is
        # what the "agents<50s" budget (ARCHITECTURE.md §5k) means.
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
                embedding=embed_text(f"{f.title}. {f.description}"),
            )
            for f in all_findings
        ]
        session.add_all(finding_rows)
        session.flush()

        # ConflictVerdict rows need real Finding ids, so this can only
        # happen after the flush above — finding_rows and all_findings
        # share the same order/indices, which is how ResolvedConflict's
        # finding_a_index/finding_b_index (assigned back in the Orchestrator,
        # before any DB id existed) line up with actual rows here.
        for resolved in resolved_conflicts:
            finding_a_row = finding_rows[resolved.finding_a_index]
            finding_b_row = finding_rows[resolved.finding_b_index]
            verdict = resolved.verdict

            if verdict.escalate_to_human:
                finding_a_row.status = "escalated"
                finding_b_row.status = "escalated"
            elif verdict.winning_agent:
                losing_row = finding_b_row if verdict.winning_agent == finding_a_row.agent_name else finding_a_row
                losing_row.status = "superseded"
            # else: a resolved-but-no-clear-winner verdict (e.g. a combined
            # suggestion) leaves both findings "active" — neither is wrong.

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

        # Synthesis (Weekend 11): the losing side of each duplicate group
        # is marked "merged" (its content is redundant with the surviving
        # "primary" finding, kept in the DB for audit but not posted).
        for group in synthesis_result.duplicate_groups:
            for duplicate_index in group.duplicate_indices:
                finding_rows[duplicate_index].status = "merged"
        # A finding that cleared dedup/conflicts but didn't meet this repo's
        # (preferences-adapted) severity floor for its category is marked
        # "below_threshold" rather than left "active" — otherwise the
        # dashboard would keep showing it as a current issue even though
        # the repo's own preferences said not to surface it, making
        # Preferences look like it has no effect (post-launch fix).
        for below_threshold_index in synthesis_result.below_threshold_indices:
            finding_rows[below_threshold_index].status = "below_threshold"
        session.flush()

        # What actually gets posted: Synthesis's posting_order is already
        # deduped, ranked by severity/impact, and category-weighted; it also
        # excludes conflict-losers (see Orchestrator._losing_conflict_indices).
        # github_poster.py's own MAX_FINDINGS_PER_REVIEW=20 slice then takes
        # the best 20 of this properly-ordered list, not an arbitrary 20.
        findings_to_post = [finding_rows[i] for i in synthesis_result.posting_order]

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
    except Exception as exc:
        session.rollback()
        review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
        if review_job is not None:
            review_job.status = "failed"
            review_job.error_message = str(exc)[:2000]
            session.commit()
        logger.exception("review_pipeline_task_failed", review_job_id=review_job_id)
    finally:
        session.close()
        await github.aclose()
