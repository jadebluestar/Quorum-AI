import ast
from dataclasses import dataclass

# [designed — no upstream spec for these numbers]: chosen as round, commonly
# cited thresholds (e.g. Fowler's "long method"/"large class" smells) rather
# than derived from any measured corpus.
GOD_CLASS_METHOD_THRESHOLD = 15
GOD_CLASS_ATTRIBUTE_THRESHOLD = 10
LONG_FUNCTION_LINE_THRESHOLD = 50
DEEP_NESTING_THRESHOLD = 4

_NESTING_NODE_TYPES = (ast.If, ast.For, ast.While, ast.Try, ast.With)


@dataclass
class SolidIssue:
    kind: str  # god_class | long_function | deep_nesting
    line: int
    message: str


def _count_class_attributes(class_node: ast.ClassDef) -> int:
    attributes: set[str] = set()
    for node in ast.walk(class_node):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name):
            if node.value.id == "self":
                attributes.add(node.attr)
    return len(attributes)


def _count_methods(class_node: ast.ClassDef) -> int:
    return sum(1 for n in class_node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))


def _max_nesting_depth(node: ast.AST) -> int:
    """Deepest chain of if/for/while/try/with blocks anywhere in `node`."""

    def depth(n: ast.AST, current: int) -> int:
        best = current
        for child in ast.iter_child_nodes(n):
            child_depth = depth(child, current + 1 if isinstance(child, _NESTING_NODE_TYPES) else current)
            best = max(best, child_depth)
        return best

    return depth(node, 0)


def analyze_solid_violations(source: str) -> list[SolidIssue]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    issues: list[SolidIssue] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            method_count = _count_methods(node)
            attribute_count = _count_class_attributes(node)
            if method_count > GOD_CLASS_METHOD_THRESHOLD or attribute_count > GOD_CLASS_ATTRIBUTE_THRESHOLD:
                issues.append(
                    SolidIssue(
                        kind="god_class",
                        line=node.lineno,
                        message=(
                            f"Class '{node.name}' has {method_count} methods and {attribute_count} attributes — "
                            "consider splitting responsibilities across smaller classes."
                        ),
                    )
                )

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if length > LONG_FUNCTION_LINE_THRESHOLD:
                issues.append(
                    SolidIssue(
                        kind="long_function",
                        line=node.lineno,
                        message=f"Function '{node.name}' is {length} lines long — consider extracting smaller functions.",
                    )
                )

            depth = _max_nesting_depth(node)
            if depth > DEEP_NESTING_THRESHOLD:
                issues.append(
                    SolidIssue(
                        kind="deep_nesting",
                        line=node.lineno,
                        message=f"Function '{node.name}' nests control flow {depth} levels deep — consider early returns/extraction.",
                    )
                )

    return issues
