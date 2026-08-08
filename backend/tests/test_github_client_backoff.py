import httpx
import pytest

from app.core.github_client import GithubClient

# Real network access to api.github.com is unreachable in some environments
# (see TASKS.md's Weekend 1-3 notes) and this test doesn't need it anyway —
# httpx.MockTransport drives GithubClient's actual retry/backoff logic
# end-to-end without a real GitHub API call.


@pytest.mark.asyncio
async def test_succeeds_immediately_with_no_retry_on_200(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"number": 42})

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    sleep_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr("app.core.github_client.asyncio.sleep", fake_sleep)

    result = await client.get_pr("o", "r", 42)

    assert result == {"number": 42}
    assert len(calls) == 1
    assert sleep_calls == []
    await client.aclose()


@pytest.mark.asyncio
async def test_retries_and_succeeds_after_retry_after_header(monkeypatch):
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"message": "rate limited"})
        return httpx.Response(200, json={"number": 7})

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    sleep_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr("app.core.github_client.asyncio.sleep", fake_sleep)

    result = await client.get_pr("o", "r", 7)

    assert result == {"number": 7}
    assert len(attempts) == 2
    assert len(sleep_calls) == 1
    assert 1.0 <= sleep_calls[0] <= 2.0  # Retry-After=1 plus up to 1s jitter
    await client.aclose()


@pytest.mark.asyncio
async def test_uses_rate_limit_reset_header_when_remaining_is_zero(monkeypatch):
    attempts = []
    reset_time = 1_700_000_100.0

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(
                403,
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset_time)},
                json={"message": "rate limited"},
            )
        return httpx.Response(200, json={"number": 1})

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    sleep_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr("app.core.github_client.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("app.core.github_client.time.time", lambda: reset_time - 5.0)

    result = await client.get_pr("o", "r", 1)

    assert result == {"number": 1}
    assert 5.0 <= sleep_calls[0] <= 6.0  # 5s until reset, plus up to 1s jitter
    await client.aclose()


@pytest.mark.asyncio
async def test_raises_after_exhausting_all_retries(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0"}, json={"message": "still limited"})

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")

    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr("app.core.github_client.asyncio.sleep", fake_sleep)

    with pytest.raises(httpx.HTTPStatusError):
        await client.get_pr("o", "r", 1)

    await client.aclose()


@pytest.mark.asyncio
async def test_non_rate_limit_error_raises_immediately_without_retry(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(404, json={"message": "not found"})

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    sleep_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr("app.core.github_client.asyncio.sleep", fake_sleep)

    with pytest.raises(httpx.HTTPStatusError):
        await client.get_pr("o", "r", 1)

    assert len(calls) == 1, "a 404 is not a rate limit, so it should not be retried"
    assert sleep_calls == []
    await client.aclose()
