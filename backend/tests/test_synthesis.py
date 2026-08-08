from app.agents.base import FindingsObject
from app.services.synthesis import (
    DEFAULT_CATEGORY_WEIGHTS,
    find_duplicate_groups,
    rank_findings,
    rank_key,
    synthesize,
)


def _finding(agent_name, category, title, description, line=10, file_path="a.py", **kwargs):
    defaults = {"severity": "medium", "confidence": 0.6}
    defaults.update(kwargs)
    return FindingsObject(
        agent_name=agent_name,
        category=category,
        file_path=file_path,
        line_start=line,
        line_end=line,
        title=title,
        description=description,
        **defaults,
    )


# --- Dedup: 5 near-duplicate pairs (calibrated against the real MiniLM
# model to clear the 0.85 threshold — see ARCHITECTURE.md §5j) + 5 distinct
# pairs, plus a same-line/different-category edge case. -------------------

NEAR_DUP_PAIRS = [
    (
        _finding("security", "SECURITY", "Hardcoded AWS access key detected", "This looks like a hardcoded AWS credential in the source."),
        _finding("security", "SECURITY", "Hardcoded AWS access key detected", "This appears to be a hardcoded AWS credential in the code."),
    ),
    (
        _finding("security", "SECURITY", "SQL injection vulnerability in this query", "User input is concatenated directly into SQL."),
        _finding("bug", "BUG", "Possible SQL injection", "User input is directly concatenated into the SQL query string."),
    ),
    (
        _finding("security", "SECURITY", "Weak hash algorithm MD5 used for password", "hashlib.md5 is not secure for hashing passwords."),
        _finding("security", "SECURITY", "MD5 is a weak hash for password hashing", "Using hashlib.md5 here is insecure."),
    ),
    (
        _finding("performance", "PERFORMANCE", "N plus one query detected inside this loop", "ORM call issues a query per iteration."),
        _finding("performance", "PERFORMANCE", "N+1 query detected inside this loop", "This ORM call issues a query on every iteration."),
    ),
    (
        _finding("quality", "QUALITY", "God class: too many responsibilities in this class", "This class has far too many methods."),
        _finding("quality", "QUALITY", "God class detected: too many responsibilities in this class", "which has far too many methods."),
    ),
]

DISTINCT_PAIRS = [
    # different topics, same location
    (
        _finding("security", "SECURITY", "Hardcoded AWS access key detected", "This looks like a hardcoded AWS credential."),
        _finding("performance", "PERFORMANCE", "This loop should be optimized", "Repeated computation on every iteration is wasteful."),
    ),
    # same topic, but different location entirely
    (
        _finding("security", "SECURITY", "Hardcoded AWS access key detected", "This looks like a hardcoded AWS credential.", line=10),
        _finding("security", "SECURITY", "Hardcoded AWS access key detected", "This looks like a hardcoded AWS credential.", line=500),
    ),
    (
        _finding("bug", "BUG", "Off-by-one error in the loop bound", "range(len(items) - 1) drops the last element."),
        _finding("quality", "QUALITY", "Duplicated code block", "This block is a near-exact copy of another function."),
    ),
    (
        _finding("test_coverage", "TEST", "Test has no assertions", "This test function doesn't actually assert anything."),
        _finding("security", "SECURITY", "Disabled certificate verification", "requests.get called with verify=False."),
    ),
    (
        _finding("quality", "QUALITY", "Deep nesting makes this function hard to follow", "Excessive nested if/for blocks reduce readability."),
        _finding("bug", "BUG", "Incorrect string format arguments", "Format args are swapped, producing a misleading message."),
    ),
]

# Same line, different category, and — deliberately — different topics, so
# this should NOT be merged: dedup is similarity-driven, not just
# location-driven (mirrors Weekend 9's conflict detection distinction).
SAME_LINE_DIFFERENT_CATEGORY_EDGE_CASE = (
    _finding("bug", "BUG", "Off-by-one error in the loop bound", "range(len(items) - 1) drops the last element.", line=42),
    _finding("security", "SECURITY", "Hardcoded AWS access key detected", "This looks like a hardcoded AWS credential.", line=42),
)


def test_five_near_duplicate_pairs_are_merged():
    for finding_a, finding_b in NEAR_DUP_PAIRS:
        groups = find_duplicate_groups([finding_a, finding_b])
        assert len(groups) == 1, f"expected a merge for {finding_a.title!r} / {finding_b.title!r}"
        assert set(groups[0].duplicate_indices) | {groups[0].primary_index} == {0, 1}


def test_five_distinct_pairs_are_not_merged():
    for finding_a, finding_b in DISTINCT_PAIRS:
        groups = find_duplicate_groups([finding_a, finding_b])
        assert groups == [], f"did not expect a merge for {finding_a.title!r} / {finding_b.title!r}"


