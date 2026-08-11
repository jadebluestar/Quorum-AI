import uuid

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session as SASession

from app.agents.base import FindingsObject
from app.agents.tasks import _run_review_pipeline
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_002
TEST_OWNER = "quorum-test"
TEST_REPO = "sandbox-task"
TEST_PR_NUMBER = 77
TEST_HEAD_SHA = "task-head-sha"

RAW_DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,5 +1,5 @@ def compute_total(items):
 def compute_total(items):
     total = 0
     for item in items:
-        total += item.price
+        total += item.price * item.quantity
     return total
"""

CONTEXTS = [
    {
        "file_path": "billing.py",
        "surrounding_context": "def compute_total(items):\n    total = 0\n    return total\n",
        "surrounding_context_start_line": 1,
        "changed_lines": [4],
        "patch_text": "",
        "ast_annotations": [],
    }
]


class StubBugAgent:
    agent_name = "bug"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="bug",
                category="BUG",
                severity="high",
                confidence=0.9,
                file_path="billing.py",
                line_start=4,
                line_end=4,
                title="Missing quantity multiplier",
                description="total is computed without multiplying by quantity.",
            )
        ]


class StubSecurityAgent:
    agent_name = "security"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="security",
                category="SECURITY",
                severity="critical",
                confidence=0.8,
                file_path="billing.py",
                line_start=4,
                line_end=4,
                title="Hardcoded secret",
                description="Looks like a hardcoded credential.",
                cvss_score=9.1,
                cwe_id="CWE-798",
            )
        ]


class StubPerformanceAgent:
    agent_name = "performance"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="performance",
                category="PERFORMANCE",
                severity="medium",
                confidence=0.6,
                file_path="billing.py",
                line_start=3,
                line_end=3,
                title="n plus one query",
                description="Loop body issues a query per iteration.",
                impact_score=1.2,
            )
        ]


class NoOpContextOracle:
    """Stands in for the real Context Oracle (app/agents/context_oracle.py)
    so these tests never make a real LLM call for change-intent
    extraction — same rationale as StubConflictResolver below."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def extract_change_intent(self, pr_title, pr_description):
        return None


class StubConflictResolver:
    """Stub for the real ConflictResolver (Weekend 10): the Bug/Security
    stub findings above happen to land on the same line, which can trip
    conflict detection — this avoids a real LLM call (no OPENAI_API_KEY
    here) if that happens. The 3-turn debate itself is covered by
    tests/test_conflict_resolver.py.
    """

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def resolve(self, finding_a, finding_b):
        from app.agents.conflict_resolver import ConflictVerdictResult

        return ConflictVerdictResult(
            winning_agent=None,
            confidence=0.9,
            trade_off_summary="stub verdict",
            conditions=None,
            escalate_to_human=False,
            combined_suggestion=None,
            debate_log=[{}, {}, {}],
        )


class StubGithubClient:
    def __init__(self, *args, **kwargs):
        self.create_review_calls = []
        self.closed = False

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append(
            {"owner": owner, "repo": repo, "pr_number": pr_number, "commit_id": commit_id, "comments": comments}
        )
        return {"id": 1}

    async def aclose(self):
        self.closed = True


class GarbledPatchConflictResolver(StubConflictResolver):
    """A resolver whose judge otherwise succeeds normally (high confidence,
    not escalated) but whose combined_suggestion is garbled — unbalanced
    brackets, the signature of truncated LLM output — to test the patch
    validation gate independent of the escalate-on-failure path."""

    async def resolve(self, finding_a, finding_b):
        from app.agents.conflict_resolver import ConflictVerdictResult

        return ConflictVerdictResult(
            winning_agent=None,
            confidence=0.9,
            trade_off_summary="stub verdict",
            conditions=None,
            escalate_to_human=False,
            combined_suggestion="def f(x:\n    return {'total': x",  # unbalanced parens/braces
            debate_log=[{}, {}, {}],
        )


@pytest.fixture
def review_job():
    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID,
        owner=TEST_OWNER,
        name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}",
        webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session,
        repository_id=repository.id,
        pr_number=TEST_PR_NUMBER,
        pr_title="Fix billing total",
        head_sha=TEST_HEAD_SHA,
        base_sha="base-sha",
    )
    session.close()

    yield job

    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


