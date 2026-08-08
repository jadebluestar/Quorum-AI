"""GitHub poster v2 (Weekend 11): difflib-generated suggestion blocks for a
curated set of Bandit findings whose fix is a mechanical, one-line
substitution — no LLM judgement needed, so these are computed at the same
static-analysis stage that produces the finding itself (SecurityAgentV0),
rather than at posting time (Finding rows don't retain the original source
text, only file_path/line numbers).
"""

import difflib
import re
from collections.abc import Callable

_WEAK_HASH = re.compile(r"\bhashlib\.(?:md5|sha1)\(")
_YAML_LOAD = re.compile(r"\byaml\.load\(")
_CERT_VERIFY_FALSE = re.compile(r",\s*verify\s*=\s*False")


def _fix_weak_hash(line: str) -> str | None:
    fixed = _WEAK_HASH.sub("hashlib.sha256(", line)
    return fixed if fixed != line else None


def _fix_unsafe_yaml_load(line: str) -> str | None:
    fixed = _YAML_LOAD.sub("yaml.safe_load(", line)
    return fixed if fixed != line else None


def _fix_disabled_cert_verify(line: str) -> str | None:
    fixed = _CERT_VERIFY_FALSE.sub("", line)
    return fixed if fixed != line else None


# Keyed by Bandit test_id (see app/services/cvss.py's BANDIT_CVSS_VECTORS
# for the same set of well-known check IDs).
DETERMINISTIC_FIXERS: dict[str, Callable[[str], str | None]] = {
    "B303": _fix_weak_hash,
    "B324": _fix_weak_hash,
    "B506": _fix_unsafe_yaml_load,
    "B501": _fix_disabled_cert_verify,
}


def build_suggested_diff(original_line: str, fixed_line: str) -> str:
    """Renders via difflib.unified_diff, then keeps only the -/+ content
    lines — this codebase's established suggested_diff convention (see
    e.g. BugAgentV0's LLM-authored ones) is a bare "-old\\n+new" pair, not
    a full unified diff with file/hunk headers.
    """
    diff_lines = difflib.unified_diff([original_line], [fixed_line], lineterm="")
    return "\n".join(line for line in diff_lines if line.startswith(("-", "+")) and not line.startswith(("---", "+++")))


def generate_deterministic_fix(test_id: str, source_line: str) -> str | None:
    fixer = DETERMINISTIC_FIXERS.get(test_id)
    if fixer is None:
        return None
    fixed_line = fixer(source_line)
    if fixed_line is None:
        return None
    return build_suggested_diff(source_line, fixed_line)
