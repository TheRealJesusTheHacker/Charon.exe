"""CHARON.EXE — the install seam for packages from a maker's own source.

Three commands exist here and nowhere else:

- ``pnputil /add-driver <inf> /install`` hands one driver to Windows.
  Windows still decides: a device keeps a driver that fits it better.
- NVIDIA's own installer, silent, without a restart, display driver
  only. The switches are the ones NVIDIA documents for ``setup.exe``:
  https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/latest/windows.html
  The GeForce package contains the same installer and passes them on.
- Intel's own installers, silent and without a restart. The graphics
  switches and exit codes are in the readme inside that package.

``tests/real`` runs all of them on a machine that is thrown away.

Callers must have passed the toll gate; ``charon.apply`` is the only
one. An installer that runs too long is never stopped halfway.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .winsys import ToolTimeout, run_installer, system32
from .wua_install import (
    RESULT_FAILED,
    RESULT_SUCCEEDED,
    InstallOutcome,
)

log = logging.getLogger("charon.package_install")

#: -s silent, -n no restart; the name limits it to the display driver.
NVIDIA_SWITCHES = ("-s", "-n", "Display.Driver")

_PNPUTIL_SECONDS = 15 * 60
_NVIDIA_SECONDS = 40 * 60

_ERROR_NO_MORE_ITEMS = 259
_ERROR_RESTART_REQUIRED = 3010
_NVIDIA_RESTART_REQUIRED = 1


def _run(args: list[str], seconds: int) -> int | InstallOutcome:
    try:
        return run_installer(args, timeout=seconds).returncode
    except ToolTimeout as exc:
        log.warning("installer still running: %s", exc)
        return InstallOutcome(
            status=RESULT_FAILED,
            detail=(
                "The installer is still running after a long time. Charon "
                "left it alone, because stopping it halfway could leave "
                "the device without a driver. Give it time, then restart "
                "the PC and scan again."
            ),
            still_running=True,
        )
    except OSError as exc:
        log.warning("installer did not start: %s", exc)
        return InstallOutcome(
            status=RESULT_FAILED,
            detail="Windows could not start the installer. Nothing was "
            "changed.",
        )


def _failed(code: int) -> InstallOutcome:
    return InstallOutcome(
        status=RESULT_FAILED,
        result_code=code,
        detail=f"The installer reported a failure (code {code}).",
    )


def install_inf(inf: Path) -> InstallOutcome:
    """Hand one checked driver to Windows."""
    code = _run(
        [system32("pnputil.exe"), "/add-driver", str(inf), "/install"],
        _PNPUTIL_SECONDS,
    )
    if isinstance(code, InstallOutcome):
        return code
    if code == _ERROR_NO_MORE_ITEMS:
        return InstallOutcome(
            status=RESULT_FAILED,
            result_code=code,
            detail=(
                "Windows kept the driver it has, because it fits this "
                "device better. Nothing changed."
            ),
        )
    if code not in (0, _ERROR_RESTART_REQUIRED):
        return _failed(code)
    return InstallOutcome(
        status=RESULT_SUCCEEDED,
        result_code=code,
        reboot_required=code == _ERROR_RESTART_REQUIRED,
    )


def install_nvidia(package: Path) -> InstallOutcome:
    """Run NVIDIA's checked installer, silent and without a restart."""
    code = _run([str(package), *NVIDIA_SWITCHES], _NVIDIA_SECONDS)
    if isinstance(code, InstallOutcome):
        return code
    if code not in (0, _NVIDIA_RESTART_REQUIRED):
        return _failed(code)
    return InstallOutcome(
        status=RESULT_SUCCEEDED,
        result_code=code,
        reboot_required=code == _NVIDIA_RESTART_REQUIRED,
    )


#: Each Intel package is its own kind of installer. None of them
#: restarts the PC with these switches.
INTEL_SWITCHES = {
    "graphics": ("--silent", "--noExtras"),
    "wifi": ("-q",),
    "bluetooth": ("/qn", "/norestart"),
}
_INTEL_SECONDS = 30 * 60
_ERROR_RESTART_STARTED = 1641
_GRAPHICS_RESTART_REQUIRED = 14
_GRAPHICS_RESTART_FIRST = 13
_GRAPHICS_NO_DEVICE = 8
# The package answers with its installer's own code plus this (seen for
# 8). The device check after the install has the last word either way.
_GRAPHICS_OFFSET = 1000


def install_intel(package: Path, kind: str) -> InstallOutcome:
    """Run one of Intel's checked installers, silent, no restart."""
    code = _run([str(package), *INTEL_SWITCHES[kind]], _INTEL_SECONDS)
    if isinstance(code, InstallOutcome):
        return code
    if kind == "graphics":
        if _GRAPHICS_OFFSET <= code < _GRAPHICS_OFFSET + 100:
            code -= _GRAPHICS_OFFSET
        if code == _GRAPHICS_NO_DEVICE:
            return InstallOutcome(
                status=RESULT_FAILED,
                result_code=code,
                detail="Intel's installer found no device for this driver. "
                "Nothing changed.",
            )
        if code == _GRAPHICS_RESTART_FIRST:
            return InstallOutcome(
                status=RESULT_FAILED,
                result_code=code,
                detail="Windows has to restart before this driver can be "
                "installed. Nothing changed. Restart the PC, then cross "
                "again.",
            )
        restart = code == _GRAPHICS_RESTART_REQUIRED
    else:
        restart = code in (_ERROR_RESTART_REQUIRED, _ERROR_RESTART_STARTED)
    if code != 0 and not restart:
        return _failed(code)
    return InstallOutcome(
        status=RESULT_SUCCEEDED, result_code=code, reboot_required=restart
    )
