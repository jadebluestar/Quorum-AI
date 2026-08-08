import re

_TEST_FILENAME = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")


def is_test_file(file_path: str, source: str = "") -> bool:
    """Naming-convention heuristic [designed]: pytest's own default
    discovery pattern (`test_*.py` / `*_test.py`), falling back to a
    content sniff (a top-level `def test_...`) for files that don't follow
    that convention but clearly contain tests.
    """
    if _TEST_FILENAME.search(file_path):
        return True
    return bool(re.search(r"^\s*def test_\w+", source, re.MULTILINE))
