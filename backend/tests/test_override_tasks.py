import asyncio

import pytest
from sqlalchemy import delete

from app.agents.override_tasks import (
    POLL_ATTEMPTS,
    _post_human_override_comment,
    _poll_human_override_outcome,
    poll_human_override_outcome,
)
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_170
TEST_OWNER = "quorum-test"
TEST_REPO = "override-tasks"

DIFF = """--- a/a.py
+++ b/a.py
@@ -8,3 +8,3 @@ def f():
 def f():
-    old
+    new
     tail
"""


@pytest.fixture
def escalated_conflict():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t", head_sha="sha-1", base_sha="base",
    )
    finding_a = Finding(
        review_job_id=job.id, agent_name="security", category="SECURITY", severity="high", confidence=0.7,
        file_path="a.py", line_start=9, line_end=9, title="a", description="d", status="active",
        suggested_diff="left patch",
    )
    finding_b = Finding(
        review_job_id=job.id, agent_name="performance", category="PERFORMANCE", severity="medium", confidence=0.6,
        file_path="a.py", line_start=9, line_end=9, title="b", description="d", status="superseded",
        suggested_diff="right patch",
    )
    session.add_all([finding_a, finding_b])
    session.commit()
    session.refresh(finding_a)
    session.refresh(finding_b)

    conflict = ConflictVerdict(
        review_job_id=job.id, finding_a_id=finding_a.id, finding_b_id=finding_b.id,
        winning_agent=None, confidence=0.3, trade_off_summary="unclear", escalate_to_human=True,
        human_override_choice="left", human_override_patch="left patch",
        debate_log=[{}, {}, {}],
    )
    session.add(conflict)
    session.commit()
    session.refresh(conflict)
    session.refresh(repository)
    session.close()

    yield repository, job, conflict, finding_a, finding_b

    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


class StubGithubClient:
    def __init__(self, *, diff=DIFF, review_id=1, list_review_comments_response=None, comment_node_id="node-1"):
        self.diff = diff
        self.review_id = review_id
        self._list_review_comments_response = list_review_comments_response
        self.comment_node_id = comment_node_id
        self.create_review_calls = []
        self.create_issue_comment_calls = []
        self.aclosed = False

    async def get_pr_diff(self, owner, repo, pr_number):
        return self.diff

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments})
        return {"id": self.review_id}

    async def list_review_comments(self, owner, repo, pr_number):
        if self._list_review_comments_response is not None:
            return self._list_review_comments_response
        [comment] = self.create_review_calls[-1]["comments"]
        return [{"id": 555, "node_id": self.comment_node_id, "pull_request_review_id": self.review_id, "body": comment["body"]}]

    async def create_issue_comment(self, owner, repo, pr_number, body):
        self.create_issue_comment_calls.append({"body": body})
        return {"id": 777}

    async def aclose(self):
        self.aclosed = True


