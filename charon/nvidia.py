"""CHARON.EXE — asking NVIDIA which driver belongs to a card.

Pure lookup logic over the fetch seam; nothing is downloaded here.

NVIDIA's service wants a product family and a product number. The
family decides between the desktop and the notebook package, and the
two are not interchangeable. Several notebook chips carry the same
name as the desktop card, so a shared name is settled by the chip's
device id. When that id is not known either, Charon says so and
offers nothing.

Cards that only get security updates are on a branch of their own.
The lookup goes by product, so it answers with the right branch.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from datetime import date
from urllib.parse import unquote, urlencode, urlsplit
from xml.etree import ElementTree

from .model import (
    SOURCE_LABELS,
    SOURCE_NVIDIA,
    InstalledDriver,
    UpdateCandidate,
    nvidia_version,
    parse_version,
)
from .winsys import WindowsFacts

log = logging.getLogger("charon.nvidia")

_LISTS = "https://www.nvidia.com/Download/API/lookupValueSearch.aspx?TypeID="
_FAMILIES, _PRODUCTS = "2", "3"
_LOOKUP = (
    "https://gfwsl.geforce.com/services_toolkit/services/com/nvidia/"
    "services/AjaxDriverService.php?"
)
_WINDOWS_11, _WINDOWS_10_64 = "135", "57"
#: The first Windows 10 that takes NVIDIA's DCH packages.
_FIRST_DCH_BUILD = 17134

_CARD_ID = re.compile(r"^PCI\\VEN_10DE&DEV_([0-9A-F]{4})")
_VERSION = re.compile(r"^\d{3}\.\d{2}$")
_SIZE = re.compile(r"^([\d.]+)\s*(KB|MB|GB)$", re.IGNORECASE)
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

# Chips whose name NVIDIA lists for desktops and for notebooks. Read
# from the PCI ID database (pci-ids.ucw.cz).
_NOTEBOOK_CHIPS = frozenset(
    "13DA 161A 1BA0 1BA1 1BA2 1BB5 1BB6 1BB7 1BB8 1BE0 1BE1 1C20 1C21 "
    "1C22 1C23 1C35 1C60 1C61 1C62 1C8C 1C8D 1C8F 1C91 1C92 1CBA 1CBB "
    "1CBC 1CBD 1CCC 1CCD 1E90 1E91 1E93 1EB5 1EB6 1ED0 1ED1 1ED3 1EF5 "
    "1F10 1F11 1F12 1F14 1F15 1F36 1F50 1F51 1F54 1F55 1F76 1F91 1F92 "
    "1F94 1F96 1F99 1F9D 1FB0 1FB8 1FB9 1FD9 1FDD 1FF9 2191 21D1".split()
)
_DESKTOP_CHIPS = frozenset(
    "13C0 1B80 1B81 1B83 1B84 1BB0 1BB1 1C02 1C03 1C04 1C06 1C30 1C81 "
    "1C82 1C83 1CB1 1CB2 1CB6 1CFA 1CFB 1E36 1E81 1E82 1E84 1E87 1E89 "
    "1EB0 1EB1 1EC2 1EC7 1F02 1F03 1F07 1F08 1F0A 1F82 2182 2188".split()
)


@dataclass(frozen=True)
class NvidiaAnswer:
    """The newest driver NVIDIA lists for a card, or why there is none."""

    candidate: UpdateCandidate | None = None
    note: str = ""


@dataclass(frozen=True)
class _Product:
    family: str
    number: str
    name: str
    notebook: bool


def card_chip(driver: InstalledDriver) -> str:
    """The card's device id ("1C82"), or "" when this is no NVIDIA card.

    The class is not asked: a card without a driver has none.
    """
    if driver.device_class.strip().upper() not in ("DISPLAY", ""):
        return ""
    for hardware_id in driver.hardware_ids:
        found = _CARD_ID.match(hardware_id)
        if found:
            return found.group(1)
    return ""


def _plain_name(name: str) -> str:
    name = re.sub(r"^nvidia\s+", "", name.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", name).lower()


def _card_names(device_name: str) -> list[str]:
    """Spellings to look for, most exact first. Windows adds the
    memory size or "with Max-Q Design", NVIDIA's list does not."""
    name = _plain_name(device_name)
    without_memory = re.sub(r"\s+\d+\s?gb$", "", name)
    without_maxq = re.sub(r"\s+with max-q design$", "", name)
    return list(dict.fromkeys((name, without_memory, without_maxq)))


