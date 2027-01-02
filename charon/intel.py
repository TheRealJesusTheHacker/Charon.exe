"""CHARON.EXE — asking Intel which driver belongs to a device.

Pure lookup logic over the fetch seam; nothing is downloaded here but
Intel's own list. It is the one Intel's Driver & Support Assistant
reads: a small zip file that names, per package, the chips it serves,
the Windows releases it is for, its version and its files.

An entry counts only when it names this chip and this Windows release.
Left out on purpose: betas, packages for Intel's own boards, packages
Intel made for one PC maker's model, old drivers numbered in a way that
cannot be compared, and wired network packages, which come as an
archive without an installer.
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import zipfile
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

from .model import (
    SOURCE_INTEL,
    SOURCE_LABELS,
    InstalledDriver,
    UpdateCandidate,
    parse_version,
)
from .winsys import WindowsFacts

log = logging.getLogger("charon.intel")

LIST_ADDRESS = "https://dsadata.intel.com/data/en"
_LIST_NAME = "software-configurations.json"
_LIST_LIMIT = 32 * 1024 * 1024

KIND_GRAPHICS = "graphics"
KIND_WIFI = "wifi"
KIND_BLUETOOTH = "bluetooth"

# Intel's category, and the device class Windows gives such a device.
_KINDS = {
    "Graphics": (KIND_GRAPHICS, "DISPLAY"),
    "Wireless": (KIND_WIFI, "NET"),
    "Bluetooth": (KIND_BLUETOOTH, "BLUETOOTH"),
}
#: The first graphics driver numbered like the ones Windows shows.
_FIRST_COMPARABLE_GRAPHICS = (26,)

_CHIP = re.compile(r"^(?:PCI\\VEN_8086&|USB\\VID_8087&)")
_PATTERN = re.compile(r"(?:VEN_8086&DEV|VID_8087&PID)_[0-9A-F]{4}[0-9A-Z_&*]*")
_VERSION = re.compile(r"\d+(\.\d+){3}")
_SHA1 = re.compile(r"[0-9a-f]{40}")
_ID = re.compile(r"\d{1,9}")
#: Made for one model, or kept for the record.
_NOT_FOR_EVERYBODY = re.compile(r"\bfor (HP|Dell)\b|^Historical", re.IGNORECASE)
_PRO = re.compile(r"\bPro Graphics\b", re.IGNORECASE)


@dataclass(frozen=True)
class IntelPackage:
    """One installer on Intel's list, for one kind of device."""

    number: str
    name: str
    kind: str
    version: str
    day: date | None
    address: str
    sha1: str
    size: int | None
    page: str
    systems: frozenset[str]
    chips: tuple[str, ...]

    @property
    def update_id(self) -> str:
        """The kind belongs to the id: it decides how the package is
        installed, also days later and without asking Intel again."""
        return f"{self.kind}-{self.number}"

    def serves(self, driver: InstalledDriver) -> bool:
        return any(
            re.match(
                r"(?:PCI|USB)\\"
                + re.escape(chip).replace(r"\*", "[0-9A-F]*")
                + "(?:&|$)",
                hardware_id,
            )
            for chip in self.chips
            for hardware_id in driver.hardware_ids
        )


@dataclass(frozen=True)
class IntelAnswer:
    candidate: UpdateCandidate | None = None
    notes: tuple[str, ...] = ()


def is_asked_about(driver: InstalledDriver) -> bool:
    """Intel graphics, Wi-Fi and Bluetooth, working or not."""
    classes = {device_class for _, device_class in _KINDS.values()}
    return driver.device_class.strip().upper() in classes | {""} and any(
        _CHIP.match(hardware_id) for hardware_id in driver.hardware_ids
    )


def system_name(facts: WindowsFacts) -> str:
    """Intel's name for this Windows; "" when Intel has none."""
    if facts.arch != "amd64" or facts.is_server or not facts.release:
        return ""
    number = "11" if facts.is_windows_11 else "10"
    return f"windows-{number}-{facts.release.lower()}-64"


