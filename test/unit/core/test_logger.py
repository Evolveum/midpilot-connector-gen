# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import logging
import sys

import pytest
from fastapi.exceptions import ResponseValidationError
from pydantic import BaseModel, ValidationError

from src.config import config
from src.config.logging import LogLevel
from src.core.db import engine
from src.core.observability.logging import PAYLOAD_LOGGING_LIBRARIES, ValidationErrorFilter, setup_logging


def test_logger_output(caplog):
    # Initialize logging configuration
    setup_logging()

    logger = logging.getLogger("test_logger")

    # Set log level to DEBUG for the test (optional, depends on your setup)
    logger.setLevel(logging.WARNING)

    with caplog.at_level(logging.DEBUG):
        logger.debug("Debug message")
        logger.info("Info message")
        logger.warning("Warning message")
        logger.error("Error message")
        logger.critical("Critical message")

    # Check that expected messages are in the captured logs
    assert "Debug message" not in caplog.text
    assert "Info message" not in caplog.text
    assert "Warning message" in caplog.text
    assert "Error message" in caplog.text
    assert "Critical message" in caplog.text


def test_debug_level_does_not_enable_client_library_payload_logs(monkeypatch: pytest.MonkeyPatch):
    """openai logs the whole request, prompt included, at DEBUG; a debug run must not write it."""
    previous_levels = {library: logging.getLogger(library).level for library in PAYLOAD_LOGGING_LIBRARIES}
    monkeypatch.setattr(config.logging, "level", LogLevel.debug)
    try:
        setup_logging()

        for library in PAYLOAD_LOGGING_LIBRARIES:
            assert logging.getLogger(library).getEffectiveLevel() == logging.INFO
        assert not logging.getLogger("openai._base_client").isEnabledFor(logging.DEBUG)
    finally:
        for library, level in previous_levels.items():
            logging.getLogger(library).setLevel(level)


def test_database_errors_do_not_quote_bound_values():
    """SQLAlchemy errors quote bound values, such as uploaded documentation, unless hidden."""
    assert engine.sync_engine.hide_parameters is True


# A constant, because tracebacks print the source line that raised the error.
_PERSONAL_VALUE = "jane.doe@example.com"


class _Contact(BaseModel):
    count: int


def _pydantic_error() -> ValidationError:
    with pytest.raises(ValidationError) as raised:
        _Contact.model_validate({"count": _PERSONAL_VALUE})
    return raised.value


def _response_error() -> ResponseValidationError:
    """FastAPI quotes the whole rejected value, however long it is."""
    return ResponseValidationError([{"type": "int_parsing", "loc": ("count",), "input": _PERSONAL_VALUE * 50}])


def _format(record: logging.LogRecord) -> str:
    """Filter and format one record the way the configured handler does."""
    filtered = ValidationErrorFilter().filter(record)
    assert isinstance(filtered, logging.LogRecord)
    return logging.Formatter().format(filtered)


@pytest.mark.parametrize("make_error", [_pydantic_error, _response_error], ids=["pydantic", "fastapi"])
def test_validation_errors_are_logged_without_the_rejected_values(make_error):
    """Rejected values come from documentation, LLM output or stored results and may hold personal data."""
    error = make_error()
    try:
        try:
            raise error
        except Exception as exc:
            raise RuntimeError("Invalid persisted value") from exc
    except RuntimeError:
        record = logging.LogRecord("src", logging.ERROR, "", 0, "Failed: %s", (error,), sys.exc_info())
    assert _PERSONAL_VALUE in logging.Formatter().format(record)
    record.exc_text = None

    text = _format(record)

    assert _PERSONAL_VALUE not in text
    assert "input" not in text
    assert "Failed: 1 validation error(s): count (int_parsing)" in text
    assert f"{type(error).__name__}: 1 validation error(s): count (int_parsing)" in text
    assert "RuntimeError: Invalid persisted value" in text


def test_other_tracebacks_are_logged_unchanged():
    try:
        raise RuntimeError("connection refused")
    except RuntimeError:
        record = logging.LogRecord("src", logging.ERROR, "", 0, "Failed after %ss", (5,), sys.exc_info())

    assert _format(record) == logging.Formatter().format(record)


def test_setup_logging_filters_validation_errors_on_every_handler():
    setup_logging()

    handlers = logging.getLogger().handlers
    assert handlers
    for handler in handlers:
        assert sum(isinstance(installed, ValidationErrorFilter) for installed in handler.filters) == 1
