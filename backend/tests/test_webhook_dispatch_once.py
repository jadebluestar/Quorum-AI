"""Dispatch-once guard (audit fix): GitHub redelivers a webhook on
timeout/5xx. Two deliveries for the same head_sha both resolve to the same
ReviewJob row (enqueue_review_job's ON CONFLICT DO NOTHING dedupes the
row), but without claim_review_job_for_dispatch, both would still
independently call apply_async and post two duplicate GitHub reviews for
the same commit. See app/services/ingestion.py's claim_review_job_for_dispatch
and its two call sites in app/routers/webhook.py.
"""

import hashlib
import hmac
import json

import httpx
import pytest
from sqlalchemy import delete

from app.core.config import settings
from app.main import app
from app.models.db import SessionLocal
from app.models.models import Repository, ReviewJob
from app.services.ingestion import claim_review_job_for_dispatch, enqueue_review_job, upsert_repository

TEST_OWNER = "quorum-test"
TEST_GITHUB_REPO_ID = 999_000_180


class StubTaskDispatcher:
    def __init__(self):
        self.calls = []

    def apply_async(self, args=None, queue=None, **kwargs):
        self.calls.append({"args": args, "queue": queue})


class StubWebhookGithubClient:
    def __init__(self, *args, **kwargs):
        pass

    async def get_pr(self, owner, repo, pr_number):
        return {"number": pr_number, "title": "t", "head": {"sha": "same-sha"}, "base": {"sha": "base"}}

    async def get_pr_files(self, owner, repo, pr_number):
        return [{"filename": "billing.py", "status": "modified"}]

    async def get_pr_diff(self, owner, repo, pr_number):
        return "--- a/billing.py\n+++ b/billing.py\n@@ -1,2 +1,2 @@ def f():\n def f():\n-    pass\n+    return 1\n"

    async def get_file_content(self, owner, repo, path, ref):
        return "def f():\n    return 1\n"

    async def aclose(self):
        pass


def _sign(body: bytes) -> str:
    digest = hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _pull_request_payload(action: str, pr_number: int, github_repo_id: int, *, draft: bool = False) -> bytes:
    return json.dumps(
        {
            "action": action,
            "repository": {
                "id": github_repo_id,
                "name": "dispatch-once",
                "owner": {"login": TEST_OWNER},
                "full_name": f"{TEST_OWNER}/dispatch-once",
            },
            "pull_request": {"number": pr_number, "draft": draft, "head": {"sha": "same-sha"}},
        }
    ).encode()


@pytest.fixture
def cleanup_webhook_repo():
    yield TEST_GITHUB_REPO_ID
    session = SessionLocal()
    repository = session.query(Repository).filter_by(github_repo_id=TEST_GITHUB_REPO_ID).one_or_none()
    if repository is not None:
        session.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
        session.execute(delete(Repository).where(Repository.id == repository.id))
        session.commit()
    session.close()


@pytest.mark.asyncio
async def test_redelivered_webhook_dispatches_the_pipeline_only_once(monkeypatch, cleanup_webhook_repo):
    import app.routers.webhook as webhook_module

    monkeypatch.setattr(webhook_module, "GithubClient", StubWebhookGithubClient)
    full_dispatcher = StubTaskDispatcher()
    draft_dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_review_pipeline", full_dispatcher)
    monkeypatch.setattr(webhook_module, "run_draft_static_pass", draft_dispatcher)

    body = _pull_request_payload("opened", 601, cleanup_webhook_repo, draft=False)
    headers = {"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/webhook/github", content=body, headers=headers)
        second = await client.post("/webhook/github", content=body, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    # Both deliveries succeed at the HTTP layer (GitHub sees 200 either
    # way) but only the first should have actually reached Celery.
    assert len(full_dispatcher.calls) == 1
    assert draft_dispatcher.calls == []

    session = SessionLocal()
    try:
        repository = session.query(Repository).filter_by(github_repo_id=cleanup_webhook_repo).one()
        jobs = session.query(ReviewJob).filter_by(repository_id=repository.id, pr_number=601).all()
        # Still exactly one ReviewJob row for this head_sha, and it ended
        # up "running" (claimed), not left "queued" forever.
        assert len(jobs) == 1
        assert jobs[0].status == "running"
    finally:
        session.close()


@pytest.mark.asyncio
async def test_a_second_delivery_after_the_job_already_completed_does_not_redispatch(monkeypatch, cleanup_webhook_repo):
    """Not just simultaneous redelivery — a *late* redelivery arriving
    after the job already finished (any terminal-ish status other than
    'queued') must not re-dispatch either, since the from_status='queued'
    claim will no longer match."""
    import app.routers.webhook as webhook_module

    monkeypatch.setattr(webhook_module, "GithubClient", StubWebhookGithubClient)
    full_dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_review_pipeline", full_dispatcher)
    monkeypatch.setattr(webhook_module, "run_draft_static_pass", StubTaskDispatcher())

    body = _pull_request_payload("opened", 602, cleanup_webhook_repo, draft=False)
    headers = {"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/webhook/github", content=body, headers=headers)

    session = SessionLocal()
    repository = session.query(Repository).filter_by(github_repo_id=cleanup_webhook_repo).one()
    job = session.query(ReviewJob).filter_by(repository_id=repository.id, pr_number=602).one()
    job.status = "completed"
    session.commit()
    session.close()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/webhook/github", content=body, headers=headers)

    assert len(full_dispatcher.calls) == 1


def test_claim_review_job_for_dispatch_only_the_first_caller_wins():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=999_000_181, owner=TEST_OWNER, name="claim-unit",
        full_name=f"{TEST_OWNER}/claim-unit", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t", head_sha="claim-sha", base_sha="base",
    )

    first = claim_review_job_for_dispatch(session, job.id, from_status="queued", to_status="running")
    second = claim_review_job_for_dispatch(session, job.id, from_status="queued", to_status="running")

    assert first is True
    assert second is False
    session.refresh(job)
    assert job.status == "running"

    session.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    session.execute(delete(Repository).where(Repository.id == repository.id))
    session.commit()
    session.close()
