from app.services.cvss import cvss_base_score, cvss_temporal_score, score_bandit_finding

# Well-known CVSS v3.1 reference vectors (see the spec's own worked examples
# / widely published scores for these exact vectors) — used to verify the
# base-score formula implementation itself, independent of the Bandit
# vector-mapping table below.
KNOWN_VECTORS = [
    ({"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "H"}, 9.8),
    ({"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "N"}, 9.1),
    ({"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "C", "C": "H", "I": "H", "A": "H"}, 10.0),
]


def test_base_score_matches_known_reference_vectors():
    for vector, expected in KNOWN_VECTORS:
        assert cvss_base_score(vector) == expected


def test_no_impact_vector_scores_zero():
    assert cvss_base_score({"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "N", "I": "N", "A": "N"}) == 0.0


def test_temporal_score_never_exceeds_base_score():
    base = 9.8
    for rc in ("C", "R", "U"):
        assert cvss_temporal_score(base, rc) <= base


def test_temporal_score_confirmed_equals_base():
    assert cvss_temporal_score(9.8, "C") == 9.8


def test_score_bandit_finding_uses_mapped_vector_for_known_test_id():
    # B602 (subprocess shell=True) is mapped to a critical command-injection
    # vector; HIGH confidence keeps the full base score (RC:C multiplier 1.0).
    score = score_bandit_finding("B602", severity="HIGH", confidence="HIGH")
    assert score == cvss_base_score({"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "H"})


def test_score_bandit_finding_falls_back_to_severity_for_unmapped_test_id():
    score = score_bandit_finding("B999_NOT_A_REAL_TEST", severity="LOW", confidence="LOW")
    assert 0.0 <= score <= 10.0


def test_score_bandit_finding_lower_confidence_yields_lower_or_equal_score():
    high_conf = score_bandit_finding("B608", severity="MEDIUM", confidence="HIGH")
    low_conf = score_bandit_finding("B608", severity="MEDIUM", confidence="LOW")
    assert low_conf <= high_conf