def test_same_line_different_category_edge_case_is_not_merged():
    finding_a, finding_b = SAME_LINE_DIFFERENT_CATEGORY_EDGE_CASE
    assert finding_a.line_start == finding_b.line_start  # same location...
    assert finding_a.category != finding_b.category  # ...different category...

    groups = find_duplicate_groups([finding_a, finding_b])

    assert groups == [], "same location alone must not be enough to merge — needs high similarity too"


def test_duplicate_group_keeps_highest_ranked_finding_as_primary():
    low_confidence = _finding("security", "SECURITY", "Hardcoded AWS access key detected", "credential found", confidence=0.5, cvss_score=6.0)
    high_confidence = _finding("security", "SECURITY", "Hardcoded AWS access key detected", "credential found here", confidence=0.9, cvss_score=9.0)

    groups = find_duplicate_groups([low_confidence, high_confidence])

    assert len(groups) == 1
    assert groups[0].primary_index == 1  # the higher-cvss finding


def test_rank_key_uses_cvss_for_bug_and_security():
    finding = _finding("security", "SECURITY", "t", "d", cvss_score=8.4)
    assert rank_key(finding) == 8.4


def test_rank_key_uses_impact_score_for_performance_quality_test():
    finding = _finding("performance", "PERFORMANCE", "t", "d", impact_score=2.5)
    assert rank_key(finding) == 2.5


def test_rank_findings_sorts_descending_by_rank_key():
    low = _finding("security", "SECURITY", "low", "d", cvss_score=3.0)
    high = _finding("security", "SECURITY", "high", "d", cvss_score=9.0)
    mid = _finding("security", "SECURITY", "mid", "d", cvss_score=6.0)

    order = rank_findings([low, high, mid])

    assert order == [1, 2, 0]


def test_preference_weights_can_change_ranking_order():
    security_finding = _finding("security", "SECURITY", "s", "d", cvss_score=5.0)
    performance_finding = _finding("performance", "PERFORMANCE", "p", "d", impact_score=4.0)

    default_order = rank_findings([security_finding, performance_finding], DEFAULT_CATEGORY_WEIGHTS)
    assert default_order == [0, 1]  # security (5.0) ranks above performance (4.0) by default

    downweighted_security = rank_findings(
        [security_finding, performance_finding], {**DEFAULT_CATEGORY_WEIGHTS, "SECURITY": 0.2}
    )
    assert downweighted_security == [1, 0]  # 5.0*0.2=1.0 < 4.0*1.0 -> performance now ranks first


def test_synthesize_excludes_duplicates_and_externally_excluded_indices():
    dup_a, dup_b = NEAR_DUP_PAIRS[0]
    distinct = _finding("performance", "PERFORMANCE", "distinct", "d", line=999, impact_score=1.0)
    conflict_loser = _finding("bug", "BUG", "loser", "d", line=888, cvss_score=1.0)

    findings = [dup_a, dup_b, distinct, conflict_loser]
    result = synthesize(findings, excluded_indices={3})

    assert 1 in {group.primary_index for group in result.duplicate_groups} or any(
        1 in g.duplicate_indices for g in result.duplicate_groups
    )
    assert 3 not in result.posting_order
    # one of dup_a/dup_b was excluded as a duplicate, the other (higher-ranked) kept
    posted_dup_count = sum(1 for i in result.posting_order if i in (0, 1))
    assert posted_dup_count == 1
    assert 2 in result.posting_order


# --- Weekend 13: severity_thresholds (Learning Agent-adapted floor per
# category) filters posting_order without touching dedup or ranking. -------


def test_severity_threshold_filters_out_findings_below_the_floor():
    low = _finding("quality", "QUALITY", "minor nit", "d", line=1, severity="low", impact_score=1.0)
    high = _finding("quality", "QUALITY", "real issue", "d", line=50, severity="high", impact_score=8.0)

    result = synthesize([low, high], severity_thresholds={"QUALITY": "medium"})

    assert 0 not in result.posting_order
    assert 1 in result.posting_order


def test_severity_threshold_only_applies_to_configured_categories():
    low_quality = _finding("quality", "QUALITY", "minor nit", "d", line=1, severity="low", impact_score=1.0)
    low_security = _finding("security", "SECURITY", "low sev finding", "d", line=2, severity="low", cvss_score=2.0)

    result = synthesize([low_quality, low_security], severity_thresholds={"QUALITY": "high"})

    assert 0 not in result.posting_order, "QUALITY floor raised to high, so a low finding is dropped"
    assert 1 in result.posting_order, "SECURITY has no configured threshold, so its low finding still posts"


def test_no_severity_thresholds_means_no_filtering():
    low = _finding("quality", "QUALITY", "minor nit", "d", line=1, severity="low", impact_score=1.0)

    result = synthesize([low], severity_thresholds=None)

    assert 0 in result.posting_order
