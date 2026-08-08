import pytest
from sqlalchemy import delete

from app.agents.base import FindingsObject
from app.agents.tasks import _run_review_pipeline
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, RepositoryPreferences, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_050
TEST_OWNER = "quorum-test"
TEST_REPO = "synthesis-pipeline"
TEST_PR_NUMBER = 701
TEST_HEAD_SHA = "synthesis-head-sha"

RAW_DIFF = """--- a/auth.py
+++ b/auth.py
@@ -1,2 +1,2 @@ def get_token():
 def get_token():
-    return "old"
+    return "AKIAIOSFODNN7EXAMPLE"
"""

CONTEXTS = [
    {
        "file_path": "auth.py",
        "surrounding_context": 'def get_token():\n    return "AKIAIOSFODNN7EXAMPLE"\n',
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }
]


class StubDupAgentA:
    agent_name = "security"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="security",
                category="SECURITY",
                severity="critical",
                confidence=0.9,
                file_path="auth.py",
                line_start=2,
                line_end=2,
                title="Hardcoded AWS access key detected",
                description="This looks like a hardcoded AWS credential in the source.",
                cvss_score=9.1,
            )
        ]


class StubDupAgentB:
    agent_name = "bug"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="bug",
                category="SECURITY",
                severity="high",
                confidence=0.6,
                file_path="auth.py",
                line_start=2,
                line_end=2,
                title="Hardcoded AWS access key detected",
                description="This appears to be a hardcoded AWS credential in the code.",
                cvss_score=7.0,
            )
        ]


class StubEmptyAgent:
    agent_name = "empty"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return []


class NoOpContextOracle:
    """Stands in for the real Context Oracle (app/agents/context_oracle.py)
    so this test never makes a real LLM call for change-intent
    extraction — same rationale as StubConflictResolver below."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def extract_change_intent(self, pr_title, pr_description):
        return None


class StubConflictResolver:
    """Stub for the real ConflictResolver (Weekend 10) so a spatially +
    semantically conflicting pair of stub findings never attempts a real
    LLM call (no OPENAI_API_KEY here). The 3-turn debate itself is covered
    by tests/test_conflict_resolver.py.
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

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments, "body": body})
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
        pr_title="Add token",
        head_sha=TEST_HEAD_SHA,
        base_sha="base-sha",
    )
    session.close()

    yield job

    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(RepositoryPreferences).where(RepositoryPreferences.repository_id == repository.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


@pytest.mark.asyncio
async def test_near_duplicate_findings_one_merged_only_primary_posted(review_job, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubDupAgentB)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubDupAgentA)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    github_client = StubGithubClient()
    monkeypatch.setattr("app.agents.tasks.GithubClient", lambda: github_client)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"
        assert completed_job.latency_breakdown["duplicate_count"] == 1

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        assert len(findings) == 2, "both findings stay in the DB for audit, even the merged one"

        statuses = sorted(f.status for f in findings)
        assert statuses == ["active", "merged"]

        # the higher-CVSS finding (security agent, 9.1) survives as primary
        primary = next(f for f in findings if f.status == "active")
        assert primary.agent_name == "security"
        assert primary.cvss_score == 9.1
    finally:
        session.close()

    assert len(github_client.create_review_calls) == 1
    comments = github_client.create_review_calls[0]["comments"]
    assert len(comments) == 1, "only the surviving primary finding should be posted, not its duplicate"


# Two separately-changed lines in one hunk, far enough apart (and about
# completely different topics) that dedup never merges them, but both
# still land inside the diff's mapped positions for posting.
ORDER_TEST_RAW_DIFF = """--- a/multi.py
+++ b/multi.py
@@ -1,5 +1,5 @@ def handler():
 def handler():
-    a = 1
+    a = 2
     b = 2
-    c = 3
+    c = 4
     return a
"""

ORDER_TEST_CONTEXTS = [
    {
        "file_path": "multi.py",
        "surrounding_context": "def handler():\n    a = 2\n    b = 2\n    c = 4\n    return a\n",
        "surrounding_context_start_line": 1,
        "changed_lines": [2, 4],
        "patch_text": "",
        "ast_annotations": [],
    }
]


class StubSecurityFinding:
    agent_name = "security"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="security",
                category="SECURITY",
                severity="high",
                confidence=0.6,
                file_path="multi.py",
                line_start=2,
                line_end=2,
                title="Hardcoded AWS access key detected",
                description="This looks like a hardcoded AWS credential.",
                cvss_score=7.0,
            )
        ]


class StubPerformanceFinding:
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
                file_path="multi.py",
                line_start=4,
                line_end=4,
                title="N plus one query detected",
                description="This loop issues a query per iteration.",
                impact_score=5.0,
            )
        ]


@pytest.mark.asyncio
async def test_repository_preferences_reweight_posting_order(review_job, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityFinding)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceFinding)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    github_client = StubGithubClient()
    monkeypatch.setattr("app.agents.tasks.GithubClient", lambda: github_client)

    # Default weights: SECURITY (cvss=7.0) outranks PERFORMANCE (impact=5.0).
    await _run_review_pipeline(str(review_job.id), ORDER_TEST_CONTEXTS, ORDER_TEST_RAW_DIFF)

    assert len(github_client.create_review_calls) == 1
    default_order_bodies = [c["body"] for c in github_client.create_review_calls[0]["comments"]]
    assert len(default_order_bodies) == 2
    assert "SECURITY" in default_order_bodies[0]
    assert "PERFORMANCE" in default_order_bodies[1]

    # Now downweight SECURITY enough that PERFORMANCE should rank first.
    session = SessionLocal()
    repository = session.query(Repository).filter_by(github_repo_id=TEST_GITHUB_REPO_ID).one()
    session.add(
        RepositoryPreferences(
            repository_id=repository.id,
            category_weights={"BUG": 1.0, "SECURITY": 0.1, "PERFORMANCE": 1.0, "QUALITY": 1.0, "TEST": 1.0},
        )
    )
    session.commit()
    session.close()

    second_job = enqueue_review_job(
        SessionLocal(),
        repository_id=repository.id,
        pr_number=TEST_PR_NUMBER + 1,
        pr_title="second run",
        head_sha=TEST_HEAD_SHA + "-2",
        base_sha="base-sha",
    )
    github_client_2 = StubGithubClient()
    monkeypatch.setattr("app.agents.tasks.GithubClient", lambda: github_client_2)

    await _run_review_pipeline(str(second_job.id), ORDER_TEST_CONTEXTS, ORDER_TEST_RAW_DIFF)

    reweighted_order_bodies = [c["body"] for c in github_client_2.create_review_calls[0]["comments"]]
    assert "PERFORMANCE" in reweighted_order_bodies[0]
    assert "SECURITY" in reweighted_order_bodies[1]

    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == second_job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == second_job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == second_job.id))
    cleanup.commit()
    cleanup.close()
