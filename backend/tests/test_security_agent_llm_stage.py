import pytest

from app.agents.security_agent import SecurityAgentV0

# Clean by itself so the static-first filter would otherwise skip the LLM
# stage entirely; individual tests monkeypatch in a fake Bandit/secret hit
# to force the LLM stage to actually run, same pattern as
# test_bug_agent_llm_stage.py.
CONTEXT = {
    "file_path": "auth.py",
    "surrounding_context": "def check_password(password, expected):\n    return password == expected\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [{"name": "check_password", "language": "python", "start_line": 1, "end_line": 2, "source": "..."}],
}

FAKE_BANDIT_RESULT = [
    {
        "test_id": "B999",
        "test_name": "fake_rule",
        "issue_severity": "MEDIUM",
        "issue_confidence": "HIGH",
        "issue_text": "stubbed bandit finding",
        "line_number": 2,
        "issue_cwe": {"id": 327},
    }
]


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
                    "severity": "high",
                    "confidence": 0.75,
                    "file_path": "auth.py",
                    "line_start": 2,
                    "line_end": 2,
                    "title": "Non-constant-time password comparison",
                    "description": "Using == to compare secrets is vulnerable to timing attacks.",
                    "cwe_id": "CWE-208",
                    "suggested_diff": "-    return password == expected\n+    return hmac.compare_digest(password, expected)",
                    "reasoning": "String equality short-circuits on first differing byte.",
                }
            ]
        }
    )
    agent = SecurityAgentV0(llm_client=stub)
    monkeypatch.setattr(agent, "_bandit_results", lambda context: FAKE_BANDIT_RESULT)
    monkeypatch.setattr(agent, "_secret_matches", lambda context: [])
    monkeypatch.setattr("app.agents.security_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.security_agent.set_cached_response", lambda key, value: None)

    findings = await agent.analyze(CONTEXT)

    # one static (Bandit-derived, CVSS-scored) finding + one LLM finding
    by_title = {f.title: f for f in findings}
    assert "fake_rule" in by_title
    assert by_title["fake_rule"].cvss_score is not None
    assert "Non-constant-time password comparison" in by_title
    llm_finding = by_title["Non-constant-time password comparison"]
    assert llm_finding.cwe_id == "CWE-208"
    assert llm_finding.reasoning is not None

    system_prompt, user_prompt = stub.calls[0]
    assert "OWASP" in system_prompt
    assert "check_password" in user_prompt


@pytest.mark.asyncio
async def test_analyze_skips_llm_call_when_static_stage_finds_nothing():
    stub = StubLLMClient({"findings": [{"title": "should never be seen"}]})
    agent = SecurityAgentV0(llm_client=stub)
    # No monkeypatch on _bandit_results/_secret_matches: CONTEXT's snippet
    # has no Bandit-flaggable pattern and no secret-shaped literal.

    findings = await agent.analyze(CONTEXT)

    assert findings == []
    assert stub.calls == []
