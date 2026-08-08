import logging

from app.core.github_client import GithubClient
from app.models.models import Finding
from app.services.diff_position import compute_diff_positions

logger = logging.getLogger("quorum.poster")

MAX_FINDINGS_PER_REVIEW = 20


def build_review_comments(
    findings: list[Finding], positions_by_file: dict[str, dict[int, int]]
) -> tuple[list[dict], list[Finding]]:
    """Build GitHub review-comment payloads via diff position mapping.

    Returns (comment payloads, findings actually included) — a finding is
    dropped if its line isn't part of the diff (no computed position), which
    can happen for lines only present in ±20-line surrounding context.
    """
    comments = []
    included = []

    for finding in findings[:MAX_FINDINGS_PER_REVIEW]:
        file_positions = positions_by_file.get(finding.file_path, {})
        position = file_positions.get(finding.line_end) or file_positions.get(finding.line_start)
        if position is None:
            continue

        body_parts = [f"**[{finding.category}] {finding.title}**", finding.description]
        if finding.cvss_score is not None:
            cwe_suffix = f" · **CWE:** {finding.cwe_id}" if finding.cwe_id else ""
            body_parts.append(f"**CVSS:** {finding.cvss_score}{cwe_suffix}")
        if finding.reasoning:
            body_parts.append(f"_Reasoning:_ {finding.reasoning}")
        if finding.suggested_diff:
            body_parts.append(f"```suggestion\n{finding.suggested_diff}\n```")

        comments.append({"path": finding.file_path, "position": position, "body": "\n\n".join(body_parts)})
        included.append(finding)

    return comments, included


_SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def build_summary_body(findings: list[Finding]) -> str:
    """GitHub poster v2 (Weekend 11): a real Markdown table (category,
    count, highest severity present) instead of a bullet list, above the
    per-line comments GitHub attaches to the diff itself.
    """
    if not findings:
        return "**Quorum AI automated review** — no findings."

    by_category: dict[str, list[Finding]] = {}
    for finding in findings:
        by_category.setdefault(finding.category, []).append(finding)

    rows = []
    for category, category_findings in sorted(by_category.items()):
        highest = max(category_findings, key=lambda f: _SEVERITY_RANK.get(f.severity, 0))
        rows.append(f"| {category} | {len(category_findings)} | {highest.severity} |")

    header = f"**Quorum AI automated review** — {len(findings)} finding{'s' if len(findings) != 1 else ''} across {len(by_category)} categor{'y' if len(by_category) == 1 else 'ies'}"
    table = "| Category | Count | Highest severity |\n|---|---|---|\n" + "\n".join(rows)
    return f"{header}\n\n{table}"


async def _link_comment_ids(
    github: GithubClient,
    *,
    owner: str,
    repo: str,
    pr_number: int,
    review_response: dict,
    included: list[Finding],
    comments: list[dict],
) -> None:
    """Sets `finding.github_comment_id` on each posted Finding — Weekend
    13's signal collector needs it to know which comment to poll for
    reactions. `create_review`'s own response doesn't carry per-comment ids
    (GitHub batches them into one review), so this re-fetches the PR's
    comment list and matches back by (review id, exact body text) — bodies
    are built from `finding.title`/`description` above and unique per
    finding within a review. Best-effort: any failure here (including a
    stub client without this method, in tests) is logged and swallowed
    rather than failing an otherwise-successful review post.
    """
    try:
        review_id = review_response.get("id")
        all_comments = await github.list_review_comments(owner, repo, pr_number)
    except Exception:
        logger.warning("failed to fetch posted review comments; github_comment_id linkage skipped", exc_info=True)
        return

    body_to_comment_id = {c.get("body"): c.get("id") for c in all_comments if c.get("pull_request_review_id") == review_id}
    for finding, comment in zip(included, comments):
        comment_id = body_to_comment_id.get(comment["body"])
        if comment_id is not None:
            finding.github_comment_id = comment_id


async def post_review(
    github: GithubClient,
    *,
    owner: str,
    repo: str,
    pr_number: int,
    commit_sha: str,
    raw_diff: str,
    findings: list[Finding],
) -> dict | None:
    if not findings:
        return None

    positions_by_file = compute_diff_positions(raw_diff)
    comments, included = build_review_comments(findings, positions_by_file)

    if not comments:
        logger.warning(
            "no findings mapped to a diff position; skipping review post",
            extra={"pr_number": pr_number, "finding_count": len(findings)},
        )
        return None

    response = await github.create_review(
        owner,
        repo,
        pr_number,
        commit_id=commit_sha,
        body=build_summary_body(included),
        event="COMMENT",
        comments=comments,
    )
    await _link_comment_ids(
        github, owner=owner, repo=repo, pr_number=pr_number, review_response=response, included=included, comments=comments
    )
    return response
