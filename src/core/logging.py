"""Structured JSON logging with request-scoped context propagation.

Decisions
---------
* Pure stdlib ``logging`` + a JSON formatter - zero extra dependencies, and the
  output is directly ingestible by Loki / ELK / CloudWatch.
* ``contextvars`` carry ``request_id`` / ``session_id`` across ``await`` points,
  so every log line emitted while handling a request is automatically correlated
  without threading a logger parameter through every call (observability without
  coupling).
* The formatter whitelists non-standard record attributes, which prevents
  accidental leaking of huge objects while still allowing ``extra={...}``.
"""

from __future__ import annotations

import json
import logging
import logging.config
import sys
import time
import uuid
from contextvars import ContextVar, Token
from typing import Any

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
session_id_var: ContextVar[str] = ContextVar("session_id", default="-")
trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")

# Attributes that exist on every LogRecord and must not be duplicated as "extra".
_STANDARD_ATTRS = frozenset(
    {
        "args", "asctime", "created", "exc_info", "exc_text", "filename",
        "funcName", "levelname", "levelno", "lineno", "module", "msecs",
        "message", "msg", "name", "pathname", "process", "processName",
        "relativeCreated", "stack_info", "thread", "threadName", "taskName",
        "task",
    }
)


class JsonFormatter(logging.Formatter):
    """Renders log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
            "session_id": session_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            payload[key] = _json_safe(value)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        try:
            return json.dumps(payload, ensure_ascii=False, default=_json_safe)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return json.dumps({"level": "ERROR", "message": "log serialization failed"})


def _json_safe(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"
    return str(value)


class TextFormatter(logging.Formatter):
    """Human-friendly formatter for local development."""

    def format(self, record: logging.LogRecord) -> str:
        rid = request_id_var.get()
        base = (
            f"{self.formatTime(record, '%H:%M:%S')} | {record.levelname:<7} | "
            f"{record.name} | [{rid}] | {record.getMessage()}"
        )
        if record.exc_info:
            base = f"{base}\n{self.formatException(record.exc_info)}"
        return base


_CONFIGURED = False


def setup_logging(level: str = "INFO", fmt: str = "json") -> None:
    """Idempotently configure the root logger (called once from the app factory)."""
    global _CONFIGURED
    if _CONFIGURED and logging.getLogger().handlers:
        logging.getLogger().setLevel(level.upper())
        return

    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Quiet noisy third-party loggers - they are either irrelevant to request
    # tracing or would duplicate our structured output.
    for noisy in ("uvicorn.access", "uvicorn.error", "httpx", "httpcore", "openai", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").propagate = True

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def bind_request(request_id: str | None = None) -> Token:
    """Attach a fresh request id to the current context; returns a reset token."""
    return request_id_var.set(request_id or uuid.uuid4().hex)


def reset_request(token: Token) -> None:
    request_id_var.reset(token)


def current_request_id() -> str:
    return request_id_var.get()
