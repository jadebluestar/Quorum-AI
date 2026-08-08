import json

import httpx
import pytest

from app.core.github_client import GithubClient, GithubGraphQLError


def _client_with(handler) -> GithubClient:
    client = GithubClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    return client


@pytest.mark.asyncio
async def test_create_issue_comment_hits_expected_endpoint_with_body():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": 42, "body": "hello"})

    client = _client_with(handler)
    result = await client.create_issue_comment("acme", "widgets", 7, "hello")

    assert "/repos/acme/widgets/issues/7/comments" in seen["url"]
    assert seen["body"] == {"body": "hello"}
    assert result == {"id": 42, "body": "hello"}
    await client.aclose()


@pytest.mark.asyncio
async def test_graphql_posts_to_graphql_endpoint_and_returns_data():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": {"node": {"id": "abc"}}})

    client = _client_with(handler)
    data = await client.graphql("query { node(id: $id) { id } }", {"id": "abc"})

    assert seen["url"] == "https://api.github.com/graphql"
    assert data == {"node": {"id": "abc"}}
    await client.aclose()


@pytest.mark.asyncio
async def test_graphql_raises_on_query_level_errors_even_with_200_status():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": None, "errors": [{"message": "Could not resolve to a node."}]})

    client = _client_with(handler)
    with pytest.raises(GithubGraphQLError):
        await client.graphql("query { node(id: $id) { id } }", {"id": "bogus"})
    await client.aclose()


@pytest.mark.asyncio
async def test_get_review_thread_for_comment_returns_thread_state():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "node": {"pullRequestReviewThread": {"id": "thread-1", "isResolved": False, "isOutdated": True}}
                }
            },
        )

    client = _client_with(handler)
    thread = await client.get_review_thread_for_comment("comment-node-id")

    assert thread == {"id": "thread-1", "isResolved": False, "isOutdated": True}
    await client.aclose()


@pytest.mark.asyncio
async def test_get_review_thread_for_comment_returns_none_when_node_is_missing():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"node": None}})

    client = _client_with(handler)
    thread = await client.get_review_thread_for_comment("not-a-real-comment")

    assert thread is None
    await client.aclose()


@pytest.mark.asyncio
async def test_resolve_review_thread_returns_the_resolved_thread():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"resolveReviewThread": {"thread": {"id": "thread-1", "isResolved": True}}}})

    client = _client_with(handler)
    thread = await client.resolve_review_thread("thread-1")

    assert thread == {"id": "thread-1", "isResolved": True}
    await client.aclose()
