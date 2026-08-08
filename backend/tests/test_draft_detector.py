"""Draft Detector (post-launch): a draft PR runs only the static stage and
caches its results in Redis; marking it "ready for review" resumes with
only the LLM stage, using the cached static findings instead of
recomputing them, then posts exactly as a normal review would.
"""

import hashlib
import hmac
import json
import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.agents.base import DraftStageResult, FindingsObject
from app.agents.bug_agent import BugAgentV0
from app.agents.security_agent import SecurityAgentV0
from app.agents.tasks import _run_draft_static_pass, _run_llm_stage_from_draft_cache
from app.core.config import settings
from app.main import app
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob
from app.orchestrator.graph import Orchestrator
from app.services.draft_cache import delete_draft_pipeline, load_draft_pipeline, store_draft_pipeline
from app.services.ingestion import enqueue_review_job, upsert_repository

TEST_OWNER = "quorum-test"

CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    total = 0\n    return total\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [{"name": "compute_total", "language": "python", "start_line": 1, "end_line": 3, "source": "..."}],
}

SAMPLE_DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,2 +1,2 @@ def f():
 def f():
-    pass
+    return 1
"""

FAKE_SEMGREP_FINDING = [
    {
        "check_id": "python.lang.security.fake-rule",
        "start": {"line": 1},
        "end": {"line": 1},
        "extra": {"severity": "WARNING", "message": "stubbed static finding"},
    }
]


class StubLLMClient:
    def __init__(self, response: dict):
        self.response = response
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        self.calls.append((system_prompt, user_prompt))
        return self.response

    async def aclose(self):
        pass


# --- Per-agent draft/LLM-stage split ----------------------------------------


@pytest.mark.asyncio
async def test_bug_agent_draft_stage_skips_llm_needed_when_semgrep_finds_nothing():
    agent = BugAgentV0()
    # This snippet is clean — the real (isolated-venv) Semgrep run reports
    # zero findings here, same as the static-first-filter tests elsewhere.
    result = await agent.run_draft_stage(CONTEXT)

    assert result == DraftStageResult(findings=[], llm_needed=False)


@pytest.mark.asyncio
async def test_bug_agent_draft_stage_caches_semgrep_results_when_llm_needed(monkeypatch):
    agent = BugAgentV0()
    monkeypatch.setattr(agent, "_semgrep_results", lambda context: FAKE_SEMGREP_FINDING)

    result = await agent.run_draft_stage(CONTEXT)

    assert result.llm_needed is True
    # bug_agent's final analyze() output has always been LLM-only — draft
    # mode's visible findings stay empty too, matching that exactly.
    assert result.findings == []
    assert result.llm_payload == {"semgrep_results": FAKE_SEMGREP_FINDING}


@pytest.mark.asyncio
async def test_bug_agent_run_llm_stage_from_cached_payload_matches_fresh_analyze(monkeypatch):
    """The whole point of the split: run_draft_stage() now + run_llm_stage()
    later must produce the exact same result as calling analyze() once,
    fresh."""
    response = {
        "findings": [
            {
                "severity": "high",
                "confidence": 0.8,
                "file_path": "billing.py",
                "line_start": 2,
                "line_end": 2,
                "title": "Off-by-one in total calculation",
                "description": "total is never incremented.",
            }
        ]
    }
    monkeypatch.setattr("app.agents.bug_agent.get_cached_response", lambda key: None)
    monkeypatch.setattr("app.agents.bug_agent.set_cached_response", lambda key, value: None)

    fresh_agent = BugAgentV0(llm_client=StubLLMClient(response))
    monkeypatch.setattr(fresh_agent, "_semgrep_results", lambda context: FAKE_SEMGREP_FINDING)
    fresh_findings = await fresh_agent.analyze(CONTEXT)

    draft_agent = BugAgentV0()
    monkeypatch.setattr(draft_agent, "_semgrep_results", lambda context: FAKE_SEMGREP_FINDING)
    draft_result = await draft_agent.run_draft_stage(CONTEXT)
    resumed_agent = BugAgentV0(llm_client=StubLLMClient(response))
    resumed_findings = await resumed_agent.run_llm_stage(CONTEXT, draft_result.llm_payload)

    assert len(resumed_findings) == len(fresh_findings) == 1
    assert resumed_findings[0].title == fresh_findings[0].title == "Off-by-one in total calculation"


@pytest.mark.asyncio
async def test_security_agent_draft_stage_surfaces_bandit_findings_immediately(monkeypatch):
    """Unlike bug_agent, security_agent's static findings are complete on
    their own (already CVSS/CWE-scored) — a draft author should see them
    right away, not just after "ready for review"."""
    bandit_result = {
        "test_id": "B101",
        "test_name": "assert_used",
        "issue_severity": "MEDIUM",
        "issue_confidence": "HIGH",
        "issue_text": "Use of assert detected.",
        "line_number": 1,
        "issue_cwe": {"id": 703},
    }
    agent = SecurityAgentV0()
    monkeypatch.setattr(agent, "_bandit_results", lambda context: [bandit_result])
    monkeypatch.setattr(agent, "_secret_matches", lambda context: [])
    monkeypatch.setattr(agent, "_cve_findings", lambda context: _async_return([]))

    result = await agent.run_draft_stage(CONTEXT)

    assert result.llm_needed is True
    assert len(result.findings) == 1
    assert result.findings[0].title == "assert_used"
    assert "bandit_results" in result.llm_payload
    assert "visible_findings" in result.llm_payload


async def _async_return(value):
    return value


# --- draft_cache.py round trip ----------------------------------------------


def test_draft_pipeline_store_load_delete_round_trip():
    review_job_id = f"test-{uuid.uuid4()}"
    per_agent = {
        "bug": [{"context": CONTEXT, "llm_payload": {"semgrep_results": FAKE_SEMGREP_FINDING}}],
        "security": [],
    }

    assert load_draft_pipeline(review_job_id) is None

    stored = store_draft_pipeline(review_job_id, raw_diff="--- diff ---", per_agent=per_agent)
    assert stored is True

    loaded = load_draft_pipeline(review_job_id)
    assert loaded["raw_diff"] == "--- diff ---"
    assert loaded["per_agent"]["bug"][0]["llm_payload"]["semgrep_results"] == FAKE_SEMGREP_FINDING
    assert loaded["per_agent"]["security"] == []

    delete_draft_pipeline(review_job_id)
    assert load_draft_pipeline(review_job_id) is None


# --- Orchestrator: resuming from cached_llm_pairs ---------------------------


def _make_resumable_stub(agent_name: str):
    """Builds a class (not just an instance) whose only job is to prove
    which AGENT_NODE_FACTORIES slot constructed it — a single shared stub
    class can't do that, since every factory calls its agent class with
    the same (zero-arg, or known_test_names=... for test_coverage) shape,
    with nothing identifying *which* agent slot is calling. Implements
    only run_llm_stage() (no analyze()) — proves the Orchestrator's
    cached_llm_pairs branch never calls analyze() at all when resuming.
    """

    class _StubResumableAgent:
        def __init__(self, *args, **kwargs):
            self.agent_name = agent_name
            self.llm_client = None

        async def run_llm_stage(self, context, llm_payload, change_intent=None):
            return [
                FindingsObject(
                    agent_name=agent_name, category="BUG", severity="high", confidence=0.9,
                    file_path=context["file_path"], line_start=1, line_end=1,
                    title=llm_payload["title"], description="d",
                )
            ]

    return _StubResumableAgent


@pytest.mark.asyncio
async def test_orchestrator_resumes_agents_from_cached_llm_pairs_without_calling_analyze(monkeypatch):
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", _make_resumable_stub("bug"))
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", _make_resumable_stub("security"))
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", _make_resumable_stub("performance"))
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", _make_resumable_stub("quality"))
    monkeypatch.setattr("app.orchestrator.graph.TestCoverageAgent", _make_resumable_stub("test_coverage"))

    cached_llm_pairs = {
        "bug": [{"context": {"file_path": "a.py"}, "llm_payload": {"title": "resumed bug finding"}}],
        "security": [],
        "performance": [],
        "quality": [],
        "test_coverage": [],
    }

    result = await Orchestrator().run(contexts=[], cached_llm_pairs=cached_llm_pairs)

    titles = {f.title for f in result["findings"]}
    assert titles == {"resumed bug finding"}


# --- Celery tasks: run_draft_static_pass / run_llm_stage_from_draft_cache --


class DraftStubAgent:
    """Implements run_draft_stage()/run_llm_stage() but not analyze() —
    exercises exactly the surface the Draft Detector tasks actually call."""

    def __init__(self, agent_name: str, *args, **kwargs):
        self.agent_name = agent_name
        self.llm_client = None

    async def run_draft_stage(self, context):
        return DraftStageResult(
            findings=[
                FindingsObject(
                    agent_name=self.agent_name, category="BUG", severity="medium", confidence=0.6,
                    file_path=context["file_path"], line_start=1, line_end=1,
                    title=f"{self.agent_name} static finding", description="d",
                )
            ],
            llm_needed=True,
            llm_payload={"agent": self.agent_name},
        )

    async def run_llm_stage(self, context, llm_payload, change_intent=None):
        return [
            FindingsObject(
                agent_name=self.agent_name, category="BUG", severity="high", confidence=0.9,
                file_path=context["file_path"], line_start=1, line_end=1,
                title=f"{llm_payload['agent']} llm finding", description="d",
            )
        ]

    async def analyze(self, context, change_intent=None):
        # Only exercised by the cache-miss fallback path (a cold-start
        # Orchestrator.run() with no cached_llm_pairs) — mirrors a real
        # agent's analyze() being draft_stage-then-llm_stage composed.
        draft_result = await self.run_draft_stage(context)
        if not draft_result.llm_needed:
            return draft_result.findings
        return await self.run_llm_stage(context, draft_result.llm_payload)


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
    so these tests never make a real LLM call for change-intent
    extraction — draft_review_job's pr_title is non-empty, so
    _extract_change_intent() would otherwise always try."""

    def __init__(self, *args, **kwargs):
        self.llm_client = None

    async def extract_change_intent(self, pr_title, pr_description):
        return None


