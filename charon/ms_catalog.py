"""CHARON.EXE — asking the Microsoft Update Catalog about a device.

Pure lookup logic over the fetch seam; nothing is downloaded here.

The catalog holds every driver makers ever sent to Microsoft, for
every PC, so a hit means little. An entry becomes an offer only when
all of this holds:

- it is made for this Windows release and processor;
- the maker is the one whose driver is installed, and the kind of
  device fits;
- its date and its version are both newer than the installed ones;
- its own list of hardware ids names this device at least as exactly
  as the installed driver does. Windows prefers the more exact match,
  so anything vaguer would be downloaded for nothing;
- it was published by the maker itself, by the maker of this PC, or it
  names this very board. Other PC makers publish their own variants
  under the same chip ids.

Firmware, software components and extension packages are left out:
they belong to one PC model or to another package, and the catalog
does not say which. Working storage controllers are left out as well:
a driver that does not fit can keep the PC from starting.
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import logging
import re
import threading
import os
import time
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from .fetch import CATALOG_SITE, POST_ADDRESS
from .model import (
    GROUP_MAKER,
    NO_DRIVER_INSTALLED,
    SOURCE_CATALOG,
    SOURCE_LABELS,
    InstalledDriver,
    UpdateCandidate,
    compare_versions,
    group_for,
    version_from_title,
)
from .winsys import WindowsFacts

log = logging.getLogger("charon.ms_catalog")

_PAGE_SIZE = 25
#: Entries looked at closely per device, newest first.
_DETAIL_LIMIT = 8

_SKIPPED_CLASSES = frozenset(
    {"FIRMWARE", "SOFTWARECOMPONENT", "EXTENSION", "SOFTWAREDEVICE"}
)
_STORAGE_CLASSES = frozenset({"SCSIADAPTER", "HDC"})
# Devices programs add. Their ids name a program, not hardware.
_SKIPPED_BUSES = frozenset({"ROOT", "SWC", "SWD", "SW", "UEFI", "HTREE"})

# Dates Intel and Microsoft put on files that are not meant to compete
# by date.
_PLACEHOLDER_DATES = frozenset({(1968, 7), (2006, 6)})

#: Device Manager codes that a different driver can fix. A device that
#: was switched off or unplugged needs none.
DRIVER_PROBLEMS = frozenset(
    {1, 3, 10, 18, 19, 24, 28, 31, 32, 37, 39, 40, 41, 43, 48, 52}
)

# "<product> and later" names a smallest Windows build. Editions in S
# mode are written "Windows 10 S" and never match here.
_BUILDS = (
    (r"windows 11 client, version 26h1", 28000),
    (r"windows 11 client, version 25h2", 26200),
    (r"windows 11 client, version 24h2", 26100),
    (r"windows 11 client, version 23h2", 22631),
    (r"windows 11 client, version 22h2", 22621),
    (r"windows - client, version 21h2", 22000),
    (r"windows 10, vibranium", 19041),
    (r"windows 10, version 1903", 18362),
    (r"windows 10, version 1809", 17763),
    (r"windows 10,? version 1803", 17134),
    (r"windows 10 fall creators update", 16299),
    (r"windows 10 creators update", 15063),
    (r"windows 10 anniversary update", 14393),
    (r"windows 10", 10240),
)

# The catalog's kinds that have exactly one device class.
_KIND_CLASSES = {"video": "DISPLAY", "networking": "NET", "sound": "MEDIA"}


@dataclass(frozen=True)
class CatalogRow:
    """One line of a search result."""

    update_id: str
    title: str
    products: str
    kind: str
    version: str
    driver_date: date | None
    size_bytes: int | None


@dataclass(frozen=True)
class CatalogPage:
    total: int
    rows: tuple[CatalogRow, ...]


@dataclass(frozen=True)
class CatalogDetails:
    """What the catalog says about one entry."""

    title: str
    arch: str
    kind: str
    model: str
    company: str  # who published it
    provider: str  # who made the driver
    version: str
    driver_date: date | None
    hardware_ids: tuple[str, ...]


@dataclass(frozen=True)
class CatalogFile:
    address: str
    sha256: str  # hex


class CatalogBusy(Exception):
    """Microsoft asks to wait: too many searches in a short time."""


# ----------------------------------------------------------------------
# Reading the pages
# ----------------------------------------------------------------------


def _plain(fragment: str) -> str:
    text = html.unescape(re.sub(r"<[^>]*>", " ", fragment))
    return re.sub(r"\s+", " ", text).strip()


def _us_date(text: str) -> date | None:
    found = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})$", text.strip())
    if not found:
        return None
    month, day, year = (int(part) for part in found.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_search_page(page: str) -> CatalogPage:
    if "_searchThrottled" in page:
        raise CatalogBusy
    rows = []
    for found in re.finditer(
        r'<tr id="([0-9a-f-]{36})_R\d+"(.*?)</tr>', page, re.S
    ):
        update_id, body = found.groups()
        cells = [
            _plain(cell)
            for cell in re.findall(r"<td[^>]*>(.*?)</td>", body, re.S)
        ]
        if len(cells) < 7:
            continue
        size = re.search(r'_originalSize"[^>]*>\s*(\d+)\s*<', body)
        rows.append(
            CatalogRow(
                update_id=update_id,
                title=cells[1],
                products=cells[2],
                kind=cells[3],
                version=version_from_title(cells[1])
                or (cells[5] if re.fullmatch(r"\d+(\.\d+)+", cells[5]) else ""),
                driver_date=_us_date(cells[4]),
                size_bytes=int(size.group(1)) if size else None,
            )
        )
    count = re.search(r'searchDuration"[^>]*>[^<]*? of (\d+)', page)
    if not rows and "noResultText" not in page:
        raise ValueError("the catalog answered with a page Charon cannot read")
    return CatalogPage(int(count.group(1)) if count else len(rows), tuple(rows))


def parse_details_page(page: str) -> CatalogDetails:
    def field(name: str) -> str:
        found = re.search(
            rf'id="ScopedViewHandler_{name}"[^>]*>(.*?)</span>', page, re.S
        )
        return _plain(found.group(1)) if found else ""

    arch = re.search(r'id="archDiv"[^>]*>(.*?)</div>', page, re.S)
    ids = re.search(
        r'id="driverhwIDs"[^>]*>((?:\s*<div[^>]*>[^<]*</div>)*)', page, re.S
    )
    if not field("titleText") or not arch or not ids:
        raise ValueError("the catalog's details page cannot be read")
    return CatalogDetails(
        title=field("titleText"),
        arch=_plain(arch.group(1)).partition(":")[2].strip().lower(),
        kind=field("driverClass"),
        model=field("driverModel"),
        company=field("company"),
        provider=field("driverProvider"),
        version=field("version"),
        driver_date=_us_date(field("versionDate")),
        hardware_ids=tuple(
            hardware_id.upper()
            for line in re.findall(r"<div[^>]*>([^<]*)</div>", ids.group(1))
            if (hardware_id := _plain(line))
        ),
    )


def parse_download_dialog(page: str) -> list[CatalogFile]:
    files: dict[str, dict[str, str]] = {}
    for index, key, value in re.findall(
        r"files\[(\d+)\]\.(url|sha256)\s*=\s*'([^']*)'", page
    ):
        files.setdefault(index, {})[key] = value
    found = []
    for entry in files.values():
        try:
            digest = base64.b64decode(entry.get("sha256", ""), validate=True)
        except (binascii.Error, ValueError):
            digest = b""
        # Without a checksum the file could not be proven; leave it.
        if entry.get("url") and len(digest) == 32:
            found.append(CatalogFile(entry["url"], digest.hex()))
    return found


# ----------------------------------------------------------------------
# The service
# ----------------------------------------------------------------------


class SearchMemory:
    """Search answers of the last hours, in a small file.

    The catalog allows only so many searches in a few minutes, and
    Charon scans again after it was restarted as administrator. Any
    program may write to this file, so it is read as a hint and nothing
    more: what is offered is looked up again entry by entry, and what
    is installed is proven by its signature.
    """

    _KEEP_SECONDS = 12 * 3600
    _SIZE_LIMIT = 4 * 1024 * 1024

    def __init__(self, path: Path, now: Callable[[], float] = time.time):
        self._path = Path(path)
        self._now = now
        self._lock = threading.Lock()
        self._answers: dict[str, dict] = {}
        try:
            if self._path.stat().st_size <= self._SIZE_LIMIT:
                found = json.loads(self._path.read_text(encoding="utf-8"))
                self._answers = {
                    words: entry
                    for words, entry in found.items()
                    if self._page(entry) is not None
                }
        except (OSError, ValueError, AttributeError):
            pass

    def _page(self, entry) -> CatalogPage | None:
        try:
            if not 0 <= self._now() - entry["at"] < self._KEEP_SECONDS:
                return None
            rows = []
            for raw in entry["rows"]:
                day, size = raw["driver_date"], raw["size_bytes"]
                texts = {
                    name: raw[name]
                    for name in (
                        "update_id", "title", "products", "kind", "version"
                    )
                }
                if not all(isinstance(t, str) for t in texts.values()):
                    return None
                rows.append(
                    CatalogRow(
                        **texts,
                        driver_date=date.fromisoformat(day) if day else None,
                        size_bytes=int(size) if size is not None else None,
                    )
                )
            return CatalogPage(int(entry["total"]), tuple(rows))
        except (KeyError, TypeError, ValueError):
            return None

    def get(self, words: str) -> CatalogPage | None:
        with self._lock:
            entry = self._answers.get(words)
        return self._page(entry) if entry else None

    def put(self, words: str, page: CatalogPage) -> None:
        rows = [
            {
                **asdict(row),
                "driver_date": row.driver_date.isoformat()
                if row.driver_date
                else None,
            }
            for row in page.rows
        ]
        with self._lock:
            self._answers[words] = {
                "at": self._now(), "total": page.total, "rows": rows
            }

    def save(self) -> None:
        with self._lock:
            text = json.dumps(self._answers)
        part = self._path.with_name(f"{self._path.name}.{os.getpid()}.part")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            part.write_text(text, encoding="utf-8")
            os.replace(part, self._path)
        except OSError as exc:
            # A file of the administrator copy; the next scan asks again.
            log.info("search answers not saved: %s", exc)
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass


class Catalog:
    """One conversation with the catalog: answers are kept for the run
    and questions start with a short pause between them."""

    _PAUSE = 0.15
    # Now and then a page comes back broken. A moment later the same
    # question is answered.
    _TRY_AGAIN_AFTER = (1.0, 3.0)

    def __init__(
        self,
        fetcher,
        sleep: Callable[[float], None] = time.sleep,
        memory: SearchMemory | None = None,
    ):
        self._fetcher = fetcher
        self._memory = memory
        self._sleep = sleep
        self._answers: dict[tuple[str, str], object] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._guard = threading.Lock()
        self._pace = threading.Lock()

    def _ask(self, kind: str, key: str, ask: Callable[[], object]):
        slot = (kind, key)
        with self._guard:
            lock = self._locks.setdefault(slot, threading.Lock())
        with lock:  # the same question twice waits for one answer
            if slot not in self._answers:
                self._answers[slot] = self._ask_patiently(ask)
            return self._answers[slot]

    def _ask_patiently(self, ask: Callable[[], object]):
        for wait in (*self._TRY_AGAIN_AFTER, None):
            with self._pace:
                self._sleep(self._PAUSE)
            try:
                return ask()
            except ValueError as exc:
                if wait is None:
                    raise
                log.info("asking the catalog again: %s", exc)
                self._sleep(wait)
        raise AssertionError("unreachable")

    def search(self, words: str) -> CatalogPage:
        """The newest entries for these words, newest first."""
        known = self._memory.get(words) if self._memory else None
        if known is not None:
            return known
        address = f"{CATALOG_SITE}Search.aspx?q={quote(words, safe='')}"
        page = self._ask(
            "search",
            words,
            lambda: parse_search_page(self._fetcher.get_text(address)),
        )
        if self._memory:
            self._memory.put(words, page)
        return page

    def details(self, update_id: str) -> CatalogDetails:
        return self._ask(
            "details",
            update_id,
            lambda: parse_details_page(
                self._fetcher.get_text(details_address(update_id))
            ),
        )

    def files(self, update_id: str) -> list[CatalogFile]:
        question = json.dumps(
            [
                {
                    "size": 0,
                    "languages": "",
                    "uidInfo": update_id,
                    "updateID": update_id,
                }
            ]
        )
        return self._ask(
            "files",
            update_id,
            lambda: parse_download_dialog(
                self._fetcher.post_form(POST_ADDRESS, {"updateIDs": question})
            ),
        )


def details_address(update_id: str) -> str:
    return f"{CATALOG_SITE}ScopedViewInline.aspx?updateid={quote(update_id, safe='')}"


# ----------------------------------------------------------------------
# The rules
# ----------------------------------------------------------------------

_TWO_WORD_MAKERS = frozenset(
    {"advanced", "american", "general", "national", "silicon", "texas", "united"}
)


def maker_key(name: str) -> str:
    """One short word for a maker: "Intel(R) Corporation" and "INTEL"
    are the same company, "Silicon Labs" and "Silicon Motion" are not."""
    words = re.findall(
        r"[a-z0-9]+", re.sub(r"\((r|tm|c)\)", " ", (name or "").lower())
    )
    if words[:3] == ["advanced", "micro", "devices"]:
        return "amd"
    if words and words[0] in _TWO_WORD_MAKERS:
        return " ".join(words[:2])
    return words[0] if words else ""


# Brands that publish under their parent's name.
_PC_MAKERS = {"alienware": "dell", "hewlett": "hp"}


def _pc_maker_key(name: str) -> str:
    key = maker_key(name)
    return _PC_MAKERS.get(key, key)


def is_placeholder_date(day: date | None) -> bool:
    return (
        day is None
        or day.year < 2000
        or (day.year, day.month) in _PLACEHOLDER_DATES
    )


def smallest_build(products: str, facts: WindowsFacts) -> int | None:
    """The newest "and later" Windows named in ``products`` that this
    PC satisfies, as a build number; ``None`` when none fits."""
    text = products.lower()
    fitting = [
        build
        for pattern, build in _BUILDS
        if build <= facts.build and re.search(rf"{pattern} and later\b", text)
    ]
    return max(fitting, default=None)


def has_problem(driver: InstalledDriver) -> bool:
    return driver.problem_code in DRIVER_PROBLEMS


def _runs_on_basic_display(driver: InstalledDriver) -> bool:
    """A graphics chip on Windows' emergency driver shows a picture and
    no problem code, and still needs its maker's driver."""
    return (
        driver.device_class.upper() == "DISPLAY"
        and group_for(driver) != GROUP_MAKER
        and driver.matching_id.startswith("PCI\\CC_")
    )


