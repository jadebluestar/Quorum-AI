"""Impact-score formula for PERFORMANCE/QUALITY/TEST findings (BUG/SECURITY
use cvss_score instead) — see ARCHITECTURE.md §4:

    impact_score = severity_weight * confidence * (1 + complexity / 10)

[designed — no upstream spec for the severity weights or the complexity
term's shape; chosen so a low-confidence low-severity finding scores near 0
and a high-severity, high-confidence, high-complexity one scores highest,
giving Synthesis (Weekend 11) a consistent ranking signal across agents that
have no CVSS-equivalent standard to fall back on].
"""

_SEVERITY_WEIGHT = {"low": 1.0, "medium": 2.0, "high": 3.0, "critical": 4.0}


def compute_impact_score(severity: str, confidence: float, complexity: float = 0.0) -> float:
    weight = _SEVERITY_WEIGHT.get(severity, 1.0)
    return round(weight * confidence * (1 + complexity / 10), 2)
