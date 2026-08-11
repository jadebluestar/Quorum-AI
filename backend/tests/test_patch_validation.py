from app.services.patch_validation import is_plausible_patch


def test_rejects_none():
    assert is_plausible_patch(None) is False


def test_rejects_empty_and_whitespace_only():
    assert is_plausible_patch("") is False
    assert is_plausible_patch("   \n\t  ") is False


def test_rejects_a_patch_containing_a_stray_code_fence():
    assert is_plausible_patch("```python\nreturn 1\n```") is False


def test_rejects_unbalanced_parens():
    assert is_plausible_patch("def f(x:\n    return x") is False


def test_rejects_unbalanced_braces():
    assert is_plausible_patch("config = {'a': 1") is False


def test_rejects_mismatched_bracket_types():
    assert is_plausible_patch("x = (1, 2]") is False


def test_accepts_a_plausible_single_line_patch():
    assert is_plausible_patch("    total += item.price * item.quantity") is True


def test_accepts_a_plausible_multi_line_patch_with_balanced_brackets():
    assert is_plausible_patch("def f(x):\n    return {'total': sum(x)}") is True


def test_accepts_a_patch_with_no_brackets_at_all():
    assert is_plausible_patch("return None") is True
