import pytest

from app.agents.base import FindingsObject
from app.services.conflict_detection import detect_conflicts, find_spatial_overlaps

# --- Spatial overlap detector: 10 synthetic pairs, 5 overlapping / 5 not --


def _finding(file_path: str, line_start: int, line_end: int, agent_name: str = "bug") -> FindingsObject:
    return FindingsObject(
        agent_name=agent_name,
        category="BUG",
        severity="medium",
        confidence=0.6,
        file_path=file_path,
        line_start=line_start,
        line_end=line_end,
        title="t",
        description="d",
    )


SPATIAL_PAIRS = [
    # (finding_a, finding_b, expect_overlap) — finding_b is always a
    # different agent than finding_a so these cases exercise spatial logic
    # in isolation, independent of the same-agent exclusion tested below.
    (_finding("a.py", 10, 12), _finding("a.py", 11, 13, agent_name="security"), True),  # directly overlapping ranges
    (_finding("a.py", 10, 10), _finding("a.py", 14, 14, agent_name="security"), True),  # gap of 4, within tolerance 5
    (_finding("a.py", 20, 25), _finding("a.py", 25, 30, agent_name="security"), True),  # ranges touch at line 25
    (_finding("a.py", 5, 5), _finding("a.py", 10, 10, agent_name="security"), True),  # gap of exactly 5 (boundary, within tolerance)
    (_finding("a.py", 100, 105), _finding("a.py", 102, 103, agent_name="security"), True),  # nested range
    (_finding("a.py", 10, 12), _finding("b.py", 10, 12, agent_name="security"), False),  # same lines, different file
    (_finding("a.py", 10, 10), _finding("a.py", 20, 20, agent_name="security"), False),  # gap of 10, beyond tolerance
    (_finding("a.py", 1, 5), _finding("a.py", 50, 55, agent_name="security"), False),  # far apart
    (_finding("a.py", 1, 1), _finding("a.py", 7, 7, agent_name="security"), False),  # gap of 6, just beyond tolerance 5
    (_finding("a.py", 200, 210), _finding("b.py", 205, 206, agent_name="security"), False),  # different file, would overlap if same file
]


@pytest.mark.parametrize("finding_a,finding_b,expect_overlap", SPATIAL_PAIRS)
def test_spatial_overlap_detector_on_synthetic_pairs(finding_a, finding_b, expect_overlap):
    overlaps = find_spatial_overlaps([finding_a, finding_b])

    assert bool(overlaps) == expect_overlap


def test_spatial_overlap_count_across_all_ten_pairs():
    overlapping = sum(1 for _, _, expect in SPATIAL_PAIRS if expect)
    non_overlapping = sum(1 for _, _, expect in SPATIAL_PAIRS if not expect)

    assert overlapping == 5
    assert non_overlapping == 5


# --- Semantic conflict detector: 20 hand-labeled pairs -------------------
# 10 same-topic (different wording) pairs, expected NOT a conflict (high
# similarity); 10 different-topic pairs, expected a conflict (low
# similarity). Calibrated against the real MiniLM model — see
# ARCHITECTURE.md §5h for the achieved precision/recall on this exact set.

SAME_TOPIC_PAIRS = [
    ("SQL injection vulnerability in query construction.", "Possible SQL injection risk found in this query."),
    ("Hardcoded AWS access key detected.", "This looks like a hardcoded AWS credential."),
    ("This function has too many nested loops, O(n^2) risk.", "Nested loop here could cause quadratic time complexity."),
    ("N+1 query detected inside this loop.", "This ORM call in a loop is a classic N+1 query pattern."),
    ("God class: too many responsibilities in this class.", "This class has far too many methods, violating single responsibility."),
    ("Test has no assertions.", "This test function doesn't actually assert anything."),
    ("Weak hash algorithm MD5 used for password.", "MD5 is not a secure hash for storing passwords."),
    ("Command injection via shell=True.", "Using shell=True here allows command injection."),
    ("Missing test coverage for this new function.", "This changed function has no corresponding test."),
    ("Deep nesting makes this function hard to follow.", "Excessive nested if/for blocks reduce readability."),
]

