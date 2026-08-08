"""Weekend 12: per-stage latency regression budgets from ARCHITECTURE.md §5k
— ingest<3s, agents<50s, conflict<25s, synthesis<10s, post<5s. Each stage is
measured against its own budget independently, on top of Weekend 6-11's
existing end-to-end P95 checks, so a regression in one stage doesn't need to
wait for the aggregate budget to catch it.
"""

import time

import pytest
from sqlalchemy import delete

from app.agents.bug_agent import BugAgentV0
from app.agents.performance_agent import PerformanceAgentV0
from app.agents.quality_agent import CodeQualityAgent
from app.agents.security_agent import SecurityAgentV0
from app.agents.tasks import _run_review_pipeline
from app.agents.test_coverage_agent import TestCoverageAgent
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.services.ingestion import enqueue_review_job, ingest_pull_request, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_070
TEST_OWNER = "quorum-test"
TEST_REPO = "latency-budgets"
TEST_PR_NUMBER = 850
TEST_HEAD_SHA = "latency-head-sha"

INGEST_BUDGET_SECONDS = 3
AGENTS_BUDGET_SECONDS = 50
CONFLICT_BUDGET_SECONDS = 25
SYNTHESIS_BUDGET_SECONDS = 10
POST_BUDGET_SECONDS = 5

SAMPLE_SOURCE = "def compute_total(items):\n    total = 0\n    for item in items:\n        total += item.price * item.quantity\n    return total\n"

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
        "surrounding_context": SAMPLE_SOURCE,
        "surrounding_context_start_line": 1,
        "changed_lines": [4],
        "patch_text": "",
        "ast_annotations": [],
    }
]


class StubLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        return {"findings": []}

    async def aclose(self):
        pass


class NoOpContextOracle:
    """Stands in for the real Context Oracle (app/agents/context_oracle.py)
    so this test never makes a real LLM call for change-intent
    extraction — same rationale as StubConflictResolver below."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def extract_change_intent(self, pr_title, pr_description):
        return None


class StubConflictResolver:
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


class BugAgentStubLLM(BugAgentV0):
    def __init__(self, *args, **kwargs):
        super().__init__(llm_client=StubLLMClient())


class SecurityAgentStubLLM(SecurityAgentV0):
    def __init__(self, *args, **kwargs):
        super().__init__(llm_client=StubLLMClient())


class PerformanceAgentStubLLM(PerformanceAgentV0):
    def __init__(self, *args, **kwargs):
        super().__init__(llm_client=StubLLMClient())


class QualityAgentStubLLM(CodeQualityAgent):
    def __init__(self, *args, **kwargs):
        super().__init__(llm_client=StubLLMClient())


class TestCoverageAgentStubLLM(TestCoverageAgent):
    def __init__(self, *args, known_test_names=frozenset(), **kwargs):
        super().__init__(llm_client=StubLLMClient(), known_test_names=known_test_names)


class StubGithubClient:
    def __init__(self, *args, **kwargs):
        self.create_review_calls = []

    async def get_pr(self, owner, repo, pr_number):
        return {"number": pr_number, "title": "t", "head": {"sha": TEST_HEAD_SHA}, "base": {"sha": "base"}}

    async def get_pr_files(self, owner, repo, pr_number):
        return [{"filename": "billing.py", "status": "modified"}]

    async def get_pr_diff(self, owner, repo, pr_number):
        return RAW_DIFF

    async def get_file_content(self, owner, repo, path, ref):
        return SAMPLE_SOURCE

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments})
        return {"id": 1}

    async def aclose(self):
        pass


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
async def test_ingest_stage_stays_under_budget():
    # ingest_pull_request itself isn't timed internally (that's the webhook
    # handler's job, see app/routers/webhook.py's ingest_seconds) — this
    # test's own wall clock is the proxy, since everything here is fully
    # local/stubbed (no real network latency that would mask a regression).
    github = StubGithubClient()
    session = SessionLocal()
    try:
        start = time.monotonic()
        review_job, _contexts, _raw_diff = await ingest_pull_request(
            github,
            session,
            owner=TEST_OWNER,
            repo=TEST_REPO,
            github_repo_id=TEST_GITHUB_REPO_ID + 1,
            webhook_secret="test-secret",
            pr_number=TEST_PR_NUMBER,
        )
        elapsed = time.monotonic() - start
        assert elapsed < INGEST_BUDGET_SECONDS, f"ingest took {elapsed:.2f}s, over the {INGEST_BUDGET_SECONDS}s budget"
    finally:
        session.execute(delete(ReviewJob).where(ReviewJob.repository_id == review_job.repository_id))
        session.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID + 1))
        session.commit()
        session.close()


@pytest.mark.asyncio
async def test_agent_conflict_synthesis_post_stages_stay_under_budget(review_job, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", BugAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", SecurityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", PerformanceAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", QualityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", TestCoverageAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"
        latency = completed_job.latency_breakdown

        assert latency["agents_wall_seconds"] < AGENTS_BUDGET_SECONDS, (
            f"agents stage took {latency['agents_wall_seconds']}s, over the {AGENTS_BUDGET_SECONDS}s budget"
        )
        assert latency["conflict_seconds"] < CONFLICT_BUDGET_SECONDS, (
            f"conflict stage took {latency['conflict_seconds']}s, over the {CONFLICT_BUDGET_SECONDS}s budget"
        )
        assert latency["synthesis_seconds"] < SYNTHESIS_BUDGET_SECONDS, (
            f"synthesis stage took {latency['synthesis_seconds']}s, over the {SYNTHESIS_BUDGET_SECONDS}s budget"
        )
        assert latency["posting_seconds"] < POST_BUDGET_SECONDS, (
            f"posting stage took {latency['posting_seconds']}s, over the {POST_BUDGET_SECONDS}s budget"
        )
    finally:
        session.close()
