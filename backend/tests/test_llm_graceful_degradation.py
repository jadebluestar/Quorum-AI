"""Weekend 12 hardening: when an agent's LLM stage fails after LLMClient's
own retries (app/core/llm_client.py raises LLMError), each of the 5 agents
should degrade gracefully — return its static findings plus a low-confidence
advisory finding — rather than propagate the exception (which, pre-Weekend-12,
would have crashed that agent's entire graph node; see also
tests/test_orchestrator.py for the graph-level isolation of this).
"""

import pytest

from app.agents.bug_agent import BugAgentV0
from app.agents.performance_agent import PerformanceAgentV0
from app.agents.quality_agent import CodeQualityAgent
from app.agents.security_agent import SecurityAgentV0
from app.agents.test_coverage_agent import TestCoverageAgent
from app.core.llm_client import LLMError

BUG_CONTEXT = {
    "file_path": "shell_true.py",
    "surrounding_context": "import subprocess\n\n\ndef run(cmd):\n    subprocess.call(cmd, shell=True)\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [5],
    "patch_text": "",
    "ast_annotations": [],
}

SECURITY_CONTEXT = {
    "file_path": "auth_hash.py",
    "surrounding_context": "import hashlib\n\n\ndef hash_password(password):\n    return hashlib.md5(password.encode()).hexdigest()\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [4],
    "patch_text": "",
    "ast_annotations": [],
}

PERFORMANCE_CONTEXT = {
    "file_path": "views.py",
    "surrounding_context": (
        "def get_names(user_ids):\n"
        "    names = []\n"
        "    for uid in user_ids:\n"
        "        user = User.objects.get(id=uid)\n"
        "        names.append(user.name)\n"
        "    return names\n"
    ),
    "surrounding_context_start_line": 1,
    "changed_lines": [4],
    "patch_text": "",
    "ast_annotations": [],
}

QUALITY_CONTEXT = {
    "file_path": "cart.py",
    "surrounding_context": "def add_item(item, items=[]):\n    items.append(item)\n    return items\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [1],
    "patch_text": "",
    "ast_annotations": [],
}

TEST_COVERAGE_CONTEXT = {
    "file_path": "test_billing.py",
    "surrounding_context": "def test_something():\n    x = compute()\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [1],
    "patch_text": "",
    "ast_annotations": [],
}


class RaisingLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        raise LLMError("simulated: LLM unavailable after retries")

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_bug_agent_degrades_gracefully_on_llm_failure(monkeypatch):
    agent = BugAgentV0(llm_client=RaisingLLMClient())
    monkeypatch.setattr("app.agents.bug_agent.get_cached_response", lambda key: None)

    findings = await agent.analyze(BUG_CONTEXT)

    assert len(findings) == 1
    assert findings[0].title == "LLM analysis unavailable for this chunk"
    assert findings[0].confidence == 0.1
    assert findings[0].agent_name == "bug"


@pytest.mark.asyncio
async def test_security_agent_degrades_gracefully_on_llm_failure(monkeypatch):
    agent = SecurityAgentV0(llm_client=RaisingLLMClient())
    monkeypatch.setattr("app.agents.security_agent.get_cached_response", lambda key: None)

    findings = await agent.analyze(SECURITY_CONTEXT)

    titles = {f.title for f in findings}
    assert "LLM analysis unavailable for this chunk" in titles
    # the real Bandit static finding (weak hash) should still be present
    assert any(f.cvss_score is not None for f in findings)


@pytest.mark.asyncio
async def test_performance_agent_degrades_gracefully_on_llm_failure(monkeypatch):
    agent = PerformanceAgentV0(llm_client=RaisingLLMClient())
    monkeypatch.setattr("app.agents.performance_agent.get_cached_response", lambda key: None)

    findings = await agent.analyze(PERFORMANCE_CONTEXT)

    titles = {f.title for f in findings}
    assert "LLM analysis unavailable for this chunk" in titles
    assert "n plus one query" in titles


@pytest.mark.asyncio
async def test_quality_agent_degrades_gracefully_on_llm_failure(monkeypatch):
    agent = CodeQualityAgent(llm_client=RaisingLLMClient())
    monkeypatch.setattr("app.agents.quality_agent.get_cached_response", lambda key: None)

    findings = await agent.analyze(QUALITY_CONTEXT)

    titles = {f.title for f in findings}
    assert "LLM analysis unavailable for this chunk" in titles
    assert "dangerous-default-value" in titles


@pytest.mark.asyncio
async def test_test_coverage_agent_degrades_gracefully_on_llm_failure(monkeypatch):
    agent = TestCoverageAgent(llm_client=RaisingLLMClient())
    monkeypatch.setattr("app.agents.test_coverage_agent.get_cached_response", lambda key: None)

    findings = await agent.analyze(TEST_COVERAGE_CONTEXT)

    titles = {f.title for f in findings}
    assert "LLM analysis unavailable for this chunk" in titles
    assert "no assertions" in titles


@pytest.mark.asyncio
async def test_llm_unavailable_finding_does_not_fire_when_static_stage_is_clean(monkeypatch):
    # the static-first filter should still short-circuit before the LLM is
    # ever called — no static findings means no LLM call, hence no need for
    # (and no) an "LLM unavailable" note either.
    agent = BugAgentV0(llm_client=RaisingLLMClient())
    clean_context = {
        "file_path": "clean.py",
        "surrounding_context": "def add(a, b):\n    return a + b\n",
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }

    findings = await agent.analyze(clean_context)

    assert findings == []
