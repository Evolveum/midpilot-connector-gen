# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Application logging configuration."""

import copy
import logging
import sys
import traceback
from typing import Any, Final, Iterable, Mapping
from uuid import UUID

from colorlog import ColoredFormatter
from fastapi.exceptions import ValidationException
from pydantic import ValidationError

from src.config import config
from src.core.observability.correlation import current_correlation

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(process)d | %(session)s | %(job)s | %(name)s | %(message)s"
COLOR_LOG_FORMAT = f"%(log_color)s{LOG_FORMAT}"

# The session id is written in full, so all records of a session can be found by the
# id that midPoint and the database use. The job id is cut to keep log lines readable.
# Its full uuid is on the "Created job ..." record that opens a job's life.
_SESSION_ID_LENGTH = 36  # a whole uuid
_JOB_ID_LENGTH = 8

# Successful responses below this status are eligible for access-log exclusion;
# client and server errors are always logged, whatever the path.
_ACCESS_LOG_ERROR_STATUS = 400

# Client libraries that log request contents at DEBUG (openai writes the whole request,
# prompt included; httpcore the response headers). They never go below INFO, so a debug
# run of the application does not put documentation or midPoint errors into the log.
# httpx and langfuse are left alone: importing langfuse already sets both to WARNING.
PAYLOAD_LOGGING_LIBRARIES = ("openai", "httpcore")

# Errors named by describe_validation_error; the rest are only counted.
_MAX_DESCRIBED_VALIDATION_ERRORS: Final[int] = 5


def get_configured_log_level_name() -> str:
    """Return the configured logging level in stdlib/Hypercorn format."""
    return config.logging.level.value.upper()


class CorrelationFilter(logging.Filter):
    """Attach the current session and job ids to every record.

    Records with no attributable work (startup, shutdown, unauthenticated
    requests) get a placeholder so the log stays column-aligned.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        correlation = current_correlation()
        record.session = _format_id(correlation.session_id, _SESSION_ID_LENGTH)
        record.job = _format_id(correlation.job_id, _JOB_ID_LENGTH)
        return True


def _format_id(correlation_id: UUID | None, length: int) -> str:
    return "-" * length if correlation_id is None else str(correlation_id)[:length]


def describe_validation_error(exc: ValidationError | ValidationException) -> str:
    """Name the failed fields and error types without the rejected values."""
    if isinstance(exc, ValidationError):
        errors: Iterable[Any] = exc.errors(include_url=False, include_context=False, include_input=False)
    else:
        errors = exc.errors()
    described = [f"{'.'.join(str(part) for part in error['loc']) or '<root>'} ({error['type']})" for error in errors]
    return f"{len(described)} validation error(s): {', '.join(described[:_MAX_DESCRIBED_VALIDATION_ERRORS])}"


class ValidationErrorFilter(logging.Filter):
    """Write validation errors without the rejected values.

    Pydantic quotes a part of each rejected value in the error text, FastAPI the whole
    value of an invalid response. Both reach the log as message arguments and in
    tracebacks, also in those written by Hypercorn, so they are replaced here and not
    at the call sites. The record is copied because other handlers may share it.
    """

    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        redacted = copy.copy(record)
        if isinstance(record.args, tuple):
            redacted.args = tuple(
                describe_validation_error(arg) if isinstance(arg, (ValidationError, ValidationException)) else arg
                for arg in record.args
            )

        error = record.exc_info[1] if record.exc_info else None
        validation_errors = [
            exc for exc in _exception_chain(error) if isinstance(exc, (ValidationError, ValidationException))
        ]
        if error is not None and validation_errors:
            # The formatter uses exc_text as it is when it is already set.
            text = "".join(traceback.format_exception(error)).rstrip("\n")
            for exc in validation_errors:
                text = text.replace(str(exc), describe_validation_error(exc))
            redacted.exc_text = text
        return redacted


def _exception_chain(exc: BaseException | None) -> list[BaseException]:
    """Return the exception with its causes and contexts, each of them once."""
    chain: list[BaseException] = []
    pending = [exc]
    while pending:
        current = pending.pop()
        if current is None or any(current is known for known in chain):
            continue
        chain.append(current)
        pending += [current.__cause__, current.__context__]
    return chain


class AccessLogPathFilter(logging.Filter):
    """Drop successful requests to configured paths from the access log.

    Status polling and documentation endpoints are requested continuously and
    would otherwise bury the application log. Only successful responses are
    dropped: a failure on an excluded path is still worth seeing.
    """

    def __init__(self, excluded_paths: tuple[str, ...]) -> None:
        super().__init__()
        self._excluded_paths = excluded_paths

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._excluded_paths:
            return True

        atoms = record.args
        if not isinstance(atoms, Mapping):
            return True

        path = atoms.get("U")
        if not isinstance(path, str) or not any(excluded in path for excluded in self._excluded_paths):
            return True

        return not _is_successful_status(atoms.get("s"))


def _is_successful_status(status: Any) -> bool:
    try:
        return int(status) < _ACCESS_LOG_ERROR_STATUS
    except (TypeError, ValueError):
        # An unparseable status is an anomaly in itself - keep the record.
        return False


def setup_logging() -> logging.Logger:
    """
    Configure application logging and return the prepared Hypercorn error logger.

    Hypercorn accepts a ``logging.Logger`` instance for ``Config.errorlog``. Passing
    this logger prevents Hypercorn from replacing its handlers and propagation
    settings when its logging facade is initialized lazily.
    """
    level = logging.getLevelNamesMapping()[get_configured_log_level_name()]

    # Base logger config
    logging.basicConfig(
        level=level,
        format=LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)],
    )

    root_logger = logging.getLogger()

    if config.logging.colors:
        color_formatter = ColoredFormatter(
            COLOR_LOG_FORMAT,
            datefmt=None,
            reset=True,
            log_colors={
                "DEBUG": "cyan",
                "INFO": "green",
                "WARNING": "yellow",
                "ERROR": "red",
                "CRITICAL": "red,bg_white",
            },
        )
        for handler in root_logger.handlers:
            handler.setFormatter(color_formatter)

    _install_filter(root_logger.handlers, CorrelationFilter())
    _install_filter(root_logger.handlers, ValidationErrorFilter())

    for library in PAYLOAD_LOGGING_LIBRARIES:
        logging.getLogger(library).setLevel(max(level, logging.INFO))

    hypercorn_access = logging.getLogger("hypercorn.access")
    hypercorn_error = logging.getLogger("hypercorn.error")

    hypercorn_access.setLevel(level)
    _install_filter([hypercorn_access], AccessLogPathFilter(tuple(config.logging.access_log_excluded_paths)))
    hypercorn_error.setLevel(level)
    hypercorn_error.handlers.clear()
    hypercorn_error.propagate = True

    return hypercorn_error


def _install_filter(targets: Iterable[logging.Filterer], log_filter: logging.Filter) -> None:
    """Add a filter to each target, replacing any earlier instance of its type.

    ``logging.Filterer`` is the base of both ``Logger`` and ``Handler`` and is what
    owns ``filters`` - the only capability this needs from a target.

    ``setup_logging`` runs once per process, but tests and reloads may call it
    again; without the replacement the same filter would stack up.
    """
    filter_type = type(log_filter)
    for target in targets:
        target.filters = [existing for existing in target.filters if not isinstance(existing, filter_type)]
        target.addFilter(log_filter)
