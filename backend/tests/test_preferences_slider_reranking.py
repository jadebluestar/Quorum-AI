"""TASKS.md W15: "Test: slider -> 0.2 for QUALITY -> new review ranks
QUALITY lower." Unlike test_synthesis_pipeline_integration.py's own
reweight test (which writes RepositoryPreferences directly via the ORM),
this one drives the change through the real `PUT /api/repositories/{id}/preferences`
HTTP endpoint — the same path Screen 4's slider actually calls — to prove
the full UI-facing contract, not just the DB-level Synthesis behavior.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.agents.base import FindingsObject
from app.agents.tasks import _run_review_pipeline
from app.core.auth import create_access_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, RepositoryPreferences, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_095
TEST_OWNER = "quorum-test"
TEST_REPO = "slider-rerank"

RAW_DIFF = """--- a/multi.py
+++ b/multi.py
@@ -1,3 +1,3 @@ def handler():
 def handler():
-    a = 1
+    a = 2
     return a
"""

async def _always_allowed(*args, **kwargs) -> bool:
    return True


@pytest.fixture(autouse=True)
def _allow_all_repository_access(monkeypatch):
    """Per-repository access control (post-launch, app/services/access_control.py)
    checks the requester's real GitHub permission on the repo — this repo
    doesn't exist on real GitHub, so this test stubs that check "allowed"
    and covers the check itself separately in tests/test_access_control.py."""
    monkeypatch.setattr("app.routers.api.user_can_access_repository", _always_allowed)


CONTEXTS = [
    {
        "file_path": "multi.py",
        "surrounding_context": "def handler():\n    a = 2\n    return a\n",
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }
]


class StubEmptyAgent:
    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return []


class StubQualityFinding:
    agent_name = "quality"

    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return [
            FindingsObject(
                agent_name="quality",
                category="QUALITY",
                severity="high",
                confidence=0.6,
                file_path="multi.py",
                line_start=2,
                line_end=2,
                title="God class detected",
                description="This class has too many responsibilities.",
                impact_score=9.0,
            )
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
                title="Weak hash function",
                description="MD5 is used for a security-sensitive value.",
                cvss_score=7.0,
            )
        ]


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
            winning_agent=None, confidence=0.9, trade_off_summary="stub", conditions=None,
            escalate_to_human=False, combined_suggestion=None, debate_log=[{}, {}, {}],
        )


class StubGithubClient:
    def __init__(self, *args, **kwargs):
        self.create_review_calls = []

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments})
        return {"id": 1}

    async def aclose(self):
        pass


def _auth_headers():
    token = create_access_token(github_user_id=1, login="maintainer", avatar_url=None)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def repository():
    session = SessionLocal()
    repo = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID,
        owner=TEST_OWNER,
        name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}",
        webhook_secret="test-secret",
    )
    session.refresh(repo)
    session.close()

    yield repo

    cleanup = SessionLocal()
    job_ids = [row.id for row in cleanup.query(ReviewJob.id).filter_by(repository_id=repo.id).all()]
    for job_id in job_ids:
        cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job_id))
        cleanup.execute(delete(Finding).where(Finding.review_job_id == job_id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.repository_id == repo.id))
    cleanup.execute(delete(RepositoryPreferences).where(RepositoryPreferences.repository_id == repo.id))
    cleanup.execute(delete(Repository).where(Repository.id == repo.id))
    cleanup.commit()
    cleanup.close()


async def _run_pipeline_for(repository, pr_number, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityFinding)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", StubQualityFinding)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    github_client = StubGithubClient()
    monkeypatch.setattr("app.agents.tasks.GithubClient", lambda: github_client)

    session = SessionLocal()
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=pr_number, pr_title="t", head_sha=f"sha-{pr_number}", base_sha="base"
    )
    session.close()

    await _run_review_pipeline(str(job.id), CONTEXTS, RAW_DIFF)
    return github_client


@pytest.mark.asyncio
async def test_quality_slider_down_to_0_2_reranks_quality_below_security(repository, monkeypatch):
    # Default weights: QUALITY impact_score=9.0 outranks SECURITY cvss=7.0.
    github_client = await _run_pipeline_for(repository, 301, monkeypatch)
    assert len(github_client.create_review_calls) == 1
    default_order = [c["body"] for c in github_client.create_review_calls[0]["comments"]]
    assert "QUALITY" in default_order[0]
    assert "SECURITY" in default_order[1]

    # The actual Screen 4 slider action: PUT /api/repositories/{id}/preferences.
    response = client.put(
        f"/api/repositories/{repository.id}/preferences",
        headers=_auth_headers(),
        json={"category_weights": {"QUALITY": 0.2}},
    )
    assert response.status_code == 200
    assert response.json()["category_weights"]["QUALITY"] == 0.2

    github_client_2 = await _run_pipeline_for(repository, 302, monkeypatch)
    assert len(github_client_2.create_review_calls) == 1
    reweighted_order = [c["body"] for c in github_client_2.create_review_calls[0]["comments"]]
    assert "SECURITY" in reweighted_order[0]
    assert "QUALITY" in reweighted_order[1]
