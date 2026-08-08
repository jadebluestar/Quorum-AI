from app.services.impact import compute_impact_score


def test_higher_severity_yields_higher_impact_score():
    low = compute_impact_score("low", confidence=0.8)
    high = compute_impact_score("high", confidence=0.8)
    assert high > low


def test_higher_complexity_yields_higher_impact_score():
    simple = compute_impact_score("medium", confidence=0.7, complexity=0)
    complex_ = compute_impact_score("medium", confidence=0.7, complexity=20)
    assert complex_ > simple


def test_zero_confidence_yields_zero_impact():
    assert compute_impact_score("critical", confidence=0.0) == 0.0


def test_unknown_severity_falls_back_to_lowest_weight():
    assert compute_impact_score("unknown", confidence=1.0) == compute_impact_score("low", confidence=1.0)
