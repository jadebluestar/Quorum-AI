import asyncio
import hashlib
import hmac
import json

import httpx
import pytest
from sqlalchemy import delete

import app.routers.webhook as webhook_module
from app.core.config import settings
from app.main import app
from app.models.db import SessionLocal
from app.models.models import Repository, ReviewJob

TEST_GITHUB_REPO_ID = 999_000_020
TEST_OWNER = "quorum-test"
TEST_REPO = "load-test"
NUM_CONCURRENT = 5

SAMPLE_DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,5 +1,5 @@ def compute_total(items):
 def compute_total(items):
     total = 0
     for item in items:
-        total += item.price
+        total += item.price * item.quantity
     return total
"""
SAMPLE_SOURCE = (
    "def compute_total(items):\n"
    "    total = 0\n"
    "    for item in items:\n"
    "        total += item.price * item.quantity\n"
    "    return total\n"
)


class StubGithubClient:
    """Every concurrent PR gets a distinct pr_number/head_sha so this
    exercises 5 genuinely independent ReviewJob rows, not the redelivery
    dedup path tested in test_ingestion.py."""

    def __init__(self, *args, **kwargs):
        self.closed = False

    async def get_pr(self, owner, repo, pr_number):
        return {"number": pr_number, "title": "t", "head": {"sha": f"sha-{pr_number}"}, "base": {"sha": "base"}}

    async def get_pr_files(self, owner, repo, pr_number):
        return [{"filename": "billing.py", "status": "modified"}]

    async def get_pr_diff(self, owner, repo, pr_number):
        return SAMPLE_DIFF

    async def get_file_content(self, owner, repo, path, ref):
        return SAMPLE_SOURCE

    async def aclose(self):
        self.closed = True


class StubTaskDispatcher:
    """Stands in for the Celery task object so this test proves the webhook
    dispatch path (ingest -> classify priority -> enqueue) doesn't serialize
    or drop requests under concurrency, without needing a live worker/broker.
    """

    def __init__(self):
        self.calls = []

    def apply_async(self, args=None, queue=None, **kwargs):
        self.calls.append({"args": args, "queue": queue})


def _sign(body: bytes) -> str:
    digest = hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _payload(pr_number: int) -> bytes:
    return json.dumps(
        {
            "action": "opened",
            "repository": {
                "id": TEST_GITHUB_REPO_ID,
                "name": TEST_REPO,
                "owner": {"login": TEST_OWNER},
                "full_name": f"{TEST_OWNER}/{TEST_REPO}",
            },
            "pull_request": {"number": pr_number},
        }
    ).encode()


@pytest.fixture
def cleanup_repo():
    yield
    session = SessionLocal()
    repository = session.query(Repository).filter_by(github_repo_id=TEST_GITHUB_REPO_ID).one_or_none()
    if repository is not None:
        session.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
        session.execute(delete(Repository).where(Repository.id == repository.id))
        session.commit()
    session.close()


@pytest.mark.asyncio
async def test_five_concurrent_webhooks_all_queue_without_backup(monkeypatch, cleanup_repo):
    monkeypatch.setattr(webhook_module, "GithubClient", StubGithubClient)
    dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_review_pipeline", dispatcher)

    pr_numbers = list(range(90_001, 90_001 + NUM_CONCURRENT))
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bodies = [_payload(n) for n in pr_numbers]
        responses = await asyncio.gather(
            *(
                client.post(
                    "/webhook/github",
                    content=body,
                    headers={
                        "X-Hub-Signature-256": _sign(body),
                        "X-GitHub-Event": "pull_request",
                        "Content-Type": "application/json",
                    },
                )
                for body in bodies
            )
        )

    assert all(r.status_code == 200 for r in responses)
    assert len(dispatcher.calls) == NUM_CONCURRENT, "no request should be dropped or left un-dispatched"

    session = SessionLocal()
    try:
        repository = session.query(Repository).filter_by(github_repo_id=TEST_GITHUB_REPO_ID).one()
        jobs = session.query(ReviewJob).filter_by(repository_id=repository.id).all()
        assert len(jobs) == NUM_CONCURRENT
        assert len({job.head_sha for job in jobs}) == NUM_CONCURRENT, "each PR should get its own job, none merged"
        assert all(job.queue_priority == "high" for job in jobs), "this diff is tiny, all should be high priority"
    finally:
        session.close()
