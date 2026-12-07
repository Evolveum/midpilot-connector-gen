# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import logging

import pytest

from src.config import config
from src.config.logging import LogLevel
from src.core.db import engine
from src.core.observability.logging import PAYLOAD_LOGGING_LIBRARIES, setup_logging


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
