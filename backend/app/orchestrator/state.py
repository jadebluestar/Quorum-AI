import operator
from typing import Annotated, TypedDict

from app.agents.base import FindingsObject
from app.agents.conflict_resolver import ResolvedConflict
from app.services.conflict_detection import ConflictPair
from app.services.synthesis import SynthesisResult


def _merge_dicts(left: dict, right: dict) -> dict:
    """Reducer for per_agent_seconds/stage_seconds: each contributing node
    writes exactly one distinct key, so a plain union never collides."""
    return {**left, **right}


class AgentState(TypedDict):
    """LangGraph state threaded through the Orchestrator (Weekend 9). One
    instance covers a whole PR (all of its context chunks), not a single
    chunk — each agent node internally loops over every context (splitting
    oversized ones via token_budget) the same way the pre-Orchestrator
    Celery task did.
    """

    contexts: list[dict]
    known_test_names: frozenset[str]
    category_weights: dict[str, float]
    # Weekend 13's Learning Agent-adapted per-category floor (falls back to
    # "low"/no filtering for any category without an entry) — read here,
    # never written; see app/agents/learning_agent.py for the nightly update.
    severity_thresholds: dict[str, str]
    findings: Annotated[list[FindingsObject], operator.add]
    conflicts: list[ConflictPair]
    per_agent_seconds: Annotated[dict[str, float], _merge_dicts]
    # conflict_detection/conflict_resolution/synthesis each write their own
    # key (Weekend 12) — used for the per-stage latency budgets in
    # ARCHITECTURE.md §5k (conflict<25s, synthesis<10s).
    stage_seconds: Annotated[dict[str, float], _merge_dicts]
    # Populated only by the conditional conflict_resolution node (Weekend
    # 10) — no reducer needed since exactly one node ever writes this.
    resolved_conflicts: list[ResolvedConflict]
    # Populated by the final synthesis node (Weekend 11) — again a single
    # writer, no reducer needed.
    synthesis_result: SynthesisResult | None
