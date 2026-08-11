import pytest

from app.agents.base import FindingsObject
from app.agents.conflict_resolver import ConflictResolver, debate_failure_verdict


class ScriptedLLMClient:
    """Returns each of `responses` in order, one per call — models the
    3-turn debate's 3 sequential complete_json() calls (defend/rebut/judge).
    """

    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        self.calls.append((system_prompt, user_prompt))
        return self.responses.pop(0)


def _finding(agent_name: str, category: str, title: str, description: str) -> FindingsObject:
    return FindingsObject(
        agent_name=agent_name,
        category=category,
        severity="medium",
        confidence=0.6,
        file_path="app.py",
        line_start=10,
        line_end=10,
        title=title,
        description=description,
    )


# --- 5 hand-crafted conflict scenarios ---------------------------------

SCENARIO_1_SECURITY_WINS = {
    "finding_a": _finding("security", "SECURITY", "Sensitive data cached in plaintext", "Caching user PII here risks exposure if the cache is compromised."),
    "finding_b": _finding("performance", "PERFORMANCE", "Cache this expensive lookup", "This lookup runs on every request; caching would cut latency significantly."),
    "turn3": {
        "winning_agent": "security",
        "confidence": 0.85,
        "trade_off_summary": "Data exposure risk outweighs the latency win.",
        "conditions": "Cache a hashed/anonymized key instead of raw PII.",
        "escalate_to_human": False,
        "combined_suggestion": "Cache a non-reversible derived key, not the raw sensitive value.",
    },
}

SCENARIO_2_SECURITY_WINS = {
    "finding_a": _finding("security", "SECURITY", "Keep defensive null check", "This null check prevents a crash an attacker could trigger deliberately."),
    "finding_b": _finding("bug", "BUG", "Redundant null check", "This value can never be None given the caller, so the check is dead code."),
    "turn3": {
        "winning_agent": "security",
        "confidence": 0.75,
        "trade_off_summary": "The invariant assumed by finding B isn't guaranteed at every call site.",
        "conditions": None,
        "escalate_to_human": False,
        "combined_suggestion": "Keep the check; add a comment explaining why it's load-bearing.",
    },
}

SCENARIO_3_COMBINED_TRADEOFF = {
    "finding_a": _finding("performance", "PERFORMANCE", "Keep this inlined for hot-path speed", "Extracting a function here adds call overhead in a hot loop."),
    "finding_b": _finding("quality", "QUALITY", "Extract into a smaller function", "This block is doing too much and hurts readability."),
    "turn3": {
        "winning_agent": None,
        "confidence": 0.55,
        "trade_off_summary": "Readability and hot-path speed are both legitimate concerns here.",
        "conditions": "Only inline if profiling shows this loop is actually hot; otherwise extract.",
        "escalate_to_human": False,
        "combined_suggestion": "Extract the function, but mark it for inlining review if profiling flags it later.",
    },
}

SCENARIO_4_BUG_WINS = {
    "finding_a": _finding("bug", "BUG", "Dead code, should be deleted", "This function is never called anywhere in the codebase."),
    "finding_b": _finding("test_coverage", "TEST", "Missing test for this function", "This changed function has no corresponding test."),
    "turn3": {
        "winning_agent": "bug",
        "confidence": 0.8,
        "trade_off_summary": "Testing dead code is moot if it should be removed instead.",
        "conditions": None,
        "escalate_to_human": False,
        "combined_suggestion": "Delete the function; if it's actually still needed, add the test instead.",
    },
}

SCENARIO_5_ESCALATED = {
    "finding_a": _finding("security", "SECURITY", "Encrypt this field at rest", "This field contains sensitive data and should be encrypted."),
    "finding_b": _finding("performance", "PERFORMANCE", "Encryption here adds unacceptable latency", "This is a hot path with a strict SLA; encryption overhead may violate it."),
    "turn3": {
        "winning_agent": None,
        "confidence": 0.3,
        "trade_off_summary": "Both the security requirement and the latency constraint are hard requirements here.",
        "conditions": None,
        "escalate_to_human": True,
        "combined_suggestion": None,
    },
}

