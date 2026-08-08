import pytest

from app.agents.performance_agent import PerformanceAgentV0
from app.services.perf_ast_visitor import PerfIssue

# Clean on its own (no nested loops, no ORM calls, low complexity), so the
# static-first filter would otherwise skip the LLM stage entirely — tests
# that need the LLM stage to run monkeypatch in a fake static hit.
CONTEXT = {
    "file_path": "views.py",
    "surrounding_context": "def get_order(order_id):\n    return Order.objects.get(id=order_id)\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [{"name": "get_order", "language": "python", "start_line": 1, "end_line": 2, "source": "..."}],
}


class StubLLMClient:
    def __init__(self, response: dict):
        self.response = response
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        self.calls.append((system_prompt, user_prompt))
        return self.response


@pytest.mark.asyncio
async def test_analyze_includes_static_and_llm_findings(monkeypatch):
    stub = StubLLMClient(
        {
            "findings": [
                {
                    "severity": "medium",
                    "confidence": 0.7,
                    "file_path": "views.py",
                    "line_start": 2,
                    "line_end": 2,
                    "title": "Missing select_related",
                    "description": "This query could be optimized with select_related if called in a loop elsewhere.",
                    "suggested_diff": "-    return Order.objects.get(id=order_id)\n+    return Order.objects.select_related('customer').get(id=order_id)",
                    "reasoning": "Accessing related fields later would trigger extra queries.",
                }
            ]
        }
    )
    agent = PerformanceAgentV0(llm_client=stub)
    monkeypatch.setattr(
        agent, "_perf_issues", lambda context: [PerfIssue(kind="n_plus_one_query", line=2, message="stubbed")]
    )
    monkeypatch.setattr("app.agents.performance_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.performance_agent.set_cached_response", lambda key, value: None)

    findings = await agent.analyze(CONTEXT)

    by_title = {f.title: f for f in findings}
    assert "n plus one query" in by_title
    assert "Missing select_related" in by_title
    llm_finding = by_title["Missing select_related"]
    assert llm_finding.impact_score is not None
    assert llm_finding.reasoning is not None

    system_prompt, user_prompt = stub.calls[0]
    assert "performance" in system_prompt.lower()
    assert "get_order" in user_prompt


@pytest.mark.asyncio
async def test_analyze_skips_llm_call_when_static_stage_finds_nothing():
    stub = StubLLMClient({"findings": [{"title": "should never be seen"}]})
    agent = PerformanceAgentV0(llm_client=stub)
    # No monkeypatch: this snippet has no flaggable pattern (single ORM
    # call, not inside a loop; trivially low complexity).

    findings = await agent.analyze(CONTEXT)

    assert findings == []
    assert stub.calls == []
