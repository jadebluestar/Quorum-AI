from app.services.pylint_runner import run_pylint

CLEAN_SOURCE = "def add(a, b):\n    return a + b\n"

DANGEROUS_DEFAULT_SOURCE = "def append_item(item, items=[]):\n    items.append(item)\n    return items\n"

TOO_MANY_ARGS_SOURCE = "def f(a, b, c, d, e, f, g, h):\n    return a\n"


def test_clean_snippet_has_no_findings():
    assert run_pylint(CLEAN_SOURCE, "clean.py") == []


def test_flags_dangerous_default_value():
    results = run_pylint(DANGEROUS_DEFAULT_SOURCE, "sample.py")
    assert any(r["symbol"] == "dangerous-default-value" for r in results)


def test_flags_too_many_arguments():
    results = run_pylint(TOO_MANY_ARGS_SOURCE, "sample.py")
    assert any(r["symbol"] == "too-many-arguments" for r in results)


def test_non_python_file_returns_empty_list():
    assert run_pylint("function f() {}", "sample.js") == []


def test_does_not_flag_missing_docstrings():
    # the curated ENABLED_CHECKS subset deliberately excludes convention
    # checks like missing-module-docstring, which would false-positive on
    # every isolated diff-chunk snippet.
    results = run_pylint(CLEAN_SOURCE, "clean.py")
    assert not any(r["symbol"] == "missing-module-docstring" for r in results)
