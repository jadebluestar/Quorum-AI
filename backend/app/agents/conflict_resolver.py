from dataclasses import dataclass, field

from app.agents.base import FindingsObject
from app.agents.prompts import (
    CONFLICT_DEFEND_SYSTEM_PROMPT,
    CONFLICT_JUDGE_SYSTEM_PROMPT,
    CONFLICT_REBUT_SYSTEM_PROMPT,
    build_conflict_defend_prompt,
    build_conflict_judge_prompt,
    build_conflict_rebut_prompt,
)
from app.core.llm_client import LLMClient

ESCALATION_CONFIDENCE_THRESHOLD = 0.5


def _normalize_winning_agent(raw: str | None, finding_a: FindingsObject, finding_b: FindingsObject) -> str | None:
    """The judge prompt (CONFLICT_JUDGE_SYSTEM_PROMPT) asks for the literal
    agent_name it was given (e.g. "security"), but a real model observed
    against a live PR sometimes echoes the "Finding A"/"Finding B" label
    from the prompt's own section headers instead ("A", "B", "Finding A",
    ...) — every fully-mocked test up to this point only ever supplied
    already-correct agent names, so this never surfaced until a real LLM
    was in the loop. Both downstream consumers (app/agents/tasks.py,
    app/orchestrator/graph.py's _losing_conflict_indices) do a plain
    `== finding_a.agent_name` check, so normalizing once here — rather
    than duplicating this logic at both call sites — keeps that comparison
    correct regardless of which form the judge used. An unrecognized value
    normalizes to None (no clear winner), the same safe/no-op outcome as
    the judge genuinely declining to pick a side.
    """
    if raw is None:
        return None

    normalized = raw.strip().lower()
    if normalized == finding_a.agent_name.lower() or normalized in ("a", "finding a"):
        return finding_a.agent_name
    if normalized == finding_b.agent_name.lower() or normalized in ("b", "finding b"):
        return finding_b.agent_name
    return None


@dataclass
class ConflictVerdictResult:
    winning_agent: str | None
    confidence: float
    trade_off_summary: str
    conditions: str | None
    escalate_to_human: bool
    combined_suggestion: str | None
    debate_log: list[dict] = field(default_factory=list)


@dataclass
class ResolvedConflict:
    """Pairs a resolved verdict back to the finding indices (into
    AgentState.findings) it was computed from — DB ids don't exist yet at
    this point in the pipeline (see app/orchestrator/graph.py), those get
    assigned once app/agents/tasks.py persists the Finding rows."""

    finding_a_index: int
    finding_b_index: int
    verdict: ConflictVerdictResult


class ConflictResolver:
    """3-turn debate (Weekend 10): Turn 1 each side defends its own finding,
    Turn 2 each side rebuts the other's defense, Turn 3 an impartial judge
    call produces the final verdict. One LLM call per turn (not per side) —
    each turn's prompt asks for both sides' statements in a single JSON
    response, keeping this at 3 calls per conflict rather than 5+.
    """

    def __init__(self, llm_client: LLMClient | None = None):
        # Injectable for the same reason as every other agent: tests supply
        # a stub instead of needing a real OPENAI_API_KEY.
        self.llm_client = llm_client

    async def resolve(self, finding_a: FindingsObject, finding_b: FindingsObject) -> ConflictVerdictResult:
        self.llm_client = self.llm_client or LLMClient()

        turn1 = await self.llm_client.complete_json(
            CONFLICT_DEFEND_SYSTEM_PROMPT, build_conflict_defend_prompt(finding_a, finding_b)
        )
        turn2 = await self.llm_client.complete_json(
            CONFLICT_REBUT_SYSTEM_PROMPT, build_conflict_rebut_prompt(finding_a, finding_b, turn1)
        )
        turn3 = await self.llm_client.complete_json(
            CONFLICT_JUDGE_SYSTEM_PROMPT, build_conflict_judge_prompt(finding_a, finding_b, turn1, turn2)
        )

        confidence = float(turn3.get("confidence", 0.0))
        # The judge's own escalate_to_human is honored, but a low-confidence
        # verdict is escalated regardless of what it claims — see TASKS.md
        # W10: "confidence <0.5 -> escalate_to_human=true" is enforced here,
        # not left to the judge's discretion.
        escalate_to_human = confidence < ESCALATION_CONFIDENCE_THRESHOLD or bool(turn3.get("escalate_to_human", False))

        return ConflictVerdictResult(
            winning_agent=_normalize_winning_agent(turn3.get("winning_agent"), finding_a, finding_b),
            confidence=confidence,
            trade_off_summary=turn3.get("trade_off_summary", ""),
            conditions=turn3.get("conditions"),
            escalate_to_human=escalate_to_human,
            combined_suggestion=turn3.get("combined_suggestion"),
            debate_log=[turn1, turn2, turn3],
        )


def debate_failure_verdict() -> ConflictVerdictResult:
    """Deterministic fallback (audit fix) for when resolve() itself raises
    — an LLM call failing outright, or a judge response so malformed
    (non-numeric confidence, non-dict turn payload, ...) that field
    extraction throws. The caller (app/orchestrator/graph.py's
    _conflict_resolution_node) used to just log and drop the pair
    entirely: both findings would then post as ordinary "active" findings
    with no ConflictVerdict row at all — silently discarding the one
    signal a maintainer most needs (two agents disagreed here). Escalating
    instead keeps the "fail toward a human" guarantee that already applies
    to a low-confidence *verdict* consistent for a *missing* verdict too.
    confidence=0.0 is honest, not a guess — no debate actually happened.
    """
    return ConflictVerdictResult(
        winning_agent=None,
        confidence=0.0,
        trade_off_summary="Automated conflict resolution failed (LLM error or an unreadable response) — escalated for manual review.",
        conditions=None,
        escalate_to_human=True,
        combined_suggestion=None,
        debate_log=[],
    )
