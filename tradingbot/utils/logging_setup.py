"""Structured logging setup with rotating file handler."""

import logging
import logging.handlers
import sys
from pathlib import Path

import structlog


def setup_logging(log_dir: Path, log_level: str = "INFO") -> None:
    """Configure structlog with console + rotating file output."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "tradingbot.log"

    level = getattr(logging, log_level.upper(), logging.INFO)

    # Standard library logging (consumed by structlog)
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # Console handler — human-readable in dev
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)

    # Rotating file handler — 10MB per file, keep 7 days
    file_handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,
        backupCount=7,
        encoding="utf-8",
    )
    file_handler.setLevel(level)

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    console_handler.setFormatter(formatter)
    file_handler.setFormatter(formatter)

    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    # Silence noisy third-party loggers
    for noisy in ("ccxt", "asyncio", "telegram", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
