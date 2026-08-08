import json
import logging

from app.core.logging_config import configure_logging, get_logger


def _capture_output(log_fn) -> str:
    """Runs `log_fn()` with the root logger's handler swapped for one
    writing to an in-memory buffer, and returns exactly what was written —
    configure_logging() installs a StreamHandler on stdout, which pytest's
    own capture machinery interferes with, so this swaps it out temporarily
    rather than trying to capture real stdout.
    """
    import io

    configure_logging()
    root_logger = logging.getLogger()
    buffer = io.StringIO()
    original_handler = root_logger.handlers[0]
    original_handler.stream = buffer

    log_fn()

    return buffer.getvalue().strip()


def test_structlog_native_call_produces_structured_json():
    logger = get_logger("quorum.tasks")

    output = _capture_output(
        lambda: logger.info(
            "stage_completed", review_job_id="abc-123", stage="agents", duration_ms=1234, finding_count=5
        )
    )

    record = json.loads(output)
    assert record["event"] == "stage_completed"
    assert record["review_job_id"] == "abc-123"
    assert record["stage"] == "agents"
    assert record["duration_ms"] == 1234
    assert record["finding_count"] == 5
    assert record["level"] == "info"
    assert record["logger"] == "quorum.tasks"
    assert "timestamp" in record


def test_stdlib_logging_extra_fields_are_preserved():
    # Many modules across the codebase predate structlog and still use
    # plain `logging.getLogger(...).warning(msg, extra={...})` — those
    # `extra` fields must still show up in the structured output (via
    # ExtraAdder in app/core/logging_config.py), not get silently dropped.
    stdlib_logger = logging.getLogger("quorum.orchestrator")

    output = _capture_output(
        lambda: stdlib_logger.warning(
            "agent raised during analyze()", extra={"agent_name": "bug", "file_path": "x.py"}
        )
    )

    record = json.loads(output)
    assert record["event"] == "agent raised during analyze()"
    assert record["agent_name"] == "bug"
    assert record["file_path"] == "x.py"
    assert record["level"] == "warning"


def test_event_field_name_does_not_collide_with_structlog_reserved_kwarg():
    # Regression test: a field literally named "event" collides with
    # structlog's own reserved first-positional-argument name and raises
    # TypeError — this bit app/routers/webhook.py once (fixed by renaming
    # to "github_event"); this pins the naming hazard down permanently.
    logger = get_logger("quorum.webhook")

    output = _capture_output(
        lambda: logger.info("github_webhook_received", github_event="pull_request", action="opened")
    )

    record = json.loads(output)
    assert record["event"] == "github_webhook_received"
    assert record["github_event"] == "pull_request"