# An id that names one product: maker and device, not just a class or
# a kind of device such as ACPI\PNP0C0A, "any battery".
_PRODUCT_ID = re.compile(
    r"^(PCI|USB|HDAUDIO|INTELAUDIO|HID|ACPI|USBSTOR|DISPLAY|BTHENUM|SD)\\"
    r"(?!PNP[0-9A-F]{4}$)"
    r"(?:.*&)?(?:DEV_|PID_|[A-Z]{3,4}[0-9A-F]{4}$|(?:DISK|OTHER|CDROM)\w)"
)


def lookup_ids(driver: InstalledDriver) -> list[str]:
    """The ids to ask about, most exact first: as far as the id the
    installed driver was chosen by, because Windows keeps the more
    exact driver."""
    ids = list(driver.hardware_ids)
    ids += [i for i in driver.compatible_ids if i not in ids]
    if driver.matching_id in ids and not _may_be_replaced(driver):
        ids = ids[: ids.index(driver.matching_id) + 1]
    return [i for i in ids if _PRODUCT_ID.match(i)]


def search_ids(driver: InstalledDriver) -> list[str]:
    """The few ids worth a search. A search for an id also finds every
    entry for a longer form of it, so the shortest form of each kind
    covers the rest."""
    ids = lookup_ids(driver)
    plain = [i for i in ids if "&CC_" not in i and "&CTLR_" not in i] or ids
    return [
        i
        for i in plain
        if not any(i != other and i.startswith(other + "&") for other in plain)
    ]


