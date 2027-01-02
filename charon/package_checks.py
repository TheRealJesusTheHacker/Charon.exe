"""CHARON.EXE — is this package what it claims to be?

Windows Update checks its own drivers. A package from a maker's own
source is checked here: its content against the published checksum, its
signature and who signed it, and — for a driver from the Update
Catalog — whether the driver's own INF file names this very device.

Nothing here installs anything. The one program this seam runs is
``expand.exe``, which unpacks a cabinet file.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import secrets
import shutil
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterator

from .elevation import is_elevated
from .model import normalize_hardware_id, parse_driver_date
from .winsys import (
    ToolTimeout,
    WindowsFacts,
    program_data_folder,
    run_hidden,
    system32,
)

log = logging.getLogger("charon.package_checks")

NVIDIA_SIGNER = "NVIDIA Corporation"
INTEL_SIGNER = "Intel Corporation"
HARDWARE_SIGNER = "Microsoft Windows Hardware Compatibility Publisher"

#: Classes Charon never installs: firmware can break a device for good,
#: the other two only work together with a package they belong to.
REFUSED_CLASSES = frozenset(
    {"firmware", "extension", "softwarecomponent", "softwaredevice"}
)


class PackageRefused(Exception):
    """A package failed a check and will not be used (designed)."""

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail or user_message


# ----------------------------------------------------------------------
# Content
# ----------------------------------------------------------------------


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def require_sha1(path: Path, expected: str) -> None:
    """Intel publishes nothing stronger. This only notices a wrong or
    damaged file; who made it is proven by the signature."""
    digest = hashlib.sha1(usedforsecurity=False)
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != expected.lower():
        raise PackageRefused(
            "The downloaded file does not match the checksum its source "
            "published, so Charon did not use it.",
            detail=f"sha1 {digest.hexdigest()}, expected {expected}",
        )


def require_sha256(path: Path, expected: str) -> None:
    found = file_sha256(path)
    if found != expected.lower():
        raise PackageRefused(
            "The downloaded file does not match the checksum its source "
            "published, so Charon did not use it.",
            detail=f"sha256 {found}, expected {expected}",
        )


# ----------------------------------------------------------------------
# Signature
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class Signature:
    """What Windows says about a file's signature."""

    valid: bool
    signer: str = ""  # the certificate's common name
    organization: str = ""
    microsoft_root: bool = False
    detail: str = ""


_REVOCATION_UNKNOWN = {
    0x80092012,  # the certificate names nobody to ask
    0x80092013,  # the revocation server did not answer
    0x800B010E,  # the revocation check could not finish
}


def read_signature(path: Path) -> Signature:
    """Ask Windows to verify the signature of ``path``."""
    if not sys.platform.startswith("win"):
        return Signature(False, detail="signatures need Windows")
    first = _verify(path, check_revocation=True)
    if first.valid or not any(
        f"{code:08X}" in first.detail for code in _REVOCATION_UNKNOWN
    ):
        return first
    # Everything fits, only the list of withdrawn certificates is out
    # of reach. Windows itself accepts a file in that case.
    log.info("revocation list not reachable for %s", path.name)
    return _verify(path, check_revocation=False)


