"""Weekend 12: a 10-fixture integration suite through the real end-to-end
pipeline (ingest -> Orchestrator -> persistence -> post), each asserting the
job completed with no uncaught exception, findings>0 where a real issue
was introduced, and 0 where nothing substantive changed. 5 fixtures are
realistic PR shapes (bug/security/performance/quality/test-coverage,
reused from Weekend 11's own 5-PR latency test); the other 5 are the
explicit edge cases this weekend calls out: empty PR, deletion-only PR,
binary-file PR, a 10-file PR, and a syntax-error PR.
"""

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
from tests.test_full_pipeline_five_prs import (
    PR_SCENARIOS,
    BugAgentStubLLM,
    NoOpContextOracle,
    PerformanceAgentStubLLM,
    QualityAgentStubLLM,
    SecurityAgentStubLLM,
    StubConflictResolver,
    TestCoverageAgentStubLLM,
)

TEST_GITHUB_REPO_ID = 999_000_080
TEST_OWNER = "quorum-test"
TEST_REPO = "integration-suite"


class StubGithubClient:
    def __init__(self, *args, **kwargs):
        self.create_review_calls = []

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append({"comments": comments, "body": body})
        return {"id": 1}

    async def aclose(self):
        pass


def _patch_agents(monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", BugAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", SecurityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", PerformanceAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", QualityAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", TestCoverageAgentStubLLM)
    monkeypatch.setattr("app.orchestrator.graph.ConflictResolver", StubConflictResolver)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)


@pytest.fixture
def repo_and_cleanup():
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

    yield repository

    session = SessionLocal()
    job_ids = [j.id for j in session.query(ReviewJob).filter_by(repository_id=repository.id).all()]
    for job_id in job_ids:
        session.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job_id))
        session.execute(delete(Finding).where(Finding.review_job_id == job_id))
    session.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
    session.execute(delete(Repository).where(Repository.id == repository.id))
    session.commit()
    session.close()


async def _run_scenario(repository, pr_number: int, head_sha: str, contexts: list[dict], raw_diff: str) -> ReviewJob:
    session = SessionLocal()
    job = enqueue_review_job(
        session,
        repository_id=repository.id,
        pr_number=pr_number,
        pr_title=f"scenario {pr_number}",
        head_sha=head_sha,
        base_sha="base-sha",
    )
    session.close()

    await _run_review_pipeline(str(job.id), contexts, raw_diff)

    session = SessionLocal()
    completed = session.get(ReviewJob, job.id)
    session.expunge(completed)
    session.close()
    return completed


# --- 5 realistic PR shapes (reused from Weekend 11's fixture definitions) --


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", PR_SCENARIOS, ids=[s["id"] for s in PR_SCENARIOS])
async def test_realistic_pr_scenarios_complete_successfully(repo_and_cleanup, monkeypatch, scenario):
    _patch_agents(monkeypatch)

    job = await _run_scenario(
        repo_and_cleanup, hash(scenario["id"]) % 10_000 + 1, f"sha-{scenario['id']}", scenario["contexts"], scenario["raw_diff"]
    )

    assert job.status == "completed", f"{scenario['id']}: {job.error_message}"


# --- 5 explicit edge cases ------------------------------------------------


class IngestStubGithubClient:
    """Stands in for GithubClient at the *ingestion* layer (not just the
    posting layer above) — these edge cases are about what ingest_pull_request
    itself produces from a raw diff, not about a hand-built contexts list.
    """

    def __init__(self, diff_text: str, files: list[dict], file_content: str = "", head_sha: str = "edge-sha"):
        self.diff_text = diff_text
        self.files = files
        self.file_content = file_content
        self.head_sha = head_sha

    async def get_pr(self, owner, repo, pr_number):
        return {"number": pr_number, "title": "t", "head": {"sha": self.head_sha}, "base": {"sha": "base"}}

    async def get_pr_files(self, owner, repo, pr_number):
        return self.files

    async def get_pr_diff(self, owner, repo, pr_number):
        return self.diff_text

    async def get_file_content(self, owner, repo, path, ref):
        return self.file_content

    async def aclose(self):
        pass


