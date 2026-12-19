"""Structured JSON logging on top of the stdlib ``logging`` module.

Usage: ``log.info("skip", extra={"reason": "robots_disallow", "url": url})``. Every key passed in
``extra`` ends up as a top-level JSON field.
"""

from __future__ import annotations

import json
import logging
import warnings
from datetime import UTC, datetime
from typing import Any

# Attributes present on every LogRecord; anything else came from ``extra``.
_RESERVED = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys() | {"message", "asctime"}
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # Not about us: an optional feature of a dependency, and pages without an article.
    warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
    logging.getLogger("trafilatura").setLevel(logging.ERROR)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request, URL included


def configure_plain_logging(level: str = "WARNING") -> None:
    """One readable line per record, for commands a person runs and watches."""
    logging.basicConfig(level=level.upper(), format="%(levelname)s %(name)s %(message)s")
