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
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_040
TEST_OWNER = "quorum-test"
TEST_REPO = "five-agent-perf"
TEST_PR_NUMBER = 601
TEST_HEAD_SHA = "five-agent-head-sha"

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

# A single ~200-line function. Real, unstubbed static analysis runs over it
# for all 5 agents (Semgrep, Bandit, radon+AST, pylint+jscpd+SOLID, pytest
# collection+assertion-quality) — only each agent's *LLM* stage is stubbed,
# since network access to OpenAI isn't available in this environment.
_PADDING_LINES = "\n".join(f"    step_{i} = {i}" for i in range(190))
LARGE_CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": f"def compute_total(items):\n{_PADDING_LINES}\n    total = 0\n    for item in items:\n        total += item.price * item.quantity\n    return total\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [194],
    "patch_text": "",
    "ast_annotations": [{"name": "compute_total", "language": "python", "start_line": 1, "end_line": 197, "source": "..."}],
}


class StubLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        return {"findings": []}

    async def aclose(self):
        pass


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

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments})
        return {"id": 1}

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
    """Real static analysis over a 200-line function can produce findings
    that spatially+semantically conflict — stubbed so that possibility
    never reaches a real LLM call (no OPENAI_API_KEY here). The 3-turn
    debate itself is covered by tests/test_conflict_resolver.py.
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
        pr_title="Large PR",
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
async def test_five_agents_complete_within_budget_with_per_agent_latency_logged(review_job, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", BugAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", SecurityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", PerformanceAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", QualityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", TestCoverageAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), [LARGE_CONTEXT], RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"

        latency = completed_job.latency_breakdown
        assert latency["total_seconds"] < 50, f"5-agent run took {latency['total_seconds']}s, over the 50s budget"

        per_agent = latency["per_agent_seconds"]
        assert {"bug", "security", "performance", "quality", "test_coverage"} <= per_agent.keys()
        assert all(isinstance(seconds, (int, float)) for seconds in per_agent.values())
    finally:
        session.close()
