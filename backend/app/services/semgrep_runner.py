import json
import logging
import os
import subprocess
import tempfile

from app.core.config import settings

logger = logging.getLogger("quorum.semgrep")

DEFAULT_CONFIG = "p/security-audit"
TIMEOUT_SECONDS = 60


def run_semgrep(source: str, filename_hint: str, config: str = DEFAULT_CONFIG) -> list[dict]:
    """Run semgrep on a source snippet and return its raw `results` list.

    semgrep only operates on files on disk, so the snippet is written to a
    temp file with the same extension as `filename_hint` (so semgrep picks
    the right language/ruleset), then cleaned up unconditionally.
    """
    suffix = os.path.splitext(filename_hint)[1] or ".py"

    with tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False) as f:
        f.write(source)
        temp_path = f.name

    try:
        result = subprocess.run(
            [settings.semgrep_bin, "--config", config, "--json", "--quiet", "--no-git-ignore", temp_path],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
        if not result.stdout:
            logger.warning("semgrep produced no output", extra={"stderr": result.stderr[:2000]})
            return []
        payload = json.loads(result.stdout)
        return payload.get("results", [])
    except subprocess.TimeoutExpired:
        logger.warning("semgrep timed out", extra={"file": filename_hint})
        return []
    finally:
        os.unlink(temp_path)
