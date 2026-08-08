from app.services.solid_ast_visitor import analyze_solid_violations

GOD_CLASS_SOURCE = "class Manager:\n" + "".join(
    f"    def method_{i}(self):\n        self.attr_{i} = {i}\n        return self.attr_{i}\n" for i in range(18)
)

LONG_FUNCTION_SOURCE = "def long_func():\n" + "".join(f"    step_{i} = {i}\n" for i in range(60)) + "    return step_0\n"

DEEP_NESTING_SOURCE = """
def deep(x):
    if x > 0:
        for i in range(x):
            while i > 0:
                try:
                    if i % 2 == 0:
                        i -= 1
                except Exception:
                    pass
    return x
"""

CLEAN_SOURCE = "def add(a, b):\n    return a + b\n"


def _kinds(source: str) -> list[str]:
    return [issue.kind for issue in analyze_solid_violations(source)]


def test_detects_god_class():
    assert "god_class" in _kinds(GOD_CLASS_SOURCE)


def test_detects_long_function():
    assert "long_function" in _kinds(LONG_FUNCTION_SOURCE)


def test_detects_deep_nesting():
    assert "deep_nesting" in _kinds(DEEP_NESTING_SOURCE)


def test_clean_snippet_has_no_violations():
    assert analyze_solid_violations(CLEAN_SOURCE) == []


def test_invalid_syntax_returns_empty_list():
    assert analyze_solid_violations("def broken(:\n") == []


def test_small_class_is_not_flagged_as_god_class():
    source = "class Small:\n    def method_one(self):\n        return 1\n"
    assert "god_class" not in _kinds(source)


def test_single_file_with_all_three_violation_types_flags_all_three():
    # W07 deliverable: "test on file with all 3 known violation types"
    combined_source = GOD_CLASS_SOURCE + "\n\n" + LONG_FUNCTION_SOURCE + "\n\n" + DEEP_NESTING_SOURCE
    kinds = set(_kinds(combined_source))

    assert kinds == {"god_class", "long_function", "deep_nesting"}
