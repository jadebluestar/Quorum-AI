from app.services.token_budget import _token_count, split_context_by_function

BASE_CONTEXT = {
    "file_path": "sample.py",
    "patch_text": "",
    "changed_lines": [1],
    "surrounding_context_start_line": 1,
}


def test_context_within_budget_is_returned_unchanged():
    context = {**BASE_CONTEXT, "surrounding_context": "def f():\n    return 1\n", "ast_annotations": []}

    result = split_context_by_function(context, max_tokens=3000)

    assert result == [context]


def test_oversized_context_splits_per_function_annotation():
    # Each function comfortably fits within the budget on its own; only the
    # combined surrounding_context busts it, so splitting per function is
    # sufficient here (no further per-function line-split needed).
    func_a_source = "def func_a():\n" + "    step = 1\n" * 300
    func_b_source = "def func_b():\n" + "    step = 2\n" * 300
    context = {
        **BASE_CONTEXT,
        "surrounding_context": func_a_source + func_b_source,
        "ast_annotations": [
            {"name": "func_a", "start_line": 1, "end_line": 301, "source": func_a_source},
            {"name": "func_b", "start_line": 302, "end_line": 602, "source": func_b_source},
        ],
    }
    assert _token_count(context["surrounding_context"]) > 3000

    sub_contexts = split_context_by_function(context, max_tokens=3000)

    assert len(sub_contexts) == 2
    assert sub_contexts[0]["surrounding_context"] == func_a_source
    assert sub_contexts[0]["ast_annotations"] == [context["ast_annotations"][0]]
    assert sub_contexts[1]["surrounding_context"] == func_b_source
    for sub in sub_contexts:
        assert _token_count(sub["surrounding_context"]) <= 3000


def test_oversized_single_function_is_further_split_by_lines():
    # A function whose own body already busts the budget must be split
    # further, rather than emitted whole in violation of max_tokens.
    huge_func_source = "def huge():\n" + "    step = 1\n" * 500
    context = {
        **BASE_CONTEXT,
        "surrounding_context": huge_func_source,
        "ast_annotations": [{"name": "huge", "start_line": 1, "end_line": 501, "source": huge_func_source}],
    }
    assert _token_count(huge_func_source) > 3000

    sub_contexts = split_context_by_function(context, max_tokens=3000)

    assert len(sub_contexts) > 1
    for sub in sub_contexts:
        assert _token_count(sub["surrounding_context"]) <= 3000
    assert "".join(sub["surrounding_context"] for sub in sub_contexts) == huge_func_source


def test_oversized_single_function_line_split_does_not_duplicate_annotation():
    # W08 edge-case finding: only the first line-split sub-chunk actually
    # contains the function's declaration — earlier this duplicated the
    # same ast_annotations entry onto every continuation chunk, making
    # TestCoverageAgent (or any other annotation-driven check) flag the
    # same function once per sub-chunk instead of once overall.
    huge_func_source = "def huge():\n" + "    step = 1\n" * 500
    context = {
        **BASE_CONTEXT,
        "surrounding_context": huge_func_source,
        "ast_annotations": [{"name": "huge", "start_line": 1, "end_line": 501, "source": huge_func_source}],
    }

    sub_contexts = split_context_by_function(context, max_tokens=3000)

    assert len(sub_contexts) > 1
    assert sub_contexts[0]["ast_annotations"] == context["ast_annotations"]
    for sub in sub_contexts[1:]:
        assert sub["ast_annotations"] == []


def test_oversized_context_with_no_annotations_falls_back_to_line_split():
    big_source = "x = 1\n" * 3000
    context = {**BASE_CONTEXT, "surrounding_context": big_source, "ast_annotations": []}
    assert _token_count(big_source) > 3000

    sub_contexts = split_context_by_function(context, max_tokens=3000)

    assert len(sub_contexts) > 1
    for sub in sub_contexts:
        assert _token_count(sub["surrounding_context"]) <= 3000
    # no lines were dropped in the split
    assert "".join(sub["surrounding_context"] for sub in sub_contexts) == big_source
