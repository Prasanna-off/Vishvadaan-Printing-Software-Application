"""Rotating file logging configuration that avoids leaking sensitive values."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

_SENSITIVE_PATTERN = re.compile(
    r"(password|passwd|secret|token|hash)\s*[:=]\s*['\"]?[^'\"\s,;]+",
    re.IGNORECASE,
)


class SensitiveDataFilter(logging.Filter):
    """Mask accidental secret or password values in log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _SENSITIVE_PATTERN.sub(r"\1=[REDACTED]", record.msg)
        return True


def setup_logging(
    log_file: Path,
    *,
    level: int = logging.INFO,
    max_bytes: int = 2 * 1024 * 1024,
    backup_count: int = 5,
    console: bool = False,
) -> logging.Logger:
    """Configure the root application logger with rotation and secret redaction."""
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("vishvadaan")
    logger.setLevel(level)
    logger.propagate = False

    # Clear existing handlers so reconfiguration (e.g. in tests) is idempotent.
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(SensitiveDataFilter())
    logger.addHandler(file_handler)

    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(SensitiveDataFilter())
        logger.addHandler(stream_handler)

    return logger
