import pytest

from app.models.models import Finding
from app.services.diff_position import compute_diff_positions
from app.services.github_poster import build_review_comments, build_summary_body, post_review

DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,5 +1,5 @@ def compute_total(items):
 def compute_total(items):
     total = 0
     for item in items:
-        total += item.price
+        total += item.price * item.quantity
     return total
"""


def _finding(**overrides) -> Finding:
    defaults = dict(
        agent_name="bug",
        category="BUG",
        severity="high",
        confidence=0.8,
        file_path="billing.py",
        line_start=4,
        line_end=4,
        title="Missing quantity multiplier",
        description="total is computed without multiplying by quantity.",
        suggested_diff=None,
        reasoning=None,
    )
    defaults.update(overrides)
    return Finding(**defaults)


def test_build_review_comments_maps_findings_to_diff_positions():
    from app.services.diff_position import compute_diff_positions

    positions = compute_diff_positions(DIFF)
    findings = [_finding()]

    comments, included = build_review_comments(findings, positions)

    assert len(comments) == 1
    assert included == findings
    assert comments[0]["path"] == "billing.py"
    assert comments[0]["position"] == positions["billing.py"][4]
    assert "Missing quantity multiplier" in comments[0]["body"]


def test_build_review_comments_skips_findings_outside_the_diff():
    from app.services.diff_position import compute_diff_positions

    positions = compute_diff_positions(DIFF)
    findings = [_finding(file_path="unrelated.py", line_start=99, line_end=99)]

    comments, included = build_review_comments(findings, positions)

    assert comments == []
    assert included == []


def test_build_summary_body_counts_by_category():
    findings = [_finding(category="BUG"), _finding(category="BUG"), _finding(category="SECURITY")]

    body = build_summary_body(findings)

    # Weekend 11: a real Markdown table, not a bullet list.
    assert "| Category | Count | Highest severity |" in body
    assert "| BUG | 2 |" in body
    assert "| SECURITY | 1 |" in body


def test_build_summary_body_empty_findings():
    assert "no findings" in build_summary_body([]).lower()


class StubGithubClient:
    def __init__(self):
        self.create_review_calls = []

    async def create_review(self, owner, repo, pr_number, *, commit_id, body, event, comments):
        self.create_review_calls.append(
            {
                "owner": owner,
                "repo": repo,
                "pr_number": pr_number,
                "commit_id": commit_id,
                "body": body,
                "event": event,
                "comments": comments,
            }
        )
        return {"id": 1, "html_url": "https://github.com/acme/widgets/pull/1#pullrequestreview-1"}


@pytest.mark.asyncio
async def test_post_review_batches_all_findings_into_one_call():
    github = StubGithubClient()
    findings = [_finding(), _finding(title="Second finding", line_start=1, line_end=1)]

    result = await post_review(
        github,
        owner="acme",
        repo="widgets",
        pr_number=7,
        commit_sha="abc123",
        raw_diff=DIFF,
        findings=findings,
    )

    assert result is not None
    assert len(github.create_review_calls) == 1
    call = github.create_review_calls[0]
    assert call["pr_number"] == 7
    assert call["commit_id"] == "abc123"
    assert call["event"] == "COMMENT"
    assert len(call["comments"]) == 2


@pytest.mark.asyncio
async def test_post_review_returns_none_when_no_findings():
    github = StubGithubClient()

    result = await post_review(
        github, owner="acme", repo="widgets", pr_number=7, commit_sha="abc123", raw_diff=DIFF, findings=[]
    )

    assert result is None
    assert github.create_review_calls == []


@pytest.mark.asyncio
async def test_post_review_does_not_crash_when_client_lacks_comment_listing():
    """StubGithubClient (above) has no list_review_comments — matches every
    other pre-Weekend-13 test's stub. github_comment_id linkage should fail
    closed (logged, not raised), same as any other Weekend 12 degradation.
    """
    github = StubGithubClient()
    findings = [_finding()]

    result = await post_review(
        github, owner="acme", repo="widgets", pr_number=7, commit_sha="abc123", raw_diff=DIFF, findings=findings
    )

    assert result is not None
    assert findings[0].github_comment_id is None


class StubGithubClientWithCommentListing(StubGithubClient):
    def __init__(self, posted_comments: list[dict]):
        super().__init__()
        self._posted_comments = posted_comments

    async def list_review_comments(self, owner, repo, pr_number):
        return self._posted_comments


@pytest.mark.asyncio
async def test_post_review_links_github_comment_id_by_matching_body():
    findings = [_finding(), _finding(title="Second finding", line_start=1, line_end=1)]
    # Build the same bodies post_review will build, so the stub's fake
    # "already posted" comments match by exact body text like the real API.
    comments, included = build_review_comments(findings, compute_diff_positions(DIFF))
    posted_comments = [
        {"id": 100 + i, "body": c["body"], "pull_request_review_id": 1} for i, c in enumerate(comments)
    ]
    github = StubGithubClientWithCommentListing(posted_comments)

    result = await post_review(
        github, owner="acme", repo="widgets", pr_number=7, commit_sha="abc123", raw_diff=DIFF, findings=findings
    )

    assert result is not None
    assert included[0].github_comment_id == 100
    assert included[1].github_comment_id == 101
