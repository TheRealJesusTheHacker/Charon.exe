"""CHARON.EXE — data model for the scan report.

Pure data + pure helpers. Nothing in this module touches the OS, the
network, or the filesystem; the Windows-only seams live in
``platform_inventory`` and ``wua``, and the pure logic that fills these
dataclasses lives in ``inventory`` and ``matching``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

# Device classification outcomes. ``unknown`` is a first-class result:
# when nobody offers anything for a device, Charon says so and never
# guesses. ``DeviceReport.checked_by`` tells "asked, nothing newer
# offered" apart from "not asked".
STATUS_UPDATE_AVAILABLE = "update_available"
STATUS_UP_TO_DATE = "up_to_date"
STATUS_UNKNOWN = "unknown"

# Who can offer a driver. The ids are stored in reports and ledgers.
SOURCE_WINDOWS_UPDATE = "windows_update"
SOURCE_NVIDIA = "nvidia"
SOURCE_INTEL = "intel"
SOURCE_CATALOG = "ms_catalog"

SOURCE_LABELS = {
    SOURCE_WINDOWS_UPDATE: "Windows Update",
    SOURCE_NVIDIA: "NVIDIA",
    SOURCE_INTEL: "Intel",
    SOURCE_CATALOG: "Microsoft Update Catalog",
}

# Whose driver runs a device: the hardware maker's, or the one that
# came with Windows.
GROUP_MAKER = "maker"
GROUP_WINDOWS = "windows"

#: Device Manager's code for a device that has no driver at all.
NO_DRIVER_INSTALLED = 28

# How sure Charon is about a match / classification.
CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"
CONFIDENCE_NONE = "none"

# How an installed driver was paired with an offered update.
BASIS_HARDWARE_ID = "hardware_id"
BASIS_MODEL = "model"
BASIS_DATE = "date"
BASIS_NONE = "none"


@dataclass(frozen=True)
class InstalledDriver:
    """One installed driver, normalized from the platform seams."""

    device_name: str
    device_class: str = ""
    provider: str = ""
    version: str = ""
    driver_date: date | None = None
    inf_name: str = ""
    device_id: str = ""
    hardware_ids: tuple[str, ...] = ()
    is_signed: bool | None = None
    # Ids of the device family, tried by Windows after hardware_ids.
    compatible_ids: tuple[str, ...] = ()
    # The id the installed driver was chosen by; empty when unknown.
    matching_id: str = ""
    # Device Manager's problem code; 0 or None means none reported.
    problem_code: int | None = None
    # Free-form corroboration notes (e.g. "the driver-store listing
    # reports version X; the device query reports Y"). Never shown raw
    # to end users without the plain-language layer, but kept in the
    # JSON export.
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class UpdateCandidate:
    """One driver update a source offers (lookup results only)."""

    title: str
    driver_model: str = ""
    driver_class: str = ""
    provider: str = ""
    version: str = ""
    driver_date: date | None = None
    hardware_ids: tuple[str, ...] = ()
    source: str = SOURCE_WINDOWS_UPDATE
    source_label: str = SOURCE_LABELS[SOURCE_WINDOWS_UPDATE]
    update_id: str = ""
    download_url: str = ""
    sha256: str = ""
    size_bytes: int | None = None
    release_notes_url: str = ""
    is_security: bool = False
    # The installed version in the numbering of ``version`` when the
    # maker counts differently from Windows ("582.66" for
    # 32.0.15.8266); empty when both count the same.
    installed_as: str = ""
    # What the owner could lose by taking this update. An offer with a
    # caution is never picked by default.
    caution: str = ""


@dataclass(frozen=True)
class MakerAnswer:
    """What the maker's own sources said about one device."""

    candidate: UpdateCandidate | None = None
    # Ids of the sources that really answered for this device.
    checked_by: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceStatus:
    """Did one source answer during this scan?"""

    id: str
    label: str
    answered: bool
    message: str = ""
    # Answered for some devices, then no more.
    partial: bool = False


