from app.services.test_file_detector import is_test_file


def test_matches_test_prefix_filename():
    assert is_test_file("tests/test_billing.py", "")


def test_matches_test_suffix_filename():
    assert is_test_file("billing_test.py", "")


def test_matches_nested_path():
    assert is_test_file("backend/tests/test_billing.py", "")


def test_non_test_filename_without_test_content_is_not_a_test_file():
    assert not is_test_file("billing.py", "def compute_total():\n    return 1\n")


def test_non_test_filename_with_test_function_content_is_detected():
    assert is_test_file("conftest_helpers.py", "def test_something():\n    assert True\n")
