import pytest
from sqlalchemy import delete

from app.agents.security_agent import SecurityAgentV0 as RealSecurityAgentV0
from app.agents.tasks import _run_review_pipeline
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_030
TEST_OWNER = "quorum-test"
TEST_REPO = "sqli-e2e"
TEST_PR_NUMBER = 501
TEST_HEAD_SHA = "sqli-head-sha"

# A real, Bandit-flaggable SQL injection (B608 / CWE-89), end to end: no
# stubbed static-analysis results anywhere in this test.
RAW_DIFF = """--- a/sqli.py
+++ b/sqli.py
@@ -1,4 +1,4 @@ def get_user(conn, username):
 def get_user(conn, username):
-    query = "SELECT * FROM users WHERE username = '" + username + "'"
+    query = "SELECT * FROM users WHERE username = '%s'" % username
     cursor = conn.cursor()
     return cursor.execute(query).fetchone()
"""

CONTEXTS = [
    {
        "file_path": "sqli.py",
        "surrounding_context": (
            "def get_user(conn, username):\n"
            "    query = \"SELECT * FROM users WHERE username = '%s'\" % username\n"
            "    cursor = conn.cursor()\n"
            "    return cursor.execute(query).fetchone()\n"
        ),
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }
]


class StubBugAgent:
    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return []


class NoOpContextOracle:
    """Stands in for the real Context Oracle (app/agents/context_oracle.py)
    so this test never makes a real LLM call for change-intent
    extraction."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def extract_change_intent(self, pr_title, pr_description):
        return None


class StubLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        return {"findings": []}

    async def aclose(self):
        pass


class SecurityAgentRealStaticStubbedLLM(RealSecurityAgentV0):
    """The real SecurityAgentV0 (real Bandit subprocess, real CVSS scoring,
    real caching/static-first-filter logic) with only its two network-bound
    dependencies (OpenAI, NVD) swapped for stubs — network access to either
    is unavailable in this environment (see TASKS.md W05 notes)."""

    def __init__(self, *args, **kwargs):
        super().__init__(llm_client=StubLLMClient())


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
        pr_title="Fix user lookup",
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
async def test_known_sql_injection_pr_produces_cvss_scored_finding_and_gets_posted(review_job, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubBugAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", SecurityAgentRealStaticStubbedLLM)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    github_client = StubGithubClient()
    monkeypatch.setattr("app.agents.tasks.GithubClient", lambda: github_client)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        security_findings = [f for f in findings if f.category == "SECURITY"]
        assert len(security_findings) >= 1

        sqli_finding = next(f for f in security_findings if f.cwe_id == "CWE-89")
        assert sqli_finding.cvss_score is not None
        assert 0.0 < sqli_finding.cvss_score <= 10.0
        assert sqli_finding.line_start == 2
    finally:
        session.close()

    # and it actually made it into the posted GitHub review, CVSS score visible
    assert len(github_client.create_review_calls) == 1
    comment_bodies = [c["body"] for c in github_client.create_review_calls[0]["comments"]]
    assert any("SQL" in body.upper() and "CVSS" in body for body in comment_bodies)