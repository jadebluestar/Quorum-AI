import json
import logging
import os
import subprocess
import tempfile

logger = logging.getLogger("quorum.pylint")

TIMEOUT_SECONDS = 60

# A deliberately narrow subset of pylint's ~400 checks: everything else
# (missing-docstring, invalid-name, unused-import, undefined-variable, ...)
# depends on full-module context (imports, surrounding classes) that an
# isolated diff-chunk snippet doesn't have, and would false-positive on
# every single chunk. This subset only reasons about a function's own body,
# which is safe to check on a snippet in isolation.
ENABLED_CHECKS = [
    "unused-variable",
    "dangerous-default-value",
    "too-many-arguments",
    "too-many-locals",
    "too-many-branches",
    "too-many-statements",
    "redefined-outer-name",
    "pointless-statement",
]


def run_pylint(source: str, filename_hint: str) -> list[dict]:
    """Run pylint on a source snippet and return its raw JSON findings.

    Pylint is a pure-Python tool with no dependency conflicts (unlike
    Semgrep), but its programmatic API isn't meant for embedding (it calls
    sys.exit internally) — so it's shelled out to as a CLI, `--output-format
    json`, same rationale as Semgrep/Bandit.
    """
    suffix = os.path.splitext(filename_hint)[1] or ".py"
    if suffix != ".py":
        return []

    with tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False) as f:
        f.write(source)
        temp_path = f.name

    try:
        result = subprocess.run(
            [
                "pylint",
                "--disable=all",
                f"--enable={','.join(ENABLED_CHECKS)}",
                "--output-format=json",
                temp_path,
            ],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
        if not result.stdout:
            return []
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        logger.warning("pylint timed out", extra={"file": filename_hint})
        return []
    except json.JSONDecodeError:
        logger.warning("pylint produced non-JSON output", extra={"stderr": result.stderr[:2000]})
        return []
    finally:
        os.unlink(temp_path)
