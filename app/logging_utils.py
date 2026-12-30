"""Logging helpers that keep credentials out of application and HTTPX logs."""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable


# Telegram puts the bot token in the URL path.  HTTPX logs that URL at INFO
# level, so redacting only our own log statements is not sufficient.
_TELEGRAM_TOKEN = re.compile(r"(/bot)[^/\s]+(/)", re.IGNORECASE)
_BEARER = re.compile(r"(\bBearer\s+)[^\s,;]+", re.IGNORECASE)
_ASSIGNMENT = re.compile(
    r"(\b(?:token|api[_-]?key|password|secret)=)[^\s&]+",
    re.IGNORECASE,
)


class RedactingFilter(logging.Filter):
    """Replace known secrets and common credential shapes in a log record."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self.secrets = tuple(secret for secret in secrets if secret)

    def _redact(self, value: str) -> str:
        text = value
        for secret in self.secrets:
            text = text.replace(secret, "[redacted]")
        text = _TELEGRAM_TOKEN.sub(r"\1[redacted]\2", text)
        text = _BEARER.sub(r"\1[redacted]", text)
        return _ASSIGNMENT.sub(r"\1[redacted]", text)

    def filter(self, record: logging.LogRecord) -> bool:
        # Formatting first also handles records whose values are in args rather
        # than in msg.  The formatted message is safe to store back on record.
        record.msg = self._redact(record.getMessage())
        record.args = ()
        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)
        return True


def _install(target: Any, redacting: RedactingFilter) -> None:
    """Install once per target while retaining secrets from later callers."""
    for existing in target.filters:
        if isinstance(existing, RedactingFilter):
            existing.secrets = tuple(dict.fromkeys(existing.secrets + redacting.secrets))
            return
    target.addFilter(redacting)


def configure_logging(level: int, *, secrets: Iterable[str] = ()) -> None:
    """Configure application logging and sanitize propagated HTTPX records.

    Handler filters cover records propagated from child loggers.  Filters on
    httpx/httpcore also cover handlers installed by a hosting platform directly
    on those loggers.  No request payloads or authorization headers are logged.
    """
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    redacting = RedactingFilter(secrets)
    root = logging.getLogger()
    for handler in root.handlers:
        _install(handler, redacting)
    for name in ("httpx", "httpcore"):
        _install(logging.getLogger(name), redacting)