def _board_id(driver: InstalledDriver, root: str) -> str:
    """The form of ``root`` that names this very board, if there is one."""
    return next(
        (
            i
            for i in reversed(lookup_ids(driver))
            if "&SUBSYS_" in i and i.startswith(root + "&")
        ),
        "",
    )


def why_not_asked(driver: InstalledDriver, facts: WindowsFacts) -> str:
    """Why no catalog entry could ever become an offer for this device;
    "" when it is worth asking."""
    if facts.build < 10240 or facts.is_server:
        return "The catalog is only asked on Windows 10 and 11."
    device_class = driver.device_class.strip().upper()
    bus = (driver.hardware_ids or ("",))[0].partition("\\")[0]
    if device_class in _SKIPPED_CLASSES:
        return (
            "Firmware and add-on packages belong to one PC model or to "
            "another driver. Charon leaves them to Windows Update."
        )
    if bus in _SKIPPED_BUSES or not lookup_ids(driver):
        return "This is not a hardware product the catalog could look up."
    if has_problem(driver) or _runs_on_basic_display(driver):
        return ""
    if group_for(driver) != GROUP_MAKER:
        return "Its driver came with Windows, and Windows Update looks after it."
    if device_class in _STORAGE_CLASSES:
        return (
            "A storage driver that does not fit can keep the PC from "
            "starting. Charon leaves it to Windows Update."
        )
    if not driver.version or is_placeholder_date(driver.driver_date):
        return (
            "Its maker gave this driver no real date, so Charon could not "
            "prove that another one is newer."
        )
    return ""


