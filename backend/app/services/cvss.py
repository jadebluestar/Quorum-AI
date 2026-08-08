"""CVSS v3.1 base + temporal score calculator (the real published formula —
see https://www.first.org/cvss/v3-1/specification-document §7), applied to
Bandit findings.

Bandit doesn't hand back a CVSS vector, so BANDIT_CVSS_VECTORS maps a curated
set of its test IDs to a representative base vector for that vulnerability
class [designed — no upstream spec for these mappings, chosen to match how
CVSS is typically assigned to real-world CVEs of the same CWE]. Anything not
in the table falls back to a vector derived from Bandit's own severity
rating. Bandit's *confidence* rating (HIGH/MEDIUM/LOW) doesn't map to a base
metric, but maps naturally onto CVSS's own temporal "Report Confidence"
metric, so the final score returned is the temporal score.
"""

AV = {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.20}
AC = {"L": 0.77, "H": 0.44}
PR_UNCHANGED = {"N": 0.85, "L": 0.62, "H": 0.27}
PR_CHANGED = {"N": 0.85, "L": 0.68, "H": 0.50}
UI = {"N": 0.85, "R": 0.62}
CIA = {"H": 0.56, "L": 0.22, "N": 0.0}

REPORT_CONFIDENCE = {"C": 1.0, "R": 0.96, "U": 0.92}  # Confirmed / Reasonable / Unknown

# Bandit's own confidence rating maps onto CVSS's Report Confidence metric.
BANDIT_CONFIDENCE_TO_RC = {"HIGH": "C", "MEDIUM": "R", "LOW": "U"}

# Representative base vectors per Bandit test_id, keyed on the vulnerability
# class each check targets (see bandit.readthedocs.io/en/latest/plugins/).
BANDIT_CVSS_VECTORS: dict[str, dict[str, str]] = {
    "B602": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "H"},  # shell=True command injection
    "B609": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "H"},  # wildcard injection
    "B608": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "N"},  # SQL injection
    "B301": {"AV": "N", "AC": "L", "PR": "N", "UI": "R", "S": "U", "C": "H", "I": "H", "A": "H"},  # pickle deserialization
    "B506": {"AV": "N", "AC": "L", "PR": "N", "UI": "R", "S": "U", "C": "H", "I": "H", "A": "L"},  # unsafe yaml.load
    "B105": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "L", "A": "N"},  # hardcoded password
    "B106": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "L", "A": "N"},
    "B107": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "L", "A": "N"},
    "B324": {"AV": "N", "AC": "H", "PR": "N", "UI": "N", "S": "U", "C": "L", "I": "N", "A": "N"},  # weak hash (MD5/SHA1)
    "B501": {"AV": "N", "AC": "H", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "L", "A": "N"},  # disabled cert verification
    "B303": {"AV": "N", "AC": "H", "PR": "N", "UI": "N", "S": "U", "C": "L", "I": "N", "A": "N"},  # weak hash usage
}

# Fallback vectors keyed by Bandit's own severity when test_id isn't mapped above.
SEVERITY_FALLBACK_VECTORS: dict[str, dict[str, str]] = {
    "HIGH": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "H", "A": "N"},
    "MEDIUM": {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "L", "I": "L", "A": "N"},
    "LOW": {"AV": "N", "AC": "H", "PR": "N", "UI": "N", "S": "U", "C": "L", "I": "N", "A": "N"},
}


def _roundup(value: float) -> float:
    """CVSS's own rounding rule (spec §7): round up to the nearest 0.1,
    using an integer-multiplied intermediate to sidestep float error.
    """
    int_value = round(value * 100000)
    if int_value % 10000 == 0:
        return int_value / 100000
    return (int_value // 10000 + 1) / 10


def cvss_base_score(vector: dict[str, str]) -> float:
    scope_changed = vector["S"] == "C"
    pr_table = PR_CHANGED if scope_changed else PR_UNCHANGED

    iss = 1 - (1 - CIA[vector["C"]]) * (1 - CIA[vector["I"]]) * (1 - CIA[vector["A"]])
    if scope_changed:
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15
    else:
        impact = 6.42 * iss

    if impact <= 0:
        return 0.0

    exploitability = 8.22 * AV[vector["AV"]] * AC[vector["AC"]] * pr_table[vector["PR"]] * UI[vector["UI"]]

    if scope_changed:
        return min(_roundup(1.08 * (impact + exploitability)), 10.0)
    return min(_roundup(impact + exploitability), 10.0)


def cvss_temporal_score(base_score: float, report_confidence: str) -> float:
    """Exploit Code Maturity and Remediation Level are left at "Not Defined"
    (multiplier 1.0) since neither is knowable from a single static-analysis
    pass; only Report Confidence varies, driven by Bandit's own confidence
    rating for the finding.
    """
    return _roundup(base_score * REPORT_CONFIDENCE[report_confidence])


def score_bandit_finding(test_id: str, severity: str, confidence: str) -> float:
    vector = BANDIT_CVSS_VECTORS.get(test_id) or SEVERITY_FALLBACK_VECTORS.get(
        severity.upper(), SEVERITY_FALLBACK_VECTORS["LOW"]
    )
    base_score = cvss_base_score(vector)
    report_confidence = BANDIT_CONFIDENCE_TO_RC.get(confidence.upper(), "U")
    return cvss_temporal_score(base_score, report_confidence)


# A hardcoded credential's impact profile: network-reachable, low complexity,
# high confidentiality loss (the credential itself), some integrity risk if
# it's reused for writes, no direct availability impact.
SECRET_FINDING_VECTOR = {"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "H", "I": "L", "A": "N"}


def score_secret_finding(match_confidence: str) -> float:
    """CVSS score for the secrets detector's own findings (app/services/
    secrets_detector.py), whose "confidence" is the detector's own
    critical/high rating rather than Bandit's, mapped the same way onto
    CVSS's Report Confidence temporal metric.
    """
    base_score = cvss_base_score(SECRET_FINDING_VECTOR)
    report_confidence = "C" if match_confidence == "critical" else "R"
    return cvss_temporal_score(base_score, report_confidence)
