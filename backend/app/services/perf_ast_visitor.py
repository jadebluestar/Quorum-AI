import ast
import re
from dataclasses import dataclass

_ORM_CALL_PATTERN = re.compile(
    r"\.objects\.(get|filter|all|exclude|count|first|last)$|\.query\.(get|filter|all|first|one|count)$"
)

_BLOCKING_CALLS = {
    "time.sleep",
    "requests.get",
    "requests.post",
    "requests.put",
    "requests.delete",
    "requests.patch",
    "urllib.request.urlopen",
    "subprocess.run",
    "subprocess.call",
    "subprocess.check_output",
    "subprocess.check_call",
}


@dataclass
class PerfIssue:
    kind: str  # nested_loop | list_comp_in_loop | recomputed_loop_condition | n_plus_one_query | blocking_call_in_async
    line: int
    message: str


def _call_source(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _is_orm_call(call: ast.Call) -> bool:
    return bool(_ORM_CALL_PATTERN.search(_call_source(call.func)))


def _is_blocking_call(call: ast.Call) -> bool:
    return _call_source(call.func) in _BLOCKING_CALLS


class PerformanceVisitor(ast.NodeVisitor):
    """Single-pass AST visitor collecting a handful of performance
    anti-patterns a static tool like radon (complexity/maintainability only)
    doesn't surface on its own:

    - nested loops (O(n^2)-shaped iteration)
    - a comprehension/generator built fresh on every loop iteration
    - a `while` condition containing a call, re-evaluated every iteration
    - an ORM call (Django `.objects.*` / SQLAlchemy `.query.*`) inside a loop
      body — the classic N+1 query pattern
    - a known blocking call inside `async def` — starves the event loop

    All of these are heuristics over syntax, not proof of an actual
    performance bug (e.g. `len()` in a while-condition is cheap; an ORM call
    inside a loop over a handful of items is a non-issue) — the LLM stage
    is expected to use its judgement on top of these, not treat every flag
    as certain.
    """

    def __init__(self) -> None:
        self.issues: list[PerfIssue] = []
        self._loop_depth = 0
        self._async_depth = 0

    def _visit_loop(self, node: ast.For | ast.While) -> None:
        if self._loop_depth >= 1:
            self.issues.append(
                PerfIssue(
                    kind="nested_loop",
                    line=node.lineno,
                    message="Loop nested inside another loop — potential O(n^2) (or worse) iteration.",
                )
            )

        if isinstance(node, ast.While):
            for call in ast.walk(node.test):
                if isinstance(call, ast.Call):
                    self.issues.append(
                        PerfIssue(
                            kind="recomputed_loop_condition",
                            line=node.lineno,
                            message="while-condition contains a call, re-evaluated on every iteration.",
                        )
                    )
                    break

        self._loop_depth += 1
        self.generic_visit(node)
        self._loop_depth -= 1

    def visit_For(self, node: ast.For) -> None:
        self._visit_loop(node)

    def visit_While(self, node: ast.While) -> None:
        self._visit_loop(node)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node)

    def _visit_comprehension(self, node: ast.AST) -> None:
        if self._loop_depth >= 1:
            self.issues.append(
                PerfIssue(
                    kind="list_comp_in_loop",
                    line=node.lineno,
                    message="Comprehension/generator built fresh on every outer-loop iteration.",
                )
            )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if self._loop_depth >= 1 and _is_orm_call(node):
            self.issues.append(
                PerfIssue(
                    kind="n_plus_one_query",
                    line=node.lineno,
                    message="ORM call inside a loop — likely N+1 query pattern.",
                )
            )
        if self._async_depth >= 1 and _is_blocking_call(node):
            self.issues.append(
                PerfIssue(
                    kind="blocking_call_in_async",
                    line=node.lineno,
                    message=f"Blocking call `{_call_source(node.func)}` inside async def blocks the event loop.",
                )
            )
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._async_depth += 1
        self.generic_visit(node)
        self._async_depth -= 1


def analyze_performance_patterns(source: str) -> list[PerfIssue]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    visitor = PerformanceVisitor()
    visitor.visit(tree)
    return visitor.issues
