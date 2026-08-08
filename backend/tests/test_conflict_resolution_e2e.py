import pytest
from sqlalchemy import delete

from app.agents.base import FindingsObject
from app.agents.conflict_resolver import ConflictResolver
from app.agents.tasks import _run_review_pipeline
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_GITHUB_REPO_ID = 999_000_050
TEST_OWNER = "quorum-test"
TEST_REPO = "conflict-e2e"
TEST_PR_NUMBER = 701
TEST_HEAD_SHA = "conflict-head-sha"

RAW_DIFF = """--- a/query_builder.py
+++ b/query_builder.py
@@ -1,4 +1,4 @@ def build_query(conn, ids):
 def build_query(conn, ids):
-    query = "SELECT * FROM items"
+    query = "SELECT * FROM items WHERE id IN (%s)" % ",".join(str(i) for i in ids)
     cursor = conn.cursor()
     return cursor.execute(query)
"""

CONTEXTS = [
    {
        "file_path": "query_builder.py",
        "surrounding_context": (
            "def build_query(conn, ids):\n"
            '    query = "SELECT * FROM items WHERE id IN (%s)" % ",".join(str(i) for i in ids)\n'
            "    cursor = conn.cursor()\n"
            "    return cursor.execute(query)\n"
        ),
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }
]

# Calibrated to land below the 0.2 semantic-conflict threshold (see
# tests/test_conflict_detection.py) while sharing the same line, so this
# exercises real spatial + semantic conflict detection, not a stub.
SECURITY_FINDING = FindingsObject(
    agent_name="security",
    category="SECURITY",
    severity="high",
    confidence=0.7,
    file_path="query_builder.py",
    line_start=2,
    line_end=2,
    title="SQL injection vulnerability in this query",
    description="User input is concatenated directly into SQL.",
    cvss_score=8.6,
    cwe_id="CWE-89",
)

PERFORMANCE_FINDING = FindingsObject(
    agent_name="performance",
    category="PERFORMANCE",
    severity="medium",
    confidence=0.6,
    file_path="query_builder.py",
    line_start=2,
    line_end=2,
    title="This loop should be optimized to avoid repeated computation on every iteration",
    description="Building this string on every call is wasteful for large id lists.",
    impact_score=1.4,
)

JUDGE_VERDICT = {
    "winning_agent": "security",
    "confidence": 0.85,
    "trade_off_summary": "SQL injection risk outweighs the minor string-building overhead.",
    "conditions": "Use parameterized queries; the performance concern becomes moot once fixed.",
    "escalate_to_human": False,
    "combined_suggestion": "Use a parameterized IN clause instead of string interpolation.",
}


class StubEmptyAgent:
    def __init__(self, *args, **kwargs):
        pass

    async def analyze(self, context, change_intent=None):
        return []


class StubSecurityAgent(StubEmptyAgent):
    async def analyze(self, context, change_intent=None):
        return [SECURITY_FINDING]


class StubPerformanceAgent(StubEmptyAgent):
    async def analyze(self, context, change_intent=None):
        return [PERFORMANCE_FINDING]


class ScriptedLLMClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def complete_json(self, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        return self.responses.pop(0)

    async def aclose(self):
        pass


class NoOpContextOracle:
    """Stands in for the real Context Oracle (app/agents/context_oracle.py)
    so this test never makes a real LLM call for change-intent
    extraction — same rationale as ConflictResolverRealLogicStubLLM below."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def extract_change_intent(self, pr_title, pr_description):
        return None


class ConflictResolverRealLogicStubLLM(ConflictResolver):
    """The real ConflictResolver (real 3-turn orchestration, real
    escalation-threshold logic) with only the underlying LLM client
    scripted — network access to a real OPENAI_API_KEY isn't available in
    this environment."""

    def __init__(self, *args, **kwargs):
        super().__init__(
            llm_client=ScriptedLLMClient(
                [
                    {"finding_a_defense": "SQL injection is a real, exploitable risk here.", "finding_b_defense": "String rebuilding on every call is wasteful."},
                    {"finding_a_rebuttal": "The overhead is negligible next to the injection risk.", "finding_b_rebuttal": "A parameterized query would fix both concerns at once."},
                    JUDGE_VERDICT,
                ]
            )
        )


ESCALATED_JUDGE_VERDICT = {
    "winning_agent": None,
    "confidence": 0.3,
    "trade_off_summary": "Both concerns are legitimate; a human should weigh in.",
    "conditions": None,
    "escalate_to_human": True,
    # Even an escalated (no clear winner) verdict can still offer its best
    # patch as a starting point for the human reviewer — post-launch
    # "Nitrous" upgrade.
    "combined_suggestion": "Use a parameterized IN clause instead of string interpolation.",
}


class ConflictResolverEscalatedStubLLM(ConflictResolver):
    def __init__(self, *args, **kwargs):
        super().__init__(
            llm_client=ScriptedLLMClient(
                [
                    {"finding_a_defense": "...", "finding_b_defense": "..."},
                    {"finding_a_rebuttal": "...", "finding_b_rebuttal": "..."},
                    ESCALATED_JUDGE_VERDICT,
                ]
            )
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
        pr_title="Filter items by id list",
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
async def test_security_vs_performance_conflict_is_detected_resolved_and_persisted(review_job, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", ConflictResolverRealLogicStubLLM)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        completed_job = session.get(ReviewJob, review_job.id)
        assert completed_job.status == "completed"
        assert completed_job.latency_breakdown["conflict_count"] == 1
        assert completed_job.latency_breakdown["escalated_conflict_count"] == 0

        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        assert len(findings) == 2
        by_category = {f.category: f for f in findings}
        security_row = by_category["SECURITY"]
        performance_row = by_category["PERFORMANCE"]

        # security won -> performance's finding is superseded, security stays active
        assert security_row.status == "active"
        assert performance_row.status == "superseded"

        verdicts = session.query(ConflictVerdict).filter_by(review_job_id=review_job.id).all()
        assert len(verdicts) == 1
        verdict = verdicts[0]
        assert verdict.winning_agent == "security"
        assert verdict.confidence == 0.85
        assert verdict.escalate_to_human is False
        assert {verdict.finding_a_id, verdict.finding_b_id} == {security_row.id, performance_row.id}
        assert "parameterized" in verdict.combined_suggestion.lower()

        # full 3-turn debate_log stored, all 3 turns present
        assert len(verdict.debate_log) == 3
        assert "finding_a_defense" in verdict.debate_log[0]
        assert "finding_a_rebuttal" in verdict.debate_log[1]
        assert verdict.debate_log[2] == JUDGE_VERDICT
    finally:
        session.close()


@pytest.mark.asyncio
async def test_debate_combined_suggestion_reaches_the_winning_findings_posted_comment(review_job, monkeypatch):
    """Post-launch "Nitrous" upgrade: the judge's adjudicated patch
    (combined_suggestion) — not just whichever solo suggested_diff the
    winning agent proposed before the debate — is what actually gets
    posted to GitHub as the ```suggestion``` block on the surviving
    finding."""
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", ConflictResolverRealLogicStubLLM)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    github_client = StubGithubClient()
    monkeypatch.setattr("app.agents.tasks.GithubClient", lambda: github_client)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        security_row = session.query(Finding).filter_by(review_job_id=review_job.id, category="SECURITY").one()
        assert security_row.suggested_diff == "Use a parameterized IN clause instead of string interpolation."
    finally:
        session.close()

    assert len(github_client.create_review_calls) == 1
    posted_bodies = [c["body"] for c in github_client.create_review_calls[0]["comments"]]
    assert any("```suggestion" in body and "parameterized IN clause" in body for body in posted_bodies), (
        "the debate's adjudicated patch should be posted as a GitHub suggestion block"
    )


@pytest.mark.asyncio
async def test_escalated_conflict_still_applies_combined_suggestion_to_both_findings(review_job, monkeypatch):
    """An escalated (no clear winner) verdict can still carry the judge's
    best-effort patch — both surviving findings get it, since neither is
    marked wrong, giving the human reviewer a concrete starting point."""
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", StubSecurityAgent)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", StubPerformanceAgent)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", StubEmptyAgent)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", ConflictResolverEscalatedStubLLM)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    await _run_review_pipeline(str(review_job.id), CONTEXTS, RAW_DIFF)

    session = SessionLocal()
    try:
        findings = session.query(Finding).filter_by(review_job_id=review_job.id).all()
        assert len(findings) == 2
        for finding in findings:
            assert finding.status == "escalated"
            assert finding.suggested_diff == "Use a parameterized IN clause instead of string interpolation."
    finally:
        session.close()