@dataclass(frozen=True)
class DeviceReport:
    """The verdict for one installed driver."""

    driver: InstalledDriver
    status: str
    update: UpdateCandidate | None = None
    confidence: str = CONFIDENCE_NONE
    basis: str = BASIS_NONE
    explanation: str = ""
    notes: tuple[str, ...] = ()
    group: str = ""
    # Ids of the sources that really answered for this device.
    checked_by: tuple[str, ...] = ()

    @property
    def nothing_offered(self) -> bool:
        """Asked, and nobody offers anything for this device."""
        return (
            self.status == STATUS_UNKNOWN
            and self.update is None
            and bool(self.checked_by)
        )

    @property
    def not_checked(self) -> bool:
        """Nobody was asked about this device, or nobody answered."""
        return self.status == STATUS_UNKNOWN and not (
            self.checked_by or self.update
        )


@dataclass
class ScanReport:
    """The whole passenger manifest for one machine scan."""

    generated_at: datetime
    computer: str = ""
    sources: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    devices: list[DeviceReport] = field(default_factory=list)
    # Driver updates Windows Update offered that no inventoried
    # device could be tied to. They are part of the report, never
    # silently dropped: an offer Charon cannot place is a fact the
    # owner is owed.
    unmatched_updates: list[UpdateCandidate] = field(default_factory=list)
    # One entry per source, answered or not. Empty in reports saved
    # before Charon knew more than one source.
    source_status: list[SourceStatus] = field(default_factory=list)

    # ------------------------------------------------------------------
    # Summary helpers
    # ------------------------------------------------------------------
    def count(self, status: str) -> int:
        return sum(1 for d in self.devices if d.status == status)

    @property
    def total(self) -> int:
        return len(self.devices)

    @property
    def updates_available(self) -> int:
        return self.count(STATUS_UPDATE_AVAILABLE)

    @property
    def up_to_date(self) -> int:
        return self.count(STATUS_UP_TO_DATE)

    @property
    def unknown(self) -> int:
        return self.count(STATUS_UNKNOWN)

    @property
    def unsigned(self) -> int:
        return sum(1 for d in self.devices if d.driver.is_signed is False)

    @property
    def nothing_offered(self) -> int:
        return sum(1 for d in self.devices if d.nothing_offered)

    @property
    def not_checked(self) -> int:
        return sum(1 for d in self.devices if d.not_checked)

    @property
    def needs_a_look(self) -> int:
        """Devices with an offer Charon could not compare."""
        return self.unknown - self.nothing_offered - self.not_checked

    @property
    def unmatched_count(self) -> int:
        return len(self.unmatched_updates)

    @property
    def silent_sources(self) -> list[SourceStatus]:
        return [s for s in self.source_status if not s.answered]

    @property
    def clean_bill(self) -> bool:
        """True only when the scan's answer is complete: nothing
        waiting, every listed driver asked about, every source heard,
        and every offer placed on a device. It means "nobody asked
        offers anything newer", never "these are the newest drivers
        that exist"."""
        return (
            self.updates_available == 0
            and self.not_checked == 0
            and self.needs_a_look == 0
            and not self.unmatched_updates
            and not self.silent_sources
        )

    def summary_line(self) -> str:
        parts = [
            f"{self.updates_available} with updates available",
            f"{self.up_to_date} up to date",
        ]
        if self.nothing_offered:
            parts.append(
                f"{self.nothing_offered} asked about with nothing "
                f"newer offered"
            )
        if self.needs_a_look:
            parts.append(f"{self.needs_a_look} to look at yourself")
        if self.not_checked:
            parts.append(f"{self.not_checked} not checked")
        line = f"{self.total} drivers checked: {', '.join(parts)}."
        if self.unmatched_updates:
            n = len(self.unmatched_updates)
            line += (
                f" Windows Update also offered {n} "
                f"update{'s' if n != 1 else ''} Charon could not "
                f"tie to a listed driver."
            )
        return line

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict) -> "ScanReport":
        """Rebuild a report from :meth:`to_dict` output.

        Defensive about everything except the shape itself: a saved
        scan report is user-facing data a human may have moved or
        trimmed, so missing fields degrade to empties rather than
        raising. Used by ``charon download --from-report``.
        """
        generated = data.get("generated_at") or ""
        try:
            generated_at = datetime.fromisoformat(
                str(generated).replace("Z", "+00:00")
            )
        except ValueError:
            generated_at = datetime.now().astimezone()
        devices = []
        for raw in _list_or_empty(data.get("devices")):
            if not isinstance(raw, dict):
                continue
            devices.append(device_from_dict(raw))
        unmatched = [
            _update_from_dict(raw)
            for raw in _list_or_empty(data.get("unmatched_updates"))
            if isinstance(raw, dict)
        ]
        return cls(
            generated_at=generated_at,
            computer=str(data.get("computer") or ""),
            sources=[str(s) for s in _list_or_empty(data.get("sources"))],
            warnings=[str(w) for w in _list_or_empty(data.get("warnings"))],
            devices=devices,
            unmatched_updates=unmatched,
            source_status=[
                SourceStatus(
                    id=str(raw.get("id") or ""),
                    label=str(raw.get("label") or ""),
                    answered=raw.get("answered") is True,
                    message=str(raw.get("message") or ""),
                    partial=raw.get("partial") is True,
                )
                for raw in _list_or_empty(data.get("source_status"))
                if isinstance(raw, dict)
            ],
        )

    def to_dict(self) -> dict:
        return {
            "generated_at": self.generated_at.astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "computer": self.computer,
            "sources": list(self.sources),
            "warnings": list(self.warnings),
            "source_status": [
                {
                    "id": s.id,
                    "label": s.label,
                    "answered": s.answered,
                    "message": s.message,
                    "partial": s.partial,
                }
                for s in self.source_status
            ],
            "summary": {
                "total": self.total,
                "updates_available": self.updates_available,
                "up_to_date": self.up_to_date,
                "unknown": self.unknown,
                "unsigned": self.unsigned,
                "nothing_offered": self.nothing_offered,
                "not_checked": self.not_checked,
                "text": self.summary_line(),
            },
            "devices": [_device_to_dict(d) for d in self.devices],
            "unmatched_updates": [
                _update_to_dict(u) for u in self.unmatched_updates
            ],
        }


