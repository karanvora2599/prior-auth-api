"""A correlation ID for every HTTP request.

It is returned in the ``X-Request-ID`` response header and in every error body, and written
to every log line, audit event and submission attempt. When an office calls support, this ID
(or their practice and the time) is how support finds what happened.
"""

import logging
import re
import uuid
from contextvars import ContextVar, Token

HEADER = "X-Request-ID"

_current: ContextVar[str] = ContextVar("correlation_id", default="-")
# Callers may send their own ID so they can quote it from their own logs. Accept only IDs
# that are safe to log and store; otherwise make one up.
_acceptable_incoming_id = re.compile(r"[A-Za-z0-9._-]{8,64}")


def start(incoming: str | None) -> Token[str]:
    """Set the correlation ID for the current request. Returns a token for ``end``."""
    incoming = incoming or ""
    chosen = incoming if _acceptable_incoming_id.fullmatch(incoming) else uuid.uuid4().hex
    return _current.set(chosen)


def end(token: Token[str]) -> None:
    _current.reset(token)


def current_correlation_id() -> str:
    return _current.get()


class CorrelationIdLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = current_correlation_id()
        return True
