import logging
import time
from typing import Callable

from langgraph.graph import END, START, StateGraph

from app.agents.base import BaseAgent
from app.agents.bug_agent import BugAgentV0
from app.agents.conflict_resolver import ConflictResolver, ResolvedConflict, debate_failure_verdict
from app.agents.performance_agent import PerformanceAgentV0
from app.agents.quality_agent import CodeQualityAgent
from app.agents.security_agent import SecurityAgentV0
from app.agents.test_coverage_agent import TestCoverageAgent
from app.orchestrator.state import AgentState
from app.services.conflict_detection import detect_conflicts
from app.services.synthesis import DEFAULT_CATEGORY_WEIGHTS, find_duplicate_groups, synthesize
from app.services.token_budget import split_context_by_function

logger = logging.getLogger("quorum.orchestrator")

AgentFactory = Callable[[AgentState], BaseAgent]


def _make_agent_node(agent_factory: AgentFactory):
    """Wraps one specialist agent as a LangGraph node: loop over every
    context (splitting oversized ones the same way the pre-Orchestrator
    Celery task did), run analyze() per sub-context, and report both the
    findings and this agent's own elapsed time — mirrors the old
    `_timed_analyze` helper, just per-node instead of per-call.

    Weekend 12 hardening: a single sub-context raising (a bug in one
    agent, a static tool crashing on unusual input, ...) used to fail the
    *entire* graph invocation — LangGraph propagates a node exception out
    of `ainvoke()` — which meant one agent's bug failed the whole review
    job even though the other four agents succeeded. Each sub-context's
    `analyze()` call is now isolated: a failure is logged and contributes
    no findings for that chunk, rather than aborting the job.
    """

    async def node(state: AgentState) -> dict:
        agent = agent_factory(state)
        name = getattr(agent, "agent_name", agent.__class__.__name__)
        start = time.monotonic()
        findings = []
        change_intent = state.get("change_intent")
        # Draft Detector (post-launch): resuming from a draft's cached
        # static pass runs only run_llm_stage() over the cached pairs —
        # the static tools already ran while this PR was still a draft
        # (app.agents.tasks.run_draft_static_pass), so nothing here
        # re-chunks `state["contexts"]` or calls analyze() from scratch.
        cached_pairs = (state.get("cached_llm_pairs") or {}).get(name)
        try:
            if cached_pairs is not None:
                for pair in cached_pairs:
                    try:
                        findings.extend(
                            await agent.run_llm_stage(pair["context"], pair["llm_payload"], change_intent)
                        )
                    except Exception:
                        logger.exception(
                            "agent raised during run_llm_stage(), skipping this cached chunk",
                            extra={"agent_name": name, "file_path": pair["context"].get("file_path")},
                        )
            else:
                for context in state["contexts"]:
                    for sub_context in split_context_by_function(context):
                        try:
                            findings.extend(await agent.analyze(sub_context, change_intent))
                        except Exception:
                            logger.exception(
                                "agent raised during analyze(), skipping this chunk",
                                extra={"agent_name": name, "file_path": sub_context.get("file_path")},
                            )
        finally:
            if getattr(agent, "llm_client", None) is not None:
                await agent.llm_client.aclose()
            if getattr(agent, "nvd_client", None) is not None:
                await agent.nvd_client.aclose()
        elapsed = time.monotonic() - start
        return {"findings": findings, "per_agent_seconds": {name: elapsed}}

    return node


async def _conflict_detection_node(state: AgentState) -> dict:
    """Fan-in node: runs once, after all 5 agent nodes complete, over the
    PR's complete findings list — conflict detection needs that full
    picture, not a per-chunk view (see ARCHITECTURE.md §5h).

    Audit fix: near-duplicate findings (two agents/passes independently
    describing the same underlying issue in similar words — Synthesis's
    own dedup criteria, reused here as a pre-pass via find_duplicate_groups)
    are excluded from *pairing*, keeping only each group's single primary
    representative as a conflict candidate. Without this, two near-dup
    findings on one side cross-paired against two near-dup findings on the
    other produce N*M redundant "conflicts" — and N*M separate 3-turn LLM
    debates — for what's really one disagreement (observed live: 4
    debates, 12 LLM calls, for a single quality-vs-test_coverage
    disagreement duplicated 2x on each side). Every finding is still
    returned untouched for persistence and Synthesis's own later dedup
    pass — only which *pairs* reach the debate stage changes.
    """
    start = time.monotonic()
    findings = state["findings"]
    duplicate_indices = {i for group in find_duplicate_groups(findings) for i in group.duplicate_indices}
    conflicts = [
        pair
        for pair in detect_conflicts(findings)
        if pair.finding_a_index not in duplicate_indices and pair.finding_b_index not in duplicate_indices
    ]
    return {"conflicts": conflicts, "stage_seconds": {"conflict_detection": time.monotonic() - start}}


def _route_after_conflict_detection(state: AgentState) -> str:
    """Conditional edge (Weekend 10): the 3-turn debate is an LLM-cost
    real cost, so it only runs when conflict_detection actually found
    something to resolve."""
    return "conflict_resolution" if state["conflicts"] else "synthesis"


