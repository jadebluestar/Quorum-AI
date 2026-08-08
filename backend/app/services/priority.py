from unidiff import PatchSet

from app.core.config import settings


def total_changed_lines(raw_diff: str) -> int:
    """Total added+removed lines across every file in the diff, used to
    decide Celery queue priority (see classify_queue_priority)."""
    patch_set = PatchSet(raw_diff)
    return sum(f.added + f.removed for f in patch_set)


def classify_queue_priority(raw_diff: str, max_lines: int | None = None) -> str:
    """Small diffs (< high_priority_max_lines changed lines) go to the "high"
    queue so a one-line fix isn't stuck behind a large PR's review; anything
    bigger goes to "normal". See app/core/celery_app.py for queue wiring.
    """
    threshold = max_lines if max_lines is not None else settings.high_priority_max_lines
    return "high" if total_changed_lines(raw_diff) < threshold else "normal"