@pytest.mark.asyncio
async def test_run_review_pipeline_persists_findings_posts_review_and_completes_job(
    review_job, monkeypatch
):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubBugAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"
        assert completed_job.completed_at is not None

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        assert len(findings) == 3, "Bug, Security, and Performance agents' findings should all be merged"
        by_category = {f.category: f for f in findings}
        assert by_category["BUG"].title == "Missing quantity multiplier"
        assert by_category["SECURITY"].title == "Hardcoded secret"
        assert by_category["SECURITY"].cvss_score == 9.1
        assert by_category["SECURITY"].cwe_id == "CWE-798"
        assert by_category["PERFORMANCE"].title == "n plus one query"
        assert by_category["PERFORMANCE"].impact_score == 1.2

        latency = completed_job.latency_breakdown
        assert latency is not None
        assert {"agent_seconds", "per_agent_seconds", "posting_seconds", "total_seconds"} <= latency.keys()
        assert isinstance(latency["per_agent_seconds"], dict)
        assert {"bug", "security", "performance", "quality", "test_coverage"} <= latency["per_agent_seconds"].keys()
        for key in ("agent_seconds", "posting_seconds", "total_seconds"):
            assert isinstance(latency[key], (int, float))
    finally:
        session.close()


@pytest.mark.asyncio
async def test_run_review_pipeline_survives_one_agent_raising(review_job, monkeypatch):
    # Weekend 12 hardening: a single agent's exception is isolated inside
    # its own graph node (app/orchestrator/graph.py's `node()`) and logged,
    # not propagated — so the other agents' findings still get persisted
    # and posted, and the job still completes.
    class ExplodingAgent(StubBugAgent):
        async def analyze(self, context, change_intent=None):
            raise RuntimeError("boom")

    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", ExplodingAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        categories = {f.category for f in findings}
        assert "BUG" not in categories, "the exploding agent should contribute no findings"
        assert "SECURITY" in categories
        assert "PERFORMANCE" in categories
    finally:
        session.close()


@pytest.mark.asyncio
async def test_run_review_pipeline_marks_job_failed_on_exception_outside_agent_nodes(review_job, monkeypatch):
    # A failure *outside* the per-agent try/except (e.g. GitHub posting
    # itself raising) must still fail the whole job — isolation is
    # per-agent-node, not blanket exception-swallowing.
    class ExplodingGithubClient(StubGithubClient):
        async def create_review(self, *args, **kwargs):
            raise RuntimeError("github is down")

    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubBugAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", ExplodingGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        failed_job = session.get(ReviewJob, review_job.id)
        assert failed_job.status == "failed"
        assert "github is down" in failed_job.error_message
    finally:
        session.close()


@pytest.mark.asyncio
async def test_run_review_pipeline_keeps_findings_when_the_final_commit_fails_after_posting(review_job, monkeypatch):
    # Audit fix: findings/conflicts now commit BEFORE the GitHub post, not
    # after — so a failure in the *final* post-posting commit (DB hiccup,
    # pool exhaustion) must not roll back the findings a review that's
    # already live on GitHub depends on. Previously this exact scenario
    # wiped the whole Finding/ConflictVerdict batch, leaving a real GitHub
    # review with zero record of it in the DB.
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubBugAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    original_commit = SASession.commit
    calls = {"n": 0}

    def flaky_commit(self, *args, **kwargs):
        calls["n"] += 1
        # Call order: 1) status -> "running", 2) findings/conflicts
        # (before posting — the fix under test), 3) the final
        # post-posting commit, which is the one that fails here.
        if calls["n"] == 3:
            raise RuntimeError("db pool exhausted")
        return original_commit(self, *args, **kwargs)

    monkeypatch.setattr(SASession, "commit", flaky_commit)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        failed_job = session.get(ReviewJob, review_job.id)
        assert failed_job.status == "failed"
        assert "db pool exhausted" in failed_job.error_message

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        assert len(findings) == 3, "findings committed before posting must survive a later commit failure"
    finally:
        session.close()


@pytest.mark.asyncio
async def test_run_review_pipeline_discards_a_garbled_combined_suggestion(review_job, monkeypatch):
    # Audit fix: a debate verdict can succeed (high confidence, not
    # escalated) while still carrying a garbled combined_suggestion — this
    # must not end up posted verbatim as a GitHub suggestion block.
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubBugAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", GarbledPatchConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        by_category = {f.category: f for f in findings}
        # Bug and Security land on the same line -> conflict -> debate; both
        # survive (no clear winner) but neither should carry the garbled patch.
        assert by_category["BUG"].suggested_diff is None
        assert by_category["SECURITY"].suggested_diff is None
    finally:
        session.close()


@pytest.mark.asyncio
async def test_run_review_pipeline_missing_job_id_is_a_noop(monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubBugAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    # should not raise even though this review job doesn't exist
    await _run_review_pipeline(str(uuid.uuid4()), CONTEXTS, RAW_DIFF)
