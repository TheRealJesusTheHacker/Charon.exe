"""CHARON.EXE — asking Windows for administrator rights.

Restore points and installs need them, scanning does not. So Charon
starts as an ordinary program, and this module starts a second copy
with administrator rights when the person agrees. Windows asks the
question; Charon only hears yes or no.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

log = logging.getLogger("charon.elevation")

_SW_SHOWNORMAL = 1
#: ShellExecute answers with a number above 32 when the program started.
_STARTED_ABOVE = 32


def is_elevated() -> bool:
    """Does this copy of Charon have administrator rights?"""
    if not sys.platform.startswith("win"):
        return False
    import ctypes

    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def _launch_plan() -> tuple[str, str, str]:
    """(program, arguments, folder) that open Charon's window again."""
    program = str(Path(sys.executable).resolve())
    if getattr(sys, "frozen", False):
        # Charon.exe without arguments is the window.
        return program, "", str(Path(program).parent)
    return program, "-m charon gui", str(Path(__file__).resolve().parents[1])


def _shell_execute_as_admin(program: str, arguments: str, folder: str) -> int:
    import ctypes
    from ctypes import wintypes

    call = ctypes.windll.shell32.ShellExecuteW
    call.restype = ctypes.c_ssize_t
    call.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    return int(
        call(None, "runas", program, arguments, folder, _SW_SHOWNORMAL)
    )


def relaunch_elevated() -> bool:
    """Start Charon again as administrator.

    ``True``: the new copy is running and the caller should close.
    ``False``: the person said no, or Windows could not start it.
    """
    if not sys.platform.startswith("win"):
        return False
    program, arguments, folder = _launch_plan()
    try:
        answer = _shell_execute_as_admin(program, arguments, folder)
    except OSError as exc:
        log.warning("administrator copy could not be started: %s", exc)
        return False
    if answer <= _STARTED_ABOVE:
        log.info("administrator copy did not start (answer %s)", answer)
        return False
    return True
