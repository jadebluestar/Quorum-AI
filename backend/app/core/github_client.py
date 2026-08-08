import asyncio
import logging
import random
import time

import httpx

from app.core.config import settings

logger = logging.getLogger("quorum.github")

MAX_RETRIES = 3
BASE_BACKOFF_SECONDS = 1.0
_RATE_LIMIT_STATUSES = (403, 429)


class GithubClient:
    """Thin async wrapper around the GitHub REST API endpoints Quorum AI needs:
    PR metadata/files/commits, raw unified diff, and raw file contents (the
    latter needed to build ±20-line surrounding context beyond what a diff's
    own context lines cover).

    Every call goes through `_request()` (Weekend 12 hardening), which
    retries a rate-limited response (403 primary / 429 secondary) with
    backoff+jitter — GitHub's own documented signals take priority over a
    generic backoff: `Retry-After` (secondary rate limits) first, then
    `X-RateLimit-Reset` (primary rate limit exhausted), falling back to
    exponential backoff only when neither header is present.
    """

    def __init__(self, token: str | None = None):
        self.token = token or settings.github_token
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self._client = httpx.AsyncClient(base_url="https://api.github.com", headers=headers, timeout=15.0)

    @staticmethod
    def _retry_wait_seconds(response: httpx.Response, fallback_delay: float) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                return float(retry_after) + random.uniform(0, 1)
            except ValueError:
                pass

        reset_header = response.headers.get("X-RateLimit-Reset")
        remaining = response.headers.get("X-RateLimit-Remaining")
        if reset_header is not None and remaining == "0":
            try:
                wait = max(float(reset_header) - time.time(), 0)
                return wait + random.uniform(0, 1)
            except ValueError:
                pass

        return fallback_delay + random.uniform(0, fallback_delay)

    async def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        delay = BASE_BACKOFF_SECONDS
        response = None

        for attempt in range(1, MAX_RETRIES + 1):
            response = await self._client.request(method, url, **kwargs)
            if response.status_code not in _RATE_LIMIT_STATUSES:
                response.raise_for_status()
                return response

            if attempt == MAX_RETRIES:
                break

            wait_seconds = self._retry_wait_seconds(response, delay)
            logger.warning(
                "GitHub rate limit hit, backing off",
                extra={"status_code": response.status_code, "attempt": attempt, "wait_seconds": round(wait_seconds, 2)},
            )
            await asyncio.sleep(wait_seconds)
            delay *= 2

        response.raise_for_status()
        return response

    async def get_pr(self, owner: str, repo: str, pr_number: int) -> dict:
        response = await self._request("GET", f"/repos/{owner}/{repo}/pulls/{pr_number}")
        return response.json()

    async def get_pr_files(self, owner: str, repo: str, pr_number: int) -> list[dict]:
        response = await self._request(
            "GET", f"/repos/{owner}/{repo}/pulls/{pr_number}/files", params={"per_page": 100}
        )
        return response.json()

    async def get_pr_commits(self, owner: str, repo: str, pr_number: int) -> list[dict]:
        response = await self._request("GET", f"/repos/{owner}/{repo}/pulls/{pr_number}/commits")
        return response.json()

    async def get_pr_diff(self, owner: str, repo: str, pr_number: int) -> str:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{pr_number}",
            headers={"Accept": "application/vnd.github.v3.diff"},
        )
        return response.text

    async def get_file_content(self, owner: str, repo: str, path: str, ref: str) -> str:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{path}",
            params={"ref": ref},
            headers={"Accept": "application/vnd.github.raw"},
        )
        return response.text

    async def list_review_comments(self, owner: str, repo: str, pr_number: int) -> list[dict]:
        """Every inline comment on a PR (across all reviews), each carrying
        `pull_request_review_id` — used to match a posted comment back to
        the `Finding` it came from (app/services/github_poster.py) and,
        later, to find which review a comment belongs to for dismissal
        checks (Weekend 13's signal collector, app/services/signal_collector.py).
        """
        response = await self._request(
            "GET", f"/repos/{owner}/{repo}/pulls/{pr_number}/comments", params={"per_page": 100}
        )
        return response.json()

    async def list_comment_reactions(self, owner: str, repo: str, comment_id: int) -> list[dict]:
        """Reactions (thumbs up/down/etc.) on one review comment — Weekend
        13's primary accept/reject signal source."""
        response = await self._request(
            "GET", f"/repos/{owner}/{repo}/pulls/comments/{comment_id}/reactions", params={"per_page": 100}
        )
        return response.json()

    async def get_review(self, owner: str, repo: str, pr_number: int, review_id: int) -> dict:
        """Fetches one review's current state (e.g. "DISMISSED") — GitHub's
        REST API has no per-comment "resolved" flag (that's GraphQL-only),
        so a maintainer dismissing the whole review is the finest-grained
        reject signal Weekend 13's signal collector can read over REST."""
        response = await self._request("GET", f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews/{review_id}")
        return response.json()

    async def list_user_repos(self, max_pages: int = 5) -> list[dict]:
        """Every repo this deployment's GITHUB_TOKEN can see — for a
        fine-grained PAT scoped to specific repos, that's exactly those
        repos, which is the correct scope for "repos Quorum AI could review"
        (app/services/repo_registration.py's repo-browse feature). Paginated
        up to max_pages*100 repos, which comfortably covers a personal
        account or small org without risking an unbounded fetch.
        """
        repos: list[dict] = []
        for page in range(1, max_pages + 1):
            response = await self._request(
                "GET", "/user/repos", params={"per_page": 100, "page": page, "sort": "updated"}
            )
            batch = response.json()
            repos.extend(batch)
            if len(batch) < 100:
                break
        return repos

    async def create_webhook(self, owner: str, repo: str, webhook_url: str, secret: str) -> dict:
        """Registers a `pull_request`-events webhook — what a maintainer
        would otherwise do by hand via Settings > Webhooks (see
        LOCAL_SETUP.md step 3e). Needs the token's fine-grained "Webhooks:
        Read and write" permission (or classic `admin:repo_hook`/`repo`
        scope) — a 403 here is a real permission gap, not a bug; the
        caller (app/services/repo_registration.py) degrades to "register
        the repo, skip the webhook" rather than failing the whole request.
        """
        payload = {
            "name": "web",
            "active": True,
            "events": ["pull_request"],
            "config": {"url": webhook_url, "content_type": "json", "secret": secret},
        }
        response = await self._request("POST", f"/repos/{owner}/{repo}/hooks", json=payload)
        return response.json()

    async def create_review(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        *,
        commit_id: str,
        body: str,
        event: str,
        comments: list[dict],
    ) -> dict:
        payload = {"commit_id": commit_id, "body": body, "event": event, "comments": comments}
        response = await self._request("POST", f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews", json=payload)
        return response.json()

    async def aclose(self) -> None:
        await self._client.aclose()
