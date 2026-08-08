import json
import logging
import os
import subprocess
import tempfile

from app.core.config import settings

logger = logging.getLogger("quorum.jscpd")

TIMEOUT_SECONDS = 60
MIN_LINES = 6
MIN_TOKENS = 20


def run_jscpd(source: str, filename_hint: str) -> list[dict]:
    """Run jscpd (copy-paste detection, clones >= 6 lines) on a source
    snippet and return its raw `duplicates` list.

    jscpd is a Node.js tool (no Python equivalent with comparable language
    coverage), shelled out to via `npx` — `JSCPD_BIN` (default "npx --yes
    jscpd") can point at a global install instead, which is what the Docker
    image uses to avoid npx's first-run resolution overhead on every call.

    Limitation: this runs jscpd over a single diff-chunk snippet in
    isolation, not the whole repository — Quorum AI's ingestion pipeline
    works off GitHub API diffs/file content, not a full clone (see
    ARCHITECTURE.md), so only *within-chunk* duplication is detectable this
    way. Cross-file clone detection would need a real repo checkout.
    """
    suffix = os.path.splitext(filename_hint)[1] or ".py"

    with tempfile.TemporaryDirectory() as tmp_dir:
        source_path = os.path.join(tmp_dir, f"snippet{suffix}")
        report_dir = os.path.join(tmp_dir, "report")
        with open(source_path, "w") as f:
            f.write(source)

        try:
            result = subprocess.run(
                [
                    *settings.jscpd_bin.split(),
                    "--min-lines",
                    str(MIN_LINES),
                    "--min-tokens",
                    str(MIN_TOKENS),
                    "--reporters",
                    "json",
                    "--output",
                    report_dir,
                    "-s",
                    source_path,
                ],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
            )
            report_path = os.path.join(report_dir, "jscpd-report.json")
            if result.returncode not in (0, 1) or not os.path.exists(report_path):
                logger.warning("jscpd produced no report", extra={"stderr": result.stderr[:2000]})
                return []
            with open(report_path) as f:
                payload = json.load(f)
            return payload.get("duplicates", [])
        except subprocess.TimeoutExpired:
            logger.warning("jscpd timed out", extra={"file": filename_hint})
            return []
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("jscpd report unreadable", extra={"error": str(exc)})
            return []
