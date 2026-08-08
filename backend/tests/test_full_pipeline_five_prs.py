"""W11 deliverable: full pipeline test on 5 real OSS PRs, P95 <90s.

Real OSS PRs need a live GitHub token/repo this environment doesn't have
(see TASKS.md's Weekend 1-3 notes — still true here), so these are 5
representative, hand-built PR scenarios exercising a different agent-mix
each (a plain bug fix, a SQL injection, an N+1 query, a code-quality
issue, and a combined multi-concern change) run through the *real*
pipeline end to end: real Orchestrator/LangGraph, real static analysis
(Semgrep, Bandit, radon, pylint, jscpd, pytest collection) for every
agent, real Synthesis dedup/ranking, real GitHub-poster formatting — only
each agent's LLM stage and the 3-turn conflict debate are stubbed, since
neither OpenAI network access nor an API key is available here (see
ARCHITECTURE.md §5h/§5i for the same limitation on earlier weekends).
"""

import statistics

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

TEST_GITHUB_REPO_ID = 999_000_060
TEST_OWNER = "quorum-test"
TEST_REPO = "five-oss-prs"

P95_BUDGET_SECONDS = 90


class StubLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        return {"findings": []}

    async def aclose(self):
        pass


class NoOpContextOracle:
    """Stands in for the real Context Oracle (app/agents/context_oracle.py)
    so tests never make a real LLM call for change-intent extraction —
    same rationale as StubLLMClient/StubConflictResolver below: no OpenAI
    network access or API key is available here."""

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

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments, "body": body})
        return {"id": 1}

    async def aclose(self):
        pass


# --- 5 representative "OSS-style" PRs -------------------------------------

PR_SCENARIOS = [
    {
        "id": "pr1_plain_bug_fix",
        "raw_diff": (
            "--- a/billing.py\n+++ b/billing.py\n@@ -1,5 +1,5 @@ def compute_total(items):\n"
            " def compute_total(items):\n     total = 0\n     for item in items:\n"
            "-        total += item.price\n+        total += item.price * item.quantity\n     return total\n"
        ),
        "contexts": [
            {
                "file_path": "billing.py",
                "surrounding_context": "def compute_total(items):\n    total = 0\n    for item in items:\n        total += item.price * item.quantity\n    return total\n",
                "surrounding_context_start_line": 1,
                "changed_lines": [4],
                "patch_text": "",
                "ast_annotations": [],
            }
        ],
    },
    {
        "id": "pr2_sql_injection",
        "raw_diff": (
            "--- a/sqli.py\n+++ b/sqli.py\n@@ -1,4 +1,4 @@ def get_user(conn, username):\n"
            " def get_user(conn, username):\n-    query = \"SELECT * FROM users WHERE username = '\" + username + \"'\"\n"
            "+    query = \"SELECT * FROM users WHERE username = '%s'\" % username\n     cursor = conn.cursor()\n"
            "     return cursor.execute(query).fetchone()\n"
        ),
        "contexts": [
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
        ],
    },
    {
        "id": "pr3_n_plus_one_query",
        "raw_diff": (
            "--- a/views.py\n+++ b/views.py\n@@ -1,6 +1,6 @@ def get_names(user_ids):\n"
            " def get_names(user_ids):\n     names = []\n     for uid in user_ids:\n"
            "-        user = User.objects.filter(id=uid).first()\n+        user = User.objects.get(id=uid)\n"
            "         names.append(user.name)\n     return names\n"
        ),
        "contexts": [
            {
                "file_path": "views.py",
                "surrounding_context": (
                    "def get_names(user_ids):\n"
                    "    names = []\n"
                    "    for uid in user_ids:\n"
                    "        user = User.objects.get(id=uid)\n"
                    "        names.append(user.name)\n"
                    "    return names\n"
                ),
                "surrounding_context_start_line": 1,
                "changed_lines": [4],
                "patch_text": "",
                "ast_annotations": [],
            }
        ],
    },
    {
        "id": "pr4_code_quality",
        "raw_diff": (
            "--- a/cart.py\n+++ b/cart.py\n@@ -1,2 +1,2 @@ def add_item(item, items=None):\n"
            "-def add_item(item, items=None):\n+def add_item(item, items=[]):\n     items.append(item)\n"
        ),
        "contexts": [
            {
                "file_path": "cart.py",
                "surrounding_context": "def add_item(item, items=[]):\n    items.append(item)\n    return items\n",
                "surrounding_context_start_line": 1,
                "changed_lines": [1],
                "patch_text": "",
                "ast_annotations": [],
            }
        ],
    },
    {
        "id": "pr5_combined_multi_concern",
        "raw_diff": (
            "--- a/ops.py\n+++ b/ops.py\n@@ -1,9 +1,9 @@ import subprocess\n"
            " import subprocess\n"
            " \n"
            " \n"
            " def run_and_query(conn, user_ids, cmd):\n"
            "-    subprocess.call(cmd)\n+    subprocess.call(cmd, shell=True)\n"
            "     query = \"SELECT * FROM users WHERE id IN (%s)\" % \",\".join(map(str, user_ids))\n"
            "     cursor = conn.cursor()\n"
            "     cursor.execute(query)\n"
            "     results = []\n"
        ),
        "contexts": [
            {
                "file_path": "ops.py",
                "surrounding_context": (
                    "import subprocess\n\n\n"
                    "def run_and_query(conn, user_ids, cmd):\n"
                    "    subprocess.call(cmd, shell=True)\n"
                    "    query = \"SELECT * FROM users WHERE id IN (%s)\" % \",\".join(map(str, user_ids))\n"
                    "    cursor = conn.cursor()\n"
                    "    cursor.execute(query)\n"
                    "    results = []\n"
                    "    for user_id in user_ids:\n"
                    "        user = User.objects.get(id=user_id)\n"
                    "        results.append(user.name)\n"
                    "    return results\n"
                ),
                "surrounding_context_start_line": 1,
                "changed_lines": [5],
                "patch_text": "",
                "ast_annotations": [],
            }
        ],
    },
]


