"""Context Oracle (post-launch): a short "change intent" extracted once per
review from the PR's title/description, prefixed onto every specialist
agent's system prompt so it can tell a deliberate, in-scope change (e.g. a
deprecated function's removal) apart from an actual mistake.
"""

import pytest

from app.agents.bug_agent import BugAgentV0
from app.agents.context_oracle import ContextOracle
from app.agents.prompts import BUG_AGENT_SYSTEM_PROMPT, apply_change_intent
from app.core.cache import _get_client, cache_key_for_chunk


class StubLLMClient:
    def __init__(self, response: dict):
        self.response = response
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        self.calls.append((system_prompt, user_prompt))
        return self.response

    async def aclose(self):
        pass


class RaisingLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        from app.core.llm_client import LLMError

        raise LLMError("boom")

    async def aclose(self):
        pass


# --- apply_change_intent (prompts.py) ---------------------------------------


def test_apply_change_intent_is_a_noop_when_intent_is_none():
    assert apply_change_intent(BUG_AGENT_SYSTEM_PROMPT, None) == BUG_AGENT_SYSTEM_PROMPT


def test_apply_change_intent_prefixes_the_system_prompt_when_intent_is_present():
    result = apply_change_intent(BUG_AGENT_SYSTEM_PROMPT, "Remove legacy code")

    assert result != BUG_AGENT_SYSTEM_PROMPT
    assert "Remove legacy code" in result
    assert result.endswith(BUG_AGENT_SYSTEM_PROMPT)


# --- ContextOracle ------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_context_oracle_cache():
    keys_seen = []

    def _key(title, desc):
        k = cache_key_for_chunk("context_oracle", f"{title or ''}\n{desc or ''}")
        keys_seen.append(k)
        return k

    yield _key
    for k in keys_seen:
        _get_client().delete(k)


@pytest.mark.asyncio
async def test_extract_change_intent_returns_none_when_no_title_or_description(_clear_context_oracle_cache):
    oracle = ContextOracle(llm_client=StubLLMClient({"change_intent": "should never be seen"}))

    result = await oracle.extract_change_intent(None, None)

    assert result is None
    assert oracle.llm_client.calls == []


@pytest.mark.asyncio
async def test_extract_change_intent_calls_llm_and_returns_intent(_clear_context_oracle_cache):
    _clear_context_oracle_cache("Remove deprecated login endpoint", "Deletes the old /login/v1 route.")
    stub = StubLLMClient({"change_intent": "Remove legacy code"})
    oracle = ContextOracle(llm_client=stub)

    result = await oracle.extract_change_intent("Remove deprecated login endpoint", "Deletes the old /login/v1 route.")

    assert result == "Remove legacy code"
    assert len(stub.calls) == 1
    system_prompt, user_prompt = stub.calls[0]
    assert "change intent" in system_prompt.lower()
    assert "Remove deprecated login endpoint" in user_prompt
    assert "Deletes the old /login/v1 route." in user_prompt


@pytest.mark.asyncio
async def test_extract_change_intent_is_cached_across_calls(_clear_context_oracle_cache):
    _clear_context_oracle_cache("Fix auth bug", "session token wasn't validated")
    stub = StubLLMClient({"change_intent": "Fix auth"})
    oracle = ContextOracle(llm_client=stub)

    first = await oracle.extract_change_intent("Fix auth bug", "session token wasn't validated")
    second = await oracle.extract_change_intent("Fix auth bug", "session token wasn't validated")

    assert first == second == "Fix auth"
    assert len(stub.calls) == 1, "second identical title/description should be served from cache"


@pytest.mark.asyncio
async def test_extract_change_intent_degrades_to_none_on_llm_error(_clear_context_oracle_cache):
    _clear_context_oracle_cache("Some title", "some description")
    oracle = ContextOracle(llm_client=RaisingLLMClient())

    result = await oracle.extract_change_intent("Some title", "some description")

    assert result is None


# --- Reaches the real agent prompt / cache key --------------------------------

FAKE_SEMGREP_FINDING = [
    {
        "check_id": "python.lang.security.fake-rule",
        "start": {"line": 1},
        "end": {"line": 1},
        "extra": {"severity": "WARNING", "message": "stubbed static finding"},
    }
]

CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    total = 0\n    return total\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [],
}


@pytest.mark.asyncio
async def test_agent_run_llm_stage_prefixes_system_prompt_with_change_intent(monkeypatch):
    monkeypatch.setattr("app.agents.bug_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.bug_agent.set_cached_response", lambda key, value: None)

    stub = StubLLMClient({"findings": []})
    agent = BugAgentV0(llm_client=stub)

    await agent.run_llm_stage(CONTEXT, {"semgrep_results": FAKE_SEMGREP_FINDING}, change_intent="Remove legacy code")

    system_prompt, _ = stub.calls[0]
    assert "Remove legacy code" in system_prompt
    assert system_prompt.endswith(BUG_AGENT_SYSTEM_PROMPT)


@pytest.mark.asyncio
async def test_agent_run_llm_stage_cache_key_is_scoped_by_change_intent(monkeypatch):
    """Same code chunk, different change_intent, must not share a cache
    entry — otherwise a response computed under one PR's intent could be
    wrongly served to a different PR whose intent changes how the LLM
    should judge the exact same snippet."""
    calls = {"count": 0}
    real_cache: dict[str, dict] = {}

    def fake_get(key):
        return real_cache.get(key)

    def fake_set(key, value):
        calls["count"] += 1
        real_cache[key] = value

    monkeypatch.setattr("app.agents.bug_agent.get_cached_response", fake_get)
    monkeypatch.setattr("app.agents.bug_agent.set_cached_response", fake_set)

    agent_a = BugAgentV0(llm_client=StubLLMClient({"findings": []}))
    await agent_a.run_llm_stage(CONTEXT, {"semgrep_results": FAKE_SEMGREP_FINDING}, change_intent="Fix auth")

    agent_b = BugAgentV0(llm_client=StubLLMClient({"findings": []}))
    await agent_b.run_llm_stage(CONTEXT, {"semgrep_results": FAKE_SEMGREP_FINDING}, change_intent="Remove legacy code")

    assert calls["count"] == 2, "different change_intent on the same chunk must not collide in the cache"
    assert len(agent_a.llm_client.calls) == 1
    assert len(agent_b.llm_client.calls) == 1
