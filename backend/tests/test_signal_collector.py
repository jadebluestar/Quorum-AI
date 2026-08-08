import pytest
from sqlalchemy import delete

from app.models.db import SessionLocal
from app.models.models import Finding, Repository, ReviewJob, ReviewSignal
from app.services.ingestion import enqueue_review_job, upsert_repository
from app.services.signal_collector import collect_signals_for_review_job

TEST_GITHUB_REPO_ID = 999_000_060
TEST_OWNER = "quorum-test"
TEST_REPO = "signal-collector"
TEST_PR_NUMBER = 801
TEST_HEAD_SHA = "signals-head-sha"


class StubGithubClient:
    def __init__(self, *, reactions=None, review_state=None, pr_head_sha=None, file_content=None):
        self._reactions = reactions or {}
        self._review_state = review_state
        self._pr_head_sha = pr_head_sha
        self._file_content = file_content or {}
        self.reaction_calls = []
        self.file_content_calls = []

    async def list_review_comments(self, owner, repo, pr_number):
        return [
            {"id": comment_id, "body": f"body-{comment_id}", "pull_request_review_id": 1}
            for comment_id in self._reactions
        ]

    async def list_comment_reactions(self, owner, repo, comment_id):
        self.reaction_calls.append(comment_id)
        return self._reactions.get(comment_id, [])

    async def get_review(self, owner, repo, pr_number, review_id):
        return {"id": review_id, "state": self._review_state}

    async def get_pr(self, owner, repo, pr_number):
        return {"head": {"sha": self._pr_head_sha}}

    async def get_file_content(self, owner, repo, path, ref):
        self.file_content_calls.append((path, ref))
        return self._file_content.get(path, "")


@pytest.fixture
def review_job_with_finding():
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
        pr_title="Add signals",
        head_sha=TEST_HEAD_SHA,
        base_sha="base-sha",
    )
    finding = Finding(
        review_job_id=job.id,
        agent_name="quality",
        category="QUALITY",
        severity="medium",
        confidence=0.7,
        file_path="a.py",
        line_start=2,
        line_end=2,
        title="Long function",
        description="Consider splitting this up.",
        github_comment_id=100,
    )
    session.add(finding)
    session.commit()
    session.refresh(finding)
    session.refresh(job)
    session.close()

    yield job, finding, repository

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewSignal).where(ReviewSignal.finding_id == finding.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def _signals_for(session, finding_id):
    return session.query(ReviewSignal).filter_by(finding_id=finding_id).all()


@pytest.mark.asyncio
async def test_new_reactions_create_signal_rows(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    github = StubGithubClient(
        reactions={100: [{"content": "+1"}, {"content": "+1"}, {"content": "-1"}]}
    )
    session = SessionLocal()

    new_count = await collect_signals_for_review_job(session, github, job, repository)
    session.commit()

    assert new_count == 3
    signals = _signals_for(session, finding.id)
    assert sorted(s.signal_type for s in signals) == ["accept", "accept", "reject"]
    assert all(s.reaction_source == "reaction" for s in signals)
    session.close()


@pytest.mark.asyncio
async def test_polling_twice_with_same_reactions_does_not_double_count(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    github = StubGithubClient(reactions={100: [{"content": "+1"}]})
    session = SessionLocal()

    first = await collect_signals_for_review_job(session, github, job, repository)
    session.commit()
    second = await collect_signals_for_review_job(session, github, job, repository)
    session.commit()

    assert first == 1
    assert second == 0
    assert len(_signals_for(session, finding.id)) == 1
    session.close()


@pytest.mark.asyncio
async def test_reaction_count_increasing_only_adds_the_delta(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    session = SessionLocal()

    github_first = StubGithubClient(reactions={100: [{"content": "+1"}]})
    first = await collect_signals_for_review_job(session, github_first, job, repository)
    session.commit()

    github_second = StubGithubClient(reactions={100: [{"content": "+1"}, {"content": "+1"}, {"content": "+1"}]})
    second = await collect_signals_for_review_job(session, github_second, job, repository)
    session.commit()

    assert first == 1
    assert second == 2
    assert len(_signals_for(session, finding.id)) == 3
    session.close()


@pytest.mark.asyncio
async def test_dismissed_review_creates_one_reject_signal_and_skips_reactions(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    github = StubGithubClient(reactions={100: [{"content": "+1"}]}, review_state="DISMISSED")
    session = SessionLocal()

    new_count = await collect_signals_for_review_job(session, github, job, repository)
    session.commit()

    assert new_count == 1
    signals = _signals_for(session, finding.id)
    assert len(signals) == 1
    assert signals[0].signal_type == "reject"
    assert signals[0].reaction_source == "dismissed"
    assert github.reaction_calls == [], "a dismissed review should short-circuit per-comment reaction polling"
    session.close()


@pytest.mark.asyncio
async def test_apply_suggestion_detected_when_head_moved_and_content_matches(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    session = SessionLocal()
    finding_row = session.get(Finding, finding.id)
    finding_row.suggested_diff = "    total = compute(item)"
    session.commit()

    github = StubGithubClient(
        reactions={},
        pr_head_sha="a-later-commit-sha",
        file_content={"a.py": "def f():\n    total = compute(item)\n    return total\n"},
    )

    new_count = await collect_signals_for_review_job(session, github, job, repository)
    session.commit()

    assert new_count == 1
    signals = _signals_for(session, finding.id)
    assert signals[0].signal_type == "accept"
    assert signals[0].reaction_source == "apply_suggestion"
    session.close()


@pytest.mark.asyncio
async def test_apply_suggestion_skipped_when_head_has_not_moved(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    session = SessionLocal()
    finding_row = session.get(Finding, finding.id)
    finding_row.suggested_diff = "    total = compute(item)"
    session.commit()

    github = StubGithubClient(reactions={}, pr_head_sha=TEST_HEAD_SHA)

    new_count = await collect_signals_for_review_job(session, github, job, repository)

    assert new_count == 0
    assert github.file_content_calls == [], "head sha unchanged from the reviewed commit; nothing to check yet"
    session.close()


@pytest.mark.asyncio
async def test_findings_without_a_posted_comment_id_are_skipped(review_job_with_finding):
    job, finding, repository = review_job_with_finding
    session = SessionLocal()
    finding_row = session.get(Finding, finding.id)
    finding_row.github_comment_id = None
    session.commit()

    github = StubGithubClient(reactions={100: [{"content": "+1"}]})
    new_count = await collect_signals_for_review_job(session, github, job, repository)

    assert new_count == 0
    assert github.reaction_calls == []
    session.close()