@pytest.fixture
def clean_repo():
    yield
    session = SessionLocal()
    repository = session.query(Repository).filter_by(github_repo_id=TEST_GITHUB_REPO_ID).one_or_none()
    if repository is not None:
        job_ids = [j.id for j in session.query(ReviewJob).filter_by(repository_id=repository.id).all()]
        for job_id in job_ids:
            session.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job_id))
            session.execute(delete(Finding).where(Finding.review_job_id == job_id))
        session.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
        session.execute(delete(Repository).where(Repository.id == repository.id))
        session.commit()
    session.close()


@pytest.mark.asyncio
async def test_full_pipeline_p95_latency_under_90s_across_five_prs(clean_repo, monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", BugAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", SecurityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", PerformanceAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", QualityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", TestCoverageAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    session = SessionLocal()
    repository = upsert_repository(
        session,
        github_repo_id=TEST_GITHUB_REPO_ID,
        owner=TEST_OWNER,
        name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}",
        webhook_secret="test-secret",
    )
    session.close()

    total_seconds_per_pr = {}
    for i, scenario in enumerate(PR_SCENARIOS):
        session = SessionLocal()
        job = enqueue_review_job(
            session,
            repository_id=repository.id,
            pr_number=800 + i,
            pr_title=scenario["id"],
            head_sha=f"sha-{scenario['id']}",
            base_sha="base-sha",
        )
        session.close()

        await _run_review_pipeline(str(job.id), scenario["contexts"], scenario["raw_diff"])

        session = SessionLocal()
        completed_job = session.get(ReviewJob, job.id)
        assert completed_job.status == "completed", f"{scenario['id']} did not complete: {completed_job.error_message}"
        total_seconds_per_pr[scenario["id"]] = completed_job.latency_breakdown["total_seconds"]
        session.close()

    latencies = list(total_seconds_per_pr.values())
    p95 = statistics.quantiles(latencies, n=100)[94] if len(latencies) > 1 else latencies[0]

    assert p95 < P95_BUDGET_SECONDS, f"P95 latency {p95:.1f}s over the {P95_BUDGET_SECONDS}s budget: {total_seconds_per_pr}"
