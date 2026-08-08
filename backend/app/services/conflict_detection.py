"""Two-stage conflict detection (Weekend 9) — see ARCHITECTURE.md's
high-level data flow: spatial overlap (file + line range ±5) narrows every
finding pair down to candidates, then semantic similarity (MiniLM
embeddings) decides which of those candidates are genuine conflicts.

Two agents commenting on the *same* location isn't itself a conflict (they
might be complementary, or even the same underlying issue caught twice —
that's Synthesis's dedup job, Weekend 11). A conflict, for this weekend's
purposes, is two co-located findings whose write-ups are about
*semantically distant* things — a signal worth surfacing for Weekend 10's
resolution agent to actually adjudicate, not proof either finding is wrong.

Only pairs from *different* agents are considered (post-launch fix, see
ARCHITECTURE.md §5p): a single agent legitimately reports several distinct,
unrelated findings at the same spot fairly often — e.g. the Security agent
attributing every NVD CVE match for a file's imports to that file's import
line, producing five or six real-but-different findings all on line 1. Two
such same-agent findings landing near each other is not a disagreement to
adjudicate — there is no "other side" to debate — so treating it as a
conflict just wastes a 3-turn LLM debate and clutters the UI with
"security vs security" verdicts a developer can't act on.
"""

from dataclasses import dataclass
from itertools import combinations

from app.agents.base import FindingsObject
from app.core.embeddings import cosine_similarity, embed_text

SPATIAL_LINE_TOLERANCE = 5
SEMANTIC_CONFLICT_THRESHOLD = 0.2


@dataclass
class ConflictPair:
    finding_a_index: int
    finding_b_index: int
    similarity: float


def _ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int, tolerance: int) -> bool:
    """Two [start, end] ranges "overlap within `tolerance`" if extending
    each by `tolerance` on both sides would make them intersect."""
    return a_start - tolerance <= b_end and b_start - tolerance <= a_end


def find_spatial_overlaps(findings: list[FindingsObject]) -> list[tuple[int, int]]:
    """Index pairs (i, j) from *different* agents whose findings share a
    file and have line ranges within SPATIAL_LINE_TOLERANCE lines of each
    other — see the module docstring for why same-agent pairs are excluded.
    """
    pairs = []
    for i, j in combinations(range(len(findings)), 2):
        a, b = findings[i], findings[j]
        if a.agent_name == b.agent_name:
            continue
        if a.file_path != b.file_path:
            continue
        if _ranges_overlap(a.line_start, a.line_end, b.line_start, b.line_end, SPATIAL_LINE_TOLERANCE):
            pairs.append((i, j))
    return pairs


def _finding_text(finding: FindingsObject) -> str:
    return f"{finding.title}. {finding.description}"


def detect_conflicts(
    findings: list[FindingsObject], semantic_threshold: float = SEMANTIC_CONFLICT_THRESHOLD
) -> list[ConflictPair]:
    """Spatially-overlapping finding pairs whose MiniLM-embedded text has
    cosine similarity below `semantic_threshold` — see module docstring for
    why low similarity, not high, is the conflict signal here.
    """
    spatial_pairs = find_spatial_overlaps(findings)
    conflicts = []

    for i, j in spatial_pairs:
        similarity = cosine_similarity(
            embed_text(_finding_text(findings[i])), embed_text(_finding_text(findings[j]))
        )
        if similarity < semantic_threshold:
            conflicts.append(ConflictPair(finding_a_index=i, finding_b_index=j, similarity=similarity))

    return conflicts
