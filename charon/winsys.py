"""CHARON.EXE — facts about this Windows, and the one place that starts a program.

Charon may run as administrator, so nothing here trusts the
environment: the Windows folder comes from the Windows API, every
tool is started by its full System32 path, and the child gets a
module path only administrators can write to. Programs run without
a window.

What a program is asked to do is pinned in the seam that asks.
This module only knows how to start one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

_CREATE_NO_WINDOW = 0x08000000

#: First words of every PowerShell script. Without them PowerShell
#: answers in the old console code page and a name such as
#: "Intel(R)" or "Müller" arrives damaged.
PS_UTF8 = (
    "[Console]::OutputEncoding = "
    "[System.Text.UTF8Encoding]::new($false); "
)


class ToolTimeout(Exception):
    """A program did not finish in the time it was given."""


@dataclass(frozen=True)
class ToolResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class WindowsFacts:
    """What a driver source needs to know about this Windows."""

    build: int = 0
    release: str = ""  # "24H2"; empty on very old builds
    arch: str = "amd64"  # "amd64", "arm64" or "x86"
    is_server: bool = False

    @property
    def is_windows_11(self) -> bool:
        return self.build >= 22000


def is_windows() -> bool:
    return sys.platform.startswith("win")


def windows_directory() -> str:
    """The real Windows folder, never ``%SystemRoot%``.

    The variable can be set by whoever starts Charon; the API answer
    cannot.
    """
    if not is_windows():
        return r"C:\Windows"
    import ctypes

    buffer = ctypes.create_unicode_buffer(260)
    length = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, 260)
    if not 0 < length < 260:
        return r"C:\Windows"
    return buffer.value


def system32(*parts: str) -> str:
    return str(PureWindowsPath(windows_directory(), "System32", *parts))


def powershell_path() -> str:
    return system32("WindowsPowerShell", "v1.0", "powershell.exe")


def powershell_args(script: str) -> list[str]:
    return [
        powershell_path(),
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        script,
    ]


def _child_environment() -> dict[str, str]:
    windows = windows_directory()
    env = dict(os.environ)
    env["SystemRoot"] = windows
    env["windir"] = windows
    env["SystemDrive"] = PureWindowsPath(windows).drive
    # Only the modules that ship with Windows. An inherited path can
    # name a folder any program may write to, and one inherited from
    # PowerShell 7 makes Windows PowerShell load the wrong modules.
    env["PSModulePath"] = system32("WindowsPowerShell", "v1.0", "Modules")
    return env


def _oem_encoding() -> str:
    import ctypes

    return f"cp{ctypes.windll.kernel32.GetOEMCP()}"


def decode_output(data: bytes) -> str:
    """Text from a program: UTF-8 when it is UTF-8, else the console
    code page older tools such as pnputil still write."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode(_oem_encoding())
    except (LookupError, UnicodeDecodeError, AttributeError, ImportError):
        return data.decode("utf-8", errors="replace")


def run_hidden(args: list[str], timeout: float) -> ToolResult:
    """Run one program to its end, without a window, and read it.

    Raises ``OSError`` when it cannot start and :class:`ToolTimeout`
    when it does not finish; it is stopped in that case.
    """
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
            env=_child_environment(),
            cwd=system32() if is_windows() else None,
            creationflags=_CREATE_NO_WINDOW if is_windows() else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolTimeout(f"{args[0]} did not finish in {timeout}s") from exc
    return ToolResult(
        returncode=proc.returncode,
        stdout=decode_output(proc.stdout or b""),
        stderr=decode_output(proc.stderr or b""),
    )


def run_installer(args: list[str], timeout: float) -> ToolResult:
    """Run an installer and wait for its exit code.

    An installer that takes too long is left alone: stopping one
    halfway can leave a device without a driver. The caller gets
    :class:`ToolTimeout` and must not start another.
    """
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_child_environment(),
        cwd=system32() if is_windows() else None,
        creationflags=_CREATE_NO_WINDOW if is_windows() else 0,
    )
    try:
        return ToolResult(returncode=proc.wait(timeout=timeout))
    except subprocess.TimeoutExpired as exc:
        raise ToolTimeout(f"{args[0]} did not finish in {timeout}s") from exc


# ----------------------------------------------------------------------
# This Windows
# ----------------------------------------------------------------------

_MACHINES = {0x8664: "amd64", 0xAA64: "arm64", 0x014C: "x86"}


def _native_arch() -> str:
    """The processor Windows runs on. The process may be emulated,
    so its own idea of the machine is not enough."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    try:
        ask = kernel32.IsWow64Process2
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        ask.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.USHORT),
            ctypes.POINTER(wintypes.USHORT),
        ]
        process, native = wintypes.USHORT(), wintypes.USHORT()
        if ask(
            kernel32.GetCurrentProcess(),
            ctypes.byref(process),
            ctypes.byref(native),
        ):
            return _MACHINES.get(native.value, "")
    except AttributeError:
        pass
    return "amd64" if sys.maxsize > 2**32 else "x86"


def windows_facts() -> WindowsFacts:
    """Build, release and processor of this PC (empty elsewhere)."""
    if not is_windows():
        return WindowsFacts()
    import winreg

    def read(key, name: str) -> str:
        try:
            return str(winreg.QueryValueEx(key, name)[0])
        except OSError:
            return ""

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
    ) as key:
        build = read(key, "CurrentBuildNumber")
        return WindowsFacts(
            build=int(build) if build.isdigit() else 0,
            release=read(key, "DisplayVersion"),
            arch=_native_arch(),
            is_server=read(key, "InstallationType").lower().startswith("server"),
        )


# ----------------------------------------------------------------------
# Folders
# ----------------------------------------------------------------------

_FOLDERID_DOCUMENTS = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"
_FOLDERID_PROGRAM_DATA = "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}"


def _known_folder(folder_id: str) -> Path | None:
    import ctypes
    from ctypes import wintypes

    guid = (ctypes.c_byte * 16)()
    if ctypes.windll.ole32.CLSIDFromString(folder_id, ctypes.byref(guid)):
        return None
    found = wintypes.LPWSTR()
    status = ctypes.windll.shell32.SHGetKnownFolderPath(
        ctypes.byref(guid), 0, None, ctypes.byref(found)
    )
    try:
        return Path(found.value) if status == 0 and found.value else None
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)


def documents_folder() -> Path:
    """The person's Documents folder, wherever OneDrive or the person
    has moved it."""
    if is_windows():
        folder = _known_folder(_FOLDERID_DOCUMENTS)
        if folder is not None:
            return folder
    return Path.home() / "Documents"


def program_data_folder() -> Path:
    if is_windows():
        folder = _known_folder(_FOLDERID_PROGRAM_DATA)
        if folder is not None:
            return folder
    return Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
