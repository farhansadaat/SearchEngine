"""
Logging configuration for the search engine.
"""

import logging
import logging.handlers
from pathlib import Path


def setup_logging(name: str, log_dir: str = "logs") -> logging.Logger:
    """
    Setup logging configuration.

    Args:
        name: Logger name
        log_dir: Directory to store log files

    Returns:
        Configured logger instance
    """
    log_path = Path(log_dir)
    log_path.mkdir(exist_ok=True)

    logger = logging.getLogger(name)
    if logger.handlers:  # already configured; don't attach duplicate handlers
        return logger
    logger.setLevel(logging.DEBUG)

    # File handler
    fh = logging.handlers.RotatingFileHandler(
        log_path / f"{name}.log",
        maxBytes=10485760,  # 10MB
        backupCount=5,
    )
    fh.setLevel(logging.DEBUG)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)

    # Formatter
    formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    fh.setFormatter(formatter)
    ch.setFormatter(formatter)

    logger.addHandler(fh)
    logger.addHandler(ch)

    return logger
