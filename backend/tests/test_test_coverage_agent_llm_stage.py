import pytest

from app.agents.test_coverage_agent import TestCoverageAgent

# A changed function with no matching test name, so the static-first filter
# lets the LLM stage run.
SOURCE_CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    return sum(i.price for i in items)\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [1],
    "patch_text": "",
    "ast_annotations": [{"name": "compute_total", "language": "python", "start_line": 10, "end_line": 11, "source": "..."}],
}

# Clean: a well-tested function, no assertion issues — static-first filter
# should skip the LLM stage entirely.
TESTED_CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    return sum(i.price for i in items)\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [1],
    "patch_text": "",
    "ast_annotations": [{"name": "compute_total", "language": "python", "start_line": 10, "end_line": 11, "source": "..."}],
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
                    "severity": "low",
                    "confidence": 0.5,
                    "file_path": "billing.py",
                    "line_start": 10,
                    "line_end": 11,
                    "title": "Consider a happy-path and empty-list test",
                    "description": "No test in this PR references compute_total.",
                    "reasoning": "New aggregation logic without a corresponding test.",
                }
            ]
        }
    )
    agent = TestCoverageAgent(llm_client=stub, known_test_names=frozenset({"test_unrelated"}))
    monkeypatch.setattr("app.agents.test_coverage_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.test_coverage_agent.set_cached_response", lambda key, value: None)

    findings = await agent.analyze(SOURCE_CONTEXT)

    by_title = {f.title: f for f in findings}
    assert "untested changed function" in by_title
    assert "Consider a happy-path and empty-list test" in by_title
    llm_finding = by_title["Consider a happy-path and empty-list test"]
    assert llm_finding.impact_score is not None

    system_prompt, user_prompt = stub.calls[0]
    assert "test" in system_prompt.lower()
    assert "compute_total" in user_prompt


@pytest.mark.asyncio
async def test_analyze_skips_llm_call_when_function_is_tested():
    stub = StubLLMClient({"findings": [{"title": "should never be seen"}]})
    agent = TestCoverageAgent(llm_client=stub, known_test_names=frozenset({"test_compute_total_sums_prices"}))

    findings = await agent.analyze(TESTED_CONTEXT)

    assert findings == []
    assert stub.calls == []
