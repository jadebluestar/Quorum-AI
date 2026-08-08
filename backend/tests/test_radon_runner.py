from app.services.radon_runner import analyze_complexity, analyze_maintainability

SIMPLE_SOURCE = "def add(a, b):\n    return a + b\n"

# A deliberately branch-heavy function to push cyclomatic complexity well
# past radon's A/B bands (each elif/and/or adds a branch).
COMPLEX_SOURCE = """
def classify(x):
    if x > 100:
        return "huge"
    elif x > 50:
        return "big"
    elif x > 20:
        return "medium"
    elif x > 10:
        return "small"
    elif x > 5:
        return "tiny"
    elif x > 0:
        return "positive"
    elif x == 0:
        return "zero"
    elif x < -100:
        return "very negative"
    elif x < -10:
        return "negative"
    elif x < -1:
        return "slightly negative"
    else:
        return "unknown"
"""


def test_analyze_complexity_simple_function_is_low_rank():
    results = analyze_complexity(SIMPLE_SOURCE)

    assert len(results) == 1
    assert results[0].name == "add"
    assert results[0].rank in {"A", "B"}


def test_analyze_complexity_branch_heavy_function_ranks_high():
    results = analyze_complexity(COMPLEX_SOURCE)

    assert len(results) == 1
    assert results[0].complexity >= 10
    assert results[0].rank in {"C", "D", "E", "F"}


def test_analyze_complexity_invalid_syntax_returns_empty_list():
    assert analyze_complexity("def broken(:\n") == []


def test_analyze_maintainability_returns_value_and_rank():
    result = analyze_maintainability(SIMPLE_SOURCE)

    assert result is not None
    mi_value, mi_rank_letter = result
    assert isinstance(mi_value, float)
    assert mi_rank_letter in {"A", "B", "C"}


def test_analyze_maintainability_invalid_syntax_returns_none():
    assert analyze_maintainability("def broken(:\n") is None