@pytest.mark.asyncio
async def test_posts_a_single_review_comment_with_the_suggestion_block(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    stub = StubGithubClient()
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    dispatched = []
    monkeypatch.setattr(poll_human_override_outcome, "apply_async", lambda args=None, **kw: dispatched.append(args))

    await _post_human_override_comment(str(conflict.id), "left")

    assert len(stub.create_review_calls) == 1
    body = stub.create_review_calls[0]["comments"][0]["body"]
    assert "🧑‍⚖️ **Human Override**: Accepted the Left patch." in body
    assert "```suggestion\nleft patch\n```" in body

    session = SessionLocal()
    updated = session.get(ConflictVerdict, conflict.id)
    assert updated.human_override_comment_id == 555
    session.close()

    assert dispatched == [[str(conflict.id)]]


@pytest.mark.asyncio
async def test_falls_back_to_a_plain_issue_comment_when_the_anchor_line_is_not_in_the_diff(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    stub = StubGithubClient(diff="--- a/unrelated.py\n+++ b/unrelated.py\n@@ -1,1 +1,1 @@\n-x\n+y\n")
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    dispatched = []
    monkeypatch.setattr(poll_human_override_outcome, "apply_async", lambda args=None, **kw: dispatched.append(args))

    await _post_human_override_comment(str(conflict.id), "left")

    assert stub.create_review_calls == []
    assert len(stub.create_issue_comment_calls) == 1

    session = SessionLocal()
    updated = session.get(ConflictVerdict, conflict.id)
    assert updated.human_override_comment_id == 777
    session.close()
    # a plain issue comment has no diff anchor -> still worth polling for an
    # "applied" signal via file-content diffing, so the poll still fires
    assert dispatched == [[str(conflict.id)]]


@pytest.mark.asyncio
async def test_does_nothing_for_an_unknown_conflict_id(monkeypatch):
    stub = StubGithubClient()
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)

    await _post_human_override_comment("00000000-0000-0000-0000-000000000000", "left")

    assert stub.create_review_calls == []
    assert stub.create_issue_comment_calls == []


@pytest.mark.asyncio
async def test_poll_returns_immediately_when_no_comment_was_ever_posted(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    stub = StubGithubClient()
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    sleep_calls = []
    monkeypatch.setattr(asyncio, "sleep", lambda *a: sleep_calls.append(a))

    await _poll_human_override_outcome(str(conflict.id))

    assert sleep_calls == []


@pytest.mark.asyncio
async def test_poll_detects_applied_on_first_attempt_and_resolves_the_thread(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    row = session.get(ConflictVerdict, conflict.id)
    row.human_override_comment_id = 555
    session.commit()
    session.close()

    stub = StubGithubClient(list_review_comments_response=[{"id": 555, "node_id": "node-1"}])
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    monkeypatch.setattr("app.agents.override_tasks.check_apply_suggestion", lambda *a, **kw: _async_return(1))
    resolve_calls = []
    stub.get_review_thread_for_comment = lambda node_id: _async_return({"id": "thread-1", "isResolved": False})
    stub.resolve_review_thread = lambda thread_id: (resolve_calls.append(thread_id), _async_return({}))[1]
    sleep_calls = []
    monkeypatch.setattr(asyncio, "sleep", lambda *a: sleep_calls.append(a))

    await _poll_human_override_outcome(str(conflict.id))

    assert sleep_calls == []  # detected on the very first attempt, no need to wait
    assert resolve_calls == ["thread-1"]
    session = SessionLocal()
    updated_finding = session.get(Finding, finding_a.id)
    assert updated_finding.status == "resolved"
    session.close()


@pytest.mark.asyncio
async def test_poll_detects_resolved_thread_without_an_applied_suggestion(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    row = session.get(ConflictVerdict, conflict.id)
    row.human_override_comment_id = 555
    session.commit()
    session.close()

    stub = StubGithubClient(list_review_comments_response=[{"id": 555, "node_id": "node-1"}])
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    monkeypatch.setattr("app.agents.override_tasks.check_apply_suggestion", lambda *a, **kw: _async_return(0))
    stub.get_review_thread_for_comment = lambda node_id: _async_return({"id": "thread-1", "isResolved": True, "isOutdated": False})
    monkeypatch.setattr(asyncio, "sleep", lambda *a: _async_return(None))

    await _poll_human_override_outcome(str(conflict.id))

    session = SessionLocal()
    updated_finding = session.get(Finding, finding_a.id)
    assert updated_finding.status == "resolved"
    session.close()


@pytest.mark.asyncio
async def test_poll_detects_an_outdated_thread(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    row = session.get(ConflictVerdict, conflict.id)
    row.human_override_comment_id = 555
    session.commit()
    session.close()

    stub = StubGithubClient(list_review_comments_response=[{"id": 555, "node_id": "node-1"}])
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    monkeypatch.setattr("app.agents.override_tasks.check_apply_suggestion", lambda *a, **kw: _async_return(0))
    stub.get_review_thread_for_comment = lambda node_id: _async_return({"id": "thread-1", "isResolved": False, "isOutdated": True})
    monkeypatch.setattr(asyncio, "sleep", lambda *a: _async_return(None))

    await _poll_human_override_outcome(str(conflict.id))

    session = SessionLocal()
    updated_finding = session.get(Finding, finding_a.id)
    assert updated_finding.status == "outdated"
    session.close()


@pytest.mark.asyncio
async def test_poll_gives_up_after_all_attempts_with_no_outcome(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    row = session.get(ConflictVerdict, conflict.id)
    row.human_override_comment_id = 555
    session.commit()
    session.close()

    stub = StubGithubClient(list_review_comments_response=[{"id": 555, "node_id": "node-1"}])
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    monkeypatch.setattr("app.agents.override_tasks.check_apply_suggestion", lambda *a, **kw: _async_return(0))
    stub.get_review_thread_for_comment = lambda node_id: _async_return({"id": "thread-1", "isResolved": False, "isOutdated": False})
    sleep_calls = []
    monkeypatch.setattr(asyncio, "sleep", lambda *a: (sleep_calls.append(a), _async_return(None))[1])

    await _poll_human_override_outcome(str(conflict.id))

    assert len(sleep_calls) == POLL_ATTEMPTS - 1
    session = SessionLocal()
    updated_finding = session.get(Finding, finding_a.id)
    assert updated_finding.status == "active"  # untouched
    session.close()


@pytest.mark.asyncio
async def test_merged_choice_marks_both_winning_findings(escalated_conflict, monkeypatch):
    repository, job, conflict, finding_a, finding_b = escalated_conflict
    session = SessionLocal()
    row = session.get(ConflictVerdict, conflict.id)
    row.human_override_comment_id = 555
    row.human_override_choice = "merged"
    session.commit()
    session.close()

    stub = StubGithubClient(list_review_comments_response=[{"id": 555, "node_id": "node-1"}])
    monkeypatch.setattr("app.agents.override_tasks.GithubClient", lambda: stub)
    monkeypatch.setattr("app.agents.override_tasks.check_apply_suggestion", lambda *a, **kw: _async_return(1))
    resolve_calls = []
    stub.get_review_thread_for_comment = lambda node_id: _async_return({"id": "thread-1", "isResolved": False})
    stub.resolve_review_thread = lambda thread_id: (resolve_calls.append(thread_id), _async_return({}))[1]
    monkeypatch.setattr(asyncio, "sleep", lambda *a: _async_return(None))

    await _poll_human_override_outcome(str(conflict.id))

    session = SessionLocal()
    assert session.get(Finding, finding_a.id).status == "resolved"
    assert session.get(Finding, finding_b.id).status == "resolved"
    session.close()


async def _async_return(value):
    return value