@pytest.fixture
def draft_review_job():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=999_000_095, owner=TEST_OWNER, name="draft-detector",
        full_name=f"{TEST_OWNER}/draft-detector", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=42, pr_title="WIP: something",
        head_sha="draft-head-sha", base_sha="base-sha",
    )
    session.close()

    yield job

    delete_draft_pipeline(str(job.id))
    cleanup = SessionLocal()
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == 999_000_095))
    cleanup.commit()
    cleanup.close()


@pytest.mark.asyncio
async def test_run_draft_static_pass_caches_findings_and_marks_job_draft_without_posting(draft_review_job, monkeypatch):
    monkeypatch.setattr("app.agents.tasks.BugAgentV0", lambda: DraftStubAgent("bug"))
    monkeypatch.setattr("app.agents.tasks.SecurityAgentV0", lambda: DraftStubAgent("security"))
    monkeypatch.setattr("app.agents.tasks.PerformanceAgentV0", lambda: DraftStubAgent("performance"))
    monkeypatch.setattr("app.agents.tasks.CodeQualityAgent", lambda: DraftStubAgent("quality"))
    monkeypatch.setattr(
        "app.agents.tasks.TestCoverageAgent", lambda known_test_names: DraftStubAgent("test_coverage")
    )

    await _run_draft_static_pass(str(draft_review_job.id), [CONTEXT], "--- raw diff ---")

    session = SessionLocal()
    try:
        job = session.get(ReviewJob, draft_review_job.id)
        assert job.status == "draft"
        # No findings/no GitHub post while still a draft — only cached.
        assert session.query(Finding).filter_by(review_job_id=job.id).count() == 0
    finally:
        session.close()

    cached = load_draft_pipeline(str(draft_review_job.id))
    assert cached["raw_diff"] == "--- raw diff ---"
    assert len(cached["per_agent"]["bug"]) == 1
    assert cached["per_agent"]["bug"][0]["llm_payload"] == {"agent": "bug"}


