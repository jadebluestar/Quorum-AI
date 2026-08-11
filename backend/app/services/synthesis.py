"""Synthesis Agent (Weekend 11): the final step before posting — dedup
near-identical findings, rank by severity/impact, apply per-repository
category-weight preferences, and produce the final posting order.

See ARCHITECTURE.md §5j for the full design rationale, in particular how
this deliberately mirrors-and-inverts Weekend 9's conflict detection (same
spatial-overlap-then-embedding-similarity shape, opposite threshold
direction: *high* similarity here means "the same finding twice", not "two
agents disagreeing").
"""

from dataclasses import dataclass
from itertools import combinations

from app.agents.base import FindingsObject
from app.core.embeddings import cosine_similarity, embed_text
from app.services.severity import SEVERITY_RANK

DEDUP_LINE_TOLERANCE = 2  # tighter than conflict detection's +/-5: "same location", not "nearby"
DEDUP_SIMILARITY_THRESHOLD = 0.85

# [designed — no upstream spec]: CVSS-like defaults for BUG/SECURITY findings
# that never got a real cvss_score (e.g. an LLM-only finding), and severity
# weights for the PERF/QUALITY/TEST impact-score fallback — same weights as
# app/services/impact.py's compute_impact_score, kept in sync deliberately.
_SEVERITY_CVSS_FALLBACK = {"low": 3.0, "medium": 5.0, "high": 7.5, "critical": 9.5}
_SEVERITY_WEIGHT = {"low": 1.0, "medium": 2.0, "high": 3.0, "critical": 4.0}

DEFAULT_CATEGORY_WEIGHTS = {"BUG": 1.0, "SECURITY": 1.0, "PERFORMANCE": 1.0, "QUALITY": 1.0, "TEST": 1.0}


@dataclass
class DuplicateGroup:
    primary_index: int
    duplicate_indices: list[int]


@dataclass
class SynthesisResult:
    duplicate_groups: list[DuplicateGroup]
    posting_order: list[int]  # indices into the original findings list, deduped + ranked, best first
    # Indices that survived dedup/conflict-exclusion but were dropped purely
    # because they're below this repo's preferences-adapted severity floor
    # for their category — kept separate from posting_order (rather than
    # just omitted) so the caller can mark these findings with their own
    # status instead of leaving them "active" as if the repo's preferences
    # had no effect on them (see app/agents/tasks.py).
    below_threshold_indices: list[int]


def _same_location(a: FindingsObject, b: FindingsObject, tolerance: int = DEDUP_LINE_TOLERANCE) -> bool:
    if a.file_path != b.file_path:
        return False
    return a.line_start - tolerance <= b.line_end and b.line_start - tolerance <= a.line_end


def _finding_text(finding: FindingsObject) -> str:
    return f"{finding.title}. {finding.description}"


def rank_key(finding: FindingsObject) -> float:
    """Unified severity/impact score across all 5 categories: CVSS for
    BUG/SECURITY (already 0-10), impact_score for PERF/QUALITY/TEST — both
    fall back to a severity-derived default when the agent didn't compute
    one (e.g. an LLM-only finding with no cvss_score/impact_score)."""
    if finding.category in ("BUG", "SECURITY"):
        if finding.cvss_score is not None:
            return finding.cvss_score
        return _SEVERITY_CVSS_FALLBACK.get(finding.severity, 5.0) * finding.confidence
    if finding.impact_score is not None:
        return finding.impact_score
    return _SEVERITY_WEIGHT.get(finding.severity, 1.0) * finding.confidence