def _bytes(text: str) -> int | None:
    found = _SIZE.match((text or "").strip())
    if not found:
        return None
    unit = {"KB": 1024, "MB": 1024**2, "GB": 1024**3}[found.group(2).upper()]
    try:
        return int(float(found.group(1)) * unit)
    except ValueError:
        return None


def _release_date(text: str) -> date | None:
    # "Wed Sep 30, 2026", always in English.
    found = re.search(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", text or "")
    if not found or found.group(1) not in _MONTHS:
        return None
    try:
        return date(
            int(found.group(3)),
            _MONTHS.index(found.group(1)) + 1,
            int(found.group(2)),
        )
    except ValueError:
        return None


def system_number(facts: WindowsFacts) -> str:
    """NVIDIA's number for this Windows; "" when it has no driver for it."""
    if facts.arch != "amd64" or facts.is_server:
        return ""
    if facts.is_windows_11:
        return _WINDOWS_11
    return _WINDOWS_10_64 if facts.build >= _FIRST_DCH_BUILD else ""


class NvidiaService:
    """One conversation with NVIDIA; answers are kept for the run."""

    def __init__(self, fetcher):
        self._fetcher = fetcher
        self._products: list[_Product] | None = None
        self._answers: dict[str, list[dict]] = {}
        self._lock = threading.Lock()

    def _list(self, kind: str) -> list[tuple[str, str, str]]:
        text = self._fetcher.get_text(_LISTS + kind)
        if "<!doctype" in text.lower() or "<!entity" in text.lower():
            # The real list has neither. Entities could be used to fill
            # the memory, and nothing else in the parser is open to abuse.
            raise ValueError("NVIDIA's product list has an unexpected form")
        try:
            # Bytes, because the text names its own encoding.
            root = ElementTree.fromstring(text.encode("utf-8"))
        except ElementTree.ParseError as exc:
            raise ValueError(
                f"NVIDIA's product list is unreadable: {exc}"
            ) from exc
        rows = [
            (
                entry.get("ParentID") or "",
                (entry.findtext("Value") or "").strip(),
                (entry.findtext("Name") or "").strip(),
            )
            for entry in root.iter("LookupValue")
        ]
        if not rows:
            raise ValueError("NVIDIA's product list is empty")
        return rows

    def products(self) -> list[_Product]:
        with self._lock:
            if self._products is None:
                families = {
                    number: name for _, number, name in self._list(_FAMILIES)
                }
                self._products = [
                    _Product(
                        family,
                        number,
                        _plain_name(name),
                        "notebook" in families.get(family, "").lower(),
                    )
                    for family, number, name in self._list(_PRODUCTS)
                ]
            return self._products

    def listed(self, lookup_id: str) -> list[dict]:
        """Drivers NVIDIA lists for "family-product-system"."""
        if lookup_id not in self._answers:
            parts = lookup_id.split("-")
            if len(parts) != 3 or not all(p.isdigit() for p in parts):
                raise ValueError(f"not an NVIDIA lookup: {lookup_id!r}")
            question = {
                "func": "DriverManualLookup",
                "psfid": parts[0],
                "pfid": parts[1],
                "osID": parts[2],
                "languageCode": "1033",
                "isWHQL": "1",
                "dch": "1",
                "sort1": "0",
                "numberOfResults": "5",
            }
            data = json.loads(
                self._fetcher.get_text(_LOOKUP + urlencode(question))
            )
            if not isinstance(data, dict):
                raise ValueError("NVIDIA's answer has an unexpected shape")
            rows = data.get("IDS")
            # A product without drivers has no list at all.
            self._answers[lookup_id] = [
                {
                    key: unquote(value)
                    for key, value in row["downloadInfo"].items()
                    if isinstance(value, str)
                }
                for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, dict)
                and isinstance(row.get("downloadInfo"), dict)
            ]
        return self._answers[lookup_id]


