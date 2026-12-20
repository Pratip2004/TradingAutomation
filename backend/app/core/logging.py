"""structlog JSON logging with secret scrubbing."""

from __future__ import annotations

import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

from app.core.secrets import SecretScrubber, mask_mapping

_scrubber = SecretScrubber()


def register_secret(value: str) -> None:
    """Any string registered here is masked wherever it appears in a log event."""
    _scrubber.add(value)


def _scrub_processor(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    masked = mask_mapping(dict(event_dict))
    assert isinstance(masked, dict)
    out: dict[str, Any] = {}
    for k, v in masked.items():
        out[k] = _scrubber.scrub(v) if isinstance(v, str) else v
    return out


def _stderr_logger(*_args: Any) -> structlog.PrintLogger:
    # Resolve sys.stderr per call so redirected streams (tests, daemons) are honoured.
    return structlog.PrintLogger(sys.stderr)


def configure_logging(level: str = "INFO", *, json: bool = True) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stderr, level=level.upper())
    renderer: Any = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            _scrub_processor,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[level.upper()]
        ),
        logger_factory=_stderr_logger,
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
