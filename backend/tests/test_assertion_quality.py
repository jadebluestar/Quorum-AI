from app.services.assertion_quality import check_assertion_quality

NO_ASSERTIONS = """
def test_something():
    x = 1
    y = x + 1
"""

ASSERT_TRUE_UNITTEST = """
class TestFoo:
    def test_true(self):
        self.assertTrue(True)
"""

BARE_ASSERT_TRUE = """
def test_true():
    assert True
"""

TAUTOLOGICAL = """
def test_taut():
    x = 5
    assert x == x
"""

GOOD_TEST = """
def test_add():
    assert 1 + 1 == 2
"""

PYTEST_RAISES_OK = """
import pytest

def test_raises():
    with pytest.raises(ValueError):
        raise ValueError()
"""

MOCK_ASSERTION_OK = """
def test_calls_mock(mock_obj):
    do_thing(mock_obj)
    mock_obj.assert_called_once()
"""

NON_TEST_FUNCTION_IGNORED = """
def helper():
    x = 1
"""


def _kinds(source: str) -> list[str]:
    return [issue.kind for issue in check_assertion_quality(source)]


def test_flags_no_assertions():
    assert "no_assertions" in _kinds(NO_ASSERTIONS)


def test_flags_assert_true_unittest_style():
    assert "assert_true_true" in _kinds(ASSERT_TRUE_UNITTEST)


def test_flags_bare_assert_true():
    assert "assert_true_true" in _kinds(BARE_ASSERT_TRUE)


def test_flags_tautological_assert():
    assert "tautological_assert" in _kinds(TAUTOLOGICAL)


def test_good_test_has_no_issues():
    assert check_assertion_quality(GOOD_TEST) == []


def test_pytest_raises_counts_as_an_assertion():
    assert check_assertion_quality(PYTEST_RAISES_OK) == []


def test_mock_assertion_counts_as_an_assertion():
    assert check_assertion_quality(MOCK_ASSERTION_OK) == []


def test_non_test_functions_are_ignored():
    assert check_assertion_quality(NON_TEST_FUNCTION_IGNORED) == []


def test_invalid_syntax_returns_empty_list():
    assert check_assertion_quality("def broken(:\n") == []