def _candidate(info: dict, lookup_id: str) -> UpdateCandidate | None:
    """A finished, certified DCH driver, or ``None``."""
    version = info.get("Version", "")
    address = info.get("DownloadURL", "")
    if (
        not _VERSION.match(version)
        or info.get("IsWHQL") != "1"
        or info.get("IsBeta") != "0"
        or "-dch-" not in address.lower()
        or not urlsplit(address).path.lower().endswith(".exe")
    ):
        return None
    name = info.get("Name", "").strip() or "Display Driver"
    return UpdateCandidate(
        title=f"NVIDIA {name} {version}",
        driver_class="DISPLAY",
        provider="NVIDIA",
        version=version,
        driver_date=_release_date(info.get("ReleaseDateTime", "")),
        source=SOURCE_NVIDIA,
        source_label=SOURCE_LABELS[SOURCE_NVIDIA],
        update_id=lookup_id,
        download_url=address,
        size_bytes=_bytes(info.get("DownloadURLFileSize", "")),
        release_notes_url=info.get("DetailsURL", ""),
        is_security="security" in name.lower(),
    )


def _newest_listed(
    service: NvidiaService, lookup_id: str
) -> UpdateCandidate | None:
    found = [
        candidate
        for info in service.listed(lookup_id)
        if (candidate := _candidate(info, lookup_id)) is not None
    ]
    return max(found, key=lambda c: parse_version(c.version), default=None)


def still_listed(service: NvidiaService, update: UpdateCandidate) -> bool:
    """Does NVIDIA still offer exactly this driver?"""
    return any(
        candidate is not None
        and candidate.version == update.version
        and candidate.download_url == update.download_url
        for candidate in (
            _candidate(info, update.update_id)
            for info in service.listed(update.update_id)
        )
    )


def find_driver(
    driver: InstalledDriver, facts: WindowsFacts, service: NvidiaService
) -> NvidiaAnswer:
    """What NVIDIA lists for this card on this Windows.

    Raises :class:`~charon.fetch.FetchError` or ``ValueError`` when
    NVIDIA does not answer or cannot be understood.
    """
    system = system_number(facts)
    if not system:
        return NvidiaAnswer(
            note="NVIDIA's service has no driver for this kind of Windows."
        )
    installed_as = nvidia_version(driver.version)
    if driver.version and not installed_as:
        return NvidiaAnswer(
            note="The installed version has no NVIDIA number, so Charon "
            "could not compare it with what NVIDIA lists."
        )
    products = service.products()
    matches: list[_Product] = []
    for name in _card_names(driver.device_name):
        matches = [p for p in products if p.name == name]
        if matches:
            break
    if not matches:
        return NvidiaAnswer(
            note="NVIDIA's product list does not name this card, so "
            "Charon did not guess which driver it needs."
        )
    if len({p.notebook for p in matches}) > 1:
        chip = card_chip(driver)
        if chip in _NOTEBOOK_CHIPS:
            matches = [p for p in matches if p.notebook]
        elif chip in _DESKTOP_CHIPS:
            matches = [p for p in matches if not p.notebook]
        else:
            return NvidiaAnswer(
                note="NVIDIA has a desktop and a notebook card with this "
                "name, and Charon could not tell which one this is. It "
                "offers nothing rather than guess."
            )
    offers = [
        offer
        for p in matches
        if (
            offer := _newest_listed(
                service, f"{p.family}-{p.number}-{system}"
            )
        )
        is not None
    ]
    if not offers:
        return NvidiaAnswer(
            note="NVIDIA lists no current driver for this card."
        )
    if len({o.download_url for o in offers}) > 1:
        return NvidiaAnswer(
            note="NVIDIA lists this card twice with different drivers, "
            "so Charon offers nothing rather than guess."
        )
    return NvidiaAnswer(
        candidate=UpdateCandidate(
            **{**vars(offers[0]), "installed_as": installed_as}
        )
    )
