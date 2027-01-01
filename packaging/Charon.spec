# PyInstaller spec for CHARON.EXE, the portable edition.
#
# Build (from the repo root, on Windows):
#     pyinstaller packaging/Charon.spec --noconfirm
# Output: dist/Charon/, one folder with Charon.exe and its libraries.
#
# One FOLDER, not one file, on purpose: it unzips anywhere, runs with
# no install and no Python on the machine, starts faster, and shows
# its contents honestly. Nothing is unpacked to a temp folder.
#
# No console window. The launcher (packaging/launch_charon.py) opens
# the window when started without arguments and hands any argument to
# the same command line the source tree runs.
#
# The pywin32 COM stack is named in hiddenimports because Charon's
# Windows Update seams import it inside functions, by design. The
# release workflow greps the PyInstaller warn file for these names, so
# a build that dropped them fails there instead of on a user's PC.
#
# Charon ships no data files: theme, emblem and window icon are code.
# packaging/charon.ico is only for the exe itself and is drawn by
# packaging/make_icon.py.

import re
from pathlib import Path, PureWindowsPath

# PyInstaller 6 does not put these into the spec's namespace.
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VSVersionInfo,
    VarFileInfo,
    VarStruct,
)

ROOT = Path(SPECPATH).parent

# The version is written once, in charon/__init__.py. Read as text, so
# building never runs the program.
VERSION = re.search(
    r'^__version__\s*=\s*"(\d+\.\d+\.\d+)"',
    (ROOT / "charon" / "__init__.py").read_text(encoding="utf-8"),
    re.MULTILINE,
).group(1)
NUMBERS = tuple(int(part) for part in VERSION.split(".")) + (0,)

version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=NUMBERS,
        prodvers=NUMBERS,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", "Sentinel Safeguard LLC"),
                        StringStruct(
                            "FileDescription",
                            "CHARON.EXE - Windows driver updater",
                        ),
                        StringStruct("FileVersion", f"{VERSION}.0"),
                        StringStruct("InternalName", "Charon"),
                        StringStruct(
                            "LegalCopyright", "(c) Sentinel Safeguard LLC"
                        ),
                        StringStruct("OriginalFilename", "Charon.exe"),
                        StringStruct("ProductName", "CHARON.EXE"),
                        StringStruct("ProductVersion", VERSION),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

a = Analysis(
    [str(ROOT / "packaging" / "launch_charon.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "win32com",
        "win32com.client",
        "pythoncom",
        "pywintypes",
        # HTTPS for the official driver sources.
        "ssl",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Python's own parts nobody here uses.
        "tkinter",
        "unittest",
        "pydoc",
        "doctest",
        "pip",
        "setuptools",
        "numpy",
        "PIL",
        # pywin32's editor and dialog classes.
        "pythonwin",
        "win32ui",
        "win32uiole",
        "dde",
        # Qt parts the window does not use.
        "PySide6.QtNetwork",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtSvg",
        "PySide6.QtPdf",
        "PySide6.QtOpenGL",
        "PySide6.QtWebEngineCore",
    ],
    noarchive=False,
)

# PyInstaller's Qt hooks bring every plugin, and each plugin brings its
# libraries: Quick, QML, PDF, network, a software OpenGL. Charon draws
# plain widgets, loads no picture files and makes no connection through
# Qt, so it keeps three Qt libraries and two platform plugins. The
# offscreen one is what the release workflow starts the exe with.
QT_LIBRARIES = {"qt6core.dll", "qt6gui.dll", "qt6widgets.dll"}
QT_PLUGINS = {"qwindows.dll", "qoffscreen.dll"}


def wanted(name: str) -> bool:
    path = PureWindowsPath(name.lower())
    if path.parts[0] != "pyside6":
        return True
    if "translations" in path.parts:
        return False
    if "plugins" in path.parts:
        return path.name in QT_PLUGINS
    if path.name.startswith("qt6"):
        return path.name in QT_LIBRARIES
    return not path.name.startswith(
        ("opengl32sw", "d3dcompiler", "libcrypto", "libssl")
    )


a.binaries = [item for item in a.binaries if wanted(item[0])]
a.datas = [item for item in a.datas if wanted(item[0])]
kept = {PureWindowsPath(item[0]).name.lower() for item in a.binaries}
missing = (QT_LIBRARIES | QT_PLUGINS) - kept
if missing:
    raise SystemExit(f"The window cannot start without: {sorted(missing)}")

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Charon",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "packaging" / "charon.ico"),
    version=version_info,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Charon",
)