@pytest.mark.asyncio
async def test_run_llm_stage_from_draft_cache_resumes_and_posts_without_llm_needed_agents(
    draft_review_job, monkeypatch
):
    # AGENT_NODE_FACTORIES calls each of these with zero args (test_coverage
    # is the one exception, called with known_test_names=...) — matching
    # that shape here, not the outer `lambda state: ...` factory shape.
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", lambda: DraftStubAgent("bug"))
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", lambda: DraftStubAgent("security"))
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", lambda: DraftStubAgent("performance"))
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", lambda: DraftStubAgent("quality"))
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", lambda known_test_names: DraftStubAgent("test_coverage")
    )
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClient)

    store_draft_pipeline(
        str(draft_review_job.id),
        raw_diff="--- a/billing.py\n+++ b/billing.py\n@@ -1,3 +1,3 @@ def compute_total(items):\n def compute_total(items):\n     total = 0\n-    return total\n+    return total * 2\n",
        per_agent={
            "bug": [{"context": CONTEXT, "llm_payload": {"agent": "bug"}}],
            "security": [],
            "performance": [],
            "quality": [],
            "test_coverage": [],
        },
    )

    await _run_llm_stage_from_draft_cache(str(draft_review_job.id))

    session = SessionLocal()
    try:
        job = session.get(ReviewJob, draft_review_job.id)
        assert job.status == "completed"
        findings = session.query(Finding).filter_by(review_job_id=job.id).all()
        assert len(findings) == 1
        assert findings[0].title == "bug llm finding"
    finally:
        session.close()

    assert load_draft_pipeline(str(draft_review_job.id)) is None, "cache should be cleared after a successful resume"


