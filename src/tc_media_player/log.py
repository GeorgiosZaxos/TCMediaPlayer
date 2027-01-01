"""The log file next to the settings. Levels: ERROR what failed, WARNING what was worked around, INFO each step and
how long it took, DEBUG every line heard, its fit and every web search."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LEVELS = ("ERROR", "WARNING", "INFO", "DEBUG")
logger = logging.getLogger("tc_media_player")  # the parent of every module's logger


def set_level(level: str) -> str:
    """Use this level from now on; an unknown one (a typo in the settings) means INFO."""
    level = level.upper() if level.upper() in LEVELS else "INFO"
    logger.setLevel(level)
    return level


def start(path: Path, level: str) -> None:
    """Write to `path`, and to one older file when it is full. The player works without a log if it cannot be written."""
    if logger.handlers:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # shortcut: two open players cannot rotate the file, so it grows until one runs alone; then use a file each
        handler = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=1, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    logger.addHandler(handler)
    set_level(level)

    def crashed(kind, value, trace) -> None:
        logger.critical("Unhandled error", exc_info=(kind, value, trace))
        if sys.stderr:  # None without a console
            sys.__excepthook__(kind, value, trace)

    sys.excepthook = crashed
