"""CHARON.EXE — the log file.

A small rotating file in Charon's app-state folder, so a failure on
somebody's PC can be read afterwards. Device instance ids end in a
serial number and paths carry the account name, so both are cut out
of every line before it is written.
"""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILENAME = "charon.log"
_MAX_BYTES = 512 * 1024
_KEEP = 3

# ENUMERATOR\device\instance: the third part is the serial number.
_INSTANCE_ID = re.compile(
    r"\b([A-Z][A-Z0-9_]{2,15}\\+[^\\\s'\",]+\\+)[^\s'\",|)\]]+"
)
_ACCOUNT = re.compile(r"(?i)([A-Z]:\\+Users\\+)[^\\/'\"]+")


def scrub(text: str) -> str:
    """``text`` without serial numbers and account names."""
    return _ACCOUNT.sub(r"\1…", _INSTANCE_ID.sub(r"\1…", text))


class _ScrubbingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # The finished text, tracebacks included.
        return scrub(super().format(record))


class _QuietRotatingHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        """A full disk or a second Charon holding the file must never
        disturb the step that wanted to log."""


def log_folders() -> list[Path]:
    """Where the log may live, best place first."""
    from .download import default_ledger_path

    folders = [default_ledger_path().parent / "logs"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        # A file made by the administrator copy cannot be written by
        # the ordinary one.
        folders.append(Path(local) / "Charon" / "logs")
    return folders


def start_log_file() -> Path | None:
    """Begin writing the log; ``None`` when no folder can be used."""
    logger = logging.getLogger("charon")
    for handler in logger.handlers:
        if isinstance(handler, _QuietRotatingHandler):
            return Path(handler.baseFilename)
    for folder in log_folders():
        path = folder / LOG_FILENAME
        try:
            folder.mkdir(parents=True, exist_ok=True)
            handler = _QuietRotatingHandler(
                path, maxBytes=_MAX_BYTES, backupCount=_KEEP, encoding="utf-8"
            )
        except OSError:
            continue
        handler.setLevel(logging.INFO)
        handler.setFormatter(
            _ScrubbingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)
        logger.setLevel(min(logger.getEffectiveLevel(), logging.INFO))
        return path
    return None


def stop_log_file() -> None:
    logger = logging.getLogger("charon")
    for handler in list(logger.handlers):
        if isinstance(handler, _QuietRotatingHandler):
            logger.removeHandler(handler)
            handler.close()