def _driver_to_dict(d: InstalledDriver) -> dict:
    return {
        "device_name": d.device_name,
        "device_class": d.device_class,
        "provider": d.provider,
        "version": d.version,
        "driver_date": d.driver_date.isoformat() if d.driver_date else None,
        "inf_name": d.inf_name,
        "device_id": d.device_id,
        "hardware_ids": list(d.hardware_ids),
        "is_signed": d.is_signed,
        "compatible_ids": list(d.compatible_ids),
        "matching_id": d.matching_id,
        "problem_code": d.problem_code,
        "notes": list(d.notes),
    }


def _update_to_dict(u: UpdateCandidate) -> dict:
    return {
        "title": u.title,
        "driver_model": u.driver_model,
        "driver_class": u.driver_class,
        "provider": u.provider,
        "version": u.version,
        "driver_date": u.driver_date.isoformat() if u.driver_date else None,
        "hardware_ids": list(u.hardware_ids),
        "source": u.source,
        "source_label": u.source_label,
        "update_id": u.update_id,
        "download_url": u.download_url,
        "sha256": u.sha256,
        "size_bytes": u.size_bytes,
        "release_notes_url": u.release_notes_url,
        "is_security": u.is_security,
        "installed_as": u.installed_as,
        "caution": u.caution,
    }


def _device_to_dict(d: DeviceReport) -> dict:
    return {
        "driver": _driver_to_dict(d.driver),
        "status": d.status,
        "confidence": d.confidence,
        "basis": d.basis,
        "explanation": d.explanation,
        "notes": list(d.notes),
        "group": d.group,
        "checked_by": list(d.checked_by),
        "update": _update_to_dict(d.update) if d.update else None,
    }


def _list_or_empty(value) -> list:
    """The value as a list, or empty — a saved report is user-facing
    data that may have been trimmed by hand, so a field of the wrong
    type (an int where a list belongs, a bare string) degrades to
    empty here instead of raising TypeError mid-load."""
    return list(value) if isinstance(value, (list, tuple)) else []


