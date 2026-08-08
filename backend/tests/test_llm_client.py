import json

import httpx
import pytest

from app.core.llm_client import LLMClient, LLMError


def _openai_response(content: dict, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={"choices": [{"message": {"content": json.dumps(content)}}]},
    )


@pytest.mark.asyncio
async def test_complete_json_returns_parsed_content():
    def handler(request):
        return _openai_response({"findings": []})

    client = LLMClient(api_key="test-key")
    client._client = httpx.AsyncClient(base_url="https://api.openai.com/v1", transport=httpx.MockTransport(handler))

    result = await client.complete_json("system", "user")

    assert result == {"findings": []}
    await client.aclose()


@pytest.mark.asyncio
async def test_complete_json_retries_on_server_error_then_succeeds(monkeypatch):
    monkeypatch.setattr("app.core.llm_client.asyncio.sleep", lambda *_: _noop())

    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] < 3:
            return httpx.Response(503, text="server error")
        return _openai_response({"findings": [{"title": "ok"}]})

    client = LLMClient(api_key="test-key", max_retries=5)
    client._client = httpx.AsyncClient(base_url="https://api.openai.com/v1", transport=httpx.MockTransport(handler))

    result = await client.complete_json("system", "user")

    assert result == {"findings": [{"title": "ok"}]}
    assert calls["count"] == 3
    await client.aclose()


@pytest.mark.asyncio
async def test_complete_json_raises_after_exhausting_retries(monkeypatch):
    monkeypatch.setattr("app.core.llm_client.asyncio.sleep", lambda *_: _noop())

    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        return httpx.Response(503, text="server error")

    client = LLMClient(api_key="test-key", max_retries=3)
    client._client = httpx.AsyncClient(base_url="https://api.openai.com/v1", transport=httpx.MockTransport(handler))

    with pytest.raises(LLMError):
        await client.complete_json("system", "user")

    assert calls["count"] == 3
    await client.aclose()


@pytest.mark.asyncio
async def test_complete_json_does_not_retry_on_client_error(monkeypatch):
    monkeypatch.setattr("app.core.llm_client.asyncio.sleep", lambda *_: _noop())

    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        return httpx.Response(400, text="bad request")

    client = LLMClient(api_key="test-key", max_retries=5)
    client._client = httpx.AsyncClient(base_url="https://api.openai.com/v1", transport=httpx.MockTransport(handler))

    with pytest.raises(LLMError):
        await client.complete_json("system", "user")

    assert calls["count"] == 1
    await client.aclose()


async def _noop(*_args, **_kwargs):
    return None


def test_defaults_to_openai_base_url():
    client = LLMClient(api_key="test-key")
    assert str(client._client.base_url) == "https://api.openai.com/v1/"


def test_respects_settings_openai_base_url(monkeypatch):
    # OpenRouter (https://openrouter.ai/api/v1) speaks the same
    # chat-completions wire format LLMClient already POSTs to, so
    # overriding just the base URL (+ a namespaced OPENAI_MODEL) is
    # enough to point Quorum AI's LLM stage at it instead of OpenAI.
    monkeypatch.setattr("app.core.llm_client.settings.openai_base_url", "https://openrouter.ai/api/v1")

    client = LLMClient(api_key="test-key")

    assert str(client._client.base_url) == "https://openrouter.ai/api/v1/"


def test_explicit_base_url_overrides_settings():
    client = LLMClient(api_key="test-key", base_url="https://example.com/v1")
    assert str(client._client.base_url) == "https://example.com/v1/"
