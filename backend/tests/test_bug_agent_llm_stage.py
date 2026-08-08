import pytest

from app.agents.bug_agent import BugAgentV0


class StubLLMClient:
    """Stands in for a real LLMClient so this test exercises BugAgentV0's
    LLM-stage plumbing (prompt building, response parsing) without an
    OPENAI_API_KEY or network access.
    """

    def __init__(self, response: dict):
        self.response = response
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        self.calls.append((system_prompt, user_prompt))
        return self.response


CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    total = 0\n    return total\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [{"name": "compute_total", "language": "python", "start_line": 1, "end_line": 3, "source": "..."}],
}

# The static-first filter (Weekend 4) skips the LLM call when Semgrep finds
# nothing, and CONTEXT's snippet is clean — so these tests, which exercise
# the LLM-stage prompt/parsing plumbing rather than the filter itself, stub
# out a non-empty static finding to make sure the LLM stage actually runs.
FAKE_SEMGREP_FINDING = [
    {
        "check_id": "python.lang.security.fake-rule",
        "start": {"line": 1},
        "end": {"line": 1},
        "extra": {"severity": "WARNING", "message": "stubbed static finding"},
    }
]


@pytest.mark.asyncio
async def test_analyze_parses_llm_findings(monkeypatch):
    stub = StubLLMClient(
        {
            "findings": [
                {
                    "severity": "high",
                    "confidence": 0.8,
                    "file_path": "billing.py",
                    "line_start": 2,
                    "line_end": 2,
                    "title": "Off-by-one in total calculation",
                    "description": "total is never incremented by item price.",
                    "suggested_diff": "-    total = 0\n+    total = sum(i.price for i in items)",
                    "reasoning": "The loop body is missing an accumulation step.",
                }
            ]
        }
    )
    agent = BugAgentV0(llm_client=stub)
    monkeypatch.setattr(agent, "_semgrep_results", lambda context: FAKE_SEMGREP_FINDING)
    monkeypatch.setattr("app.agents.bug_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.bug_agent.set_cached_response", lambda key, value: None)

    findings = await agent.analyze(CONTEXT)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.agent_name == "bug"
    assert finding.category == "BUG"
    assert finding.severity == "high"
    assert finding.confidence == 0.8
    assert finding.file_path == "billing.py"
    assert finding.line_start == 2
    assert finding.suggested_diff is not None
    assert finding.reasoning is not None

    # the prompt actually included the static findings + context, not just
    # a placeholder
    system_prompt, user_prompt = stub.calls[0]
    assert "Semgrep" in system_prompt or "static-analysis" in system_prompt
    assert "compute_total" in user_prompt


@pytest.mark.asyncio
async def test_analyze_returns_empty_list_when_llm_finds_nothing(monkeypatch):
    stub = StubLLMClient({"findings": []})
    agent = BugAgentV0(llm_client=stub)
    monkeypatch.setattr(agent, "_semgrep_results", lambda context: FAKE_SEMGREP_FINDING)
    monkeypatch.setattr("app.agents.bug_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.bug_agent.set_cached_response", lambda key, value: None)

    findings = await agent.analyze(CONTEXT)

    assert findings == []
    assert len(stub.calls) == 1  # the LLM was actually called, just found nothing


@pytest.mark.asyncio
async def test_analyze_skips_llm_call_when_static_stage_finds_nothing():
    """Static-first filter (Weekend 4 cost control): a clean static pass
    should never even reach the LLM stage."""
    stub = StubLLMClient({"findings": [{"title": "should never be seen"}]})
    agent = BugAgentV0(llm_client=stub)
    # No monkeypatch on _semgrep_results: this real snippet is clean, so the
    # real (isolated-venv) Semgrep run reports zero findings here.

    findings = await agent.analyze(CONTEXT)

    assert findings == []
    assert stub.calls == []
