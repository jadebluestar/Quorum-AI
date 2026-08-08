from app.services.ast_extractor import extract_functions

PY_SOURCE = """def foo():
    return 1


def bar():
    x = 1
    return x


class Baz:
    def method(self):
        return 2
"""


def test_extracts_only_functions_overlapping_changed_lines():
    # bar() spans lines 5-7; only it was touched.
    fragments = extract_functions(PY_SOURCE, "sample.py", changed_line_ranges=[(6, 6)])

    assert len(fragments) == 1
    assert fragments[0].name == "bar"
    assert fragments[0].start_line == 5
    assert fragments[0].end_line == 7


def test_extracts_method_inside_class():
    fragments = extract_functions(PY_SOURCE, "sample.py", changed_line_ranges=[(12, 12)])

    assert len(fragments) == 1
    assert fragments[0].name == "method"


def test_unsupported_extension_returns_empty():
    assert extract_functions(PY_SOURCE, "sample.rb", changed_line_ranges=[(1, 1)]) == []


def test_no_changed_lines_returns_empty():
    assert extract_functions(PY_SOURCE, "sample.py", changed_line_ranges=[]) == []