DIFFERENT_TOPIC_PAIRS = [
    ("SQL injection vulnerability in query construction.", "Consider extracting this into a smaller helper function."),
    ("Hardcoded AWS access key detected.", "This loop could be optimized to avoid O(n^2) behavior."),
    ("This function has too many nested loops, O(n^2) risk.", "This test function doesn't actually assert anything."),
    ("N+1 query detected inside this loop.", "Missing docstring is not a concern here, but naming is unclear."),
    ("God class: too many responsibilities in this class.", "Command injection risk via shell=True."),
    ("Test has no assertions.", "Weak hash algorithm MD5 used here."),
    ("Weak hash algorithm MD5 used for password.", "This duplicated code block should be refactored."),
    ("Command injection via shell=True.", "This changed function has no corresponding test."),
    ("Missing test coverage for this new function.", "Off-by-one error in the loop bound."),
    ("Deep nesting makes this function hard to follow.", "Hardcoded API token detected in this file."),
]


def _findings_pair(text_a: str, text_b: str) -> list[FindingsObject]:
    # detect_conflicts embeds f"{title}. {description}" — putting the whole
    # hand-labeled sentence in `title` with an empty description keeps this
    # equivalent to embedding the bare sentence (what this set was
    # calibrated against), rather than diluting it with a shared constant
    # prefix that would pull every pair's similarity closer together.
    return [
        FindingsObject(
            agent_name="a", category="BUG", severity="medium", confidence=0.6,
            file_path="same.py", line_start=10, line_end=10, title=text_a, description="",
        ),
        FindingsObject(
            agent_name="b", category="SECURITY", severity="medium", confidence=0.6,
            file_path="same.py", line_start=10, line_end=10, title=text_b, description="",
        ),
    ]


def test_semantic_conflict_detector_meets_precision_and_recall_targets():
    true_positives = 0
    false_negatives = 0
    for text_a, text_b in DIFFERENT_TOPIC_PAIRS:
        conflicts = detect_conflicts(_findings_pair(text_a, text_b))
        if conflicts:
            true_positives += 1
        else:
            false_negatives += 1

    false_positives = 0
    true_negatives = 0
    for text_a, text_b in SAME_TOPIC_PAIRS:
        conflicts = detect_conflicts(_findings_pair(text_a, text_b))
        if conflicts:
            false_positives += 1
        else:
            true_negatives += 1

    precision = true_positives / (true_positives + false_positives) if (true_positives + false_positives) else 0.0
    recall = true_positives / (true_positives + false_negatives) if (true_positives + false_negatives) else 0.0

    assert precision >= 0.8, f"precision {precision:.2f} below 0.8 target"
    assert recall >= 0.7, f"recall {recall:.2f} below 0.7 target"


def test_detect_conflicts_ignores_non_overlapping_findings():
    findings = [
        FindingsObject(
            agent_name="bug", category="BUG", severity="medium", confidence=0.6,
            file_path="a.py", line_start=1, line_end=1, title="Off-by-one", description="loop bound is wrong",
        ),
        FindingsObject(
            agent_name="security", category="SECURITY", severity="high", confidence=0.6,
            file_path="a.py", line_start=500, line_end=500, title="Hardcoded secret", description="AWS key found",
        ),
    ]

    assert detect_conflicts(findings) == []


def test_same_agent_findings_never_conflict_even_when_spatially_and_semantically_distant():
    """A single agent reporting several distinct real findings at the same
    spot (e.g. the Security agent attributing multiple unrelated CVE
    matches to one import line) is not a disagreement to adjudicate — see
    the module docstring."""
    findings = [
        FindingsObject(
            agent_name="security", category="SECURITY", severity="high", confidence=0.7,
            file_path="a.py", line_start=20, line_end=20,
            title="Known vulnerability in 'sqlalchemy'", description="SQL injection via arbitrary statements.",
        ),
        FindingsObject(
            agent_name="security", category="SECURITY", severity="high", confidence=0.7,
            file_path="a.py", line_start=20, line_end=20,
            title="Known vulnerability in 'notifications'", description="Remote code execution in a browser component.",
        ),
    ]

    assert find_spatial_overlaps(findings) == []
    assert detect_conflicts(findings) == []


def test_detect_conflicts_returns_empty_for_single_finding():
    findings = [
        FindingsObject(
            agent_name="bug", category="BUG", severity="medium", confidence=0.6,
            file_path="a.py", line_start=1, line_end=1, title="t", description="d",
        )
    ]

    assert detect_conflicts(findings) == []
