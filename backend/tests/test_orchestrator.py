import pytest

from app.agents.base import FindingsObject
from app.agents.conflict_resolver import ConflictVerdictResult
from app.orchestrator.graph import Orchestrator

CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    return sum(i.price for i in items)\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [],
}


def _stub_finding(agent_name: str, category: str, line: int, title: str) -> FindingsObject:
    return FindingsObject(
        agent_name=agent_name,
        category=category,
        severity="medium",
        confidence=0.6,
        file_path="billing.py",
        line_start=line,
        line_end=line,
        title=title,
        description=title,
    )


def _make_stub_agent(agent_name: str, category: str, line: int, title: str):
    class StubAgent:
        def __init__(self, *args, **kwargs):
            pass

        async def analyze(self, context, change_intent=None):
            return [_stub_finding(agent_name, category, line, title)]

    StubAgent.agent_name = agent_name
    return StubAgent


class StubConflictResolver:
    """Stands in for the real ConflictResolver so these tests never attempt
    a real LLM call (no OPENAI_API_KEY in this environment) — the
    3-turn-debate logic itself is covered by tests/test_conflict_resolver.py.
    """

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def resolve(self, finding_a, finding_b):
        return ConflictVerdictResult(
            winning_agent=finding_a.agent_name,
            confidence=0.8,
            trade_off_summary="stub verdict",
            conditions=None,
            escalate_to_human=False,
            combined_suggestion=None,
            debate_log=[{"turn": 1}, {"turn": 2}, {"turn": 3}],
        )