def _verify(path: Path, *, check_revocation: bool) -> Signature:
    import ctypes
    from ctypes import wintypes

    class Guid(ctypes.Structure):
        _fields_ = [
            ("a", wintypes.DWORD),
            ("b", wintypes.WORD),
            ("c", wintypes.WORD),
            ("d", ctypes.c_ubyte * 8),
        ]

    class FileInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("path", wintypes.LPCWSTR),
            ("file", wintypes.HANDLE),
            ("subject", ctypes.c_void_p),
        ]

    class TrustData(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("policy", ctypes.c_void_p),
            ("sip", ctypes.c_void_p),
            ("ui", wintypes.DWORD),
            ("revocation", wintypes.DWORD),
            ("union", wintypes.DWORD),
            ("file", ctypes.POINTER(FileInfo)),
            ("action", wintypes.DWORD),
            ("state", wintypes.HANDLE),
            ("url", wintypes.LPCWSTR),
            ("flags", wintypes.DWORD),
            ("context", wintypes.DWORD),
            ("settings", ctypes.c_void_p),
        ]

    class Signer(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("as_of", wintypes.FILETIME),
            ("count", wintypes.DWORD),
            ("certificates", ctypes.c_void_p),
            ("type", wintypes.DWORD),
            ("info", ctypes.c_void_p),
            ("error", wintypes.DWORD),
            ("counter_count", wintypes.DWORD),
            ("counter", ctypes.c_void_p),
            ("chain", ctypes.c_void_p),
        ]

    class Certificate(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("context", ctypes.c_void_p)]

    class PolicyPara(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("extra", ctypes.c_void_p),
        ]

    class PolicyStatus(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("error", wintypes.DWORD),
            ("chain_index", wintypes.LONG),
            ("element_index", wintypes.LONG),
            ("extra", ctypes.c_void_p),
        ]

    trust = ctypes.WinDLL("wintrust")
    crypt = ctypes.WinDLL("crypt32")
    trust.WinVerifyTrust.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(Guid),
        ctypes.POINTER(TrustData),
    ]
    trust.WinVerifyTrust.restype = wintypes.LONG
    trust.WTHelperProvDataFromStateData.argtypes = [wintypes.HANDLE]
    trust.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
    trust.WTHelperGetProvSignerFromChain.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    trust.WTHelperGetProvSignerFromChain.restype = ctypes.POINTER(Signer)
    trust.WTHelperGetProvCertFromChain.argtypes = [
        ctypes.POINTER(Signer),
        wintypes.DWORD,
    ]
    trust.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(Certificate)
    crypt.CertGetNameStringW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_char_p,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    crypt.CertGetNameStringW.restype = wintypes.DWORD
    crypt.CertVerifyCertificateChainPolicy.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(PolicyPara),
        ctypes.POINTER(PolicyStatus),
    ]
    crypt.CertVerifyCertificateChainPolicy.restype = wintypes.BOOL

    # WINTRUST_ACTION_GENERIC_VERIFY_V2
    action = Guid(
        0x00AAC56B,
        0xCD44,
        0x11D0,
        (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
    )
    file = FileInfo(ctypes.sizeof(FileInfo), str(path), None, None)
    data = TrustData(
        size=ctypes.sizeof(TrustData),
        ui=2,  # never show a window
        revocation=1 if check_revocation else 0,
        union=1,  # a file
        file=ctypes.pointer(file),
        action=1,  # verify and keep the answer until it is closed
        # The whole chain but the root; no MD2 or MD4.
        flags=(0x80 if check_revocation else 0x10) | 0x2000,
    )

    def name(context, oid: bytes) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        crypt.CertGetNameStringW(context, 3, 0, oid, buffer, 256)
        return buffer.value

    def from_microsoft(chain) -> bool:
        # Two roots: the general one and the one for programs.
        for flags in (0, 0x20000):
            para = PolicyPara(ctypes.sizeof(PolicyPara), flags, None)
            status = PolicyStatus(size=ctypes.sizeof(PolicyStatus))
            if (
                crypt.CertVerifyCertificateChainPolicy(
                    7, chain, ctypes.byref(para), ctypes.byref(status)
                )
                and status.error == 0
            ):
                return True
        return False

    answer = trust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))
    try:
        if answer != 0:
            return Signature(
                False, detail=f"WinVerifyTrust: {answer & 0xFFFFFFFF:08X}"
            )
        provider = trust.WTHelperProvDataFromStateData(data.state)
        signer = (
            trust.WTHelperGetProvSignerFromChain(provider, 0, False, 0)
            if provider
            else None
        )
        certificate = (
            trust.WTHelperGetProvCertFromChain(signer, 0) if signer else None
        )
        if not certificate:
            return Signature(False, detail="the signer could not be read")
        context = certificate.contents.context
        chain = signer.contents.chain
        return Signature(
            True,
            signer=name(context, b"2.5.4.3"),
            organization=name(context, b"2.5.4.10"),
            microsoft_root=bool(chain) and from_microsoft(chain),
        )
    finally:
        data.action = 2  # close
        trust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))


def require_nvidia(path: Path) -> str:
    """The signer's name, when this file is NVIDIA's own."""
    return _require_maker(path, NVIDIA_SIGNER, "NVIDIA")


