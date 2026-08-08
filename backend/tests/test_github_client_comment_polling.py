import httpx
import pytest

from app.core.github_client import GithubClient

# Weekend 13's signal collector needs these 3 endpoints: list every review
# comment on a PR (to match a posted Finding to its GitHub comment id and,
# separately, to find which review a comment belongs to), list reactions on
# one comment, and fetch one review's current state. All 3 already go
# through GithubClient._request(), so the rate-limit backoff behavior
# itself is covered by test_github_client_backoff.py — these just check the
# right endpoint/params are used and the response is passed through.


@pytest.mark.asyncio
async def test_list_review_comments_hits_expected_endpoint():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[{"id": 1, "body": "hi", "pull_request_review_id": 55}])

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")

    result = await client.list_review_comments("acme", "widgets", 7)

    assert "/repos/acme/widgets/pulls/7/comments" in seen["url"]
    assert result == [{"id": 1, "body": "hi", "pull_request_review_id": 55}]
    await client.aclose()


@pytest.mark.asyncio
async def test_list_comment_reactions_hits_expected_endpoint():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[{"content": "+1"}, {"content": "-1"}])

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")

    result = await client.list_comment_reactions("acme", "widgets", 999)

    assert "/repos/acme/widgets/pulls/comments/999/reactions" in seen["url"]
    assert result == [{"content": "+1"}, {"content": "-1"}]
    await client.aclose()


@pytest.mark.asyncio
async def test_get_review_hits_expected_endpoint():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"id": 55, "state": "DISMISSED"})

    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")

    result = await client.get_review("acme", "widgets", 7, 55)

    assert "/repos/acme/widgets/pulls/7/reviews/55" in seen["url"]
    assert result == {"id": 55, "state": "DISMISSED"}
    await client.aclose()