SCENARIOS = [
    SCENARIO_1_SECURITY_WINS,
    SCENARIO_2_SECURITY_WINS,
    SCENARIO_3_COMBINED_TRADEOFF,
    SCENARIO_4_BUG_WINS,
    SCENARIO_5_ESCALATED,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_conflict_resolver_runs_three_turns_and_produces_a_verdict(scenario):
    stub = ScriptedLLMClient(
        [
            {"finding_a_defense": "...", "finding_b_defense": "..."},
            {"finding_a_rebuttal": "...", "finding_b_rebuttal": "..."},
            scenario["turn3"],
        ]
    )
    resolver = ConflictResolver(llm_client=stub)

    verdict = await resolver.resolve(scenario["finding_a"], scenario["finding_b"])

    assert len(stub.calls) == 3
    assert len(verdict.debate_log) == 3
    assert verdict.winning_agent == scenario["turn3"]["winning_agent"]
    assert verdict.trade_off_summary == scenario["turn3"]["trade_off_summary"]


@pytest.mark.asyncio
async def test_low_confidence_verdict_is_escalated_even_if_judge_says_no():
    stub = ScriptedLLMClient(
        [
            {"finding_a_defense": "...", "finding_b_defense": "..."},
            {"finding_a_rebuttal": "...", "finding_b_rebuttal": "..."},
            {
                "winning_agent": "security",
                "confidence": 0.4,  # below the 0.5 threshold
                "trade_off_summary": "Leaning security but not confident.",
                "conditions": None,
                "escalate_to_human": False,  # judge itself says no escalation
                "combined_suggestion": None,
            },
        ]
    )
    resolver = ConflictResolver(llm_client=stub)

    verdict = await resolver.resolve(
        _finding("security", "SECURITY", "a", "a"), _finding("performance", "PERFORMANCE", "b", "b")
    )

    assert verdict.confidence == 0.4
    assert verdict.escalate_to_human is True, "confidence < 0.5 must force escalation regardless of the judge's own flag"


@pytest.mark.asyncio
async def test_high_confidence_verdict_is_not_escalated():
    stub = ScriptedLLMClient(
        [
            {"finding_a_defense": "...", "finding_b_defense": "..."},
            {"finding_a_rebuttal": "...", "finding_b_rebuttal": "..."},
            {
                "winning_agent": "security",
                "confidence": 0.9,
                "trade_off_summary": "Clear-cut.",
                "conditions": None,
                "escalate_to_human": False,
                "combined_suggestion": None,
            },
        ]
    )
    resolver = ConflictResolver(llm_client=stub)

    verdict = await resolver.resolve(
        _finding("security", "SECURITY", "a", "a"), _finding("performance", "PERFORMANCE", "b", "b")
    )

    assert verdict.escalate_to_human is False


@pytest.mark.asyncio
async def test_debate_prompts_thread_earlier_turns_forward():
    stub = ScriptedLLMClient(
        [
            {"finding_a_defense": "defense-a-unique-marker", "finding_b_defense": "defense-b-unique-marker"},
            {"finding_a_rebuttal": "rebuttal-a-unique-marker", "finding_b_rebuttal": "rebuttal-b-unique-marker"},
            {
                "winning_agent": "security",
                "confidence": 0.8,
                "trade_off_summary": "t",
                "conditions": None,
                "escalate_to_human": False,
                "combined_suggestion": None,
            },
        ]
    )
    resolver = ConflictResolver(llm_client=stub)

    await resolver.resolve(_finding("security", "SECURITY", "a", "a"), _finding("performance", "PERFORMANCE", "b", "b"))

    _, rebut_prompt = stub.calls[1]
    _, judge_prompt = stub.calls[2]
    assert "defense-a-unique-marker" in rebut_prompt
    assert "defense-b-unique-marker" in rebut_prompt
    assert "rebuttal-a-unique-marker" in judge_prompt
    assert "rebuttal-b-unique-marker" in judge_prompt


# --- winning_agent normalization -----------------------------------------
# A live model (observed against a real OpenRouter-served PR review, not
# something the scripted-response tests above could ever catch) sometimes
# echoes the judge prompt's own "Finding A"/"Finding B" section labels
# instead of the literal agent_name it was asked for. Every consumer of
# ConflictVerdictResult.winning_agent does a plain `== finding_a.agent_name`
# check, so this has to resolve to one of finding_a.agent_name,
# finding_b.agent_name, or None before it leaves the resolver.


async def _resolve_with_winning_agent_raw(raw_winning_agent, finding_a=None, finding_b=None):
    finding_a = finding_a or _finding("quality", "QUALITY", "a", "a")
    finding_b = finding_b or _finding("security", "SECURITY", "b", "b")
    stub = ScriptedLLMClient(
        [
            {"finding_a_defense": "...", "finding_b_defense": "..."},
            {"finding_a_rebuttal": "...", "finding_b_rebuttal": "..."},
            {
                "winning_agent": raw_winning_agent,
                "confidence": 0.9,
                "trade_off_summary": "t",
                "conditions": None,
                "escalate_to_human": False,
                "combined_suggestion": None,
            },
        ]
    )
    resolver = ConflictResolver(llm_client=stub)
    return await resolver.resolve(finding_a, finding_b)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["A", "a", "Finding A", "finding a"])