@pytest.mark.asyncio
async def test_run_llm_stage_from_draft_cache_falls_back_to_full_run_on_cache_miss(draft_review_job, monkeypatch):
    """No cache entry (expired, or a Redis outage during the draft pass) —
    should not fail the job, should just run the normal full pipeline."""
    class StubGithubClientWithIngestion(StubGithubClient):
        async def get_pr(self, owner, repo, pr_number):
            return {"number": pr_number, "title": "t", "head": {"sha": "draft-head-sha"}, "base": {"sha": "base-sha"}}

        async def get_pr_files(self, owner, repo, pr_number):
            return [{"filename": "billing.py", "status": "modified"}]

        async def get_pr_diff(self, owner, repo, pr_number):
            return SAMPLE_DIFF

        async def get_file_content(self, owner, repo, path, ref):
            return "def f():\n    return 1\n"

    monkeypatch.setattr("app.agents.tasks.GithubClient", StubGithubClientWithIngestion)
    monkeypatch.setattr("app.agents.tasks.ContextOracle", NoOpContextOracle)
    monkeypatch.setattr("app.orchestrator.graph.BugAgentV0", lambda: DraftStubAgent("bug"))
    monkeypatch.setattr("app.orchestrator.graph.SecurityAgentV0", lambda: DraftStubAgent("security"))
    monkeypatch.setattr("app.orchestrator.graph.PerformanceAgentV0", lambda: DraftStubAgent("performance"))
    monkeypatch.setattr("app.orchestrator.graph.CodeQualityAgent", lambda: DraftStubAgent("quality"))
    monkeypatch.setattr(
        "app.orchestrator.graph.TestCoverageAgent", lambda known_test_names: DraftStubAgent("test_coverage")
    )

    assert load_draft_pipeline(str(draft_review_job.id)) is None  # no cache written for this test

    await _run_llm_stage_from_draft_cache(str(draft_review_job.id))

    session = SessionLocal()
    try:
        job = session.get(ReviewJob, draft_review_job.id)
        assert job.status == "completed"
    finally:
        session.close()


# --- Webhook routing ---------------------------------------------------------


class StubTaskDispatcher:
    def __init__(self):
        self.calls = []

    def apply_async(self, args=None, queue=None, **kwargs):
        self.calls.append({"args": args, "queue": queue})


class StubWebhookGithubClient:
    def __init__(self, *args, **kwargs):
        pass

    async def get_pr(self, owner, repo, pr_number):
        return {"number": pr_number, "title": "t", "head": {"sha": f"sha-{pr_number}"}, "base": {"sha": "base"}}

    async def get_pr_files(self, owner, repo, pr_number):
        return [{"filename": "billing.py", "status": "modified"}]

    async def get_pr_diff(self, owner, repo, pr_number):
        return SAMPLE_DIFF

    async def get_file_content(self, owner, repo, path, ref):
        return "def f():\n    return 1\n"

    async def aclose(self):
        pass


def _sign(body: bytes) -> str:
    digest = hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _pull_request_payload(action: str, pr_number: int, github_repo_id: int, *, draft: bool = False, head_sha: str | None = None) -> bytes:
    return json.dumps(
        {
            "action": action,
            "repository": {
                "id": github_repo_id,
                "name": "webhook-routing",
                "owner": {"login": TEST_OWNER},
                "full_name": f"{TEST_OWNER}/webhook-routing",
            },
            "pull_request": {"number": pr_number, "draft": draft, "head": {"sha": head_sha or f"sha-{pr_number}"}},
        }
    ).encode()


@pytest.fixture
def cleanup_webhook_repo():
    github_repo_id = 999_000_096
    yield github_repo_id
    session = SessionLocal()
    repository = session.query(Repository).filter_by(github_repo_id=github_repo_id).one_or_none()
    if repository is not None:
        session.execute(delete(ReviewJob).where(ReviewJob.repository_id == repository.id))
        session.execute(delete(Repository).where(Repository.id == repository.id))
        session.commit()
    session.close()