def find_duplicate_groups(findings: list[FindingsObject], threshold: float = DEDUP_SIMILARITY_THRESHOLD) -> list[DuplicateGroup]:
    """Union-find grouping: findings at the same location (±2 lines) whose
    embedded text has cosine similarity > threshold are duplicates of each
    other, regardless of which agent/category produced them — two agents
    independently describing the same underlying issue in similar words is
    exactly the redundancy this is meant to catch. The highest-`rank_key`
    finding in each group survives as "primary".

    Known limitation, confirmed against real production data (a live
    "unclosed bracket" syntax error, reported once by a raw static-parser
    tool as "Parsing failed: '{' was never closed (tmpXXXXX, line N)" and
    separately by an LLM-backed pass as "There is an unclosed bracket in
    the code which leads to a syntax error"): these two write-ups of the
    literal same issue score only ~0.64 cosine similarity — nowhere near
    `threshold`. Every pair this threshold was actually calibrated
    against (see tests/test_synthesis.py's NEAR_DUP_PAIRS, scoring
    0.87-0.98) shares near-identical *title* wording; a raw tool message
    versus natural-language prose describing the same issue is a
    different, harder case this threshold was never tuned for. Lowering
    the threshold to catch cases like this isn't a safe blind fix: one of
    the existing calibrated near-duplicate pairs already sits at 0.87,
    uncomfortably close to any threshold low enough to catch the case
    above — and a false merge (two genuinely distinct findings silently
    treated as one) is a worse failure than the redundant-conflict
    problem this function exists to solve. Left as a known, documented
    gap rather than a blind threshold change without broader calibration
    data to check it against.
    """
    n = len(findings)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        root_i, root_j = find(i), find(j)
        if root_i != root_j:
            parent[root_j] = root_i

    embeddings = [embed_text(_finding_text(f)) for f in findings]

    for i, j in combinations(range(n), 2):
        if not _same_location(findings[i], findings[j]):
            continue
        if cosine_similarity(embeddings[i], embeddings[j]) > threshold:
            union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    duplicate_groups = []
    for indices in groups.values():
        if len(indices) <= 1:
            continue
        primary = max(indices, key=lambda i: rank_key(findings[i]))
        duplicate_groups.append(
            DuplicateGroup(primary_index=primary, duplicate_indices=[i for i in indices if i != primary])
        )
    return duplicate_groups


def rank_findings(findings: list[FindingsObject], category_weights: dict[str, float] | None = None) -> list[int]:
    """Indices into `findings`, sorted descending by category-weighted rank_key."""
    weights = category_weights or DEFAULT_CATEGORY_WEIGHTS
    indices = list(range(len(findings)))
    indices.sort(key=lambda i: rank_key(findings[i]) * weights.get(findings[i].category, 1.0), reverse=True)
    return indices


def _meets_severity_threshold(finding: FindingsObject, severity_thresholds: dict[str, str] | None) -> bool:
    if not severity_thresholds:
        return True
    threshold = severity_thresholds.get(finding.category)
    if threshold is None:
        return True
    return SEVERITY_RANK.get(finding.severity, 0) >= SEVERITY_RANK.get(threshold, 0)


def synthesize(
    findings: list[FindingsObject],
    category_weights: dict[str, float] | None = None,
    excluded_indices: set[int] | None = None,
    severity_thresholds: dict[str, str] | None = None,
) -> SynthesisResult:
    """Dedup -> rank -> filter. `excluded_indices` lets the caller fold in
    exclusions from outside Synthesis itself — concretely, the losing side
    of a resolved conflict (Weekend 10) shouldn't be posted either, even
    though conflict resolution and dedup are independent passes.

    `severity_thresholds` (Weekend 13's Learning Agent, keyed by category,
    e.g. `{"QUALITY": "medium"}`) drops findings below the repo's own
    adapted floor for that category — a repo that's rejected most low-
    severity QUALITY findings stops seeing them, without touching how the
    findings that do clear the bar get ranked.
    """
    duplicate_groups = find_duplicate_groups(findings)
    excluded = set(excluded_indices or set())
    excluded.update(i for group in duplicate_groups for i in group.duplicate_indices)

    ranked = rank_findings(findings, category_weights)
    posting_order = []
    below_threshold_indices = []
    for i in ranked:
        if i in excluded:
            continue
        if _meets_severity_threshold(findings[i], severity_thresholds):
            posting_order.append(i)
        else:
            below_threshold_indices.append(i)

    return SynthesisResult(
        duplicate_groups=duplicate_groups, posting_order=posting_order, below_threshold_indices=below_threshold_indices
    )