async def test_positional_a_label_normalizes_to_finding_a_agent_name(raw):
    verdict = await _resolve_with_winning_agent_raw(raw)
    assert verdict.winning_agent == "quality"


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["B", "b", "Finding B", "finding b"])
async def test_positional_b_label_normalizes_to_finding_b_agent_name(raw):
    verdict = await _resolve_with_winning_agent_raw(raw)
    assert verdict.winning_agent == "security"


@pytest.mark.asyncio
async def test_exact_agent_name_passes_through_unchanged():
    verdict = await _resolve_with_winning_agent_raw("security")
    assert verdict.winning_agent == "security"


@pytest.mark.asyncio
async def test_agent_name_wrong_case_normalizes_correctly():
    verdict = await _resolve_with_winning_agent_raw("SECURITY")
    assert verdict.winning_agent == "security"


@pytest.mark.asyncio
async def test_unrecognized_winning_agent_normalizes_to_none():
    verdict = await _resolve_with_winning_agent_raw("the better one")
    assert verdict.winning_agent is None


@pytest.mark.asyncio
async def test_none_winning_agent_stays_none():
    verdict = await _resolve_with_winning_agent_raw(None)
    assert verdict.winning_agent is None


@pytest.mark.asyncio
async def test_normalized_winning_agent_correctly_marks_the_loser_end_to_end():
    """The actual bug this normalization fixes: app/agents/tasks.py marks
    the loser via `verdict.winning_agent == finding_a_row.agent_name`. A
    raw "Finding A" from the judge previously failed that comparison
    against the real agent_name "quality" no matter which finding it
    meant, silently corrupting the loser-marking for roughly half of all
    conflicts (any time A, not B, was the intended winner)."""
    finding_a = _finding("quality", "QUALITY", "a", "a")
    finding_b = _finding("security", "SECURITY", "b", "b")
    verdict = await _resolve_with_winning_agent_raw("Finding A", finding_a, finding_b)

    # Mirrors the real comparison in app/agents/tasks.py / app/orchestrator/graph.py.
    loser_is_b = verdict.winning_agent == finding_a.agent_name
    assert loser_is_b, "Finding A won -> finding_b should be marked as the loser"


def test_debate_failure_verdict_always_escalates_with_zero_confidence():
    verdict = debate_failure_verdict()

    assert verdict.escalate_to_human is True
    assert verdict.confidence == 0.0
    assert verdict.winning_agent is None
    assert verdict.combined_suggestion is None
    assert verdict.debate_log == []
    assert verdict.trade_off_summary != ""