def is_newer(driver: InstalledDriver, version: str, day: date | None) -> bool:
    """Newer in both respects: version numbers restart and dates lie,
    but rarely together."""
    order = compare_versions(version, driver.version)
    return (
        order is not None
        and order > 0
        and not is_placeholder_date(day)
        and not is_placeholder_date(driver.driver_date)
        and day > driver.driver_date
    )


def _may_be_replaced(driver: InstalledDriver) -> bool:
    """A device without a driver, or one that runs badly or only just
    on a driver from Windows, may change to its maker's. Those two
    cannot be compared by number."""
    return driver.problem_code == NO_DRIVER_INSTALLED or (
        group_for(driver) != GROUP_MAKER
        and (has_problem(driver) or _runs_on_basic_display(driver))
    )


def _kind_fits(driver: InstalledDriver, kind: str) -> bool:
    text = kind.lower()
    device_class = driver.device_class.strip().upper()
    return all(
        not device_class or device_class == expected
        for word, expected in _KIND_CLASSES.items()
        if word in text
    )


def _matching_ids(
    driver: InstalledDriver, offered: tuple[str, ...]
) -> list[str]:
    """This device's ids that ``offered`` names, most exact first."""
    names = set(offered)
    found = [i for i in lookup_ids(driver) if i in names]
    if (
        found
        and _may_be_replaced(driver)
        and driver.problem_code != NO_DRIVER_INSTALLED
        and found[0] == driver.matching_id
    ):
        # Replacing another maker's driver takes a better match than
        # that driver has, or Windows keeps it.
        return []
    return found


