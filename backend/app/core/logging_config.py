"""Structured logging (Weekend 12): wires structlog into stdlib `logging` so
every existing `logging.getLogger(...)` call site across the codebase (there
are many, none rewritten for this) gets the same structured JSON output as
the new stage-transition logs in app/agents/tasks.py — job_id, stage,
duration_ms, finding_count — without needing every module to switch to
structlog's own API.
"""

import logging
import sys

import structlog


def configure_logging(json_output: bool = True) -> None:
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        # Many modules across the codebase predate this config and log via
        # plain stdlib `logging.getLogger(...).info(msg, extra={...})` —
        # without this, those `extra` fields would be silently dropped
        # instead of appearing in the structured output alongside the new
        # structlog-native call sites (app/agents/tasks.py, webhook.py).
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
    ]

    structlog.configure(
        processors=shared_processors + [structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    renderer = structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()
    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=shared_processors,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