async def _conflict_resolution_node(state: AgentState) -> dict:
    """Runs the 3-turn debate (app/agents/conflict_resolver.py) for every
    candidate conflict pair. Only reached when state["conflicts"] is
    non-empty (see _route_after_conflict_detection). One pair's debate
    failing (LLM error, bad judge JSON, ...) is logged and escalated to a
    human via debate_failure_verdict() rather than silently dropped — a
    dropped pair used to post both findings as ordinary "active" findings
    with no ConflictVerdict row at all, losing the one signal that
    mattered most (two agents disagreed here) with only a backend log
    line as evidence. One pair's failure is still isolated from the rest.
    """
    start = time.monotonic()
    resolver = ConflictResolver()
    resolved: list[ResolvedConflict] = []
    try:
        for pair in state["conflicts"]:
            finding_a = state["findings"][pair.finding_a_index]
            finding_b = state["findings"][pair.finding_b_index]
            try:
                verdict = await resolver.resolve(finding_a, finding_b)
            except Exception:
                logger.exception(
                    "conflict resolution raised, escalating this pair to a human instead of dropping it",
                    extra={"finding_a_index": pair.finding_a_index, "finding_b_index": pair.finding_b_index},
                )
                verdict = debate_failure_verdict()
            resolved.append(
                ResolvedConflict(finding_a_index=pair.finding_a_index, finding_b_index=pair.finding_b_index, verdict=verdict)
            )
    finally:
        if resolver.llm_client is not None:
            await resolver.llm_client.aclose()
    return {"resolved_conflicts": resolved, "stage_seconds": {"conflict_resolution": time.monotonic() - start}}


def _losing_conflict_indices(state: AgentState) -> set[int]:
    """Indices into state["findings"] that lost a resolved conflict with a
    clear winner — Synthesis (Weekend 11) excludes these from posting the
    same way it excludes dedup'd findings, even though conflict resolution
    and dedup are independent passes over the same findings list."""
    losing_indices: set[int] = set()
    for resolved in state["resolved_conflicts"]:
        if not resolved.verdict.winning_agent:
            continue
        finding_a = state["findings"][resolved.finding_a_index]
        losing_index = (
            resolved.finding_b_index if resolved.verdict.winning_agent == finding_a.agent_name else resolved.finding_a_index
        )
        losing_indices.add(losing_index)
    return losing_indices


async def _synthesis_node(state: AgentState) -> dict:
    """Final node (Weekend 11): dedup near-identical findings, rank by
    severity/impact, apply repository category-weight preferences, and
    exclude conflict-losers — see app/services/synthesis.py."""
    start = time.monotonic()
    result = synthesize(
        state["findings"],
        category_weights=state["category_weights"],
        excluded_indices=_losing_conflict_indices(state),
        severity_thresholds=state.get("severity_thresholds"),
    )
    return {"synthesis_result": result, "stage_seconds": {"synthesis": time.monotonic() - start}}


AGENT_NODE_FACTORIES: dict[str, AgentFactory] = {
    "bug": lambda state: BugAgentV0(),
    "security": lambda state: SecurityAgentV0(),
    "performance": lambda state: PerformanceAgentV0(),
    "quality": lambda state: CodeQualityAgent(),
    "test_coverage": lambda state: TestCoverageAgent(known_test_names=state["known_test_names"]),
}


def build_orchestrator_graph():
    graph = StateGraph(AgentState)

    for node_name, factory in AGENT_NODE_FACTORIES.items():
        graph.add_node(node_name, _make_agent_node(factory))
        graph.add_edge(START, node_name)
        graph.add_edge(node_name, "conflict_detection")

    graph.add_node("conflict_detection", _conflict_detection_node)
    graph.add_node("conflict_resolution", _conflict_resolution_node)
    graph.add_node("synthesis", _synthesis_node)
    graph.add_conditional_edges(
        "conflict_detection",
        _route_after_conflict_detection,
        {"conflict_resolution": "conflict_resolution", "synthesis": "synthesis"},
    )
    graph.add_edge("conflict_resolution", "synthesis")
    graph.add_edge("synthesis", END)

    return graph.compile()


class Orchestrator:
    """LangGraph-based replacement for the ad-hoc asyncio.gather loop
    app/agents/tasks.py used through Weekend 8: all 5 specialist agents run
    as parallel graph nodes, fanning in to a conflict-detection node once
    every agent has processed every context in the PR, which conditionally
    routes to a conflict-resolution node (Weekend 10) only when it actually
    found something to resolve, before a final synthesis node (Weekend 11:
    dedup, ranking, preference-weighting) that always runs.
    """

    def __init__(self):
        self._graph = build_orchestrator_graph()

    async def run(
        self,
        contexts: list[dict],
        known_test_names: frozenset[str] = frozenset(),
        category_weights: dict[str, float] | None = None,
        severity_thresholds: dict[str, str] | None = None,
        cached_llm_pairs: dict[str, list[dict]] | None = None,
        change_intent: str | None = None,
    ) -> AgentState:
        return await self._graph.ainvoke(
            {
                "contexts": contexts,
                "known_test_names": known_test_names,
                "cached_llm_pairs": cached_llm_pairs,
                "change_intent": change_intent,
                "category_weights": category_weights or DEFAULT_CATEGORY_WEIGHTS,
                "severity_thresholds": severity_thresholds or {},
                "findings": [],
                "conflicts": [],
                "per_agent_seconds": {},
                "stage_seconds": {},
                "resolved_conflicts": [],
                "synthesis_result": None,
            }
        )
