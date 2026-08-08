from dataclasses import dataclass

from radon.complexity import cc_rank, cc_visit
from radon.metrics import mi_rank, mi_visit


@dataclass
class ComplexityResult:
    name: str
    complexity: int
    rank: str  # A (best) .. F (worst), radon's own letter grade
    line_start: int
    line_end: int


def analyze_complexity(source: str) -> list[ComplexityResult]:
    """Per-function cyclomatic complexity via radon, used directly as a
    library (unlike Semgrep/Bandit, radon has no dependency conflicts and
    its API is the documented way to use it programmatically)."""
    try:
        blocks = cc_visit(source)
    except SyntaxError:
        return []
    return [
        ComplexityResult(
            name=block.name,
            complexity=block.complexity,
            rank=cc_rank(block.complexity),
            line_start=block.lineno,
            line_end=block.endline,
        )
        for block in blocks
    ]


def analyze_maintainability(source: str) -> tuple[float, str] | None:
    """Maintainability index for the whole snippet (radon computes MI per
    module, not per function) — None on unparseable source."""
    try:
        mi = mi_visit(source, multi=True)
    except SyntaxError:
        return None
    return mi, mi_rank(mi)