@pytest.mark.asyncio
async def test_orchestrator_runs_all_five_agents_in_parallel_and_merges_findings(monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", _make_stub_agent("bug", "BUG", 1, "bug finding"))
    monkeypatch.setattr(
        "app.orchestrator.graph.SecurityAgentV0", _make_stub_agent("security", "SECURITY", 1, "security finding")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.PerformanceAgentV0",
        _make_stub_agent("performance", "PERFORMANCE", 100, "performance finding"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.CodeQualityAgent", _make_stub_agent("quality", "QUALITY", 100, "quality finding")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", _make_stub_agent("test_coverage", "TEST", 200, "test finding")
    )

    orchestrator = Orchestrator()
    result = await orchestrator.run([CONTEXT])

    agent_names = {f.agent_name for f in result["findings"]}
    assert agent_names == {"bug", "security", "performance", "quality", "test_coverage"}
    assert set(result["per_agent_seconds"].keys()) == agent_names


@pytest.mark.asyncio
async def test_orchestrator_conflict_detection_runs_after_all_agents_complete(monkeypatch):
    # bug and security findings share a line (spatially overlapping) and
    # talk about unrelated things (semantically distant) -> a conflict;
    # the other three agents' findings are far away, so no conflicts there.
    monkeypatch.setattr(
        "app.orchestrator.graph.BugAgentV0",
        _make_stub_agent("bug", "BUG", 1, "Off-by-one error in the loop bound"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.SecurityAgentV0",
        _make_stub_agent("security", "SECURITY", 1, "Hardcoded AWS access key detected"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.PerformanceAgentV0", _make_stub_agent("performance", "PERFORMANCE", 500, "unrelated")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.CodeQualityAgent", _make_stub_agent("quality", "QUALITY", 600, "unrelated")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", _make_stub_agent("test_coverage", "TEST", 700, "unrelated")
    )
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)

    orchestrator = Orchestrator()
    result = await orchestrator.run([CONTEXT])

    assert len(result["conflicts"]) == 1
    conflict = result["conflicts"][0]
    matched_agents = {result["findings"][conflict.finding_a_index].agent_name, result["findings"][conflict.finding_b_index].agent_name}
    assert matched_agents == {"bug", "security"}


@pytest.mark.asyncio
async def test_orchestrator_resolves_conflicts_when_present(monkeypatch):
    monkeypatch.setattr(
        "app.orchestrator.graph.BugAgentV0",
        _make_stub_agent("bug", "BUG", 1, "Off-by-one error in the loop bound"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.SecurityAgentV0",
        _make_stub_agent("security", "SECURITY", 1, "Hardcoded AWS access key detected"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.PerformanceAgentV0", _make_stub_agent("performance", "PERFORMANCE", 500, "unrelated")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.CodeQualityAgent", _make_stub_agent("quality", "QUALITY", 600, "unrelated")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", _make_stub_agent("test_coverage", "TEST", 700, "unrelated")
    )
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)

    orchestrator = Orchestrator()
    result = await orchestrator.run([CONTEXT])

    assert len(result["resolved_conflicts"]) == 1
    resolved = result["resolved_conflicts"][0]
    assert resolved.verdict.trade_off_summary == "stub verdict"
    assert resolved.verdict.escalate_to_human is False


class ExplodingConflictResolver:
    """A resolver whose resolve() always raises — simulates an LLM call
    failing outright or a judge response too malformed to parse (e.g.
    non-numeric confidence)."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def resolve(self, finding_a, finding_b):
        raise RuntimeError("LLM call failed")


@pytest.mark.asyncio
async def test_orchestrator_escalates_a_conflict_instead_of_dropping_it_when_resolution_raises(monkeypatch):
    # Audit fix: a debate that fails outright must not silently vanish —
    # both findings previously ended up posted as ordinary "active"
    # findings with no ConflictVerdict row and no visible sign a conflict
    # was ever detected. It should escalate to a human instead.
    monkeypatch.setattr(
        "app.orchestrator.graph.BugAgentV0",
        _make_stub_agent("bug", "BUG", 1, "Off-by-one error in the loop bound"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.SecurityAgentV0",
        _make_stub_agent("security", "SECURITY", 1, "Hardcoded AWS access key detected"),
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.PerformanceAgentV0", _make_stub_agent("performance", "PERFORMANCE", 500, "unrelated")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.CodeQualityAgent", _make_stub_agent("quality", "QUALITY", 600, "unrelated")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", _make_stub_agent("test_coverage", "TEST", 700, "unrelated")
    )
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", ExplodingConflictResolver)

    orchestrator = Orchestrator()
    result = await orchestrator.run([CONTEXT])

    assert len(result["resolved_conflicts"]) == 1, "the pair must still appear, not be dropped"
    resolved = result["resolved_conflicts"][0]
    assert resolved.verdict.escalate_to_human is True
    assert resolved.verdict.confidence == 0.0
    assert resolved.verdict.winning_agent is None
    assert resolved.verdict.debate_log == []
    assert "escalated for manual review" in resolved.verdict.trade_off_summary.lower()


@pytest.mark.asyncio
async def test_orchestrator_skips_resolution_node_when_no_conflicts(monkeypatch):
    # all 5 findings far apart -> no spatial overlap -> no conflicts -> the
    # conditional edge should route straight to END without ever
    # instantiating ConflictResolver.
    def _boom(*args, **kwargs):
        raise AssertionError("ConflictResolver should not be constructed when there are no conflicts")

    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", _make_stub_agent("bug", "BUG", 1, "bug finding"))
    monkeypatch.setattr(
        "app.orchestrator.graph.SecurityAgentV0", _make_stub_agent("security", "SECURITY", 100, "security finding")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.PerformanceAgentV0", _make_stub_agent("performance", "PERFORMANCE", 200, "perf finding")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.CodeQualityAgent", _make_stub_agent("quality", "QUALITY", 300, "quality finding")
    )
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", _make_stub_agent("test_coverage", "TEST", 400, "test finding")
    )
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", _boom)

    orchestrator = Orchestrator()
    result = await orchestrator.run([CONTEXT])

    assert result["conflicts"] == []
    assert result["resolved_conflicts"] == []


@pytest.mark.asyncio
async def test_orchestrator_collapses_near_duplicate_findings_before_pairing_conflicts(monkeypatch):
    """Reproduces a real bug found via live testing: two near-duplicate
    quality findings (same location, near-identical wording) cross-paired
    against two near-duplicate test_coverage findings produced 4 separate
    "conflicts" — and 4 separate 3-turn LLM debates — for what a person
    would recognize as one real disagreement. Deduplication (Synthesis)
    used to run *after* conflict detection, so it never got a chance to
    collapse the near-duplicates first. This should now produce exactly 1
    conflict: the primary of each side's duplicate group."""

    class TwoQualityFindingsAgent:
        agent_name = "quality"

        def __init__(self, *args, **kwargs):
            pass

        async def analyze(self, context, change_intent=None):
            return [
                FindingsObject(
                    agent_name="quality", category="QUALITY", severity="high", confidence=0.7,
                    file_path="app.py", line_start=231, line_end=231,
                    title="Syntax error", description="Unclosed bracket near this line.",
                    impact_score=3.0,
                ),
                FindingsObject(
                    agent_name="quality", category="QUALITY", severity="critical", confidence=0.8,
                    file_path="app.py", line_start=231, line_end=231,
                    title="Syntax error", description="Unclosed bracket near this line.",
                    impact_score=5.0,
                ),
            ]

    class TwoTestCoverageFindingsAgent:
        agent_name = "test_coverage"

        def __init__(self, *args, **kwargs):
            pass

        async def analyze(self, context, change_intent=None):
            return [
                FindingsObject(
                    agent_name="test_coverage", category="TEST", severity="medium", confidence=0.6,
                    file_path="app.py", line_start=229, line_end=233,
                    title="Untested changed function", description="scan_upload has no test coverage.",
                    impact_score=2.0,
                ),
                FindingsObject(
                    agent_name="test_coverage", category="TEST", severity="high", confidence=0.7,
                    file_path="app.py", line_start=229, line_end=233,
                    title="Untested changed function", description="scan_upload has no test coverage.",
                    impact_score=3.0,
                ),
            ]

    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", _make_stub_agent("bug", "BUG", 1, "unrelated"))
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", _make_stub_agent("security", "SECURITY", 1, "unrelated"))
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", _make_stub_agent("performance", "PERFORMANCE", 1, "unrelated"))
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", TwoQualityFindingsAgent)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", TwoTestCoverageFindingsAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)

    orchestrator = Orchestrator()
    result = await orchestrator.run([CONTEXT])

    assert len(result["conflicts"]) == 1, (
        f"expected 1 conflict (primary vs primary), got {len(result['conflicts'])} — "
        "near-duplicates weren't collapsed before pairing"
    )
    conflict = result["conflicts"][0]
    winning_quality = result["findings"][conflict.finding_a_index]
    winning_test = result["findings"][conflict.finding_b_index]
    assert {winning_quality.category, winning_test.category} == {"QUALITY", "TEST"}
    # the higher-impact finding on each side is the "primary" that should
    # have survived to be the conflict candidate
    assert winning_quality.impact_score == 5.0
    assert winning_test.impact_score == 3.0
    # all 4 quality/test_coverage findings (plus 1 each from the 3 other
    # stub agents) are still present in the full findings list for
    # persistence — this fix only changes which pairs get debated
    assert len(result["findings"]) == 7
    assert sum(1 for f in result["findings"] if f.category == "QUALITY") == 2
    assert sum(1 for f in result["findings"] if f.category == "TEST") == 2
