"""Structured logging unit tests: formatters, JSON safety, context binding."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import pytest

from core.logging import (
    JsonFormatter,
    TextFormatter,
    bind_request,
    current_request_id,
    get_logger,
    reset_request,
    session_id_var,
    setup_logging,
)

pytestmark = pytest.mark.unit


def _record(
    msg: str = "hello",
    *,
    level: int = logging.INFO,
    exc_info: Any = None,
    **extra: Any,
) -> logging.LogRecord:
    record = logging.LogRecord(
        name="test.logger",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=exc_info,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


class TestJsonFormatter:
    def test_basic_fields(self) -> None:
        payload = json.loads(JsonFormatter().format(_record("started")))
        assert payload["message"] == "started"
        assert payload["level"] == "INFO"
        assert payload["logger"] == "test.logger"
        assert payload["ts"].endswith("Z")
        assert payload["request_id"] == "-"

    def test_extra_attributes_are_included(self) -> None:
        payload = json.loads(
            JsonFormatter().format(_record("done", file="report.pdf", chunks=4))
        )
        assert payload["file"] == "report.pdf"
        assert payload["chunks"] == 4

    def test_standard_attributes_not_duplicated(self) -> None:
        payload = json.loads(JsonFormatter().format(_record("clean")))
        # These come from LogRecord itself and must not be re-emitted as extras.
        for key in ("pathname", "args", "msg", "module", "lineno", "funcName"):
            assert key not in payload

    def test_exception_is_captured(self) -> None:
        try:
            raise ValueError("boom")
        except ValueError:
            import sys

            record = _record("failed", exc_info=sys.exc_info())
        payload = json.loads(JsonFormatter().format(record))
        assert "ValueError: boom" in payload["exception"]

    def test_uuid_and_exception_values_are_json_safe(self) -> None:
        payload = json.loads(
            JsonFormatter().format(
                _record("typed", doc_id=uuid.uuid4(), error=RuntimeError("x"))
            )
        )
        assert len(payload["doc_id"]) == 36
        assert payload["error"] == "RuntimeError: x"

    def test_nested_structures_are_serialized(self) -> None:
        payload = json.loads(
            JsonFormatter().format(
                _record("nested", failures=[{"code": "X", "n": 1}], flag=True)
            )
        )
        assert payload["failures"][0]["code"] == "X"
        assert payload["flag"] is True

    def test_unicode_is_preserved(self) -> None:
        payload = json.loads(JsonFormatter().format(_record("café ✓")))
        assert payload["message"] == "café ✓"

    def test_context_vars_flow_into_payload(self) -> None:
        token = bind_request("req-abc")
        try:
            session_id_var.set("sess-1")
            payload = json.loads(JsonFormatter().format(_record("ctx")))
            assert payload["request_id"] == "req-abc"
            assert payload["session_id"] == "sess-1"
        finally:
            reset_request(token)
            session_id_var.set("-")


class TestTextFormatter:
    def test_human_readable_line(self) -> None:
        line = TextFormatter().format(_record("listening"))
        assert "listening" in line
        assert "INFO" in line
        assert "test.logger" in line

    def test_request_id_bracketed(self) -> None:
        token = bind_request("rid-9")
        try:
            line = TextFormatter().format(_record("x"))
            assert "[rid-9]" in line
        finally:
            reset_request(token)

    def test_exception_included(self) -> None:
        try:
            raise KeyError("missing")
        except KeyError:
            import sys

            line = TextFormatter().format(_record("failed", exc_info=sys.exc_info()))
        assert "KeyError" in line


class TestContextBinding:
    def test_bind_generates_id_when_absent(self) -> None:
        token = bind_request()
        try:
            assert current_request_id() != "-"
            assert len(current_request_id()) == 32
        finally:
            reset_request(token)

    def test_reset_restores_previous_value(self) -> None:
        before = current_request_id()
        token = bind_request("temp")
        assert current_request_id() == "temp"
        reset_request(token)
        assert current_request_id() == before

    def test_get_logger_returns_named_logger(self) -> None:
        assert get_logger("services.x").name == "services.x"


class TestSetupLogging:
    @staticmethod
    def _fresh_setup(level: str, fmt: str) -> logging.Logger:
        """Reconfigure from scratch (setup_logging is idempotent by design)."""
        import core.logging as logging_module

        previous = logging_module._CONFIGURED
        logging_module._CONFIGURED = False
        try:
            setup_logging(level=level, fmt=fmt)
            return logging.getLogger()
        finally:
            logging_module._CONFIGURED = previous

    def test_configures_root_logger_json(self) -> None:
        root = self._fresh_setup("DEBUG", "json")
        assert root.level == logging.DEBUG
        assert isinstance(root.handlers[0].formatter, JsonFormatter)

    def test_text_format_option(self) -> None:
        # setup_logging is idempotent by design: the formatter is only chosen
        # on the first configuration, so reset the guard to exercise this path.
        root = self._fresh_setup("INFO", "text")
        assert isinstance(root.handlers[0].formatter, TextFormatter)
        # Leave a sane state for any test that runs after this one.
        setup_logging(level="INFO", fmt="json")

    def test_is_idempotent_but_updates_level(self) -> None:
        setup_logging(level="INFO", fmt="json")
        handler_before = logging.getLogger().handlers[0]
        setup_logging(level="WARNING", fmt="json")
        root = logging.getLogger()
        assert root.handlers[0] is handler_before  # handler not duplicated
        assert root.level == logging.WARNING

    def test_third_party_loggers_quieted(self) -> None:
        setup_logging(level="INFO", fmt="json")
        assert logging.getLogger("uvicorn.access").level == logging.WARNING
        assert logging.getLogger("openai").level == logging.WARNING