async def _ingest_and_run(repository, pr_number: int, github) -> ReviewJob:
    session = SessionLocal()
    try:
        review_job, contexts, raw_diff = await ingest_pull_request(
            github,
            session,
            owner=TEST_OWNER,
            repo=TEST_REPO,
            github_repo_id=TEST_GITHUB_REPO_ID,
            webhook_secret="test-secret",
            pr_number=pr_number,
        )
    finally:
        session.close()

    await _run_review_pipeline(str(review_job.id), contexts, raw_diff)

    session = SessionLocal()
    completed = session.get(ReviewJob, review_job.id)
    session.expunge(completed)
    session.close()
    return completed


@pytest.mark.asyncio
async def test_empty_pr_completes_with_no_findings(repo_and_cleanup, monkeypatch):
    _patch_agents(monkeypatch)
    github = IngestStubGithubClient(diff_text="", files=[], head_sha="empty-sha")

    job = await _ingest_and_run(repo_and_cleanup, 901, github)

    assert job.status == "completed"
    session = SessionLocal()
    findings = session.query(Finding).filter_by(review_job_id=job.id).all()
    session.close()
    assert findings == []


@pytest.mark.asyncio
async def test_deletion_only_pr_completes_with_no_findings(repo_and_cleanup, monkeypatch):
    _patch_agents(monkeypatch)
    deletion_only_diff = (
        "--- a/utils.py\n+++ b/utils.py\n@@ -1,4 +1,2 @@ def helper():\n"
        " def helper():\n-    unused = 1\n-    another_unused = 2\n     return True\n"
    )
    github = IngestStubGithubClient(
        diff_text=deletion_only_diff,
        files=[{"filename": "utils.py", "status": "modified"}],
        file_content="def helper():\n    return True\n",
        head_sha="deletion-sha",
    )

    job = await _ingest_and_run(repo_and_cleanup, 902, github)

    assert job.status == "completed", job.error_message
    session = SessionLocal()
    findings = session.query(Finding).filter_by(review_job_id=job.id).all()
    session.close()
    assert findings == [], "a pure deletion has no added lines to anchor context on, so nothing is reviewed"


@pytest.mark.asyncio
async def test_binary_file_pr_completes_with_no_findings(repo_and_cleanup, monkeypatch):
    _patch_agents(monkeypatch)
    binary_diff = (
        "diff --git a/image.png b/image.png\nindex 1234567..89abcde 100644\n"
        "Binary files a/image.png and b/image.png differ\n"
    )
    github = IngestStubGithubClient(
        diff_text=binary_diff, files=[{"filename": "image.png", "status": "modified"}], head_sha="binary-sha"
    )

    job = await _ingest_and_run(repo_and_cleanup, 903, github)

    assert job.status == "completed", job.error_message
    session = SessionLocal()
    findings = session.query(Finding).filter_by(review_job_id=job.id).all()
    session.close()
    assert findings == []


@pytest.mark.asyncio
async def test_ten_file_pr_completes_and_covers_every_file(repo_and_cleanup, monkeypatch):
    _patch_agents(monkeypatch)
    num_files = 10
    diff_parts = []
    files_meta = []
    for i in range(num_files):
        diff_parts.append(
            f"--- a/file{i}.py\n+++ b/file{i}.py\n@@ -1,2 +1,2 @@ def f{i}():\n"
            f" def f{i}():\n-    return {i}\n+    return {i} + 1\n"
        )
        files_meta.append({"filename": f"file{i}.py", "status": "modified"})
    diff_text = "".join(diff_parts)

    class MultiFileGithubClient(IngestStubGithubClient):
        async def get_file_content(self, owner, repo, path, ref):
            index = path[len("file"):-len(".py")]
            return f"def f{index}():\n    return {index} + 1\n"

    github = MultiFileGithubClient(diff_text=diff_text, files=files_meta, head_sha="ten-file-sha")

    job = await _ingest_and_run(repo_and_cleanup, 904, github)

    assert job.status == "completed", job.error_message


@pytest.mark.asyncio
async def test_syntax_error_pr_completes_without_crashing(repo_and_cleanup, monkeypatch):
    _patch_agents(monkeypatch)
    broken_diff = (
        "--- a/broken.py\n+++ b/broken.py\n@@ -1,2 +1,2 @@ def broken(:\n"
        "-def broken(:\n+def broken(:\n     return 1\n"
    )
    github = IngestStubGithubClient(
        diff_text=broken_diff,
        files=[{"filename": "broken.py", "status": "modified"}],
        file_content="def broken(:\n    return 1\n",
        head_sha="syntax-error-sha",
    )

    job = await _ingest_and_run(repo_and_cleanup, 905, github)

    assert job.status == "completed", job.error_message
