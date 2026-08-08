from app.services.pytest_collector import collect_test_functions, collect_test_functions_across_contexts
from app.services.test_file_detector import is_test_file

TEST_SOURCE = """def test_add():
    assert 1 + 1 == 2


def test_subtract():
    assert 2 - 1 == 1


class TestGroup:
    def test_method(self):
        assert True
"""


def test_collect_test_functions_finds_all_tests():
    names = collect_test_functions(TEST_SOURCE)

    assert "test_add" in names
    assert "test_subtract" in names
    assert any("test_method" in n for n in names)


def test_collect_test_functions_on_non_test_source_returns_empty():
    assert collect_test_functions("def helper():\n    return 1\n") == []


def test_collect_across_contexts_only_scans_test_files():
    contexts = [
        {"file_path": "test_billing.py", "surrounding_context": TEST_SOURCE},
        {"file_path": "billing.py", "surrounding_context": "def compute_total():\n    return 1\n"},
    ]

    names = collect_test_functions_across_contexts(contexts, is_test_file)

    assert "test_add" in names
