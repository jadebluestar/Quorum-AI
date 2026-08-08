import json
import logging
import os
import subprocess
import tempfile

logger = logging.getLogger("quorum.bandit")

TIMEOUT_SECONDS = 60


def run_bandit(source: str, filename_hint: str) -> list[dict]:
    """Run Bandit on a source snippet and return its raw `results` list.

    Bandit is installed straight into backend/requirements.txt (unlike
    Semgrep, its dependencies don't conflict with FastAPI's) but is still
    shelled out to as a CLI rather than imported: its Python API
    (bandit.core.manager) is internal/unstable across versions, while the
    `-f json` CLI output is the one documented, stable contract.
    """
    suffix = os.path.splitext(filename_hint)[1] or ".py"
    if suffix != ".py":
        # Bandit only understands Python; other languages are Weekend 5's
        # secrets detector / future agents' job instead.
        return []

    with tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False) as f:
        f.write(source)
        temp_path = f.name

    try:
        result = subprocess.run(
            ["bandit", "-f", "json", "-q", temp_path],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
        if not result.stdout:
            logger.warning("bandit produced no output", extra={"stderr": result.stderr[:2000]})
            return []
        payload = json.loads(result.stdout)
        return payload.get("results", [])
    except subprocess.TimeoutExpired:
        logger.warning("bandit timed out", extra={"file": filename_hint})
        return []
    finally:
        os.unlink(temp_path)