def read_list(data: bytes) -> list[IntelPackage]:
    """The packages on Intel's list that Charon can handle.

    Raises ``ValueError`` when the list cannot be understood.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as box:
            # The size is what the zip claims; read() stops there.
            if box.getinfo(_LIST_NAME).file_size > _LIST_LIMIT:
                raise ValueError("Intel's list is far larger than it should be")
            rows = json.loads(box.read(_LIST_NAME).decode("utf-8-sig"))
    except (
        zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError,
        EOFError, zipfile.zlib.error,
    ) as exc:
        raise ValueError(f"Intel's list is unreadable: {exc!r}") from exc
    if not isinstance(rows, list):
        raise ValueError("Intel's list has an unexpected shape")
    packages: list[IntelPackage] = []
    for row in rows:
        try:
            packages += _packages(row)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            log.info("an entry on Intel's list was skipped: %r", exc)
    if not packages:
        raise ValueError("Intel's list names no driver Charon knows")
    return packages


def _packages(row: dict) -> list[IntelPackage]:
    name = re.sub(r"\s+", " ", re.sub(r"[®™*]", "", row["Name"])).strip()
    number = str(row["Id"])
    if (
        row["IsBeta"] is not False
        or row["IntelSystemOnly"] is not False
        or row["BoardNumbers"]
        or row["ModelNumbers"]
        or not _ID.fullmatch(number)
        or _NOT_FOR_EVERYBODY.search(name)
    ):
        return []
    files = [
        f for f in row["Files"]
        if urlsplit(f["Url"]).path.lower().endswith(".exe")
        and _SHA1.fullmatch(f["Hash"].lower())
    ]
    if len(files) != 1:
        return []
    chips: dict[tuple[str, str], list[str]] = {}
    for part in row["Components"]:
        kind, _ = _KINDS.get(part["Category"], ("", ""))
        version = part["Version"]
        if not kind or not _VERSION.fullmatch(version):
            continue
        if kind == KIND_GRAPHICS and not (
            part["DchDriver"] is True
            and parse_version(version) >= _FIRST_COMPARABLE_GRAPHICS
        ):
            continue
        chips.setdefault((kind, version), []).extend(
            chip for chip in part["DetectionValues"] if _PATTERN.fullmatch(chip)
        )
    return [
        IntelPackage(
            number=number,
            name=name,
            kind=kind,
            version=version,
            day=date.fromisoformat(row["DisplayReleaseDate"][:10]),
            address=files[0]["Url"],
            sha1=files[0]["Hash"].lower(),
            size=int(files[0]["Size"]) or None,
            page=row["Url"],
            systems=frozenset(files[0]["OperatingSystems"]),
            chips=tuple(named),
        )
        for (kind, version), named in chips.items()
    ]


class IntelService:
    """One conversation with Intel; the list is read once."""

    def __init__(self, fetcher):
        self._fetcher = fetcher
        self._packages: list[IntelPackage] | None = None
        self._lock = threading.Lock()

    def packages(self) -> list[IntelPackage]:
        with self._lock:
            if self._packages is None:
                self._packages = read_list(
                    self._fetcher.get_bytes(LIST_ADDRESS)
                )
            return self._packages


def listed(service: IntelService, update: UpdateCandidate) -> IntelPackage | None:
    """The package, when Intel still lists exactly this one."""
    return next(
        (
            p for p in service.packages()
            if p.update_id == update.update_id
            and p.version == update.version
            and p.address == update.download_url
        ),
        None,
    )


def find_driver(
    driver: InstalledDriver, facts: WindowsFacts, service: IntelService
) -> IntelAnswer:
    """What Intel lists for this device on this Windows.

    Raises :class:`~charon.fetch.FetchError` or ``ValueError`` when
    Intel does not answer or cannot be understood.
    """
    system = system_name(facts)
    if not system:
        return IntelAnswer(
            notes=("Intel's list has no driver for this kind of Windows.",)
        )
    device_class = driver.device_class.strip().upper()
    fitting = [
        p
        for p in service.packages()
        if system in p.systems
        and device_class in ("", dict(_KINDS.values())[p.kind])
        and p.serves(driver)
    ]
    if not fitting:
        return IntelAnswer(
            notes=("Intel's list has no driver for this chip on this Windows.",)
        )
    if len({bool(_PRO.search(p.name)) for p in fitting}) > 1:
        return IntelAnswer(
            notes=(
                "Intel has a gaming and a professional driver for this card. "
                "The choice is yours, so Charon picks neither: "
                "https://www.intel.com/content/www/us/en/download-center/home.html",
            )
        )
    best = max(fitting, key=lambda p: parse_version(p.version))
    notes = ()
    if best.kind == KIND_GRAPHICS and re.search(
        r"&SUBSYS_[0-9A-F]{4}(?!8086)[0-9A-F]{4}", driver.matching_id
    ):
        notes = (
            "The installed driver was adapted by your PC's maker. Intel's is "
            "newer and general, so a setting the maker added can go missing. "
            "The restore point takes you back.",
        )
    return IntelAnswer(
        candidate=UpdateCandidate(
            title=f"{best.name} {best.version}",
            driver_class=dict(_KINDS.values())[best.kind],
            provider="Intel",
            version=best.version,
            driver_date=best.day,
            source=SOURCE_INTEL,
            source_label=SOURCE_LABELS[SOURCE_INTEL],
            update_id=best.update_id,
            download_url=best.address,
            size_bytes=best.size,
            release_notes_url=best.page,
        ),
        notes=notes,
    )