@pytest.mark.asyncio
async def test_draft_pr_dispatches_static_pass_not_full_pipeline(monkeypatch, cleanup_webhook_repo):
    import app.routers.webhook as webhook_module

    monkeypatch.setattr(webhook_module, "GithubClient", StubWebhookGithubClient)
    draft_dispatcher = StubTaskDispatcher()
    full_dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_draft_static_pass", draft_dispatcher)
    monkeypatch.setattr(webhook_module, "run_review_pipeline", full_dispatcher)

    body = _pull_request_payload("opened", 501, cleanup_webhook_repo, draft=True)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhook/github",
            content=body,
            headers={"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
        )

    assert response.status_code == 200
    assert len(draft_dispatcher.calls) == 1
    assert full_dispatcher.calls == []

    session = SessionLocal()
    try:
        repository = session.query(Repository).filter_by(github_repo_id=cleanup_webhook_repo).one()
        job = session.query(ReviewJob).filter_by(repository_id=repository.id, pr_number=501).one()
        assert draft_dispatcher.calls[0]["args"][0] == str(job.id)
    finally:
        session.close()


@pytest.mark.asyncio
async def test_non_draft_pr_dispatches_full_pipeline_as_before(monkeypatch, cleanup_webhook_repo):
    import app.routers.webhook as webhook_module

    monkeypatch.setattr(webhook_module, "GithubClient", StubWebhookGithubClient)
    draft_dispatcher = StubTaskDispatcher()
    full_dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_draft_static_pass", draft_dispatcher)
    monkeypatch.setattr(webhook_module, "run_review_pipeline", full_dispatcher)

    body = _pull_request_payload("opened", 502, cleanup_webhook_repo, draft=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhook/github",
            content=body,
            headers={"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
        )

    assert response.status_code == 200
    assert len(full_dispatcher.calls) == 1
    assert draft_dispatcher.calls == []


@pytest.mark.asyncio
async def test_ready_for_review_with_cached_draft_resumes_without_reingesting(monkeypatch, cleanup_webhook_repo):
    import app.routers.webhook as webhook_module

    class ExplodingGithubClient(StubWebhookGithubClient):
        """If ready_for_review's fast path is taken correctly, ingestion
        (and therefore any GitHub API call) should never happen at all."""

        async def get_pr(self, *args, **kwargs):
            raise AssertionError("should not re-ingest when a cached draft exists")

    monkeypatch.setattr(webhook_module, "GithubClient", ExplodingGithubClient)
    resume_dispatcher = StubTaskDispatcher()
    full_dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_llm_stage_from_draft_cache", resume_dispatcher)
    monkeypatch.setattr(webhook_module, "run_review_pipeline", full_dispatcher)

    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=cleanup_webhook_repo, owner=TEST_OWNER, name="webhook-routing",
        full_name=f"{TEST_OWNER}/webhook-routing", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=503, pr_title="t",
        head_sha="ready-head-sha", base_sha="base-sha",
    )
    job.status = "draft"
    session.commit()
    session.close()

    body = _pull_request_payload("ready_for_review", 503, cleanup_webhook_repo, head_sha="ready-head-sha")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhook/github",
            content=body,
            headers={"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
        )

    assert response.status_code == 200
    assert len(resume_dispatcher.calls) == 1
    assert resume_dispatcher.calls[0]["args"] == [str(job.id)]
    assert full_dispatcher.calls == []


@pytest.mark.asyncio
async def test_ready_for_review_without_a_cached_draft_falls_back_to_full_ingestion(monkeypatch, cleanup_webhook_repo):
    """e.g. GitHub redelivers ready_for_review for a PR this deployment
    never saw while it was a draft — should behave like a normal PR event,
    not silently drop it."""
    import app.routers.webhook as webhook_module

    monkeypatch.setattr(webhook_module, "GithubClient", StubWebhookGithubClient)
    resume_dispatcher = StubTaskDispatcher()
    full_dispatcher = StubTaskDispatcher()
    monkeypatch.setattr(webhook_module, "run_llm_stage_from_draft_cache", resume_dispatcher)
    monkeypatch.setattr(webhook_module, "run_review_pipeline", full_dispatcher)

    body = _pull_request_payload("ready_for_review", 504, cleanup_webhook_repo)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhook/github",
            content=body,
            headers={"X-Hub-Signature-256": _sign(body), "X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
        )

    assert response.status_code == 200
    assert len(full_dispatcher.calls) == 1
    assert resume_dispatcher.calls == []