def _publisher_fits(
    details: CatalogDetails, matched: list[str], system_maker: str
) -> bool:
    company = maker_key(details.company)
    return (
        company == maker_key(details.provider)
        or "&SUBSYS_" in matched[0]
        or bool(company)
        and _pc_maker_key(details.company) == _pc_maker_key(system_maker)
    )


def _belongs(
    driver: InstalledDriver,
    details: CatalogDetails,
    facts: WindowsFacts,
    system_maker: str,
) -> list[str]:
    """The ids that prove this entry fits the device; empty if it does
    not."""
    if details.arch != facts.arch or not _kind_fits(driver, details.kind):
        return []
    if _may_be_replaced(driver):
        if not details.version or is_placeholder_date(details.driver_date):
            return []
    elif maker_key(details.provider) != maker_key(
        driver.provider
    ) or not is_newer(driver, details.version, details.driver_date):
        return []
    matched = _matching_ids(driver, details.hardware_ids)
    if not matched or not _publisher_fits(details, matched, system_maker):
        return []
    return matched


def find_driver(
    driver: InstalledDriver,
    facts: WindowsFacts,
    catalog: Catalog,
    *,
    system_maker: str = "",
    out_of_time: Callable[[], bool] = lambda: False,
) -> UpdateCandidate | None:
    """The best proven offer for one device, or ``None``.

    Raises ``TimeoutError`` when the time for the whole scan is used
    up before this device was looked at completely.
    """
    rows: list[CatalogRow] = []
    for hardware_id in search_ids(driver):
        if out_of_time():
            raise TimeoutError
        page = catalog.search(hardware_id)
        rows += page.rows
        if page.total <= len(page.rows) or _reaches_back(driver, page):
            continue
        # More newer entries than one page shows. Narrower questions
        # bring the ones for this board and this Windows to the front.
        name = "Windows 11" if facts.is_windows_11 else "Windows 10"
        board = _board_id(driver, hardware_id)
        for words in ((board,) if board else ()) + (f"{hardware_id} {name}",):
            if out_of_time():
                raise TimeoutError
            rows += catalog.search(words).rows
    return _best_proven(driver, facts, catalog, rows, system_maker, out_of_time)


