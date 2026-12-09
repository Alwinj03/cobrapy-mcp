"""Structured logging strictly to sys.stderr (stdout is reserved for MCP stdio)."""

from __future__ import annotations

import json
import logging
import sys
import warnings
from datetime import datetime, timezone
from typing import Any


class _JsonStderrFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_stderr_logging(level: str = "INFO") -> None:
    """Configure root & library loggers to write exclusively to sys.stderr."""
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(_JsonStderrFormatter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Route Python warnings to logging (stderr) so cobra/optlang never touch stdout
    logging.captureWarnings(True)
    warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"swiglpk|optlang")

    # Quiet noisy third-party loggers while keeping stderr only
    for noisy in ("cobra", "optlang", "urllib3", "httpx", "httpcore"):
        lib_logger = logging.getLogger(noisy)
        lib_logger.handlers.clear()
        lib_logger.propagate = True
        if lib_logger.level == logging.NOTSET:
            lib_logger.setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
