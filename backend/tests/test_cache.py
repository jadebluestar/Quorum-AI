import pytest

from app.agents.bug_agent import BugAgentV0
from app.core.cache import _get_client, cache_key_for_chunk

# Reuses the eval() snippet from test_bug_agent_static.py: real Semgrep
# reliably flags it, so the static-first filter lets the LLM stage run.
BUGGY_SOURCE = """def run_command(user_input):
    eval(user_input)
    return None
"""

CONTEXT = {
    "file_path": "eval_usage.py",
    "surrounding_context": BUGGY_SOURCE,
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [],
}


class CountingLLMClient:
    def __init__(self, response: dict):
        self.response = response
        self.call_count = 0

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        self.call_count += 1
        return self.response


@pytest.fixture(autouse=True)
def _clear_cache_key():
    # Context Oracle (post-launch): the LLM-stage cache key now includes
    # the change_intent used for that call (see bug_agent.py's
    # run_llm_stage()) — analyze() with no change_intent argument computes
    # this exact "|intent=" (empty) suffixed key, not the bare code chunk.
    key = cache_key_for_chunk("bug", f"{BUGGY_SOURCE}|intent=")
    _get_client().delete(key)
    yield
    _get_client().delete(key)


def test_cache_key_for_chunk_is_deterministic_and_namespaced_by_agent():
    key_a = cache_key_for_chunk("bug", "def f(): pass")
    key_b = cache_key_for_chunk("bug", "def f(): pass")
    key_c = cache_key_for_chunk("security", "def f(): pass")

    assert key_a == key_b
    assert key_a != key_c


@pytest.mark.asyncio
async def test_second_identical_analysis_makes_zero_llm_calls():
    response = {"findings": [{"title": "eval() on user input", "severity": "critical", "confidence": 0.9}]}
    llm_client = CountingLLMClient(response)
    agent = BugAgentV0(llm_client=llm_client)

    first_findings = await agent.analyze(CONTEXT)
    assert llm_client.call_count == 1
    assert len(first_findings) == 1

    second_findings = await agent.analyze(CONTEXT)
    assert llm_client.call_count == 1, "second identical chunk should be served from cache, not the LLM"
    assert len(second_findings) == 1
    assert second_findings[0].title == first_findings[0].title