def _reaches_back(driver: InstalledDriver, page: CatalogPage) -> bool:
    """Is everything newer than the installed driver on this page? The
    catalog lists the newest first."""
    last = page.rows[-1].driver_date if page.rows else None
    return (
        not _may_be_replaced(driver)
        and last is not None
        and driver.driver_date is not None
        and last <= driver.driver_date
    )


def _best_proven(driver, facts, catalog, rows, system_maker, out_of_time):
    fitting = {}
    for row in rows:
        build = smallest_build(row.products, facts)
        title = row.title.lower().replace(" ", "")
        if (
            build is None
            or any(c.lower() in title for c in _SKIPPED_CLASSES)
            or not _kind_fits(driver, row.kind)
            or not row.version
            or is_placeholder_date(row.driver_date)
        ):
            continue
        if not _may_be_replaced(driver) and not is_newer(
            driver, row.version, row.driver_date
        ):
            continue
        fitting[row.update_id] = (row.driver_date, build, row)
    newest_first = sorted(
        fitting.values(), key=lambda item: item[:2], reverse=True
    )
    exactness = {i: place for place, i in enumerate(lookup_ids(driver))}
    best = None
    for _day, _build, row in newest_first[:_DETAIL_LIMIT]:
        if out_of_time():
            raise TimeoutError
        details = catalog.details(row.update_id)
        matched = _belongs(driver, details, facts, system_maker)
        if not matched:
            continue
        # Windows prefers the more exact driver, so Charon does too.
        place = exactness[matched[0]]
        if best is not None and place >= best[0]:
            continue
        best = place, UpdateCandidate(
            title=row.title,
            driver_model=details.model,
            driver_class=driver.device_class,
            provider=details.provider,
            version=details.version,
            driver_date=details.driver_date,
            # Only the ids of this device; the entry's whole list can
            # hold hundreds.
            hardware_ids=tuple(matched),
            source=SOURCE_CATALOG,
            source_label=SOURCE_LABELS[SOURCE_CATALOG],
            update_id=row.update_id,
            size_bytes=row.size_bytes,
            release_notes_url=details_address(row.update_id),
        )
    return best[1] if best else None
