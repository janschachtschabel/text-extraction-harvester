"""Logging setup: structlog and the standard library write one JSON line per event to stdout."""

import logging
import sys
import traceback
from typing import Literal

import structlog
from structlog.typing import Processor

_HANDLER_MARK = "_harvester_handler"
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error")
_UVICORN_ACCESS_LOGGER = "uvicorn.access"
# They log the address of every call to a worker or a language model, and at DEBUG the headers of
# the answers and what is sent.
_HTTP_CLIENT_LOGGERS = ("httpx", "httpcore", "httpx2", "httpcore2", "openai")


def place_of(error: BaseException) -> dict[str, str | None]:
    """What a log line says of an error whose text may repeat what somebody has written, a website
    or a language model: only its type and where it comes from."""
    frames = traceback.extract_tb(error.__traceback__)
    ours = [one for one in frames if "harvester" in one.filename] or list(frames)
    last = ours[-1] if ours else None
    return {
        "error": type(error).__name__,
        "place": None if last is None else f"{last.filename.rpartition('/')[2]}:{last.lineno}",
    }


def configure_logging(level: str, fmt: Literal["json", "text"]) -> None:
    """Route structlog, the root logger and the uvicorn loggers through one formatter.

    Safe to call more than once. Uvicorn's own access log is disabled because
    `TraceMiddleware` writes the access line; the HTTP client is muted below WARNING.
    """
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
    ]
    renderer: list[Processor] = (
        [
            # Frame locals would put secrets (passwords, tokens) into the log line.
            structlog.processors.ExceptionRenderer(
                structlog.tracebacks.ExceptionDictTransformer(show_locals=False)
            ),
            structlog.processors.JSONRenderer(),
        ]
        if fmt == "json"
        # Not the default: with `rich` installed that one prints frame locals.
        else [structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)]
    )

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    handler = logging.StreamHandler(sys.stdout)
    setattr(handler, _HANDLER_MARK, True)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *renderer],
        )
    )

    root = logging.getLogger()
    for existing in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)

    for name in _HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(max(root.level, logging.WARNING))

    # Uvicorn installs its own handlers (plain text); drop them and let records reach the root.
    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(logging.NOTSET)
    access_logger = logging.getLogger(_UVICORN_ACCESS_LOGGER)
    access_logger.handlers.clear()
    access_logger.propagate = False
    access_logger.disabled = True
