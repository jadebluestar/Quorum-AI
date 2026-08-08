import pytest
from sqlalchemy import delete

from app.models.db import SessionLocal
from app.models.models import Repository, ReviewJob
from app.services.ingestion import ingest_pull_request

TEST_GITHUB_REPO_ID = 999_000_001
TEST_OWNER = "quorum-test"
TEST_REPO = "sandbox"
TEST_PR_NUMBER = 42

SAMPLE_SOURCE = """def compute_total(items):
    total = 0
    for item in items:
        total += item.price * item.quantity
    return total


def unrelated():
    return "untouched"
"""

SAMPLE_DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,5 +1,5 @@ def compute_total(items):
 def compute_total(items):
     total = 0
     for item in items:
-        total += item.price
+        total += item.price * item.quantity
     return total
"""


class StubGithubClient:
    """Stands in for a real GithubClient so this test exercises the full
    ingestion pipeline (diff -> chunk -> AST -> context -> DB row) without
    needing a live GitHub token or a real repository/PR.
    """

    def __init__(self, head_sha: str = "abc123"):
        self.head_sha = head_sha
        self.closed = False

    async def get_pr(self, owner, repo, pr_number):
        return {
            "number": pr_number,
            "title": "Fix billing total to account for quantity",
            "head": {"sha": self.head_sha},
            "base": {"sha": "base456"},
        }

    async def get_pr_files(self, owner, repo, pr_number):
        return [{"filename": "billing.py", "status": "modified"}]

    async def get_pr_diff(self, owner, repo, pr_number):
        return SAMPLE_DIFF

    async def get_file_content(self, owner, repo, path, ref):
        return SAMPLE_SOURCE

    async def aclose(self):
        self.closed = True


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    # Clean up any rows this test created so repeated runs stay idempotent.
    session.rollback()
    session.execute(delete(ReviewJob).where(ReviewJob.pr_number == TEST_PR_NUMBER))
    session.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    session.commit()
    session.close()


@pytest.mark.asyncio
async def test_ingest_pull_request_stores_review_job_and_assembles_context(db_session):
    github = StubGithubClient()

    review_job, contexts, raw_diff = await ingest_pull_request(
        github,
        db_session,
        owner=TEST_OWNER,
        repo=TEST_REPO,
        github_repo_id=TEST_GITHUB_REPO_ID,
        webhook_secret="test-secret",
        pr_number=TEST_PR_NUMBER,
    )

    assert review_job.status == "queued"
    assert review_job.pr_number == TEST_PR_NUMBER
    assert review_job.head_sha == "abc123"

    # the ReviewJob row is really there, not just an in-memory object
    fetched = db_session.get(ReviewJob, review_job.id)
    assert fetched is not None
    assert fetched.status == "queued"

    repository = db_session.get(Repository, review_job.repository_id)
    assert repository.full_name == f"{TEST_OWNER}/{TEST_REPO}"

    # only the touched function should have been AST-extracted, not the
    # untouched compute_total sibling function unrelated()
    assert len(contexts) == 1
    context = contexts[0]
    assert context["file_path"] == "billing.py"
    function_names = [ann["name"] for ann in context["ast_annotations"]]
    assert function_names == ["compute_total"]
    assert "item.price * item.quantity" in context["surrounding_context"]


@pytest.mark.asyncio
async def test_ingest_pull_request_is_idempotent_on_redelivery(db_session):
    github = StubGithubClient(head_sha="same-sha")

    first, _, _ = await ingest_pull_request(
        github,
        db_session,
        owner=TEST_OWNER,
        repo=TEST_REPO,
        github_repo_id=TEST_GITHUB_REPO_ID,
        webhook_secret="test-secret",
        pr_number=TEST_PR_NUMBER,
    )
    second, _, _ = await ingest_pull_request(
        github,
        db_session,
        owner=TEST_OWNER,
        repo=TEST_REPO,
        github_repo_id=TEST_GITHUB_REPO_ID,
        webhook_secret="test-secret",
        pr_number=TEST_PR_NUMBER,
    )

    assert first.id == second.id


class EmptyDiffGithubClient(StubGithubClient):
    async def get_pr_diff(self, owner, repo, pr_number):
        return ""

    async def get_pr_files(self, owner, repo, pr_number):
        return []


class BinaryOnlyGithubClient(StubGithubClient):
    async def get_pr_diff(self, owner, repo, pr_number):
        return (
            "diff --git a/image.png b/image.png\n"
            "index 1234567..89abcde 100644\n"
            "Binary files a/image.png and b/image.png differ\n"
        )

    async def get_pr_files(self, owner, repo, pr_number):
        return [{"filename": "image.png", "status": "modified"}]


@pytest.mark.asyncio
async def test_ingest_pull_request_handles_empty_diff(db_session):
    # W08 edge-case review: an empty diff (e.g. a PR that only touches
    # metadata GitHub doesn't report as a file change) must still queue a
    # job, just with zero contexts — not raise.
    github = EmptyDiffGithubClient()

    review_job, contexts, _ = await ingest_pull_request(
        github,
        db_session,
        owner=TEST_OWNER,
        repo=TEST_REPO,
        github_repo_id=TEST_GITHUB_REPO_ID,
        webhook_secret="test-secret",
        pr_number=TEST_PR_NUMBER,
    )

    assert review_job.status == "queued"
    assert contexts == []


@pytest.mark.asyncio
async def test_ingest_pull_request_handles_binary_only_diff(db_session):
    # W08 edge-case review: unidiff.PatchSet used to raise UnidiffParseError
    # on any diff containing a binary-file entry (see
    # app/services/diff_chunker.py's _strip_binary_file_diffs) — a PR that
    # only touches a binary file must still queue a job with zero contexts,
    # not crash the webhook handler.
    github = BinaryOnlyGithubClient()

    review_job, contexts, _ = await ingest_pull_request(
        github,
        db_session,
        owner=TEST_OWNER,
        repo=TEST_REPO,
        github_repo_id=TEST_GITHUB_REPO_ID,
        webhook_secret="test-secret",
        pr_number=TEST_PR_NUMBER,
    )

    assert review_job.status == "queued"
    assert contexts == []