def require_intel(path: Path) -> str:
    """The signer's name, when this file is Intel's own."""
    return _require_maker(path, INTEL_SIGNER, "Intel")


def _require_maker(path: Path, signer: str, maker: str) -> str:
    found = read_signature(path)
    if not (
        found.valid
        and found.signer == signer
        and found.organization == signer
    ):
        raise _wrong_signer(maker, found)
    return found.signer


def require_microsoft_hardware(path: Path) -> str:
    """The signer's name, when Microsoft certified this driver."""
    found = read_signature(path)
    if not (
        found.valid
        and found.signer == HARDWARE_SIGNER
        and found.microsoft_root
    ):
        raise _wrong_signer("Microsoft", found)
    return found.signer


def _wrong_signer(wanted: str, found: Signature) -> PackageRefused:
    return PackageRefused(
        f"The downloaded file does not carry a valid signature from "
        f"{wanted}, so Charon did not use it.",
        detail=f"signature: {found}",
    )


# ----------------------------------------------------------------------
# A folder nobody else can change
# ----------------------------------------------------------------------

# Owned by the administrators, nothing inherited, and only they and
# Windows may write.
_ADMIN_ONLY = (
    "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)"
)


def _create_folder(path: Path, rules: str) -> None:
    """Create ``path`` with these access rules from its first moment."""
    import ctypes
    from ctypes import wintypes

    class Attributes(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("descriptor", ctypes.c_void_p),
            ("inherit", wintypes.BOOL),
        ]

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    kernel.CreateDirectoryW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(Attributes),
    ]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    if not convert(rules, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = Attributes(
            ctypes.sizeof(Attributes), descriptor.value, False
        )
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)


def make_private_folder() -> Path:
    """A new, empty folder for unpacking.

    For an administrator it is one that only administrators can change,
    so no other program can swap a file between check and install. It
    sits directly in ProgramData: ordinary programs cannot rename or
    remove what others put there.
    """
    if not (sys.platform.startswith("win") and is_elevated()):
        return Path(tempfile.mkdtemp(prefix="charon-"))
    path = program_data_folder() / f"CharonInstall-{secrets.token_hex(8)}"
    _create_folder(path, _ADMIN_ONLY)
    return path


