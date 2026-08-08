import math
import re
from collections import Counter
from dataclasses import dataclass

# High-confidence patterns: a specific vendor's well-known token shape, so a
# match alone is enough to flag "critical" without needing an entropy check.
_VENDOR_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
]

# Lower-confidence pattern: a variable name that *looks* like a secret,
# assigned a quoted literal — still needs the entropy check below to avoid
# flagging `api_key = "changeme"` or `password = ""`.
_ASSIGNMENT_PATTERN = re.compile(
    r"""(?i)\b(?:api[_-]?key|secret|token|password|passwd|pwd)\b\s*[:=]\s*["']([^"'\s]{8,})["']"""
)

# Bare high-entropy string literals not caught by the patterns above (e.g. a
# secret assigned through an unrecognized variable name).
_GENERIC_STRING_LITERAL = re.compile(r"""["']([A-Za-z0-9+/_\-]{20,})["']""")

ENTROPY_THRESHOLD = 4.0


@dataclass
class SecretMatch:
    kind: str
    line_number: int
    redacted: str
    confidence: str  # "critical" (vendor pattern) | "high" (entropy-backed)


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    return -sum((n / length) * math.log2(n / length) for n in counts.values())


def _redact(value: str) -> str:
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def detect_secrets(source: str) -> list[SecretMatch]:
    """Regex + Shannon-entropy secret scan over a code snippet.

    Vendor-shaped tokens (AWS keys, GitHub/Slack tokens, PEM headers) are
    flagged outright. A `password = "..."`-shaped assignment or any other
    bare quoted literal ≥20 chars is only flagged if its entropy clears
    ENTROPY_THRESHOLD, so ordinary short/low-entropy strings (placeholders,
    URLs, format strings) don't trigger false positives.
    """
    matches: list[SecretMatch] = []
    seen_spans: set[tuple[int, int, int]] = set()

    for line_number, line in enumerate(source.splitlines(), start=1):
        for kind, pattern in _VENDOR_PATTERNS:
            for m in pattern.finditer(line):
                seen_spans.add((line_number, m.start(), m.end()))
                matches.append(
                    SecretMatch(kind=kind, line_number=line_number, redacted=_redact(m.group(0)), confidence="critical")
                )

        for m in _ASSIGNMENT_PATTERN.finditer(line):
            value = m.group(1)
            if shannon_entropy(value) >= ENTROPY_THRESHOLD:
                seen_spans.add((line_number, m.start(1), m.end(1)))
                matches.append(
                    SecretMatch(kind="hardcoded_secret_assignment", line_number=line_number, redacted=_redact(value), confidence="high")
                )

        for m in _GENERIC_STRING_LITERAL.finditer(line):
            span = (line_number, m.start(1), m.end(1))
            if span in seen_spans:
                continue
            value = m.group(1)
            if shannon_entropy(value) >= ENTROPY_THRESHOLD:
                matches.append(
                    SecretMatch(kind="high_entropy_string", line_number=line_number, redacted=_redact(value), confidence="high")
                )

    return matches
