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
