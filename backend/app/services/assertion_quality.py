import ast
from dataclasses import dataclass

_UNITTEST_ASSERT_PREFIXES = ("assert",)  # self.assertTrue/assertEqual/... all start with "assert"
_MOCK_ASSERTION_SUFFIXES = ("assert_called", "assert_called_once", "assert_called_with", "assert_any_call", "assert_not_called")


@dataclass
class AssertionIssue:
    kind: str  # no_assertions | assert_true_true | tautological_assert
    line: int
    message: str


def _is_assert_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr.startswith(_UNITTEST_ASSERT_PREFIXES) or func.attr in _MOCK_ASSERTION_SUFFIXES
    return False


def _is_pytest_raises(node: ast.With) -> bool:
    for item in node.items:
        call = item.context_expr
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "raises":
            return True
    return False


def _has_any_assertion(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call) and _is_assert_call(node):
            return True
        if isinstance(node, ast.With) and _is_pytest_raises(node):
            return True
    return False


def _is_trivially_true(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _is_tautological_compare(node: ast.expr) -> bool:
    if not (isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq)):
        return False
    try:
        return ast.dump(node.left) == ast.dump(node.comparators[0])
    except Exception:
        return False


def check_assertion_quality(source: str) -> list[AssertionIssue]:
    """AST-based checks over `def test_*` functions: no assertion anywhere
    in the body (not even a `pytest.raises`/mock-assert call), a bare
    `assertTrue(True)`/`assert True`, or a tautological `assert x == x`.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    issues: list[AssertionIssue] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith("test"):
            continue

        if not _has_any_assertion(node):
            issues.append(
                AssertionIssue(kind="no_assertions", line=node.lineno, message=f"'{node.name}' has no assertions.")
            )
            continue

        for inner in ast.walk(node):
            if isinstance(inner, ast.Assert):
                if _is_trivially_true(inner.test):
                    issues.append(
                        AssertionIssue(
                            kind="assert_true_true", line=inner.lineno, message="`assert True` is always true."
                        )
                    )
                elif _is_tautological_compare(inner.test):
                    issues.append(
                        AssertionIssue(
                            kind="tautological_assert",
                            line=inner.lineno,
                            message="Assertion compares an expression to itself — always true.",
                        )
                    )
            elif isinstance(inner, ast.Call) and _is_assert_call(inner) and inner.func.attr == "assertTrue":
                if inner.args and _is_trivially_true(inner.args[0]):
                    issues.append(
                        AssertionIssue(
                            kind="assert_true_true",
                            line=inner.lineno,
                            message="`assertTrue(True)` is always true.",
                        )
                    )

    return issues
