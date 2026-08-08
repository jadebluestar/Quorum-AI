import logging
import os
import re
import subprocess
import tempfile

logger = logging.getLogger("quorum.pytest_collector")

TIMEOUT_SECONDS = 30
_COLLECTED_ITEM = re.compile(r"^\S+\.py::(.+)$")


def collect_test_functions(test_source: str) -> list[str]:
    """Run `pytest --collect-only -q` on a test-file snippet and return the
    collected test names (e.g. "test_foo" or "TestGroup::test_method").

    The file is written as `test_snippet.py` so pytest's default discovery
    naming convention (`test_*.py`) picks it up. This runs real pytest
    collection — verified against a real subprocess — but only over the
    snippet handed to it, not a full repository checkout: Quorum AI's
    ingestion pipeline works off GitHub API diffs/file content, not a git
    clone (see ARCHITECTURE.md), so cross-file fixture/conftest resolution
    isn't available here.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        test_path = os.path.join(tmp_dir, "test_snippet.py")
        with open(test_path, "w") as f:
            f.write(test_source)

        try:
            result = subprocess.run(
                ["pytest", "--collect-only", "-q", "-p", "no:cacheprovider", test_path],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
                cwd=tmp_dir,
            )
        except subprocess.TimeoutExpired:
            logger.warning("pytest collection timed out")
            return []

        names = []
        for line in result.stdout.splitlines():
            match = _COLLECTED_ITEM.match(line.strip())
            if match:
                names.append(match.group(1))
        return names


def collect_test_functions_across_contexts(contexts: list[dict], is_test_file) -> set[str]:
    """Union of collected test names across every test-file context in one
    PR's contexts — `is_test_file(file_path, source) -> bool` decides which
    contexts count as test files (see app/services/test_file_detector.py).
    """
    names: set[str] = set()
    for context in contexts:
        source = context.get("surrounding_context", "")
        if is_test_file(context.get("file_path", ""), source):
            names.update(collect_test_functions(source))
    return names
