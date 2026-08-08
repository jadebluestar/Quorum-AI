import pytest

from app.agents.quality_agent import CodeQualityAgent

# Clean on its own, so the static-first filter would otherwise skip the LLM
# stage — tests needing the LLM stage to run monkeypatch in a fake static hit.
CONTEXT = {
    "file_path": "sample.py",
    "surrounding_context": "def add(a, b):\n    return a + b\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [{"name": "add", "language": "python", "start_line": 1, "end_line": 2, "source": "..."}],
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
                    "confidence": 0.6,
                    "file_path": "sample.py",
                    "line_start": 1,
                    "line_end": 2,
                    "title": "Consider extracting shared helper",
                    "description": "This logic duplicates a pattern elsewhere.",
                    "reasoning": "Similar computation appears in another function.",
                }
            ]
        }
    )
    agent = CodeQualityAgent(llm_client=stub)
    monkeypatch.setattr(agent, "_pylint_results", lambda context: [
        {"type": "warning", "symbol": "unused-variable", "message": "stub", "line": 1, "endLine": 1}
    ])
    monkeypatch.setattr("app.agents.quality_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.quality_agent.set_cached_response", lambda key, value: None)

    findings = await agent.analyze(CONTEXT)

    by_title = {f.title: f for f in findings}
    assert "unused-variable" in by_title
    assert "Consider extracting shared helper" in by_title
    llm_finding = by_title["Consider extracting shared helper"]
    assert llm_finding.impact_score is not None
    assert llm_finding.reasoning is not None

    system_prompt, user_prompt = stub.calls[0]
    assert "quality" in system_prompt.lower()
    assert "add" in user_prompt


@pytest.mark.asyncio
async def test_analyze_skips_llm_call_when_static_stage_finds_nothing():
    stub = StubLLMClient({"findings": [{"title": "should never be seen"}]})
    agent = CodeQualityAgent(llm_client=stub)
    # No monkeypatch: CONTEXT's snippet is clean — no pylint/jscpd/SOLID hit.

    findings = await agent.analyze(CONTEXT)

    assert findings == []
    assert stub.calls == []