def _ids_from(value) -> tuple[str, ...]:
    return tuple(
        normalize_hardware_id(str(h))
        for h in _list_or_empty(value)
        if str(h).strip()
    )


def _whole_number(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _driver_from_dict(data: dict) -> InstalledDriver:
    if not isinstance(data, dict):
        data = {}
    return InstalledDriver(
        device_name=str(data.get("device_name") or "Unknown device"),
        device_class=str(data.get("device_class") or ""),
        provider=str(data.get("provider") or ""),
        version=str(data.get("version") or ""),
        driver_date=parse_driver_date(data.get("driver_date")),
        inf_name=str(data.get("inf_name") or ""),
        device_id=str(data.get("device_id") or ""),
        hardware_ids=_ids_from(data.get("hardware_ids")),
        is_signed=data.get("is_signed")
        if isinstance(data.get("is_signed"), bool)
        else None,
        compatible_ids=_ids_from(data.get("compatible_ids")),
        matching_id=normalize_hardware_id(str(data.get("matching_id") or "")),
        problem_code=_whole_number(data.get("problem_code")),
        notes=tuple(str(n) for n in _list_or_empty(data.get("notes"))),
    )


def _update_from_dict(data: dict) -> UpdateCandidate:
    if not isinstance(data, dict):
        data = {}
    source = str(data.get("source") or SOURCE_WINDOWS_UPDATE)
    return UpdateCandidate(
        title=str(data.get("title") or ""),
        driver_model=str(data.get("driver_model") or ""),
        driver_class=str(data.get("driver_class") or ""),
        provider=str(data.get("provider") or ""),
        version=str(data.get("version") or ""),
        driver_date=parse_driver_date(data.get("driver_date")),
        hardware_ids=_ids_from(data.get("hardware_ids")),
        source=source,
        source_label=str(
            data.get("source_label") or SOURCE_LABELS.get(source, source)
        ),
        update_id=str(data.get("update_id") or ""),
        download_url=str(data.get("download_url") or ""),
        sha256=str(data.get("sha256") or ""),
        size_bytes=_whole_number(data.get("size_bytes")),
        release_notes_url=str(data.get("release_notes_url") or ""),
        is_security=data.get("is_security") is True,
        installed_as=str(data.get("installed_as") or ""),
        caution=str(data.get("caution") or ""),
    )


def device_from_dict(data: dict) -> DeviceReport:
    if not isinstance(data, dict):
        data = {}
    update_raw = data.get("update")
    driver_raw = data.get("driver")
    driver = _driver_from_dict(driver_raw if isinstance(driver_raw, dict) else {})
    return DeviceReport(
        driver=driver,
        status=str(data.get("status") or STATUS_UNKNOWN),
        update=_update_from_dict(update_raw)
        if isinstance(update_raw, dict)
        else None,
        confidence=str(data.get("confidence") or CONFIDENCE_NONE),
        basis=str(data.get("basis") or BASIS_NONE),
        explanation=str(data.get("explanation") or ""),
        notes=tuple(str(n) for n in _list_or_empty(data.get("notes"))),
        group=str(data.get("group") or group_for(driver)),
        checked_by=tuple(
            str(s) for s in _list_or_empty(data.get("checked_by"))
        ),
    )


def status_words(device: DeviceReport) -> str:
    """One device's verdict in a few plain words, for lists."""
    if device.status == STATUS_UPDATE_AVAILABLE:
        return "update available"
    if device.status == STATUS_UP_TO_DATE:
        return "up to date"
    if device.nothing_offered:
        return "nothing newer offered"
    if device.not_checked:
        return "not checked"
    return "look at this yourself"


def group_for(driver: InstalledDriver) -> str:
    """Microsoft's own driver, or one from the maker of the hardware.

    A device without any driver belongs to its maker: that is who
    has one.
    """
    if driver.provider.strip().lower().startswith("microsoft"):
        return GROUP_WINDOWS
    return GROUP_MAKER


# ----------------------------------------------------------------------
# Pure parsing / comparison helpers
# ----------------------------------------------------------------------

_VERSION_SPLIT = re.compile(r"[.\-_+]")


def parse_version(text: str | None) -> tuple[int, ...] | None:
    """Parse a dotted driver version into a comparable tuple of ints.

    Returns ``None`` when there is nothing numeric to compare — callers
    must treat that as "unknown", never as zero.
    """
    if not text:
        return None
    parts: list[int] = []
    for chunk in _VERSION_SPLIT.split(str(text).strip()):
        digits = re.match(r"\d+", chunk)
        if digits is None:
            # A non-numeric component (e.g. "1.2b3") — keep what we have
            # only if something numeric came before it.
            break
        if len(digits.group(0)) > 18:
            # An absurd component (no real driver version has one):
            # int() itself refuses digit strings past a few thousand
            # characters, so treat the whole version as unparseable
            # — "unknown", the honest answer — instead of raising.
            return None
        parts.append(int(digits.group(0)))
    return tuple(parts) if parts else None


def compare_versions(a: str | None, b: str | None) -> int | None:
    """-1 if a < b, 0 if equal, 1 if a > b; ``None`` if not comparable."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return None
    width = max(len(pa), len(pb))
    pa = pa + (0,) * (width - len(pa))
    pb = pb + (0,) * (width - len(pb))
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def nvidia_version(windows_version: str | None) -> str:
    """NVIDIA's own number for a Windows driver version: the last five
    digits, so 32.0.15.8266 is 582.66. "" when it has no such number."""
    parts = re.fullmatch(
        r"\d+\.\d+\.(\d+)\.(\d{1,4})", (windows_version or "").strip()
    )
    if not parts:
        return ""
    digits = parts.group(1) + parts.group(2).zfill(4)
    return f"{digits[-5:-2]}.{digits[-2:]}" if len(digits) >= 5 else ""


# Microsoft puts the version at the end of a driver's title, either
# after a dash or in brackets. A title can also end in a model name
# ("... LPC Controller - A2C9"); that one has no version to read.
_TITLE_VERSION_RE = re.compile(
    r"(?:\s-\s(\d+(?:\.\d+){1,3})|\((\d+(?:\.\d+){1,3})\))\s*$"
)


def version_from_title(title: str | None) -> str:
    """The driver version a Microsoft update title ends with, or ""."""
    found = _TITLE_VERSION_RE.search(title or "")
    return (found.group(1) or found.group(2)) if found else ""


_MS_DATE_RE = re.compile(r"/Date\((-?\d+)\)/")
_WMI_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})")


def parse_driver_date(value) -> date | None:
    """Best-effort parse of the many shapes driver dates arrive in.

    Accepts: ``date``/``datetime`` objects, ISO strings, PowerShell's
    ``/Date(1615766400000)/`` JSON form, raw WMI ``yyyymmddHHMMSS...``
    strings, and pnputil's ``MM/DD/YYYY`` form. Anything else → None.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None

    ms = _MS_DATE_RE.search(text)
    if ms:
        try:
            return datetime.fromtimestamp(
                int(ms.group(1)) / 1000, tz=timezone.utc
            ).date()
        except (OverflowError, OSError, ValueError):
            return None

    # Raw WMI datetime: "yyyymmddHHMMSS.mmmmmm+offset" (digits continue
    # right after the 8-digit date). A bare "yyyymmdd" also counts.
    wmi = _WMI_DATE_RE.match(text)
    if wmi and (len(text) == 8 or text[8].isdigit()):
        try:
            return date(int(wmi.group(1)), int(wmi.group(2)), int(wmi.group(3)))
        except ValueError:
            return None

    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text[:19] if "T" in text else text, fmt).date()
        except ValueError:
            continue
    # ISO with timezone / fractional seconds.
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def normalize_hardware_id(text: str | None) -> str:
    """Hardware IDs compare case-insensitively; canonical form is upper."""
    return (text or "").strip().upper()


def format_date(d: date | None) -> str:
    return d.isoformat() if d else "an unknown date"