def remove_private_folder(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


@contextlib.contextmanager
def private_folder() -> Iterator[Path]:
    folder = make_private_folder()
    try:
        yield folder
    finally:
        remove_private_folder(folder)


# ----------------------------------------------------------------------
# Unpacking
# ----------------------------------------------------------------------


def unpack_cabinet(cabinet: Path, folder: Path) -> None:
    try:
        result = run_hidden(
            [system32("expand.exe"), "-F:*", str(cabinet), str(folder)],
            timeout=600,
        )
    except (OSError, ToolTimeout) as exc:
        raise PackageRefused(
            "The downloaded package could not be unpacked.",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc
    if result.returncode != 0:
        raise PackageRefused(
            "The downloaded package could not be unpacked.",
            detail=f"expand.exe exited {result.returncode}: "
            f"{result.stdout.strip()[-300:]}",
        )


# ----------------------------------------------------------------------
# The INF file: what a driver says about itself
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class Inf:
    """One driver description, read for one kind of Windows."""

    device_class: str = ""
    provider: str = ""
    version: str = ""
    driver_date: date | None = None
    # Ids it installs on, for the Windows it was read for.
    hardware_ids: tuple[str, ...] = ()


def _decode_inf(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _fields(line: str) -> list[str]:
    """Comma separated values; quotes protect commas."""
    return [
        part.strip().strip('"').strip()
        for part in re.findall(r'(?:"[^"]*"|[^,"])+', line)
    ]


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: list[str] = []
    pending = ""
    for raw in text.splitlines():
        # A semicolon starts a comment, except between quotes.
        line = re.match(r'(?:"[^"]*"|[^;"])*', raw).group(0).strip()
        if pending:
            line, pending = pending + line, ""
        if line.endswith("\\"):
            pending = line[:-1]
            continue
        header = re.match(r"\[([^\]]+)\]", line)
        if header:
            current = sections.setdefault(header.group(1).strip().lower(), [])
        elif line:
            current.append(line)
    return sections


_DECORATION = re.compile(
    r"nt(?P<arch>[a-z]\w*)?"
    r"(?:\.(?P<major>\d*))?(?:\.(?P<minor>\d*))?"
    r"(?:\.(?P<product>\w*))?(?:\.(?P<suite>\w*))?(?:\.(?P<build>\d*))?$",
    re.IGNORECASE,
)


def _decoration_rank(
    decoration: str, facts: WindowsFacts
) -> tuple[int, int, int] | None:
    """How closely ``NTamd64.10.0...19041`` fits this Windows; ``None``
    when it does not. Windows uses the closest one and no other."""
    found = _DECORATION.match(decoration.strip())
    if not found or (found["arch"] or "").lower() != facts.arch:
        return None
    version = (int(found["major"] or 0), int(found["minor"] or 0))
    build = int(found["build"] or 0)
    product = found["product"] or ""
    if version > (10, 0) or (version == (10, 0) and build > facts.build):
        return None
    if product:
        try:
            kind = int(product, 16 if product.lower().startswith("0x") else 10)
        except ValueError:
            return None
        if kind != 1:  # 1 is a PC, 2 and 3 are servers
            return None
    return (*version, build)


def parse_inf(text: str, facts: WindowsFacts) -> Inf:
    """Read an INF the way Windows picks from it on this PC."""
    sections = _sections(text)
    strings = {}
    for line in sections.get("strings", []):
        key, _, value = line.partition("=")
        strings[key.strip().lower()] = value.strip().strip('"')

    def resolve(value: str) -> str:
        return re.sub(
            r"%([^%]+)%",
            lambda m: strings.get(m.group(1).strip().lower(), m.group(0)),
            value,
        )

    head = {}
    for line in sections.get("version", []):
        key, _, value = line.partition("=")
        head.setdefault(key.strip().lower(), value.strip())

    ids: list[str] = []
    for line in sections.get("manufacturer", []):
        models, *decorations = _fields(line.partition("=")[2] or line)
        ranked = [
            (rank, decoration)
            for decoration in decorations
            if (rank := _decoration_rank(decoration, facts)) is not None
        ]
        if not ranked:
            # Without a mark for this processor a section is for
            # 32-bit Windows only.
            continue
        section = f"{models}.{max(ranked)[1]}".lower()
        for model in sections.get(section, []):
            ids += [
                normalize_hardware_id(resolve(hardware_id))
                for hardware_id in _fields(model.partition("=")[2])[1:]
                if hardware_id
            ]

    stamp = _fields(head.get("driverver", "")) + ["", ""]
    return Inf(
        device_class=resolve(head.get("class", "").strip('"')),
        provider=resolve(head.get("provider", "").strip('"')),
        version=stamp[1],
        driver_date=parse_driver_date(stamp[0]),
        hardware_ids=tuple(dict.fromkeys(ids)),
    )


def read_inf(path: Path, facts: WindowsFacts) -> Inf:
    return parse_inf(_decode_inf(path.read_bytes()), facts)


def find_matching_inf(
    folder: Path,
    devices: list[tuple[str, ...]],
    version: str,
    facts: WindowsFacts,
) -> Path:
    """The one INF in ``folder`` that serves every device.

    ``devices`` holds, per device, the ids the package was offered for.
    """
    wrong_version = ""
    for path in sorted(folder.rglob("*")):
        if path.suffix.lower() != ".inf" or not path.is_file():
            continue
        inf = read_inf(path, facts)
        if inf.device_class.lower() in REFUSED_CLASSES:
            continue
        names = set(inf.hardware_ids)
        if not devices or not all(names & set(ids) for ids in devices):
            continue
        if inf.version != version:
            wrong_version = inf.version
            continue
        return path
    if wrong_version:
        raise PackageRefused(
            f"The package holds version {wrong_version} and not {version} "
            f"as its source said, so Charon did not use it.",
            detail=f"DriverVer {wrong_version}, expected {version}",
        )
    raise PackageRefused(
        "The downloaded driver does not name this device, so Charon did "
        "not use it.",
        detail=f"no INF for build {facts.build} {facts.arch} names {devices}",
    )
