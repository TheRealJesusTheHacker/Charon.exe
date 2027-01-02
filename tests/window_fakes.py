"""An invented PC and a scripted engine for the window.

The data classes carry the 1.1.0 contract fields on top of the
engine's own, so the window tests mean the same with an engine that
already has these fields and with one that does not. Every device
here is made up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from charon.apply import (
    EVENT_CROSSING_COMPLETED,
    EVENT_CROSSING_STARTED,
    EVENT_REBOOT_REQUIRED,
    ApplyResult,
    StagedEntry,
)
from charon.download import (
    EVENT_UPDATE_COMPLETED,
    EVENT_UPDATE_PROGRESS,
    EVENT_UPDATE_STARTED,
    DownloadPlanEntry,
    ProgressEvent,
    StagedResult,
)
from charon.model import (
    STATUS_UNKNOWN,
    STATUS_UP_TO_DATE,
    STATUS_UPDATE_AVAILABLE,
    DeviceReport,
    InstalledDriver,
    ScanReport,
    UpdateCandidate,
)
from charon.toll import TollRecord


@dataclass(frozen=True)
class Update(UpdateCandidate):
    source: str = "windows_update"
    source_label: str = ""
    update_id: str = ""
    download_url: str = ""
    sha256: str = ""
    size_bytes: int | None = None
    release_notes_url: str = ""
    is_security: bool = False
    installed_as: str = ""


@dataclass(frozen=True)
class Device(DeviceReport):
    group: str = "maker"
    checked_by: tuple[str, ...] = ()


@dataclass
class Source:
    id: str
    label: str
    answered: bool = True
    message: str = ""


@dataclass
class Report(ScanReport):
    source_status: list[Source] = field(default_factory=list)


@dataclass(frozen=True)
class Event(ProgressEvent):
    device_id: str = ""


ALL_SOURCES = ("windows_update", "ms_catalog", "nvidia")
MB = 1 << 20


def sources(silent=()):
    return [
        Source(
            key, label, key not in silent,
            "" if key not in silent else f"{label} gave no answer in time.",
        )
        for key, label in (
            ("windows_update", "Windows Update"),
            ("ms_catalog", "Microsoft Update Catalog"),
            ("nvidia", "NVIDIA"),
        )
    ]


def device(
    name, device_id, maker="Contoso Audio", version="1.0.0.1",
    day=date(2021, 3, 9), group="maker", status=STATUS_UNKNOWN,
    checked=("windows_update", "ms_catalog"), update=None, kind="",
):
    return Device(
        driver=InstalledDriver(
            device_name=name, device_class=kind, provider=maker,
            version=version, driver_date=day, device_id=device_id,
        ),
        status=STATUS_UPDATE_AVAILABLE if update else status,
        update=update,
        group=group,
        checked_by=checked,
    )


def report(devices, silent=(), unmatched=(), warnings=()):
    return Report(
        generated_at=datetime.now().astimezone(),
        computer="test-pc",
        devices=list(devices),
        unmatched_updates=list(unmatched),
        warnings=list(warnings),
        source_status=sources(silent),
    )


def three_updates():
    return [
        device(
            "GeForce GT 9999 Ti", "PCI-GPU", "NVIDIA", "32.0.15.8266",
            date(2026, 3, 12), checked=ALL_SOURCES, kind="Display",
            update=Update(
                "GeForce Game Ready Driver 582.78", provider="NVIDIA",
                version="582.78", installed_as="582.66", driver_date=date(2026, 9, 30),
                source="nvidia", size_bytes=882 * MB, is_security=True,
                release_notes_url="https://example.com/notes/582.78",
            ),
        ),
        device(
            "Fabrikam Wireless 7 Adapter", "PCI-NET", "Fabrikam", "22.40.0.7",
            date(2022, 5, 2), kind="Net",
            update=Update(
                "Fabrikam - net - 23.60.1.2", provider="Fabrikam",
                version="23.60.1.2", driver_date=date(2025, 11, 4),
                size_bytes=18 * MB,
            ),
        ),
        device(
            "Contoso High Definition Audio", "HDA-1", "Contoso Audio",
            "6.0.9205.1", date(2021, 7, 20), kind="Media",
            update=Update(
                "Contoso - media - 6.0.9777.1", provider="Contoso Audio",
                version="6.0.9777.1", driver_date=date(2025, 6, 17),
                source="ms_catalog", size_bytes=6 * MB + 400_000,
            ),
        ),
    ]


def _makers(count):
    names = (
        ("Northwind SATA Controller", "Northwind"),
        ("Contoso Card Reader", "Contoso Audio"),
        ("Fabrikam Bluetooth", "Fabrikam"),
        ("Tailspin Gaming Mouse", "Tailspin Toys"),
        ("Litware Webcam", "Litware"),
        ("Proseware Touchpad", "Proseware"),
    )
    for i in range(count):
        name, maker = names[i % len(names)]
        yield device(
            name, f"MAKER-{i}", maker, f"{1 + i % 9}.{i % 4}.{100 + i * 7}.0",
            date(2012, 1, 5) + timedelta(days=i * 97) if i % 11 else None,
            status=STATUS_UP_TO_DATE if i % 3 == 0 else STATUS_UNKNOWN,
            checked=ALL_SOURCES[:2] if i % 5 else (),
        )


def _windows(count):
    names = ("Volume", "Generic PnP Monitor", "USB Root Hub (USB 3.0)",
             "HID Keyboard Device", "System timer", "PCI Express Root Port", "")
    for i in range(count):
        yield device(
            names[i % len(names)], f"WIN-{i}", "Microsoft", "10.0.26100.1",
            date(2006, 6, 21), group="windows", checked=("windows_update",),
            kind="System",
        )


def no_updates(silent=()):
    return report([*_makers(14), *_windows(64)], silent=silent)


def small_pc(silent=()):
    return report([*three_updates(), *_makers(14), *_windows(64)], silent=silent)


LONG_NAMES = (
    ("Hochauflösender Audiocontroller mit Rauschunterdrückung für "
     "Konferenzräume und Besprechungszimmer (Gehäusevorderseite)",
     "Nordwind Unterhaltungselektronik Vertriebsgesellschaft mbH & Co. KG"),
    ("Сетевой адаптер беспроводной связи с поддержкой расширенного "
     "диапазона частот и агрегированием каналов", "ООО «Северный Ветер Электроника»"),
    ("Grafikkartenbeschleuniger für Hochleistungsvisualisierung, "
     "Wissenschaftsausgabe, zweite überarbeitete Auflage", "Nordwind"),
    ("Контроллер универсальной последовательной шины с расширенными "
     "возможностями управления питанием", "Северный Ветер"),
    ("Fabrikam (R) Ultra Long Product Name Thunderbolt (TM) Dock Host "
     "Controller Interface Extension Rev. 2.10 - 7A1F", "Fabrikam"),
)


def big_pc(silent=()):
    """181 drivers, 12 updates, long names, many sharing a name."""
    updates = three_updates()
    for i in range(9):
        name, maker = LONG_NAMES[i % len(LONG_NAMES)]
        updates.append(
            device(
                name, f"LONG-{i}", maker, f"10.{i}.22621.{1000 + i}",
                date(2018 + i % 6, 4, 8),
                update=Update(
                    f"{maker[:20]} - system - 11.{i}.22631.48", provider=maker,
                    version=f"11.{i}.22631.48", driver_date=date(2026, 1 + i, 3),
                    source="ms_catalog" if i % 2 else "windows_update",
                    size_bytes=(3 + i * 11) * MB, is_security=i == 4,
                ),
            )
        )
    makers = list(_makers(36))
    for i, (name, maker) in enumerate(LONG_NAMES):
        makers.append(device(name, f"LONGM-{i}", maker, "4.2.0.1", date(2015, 2, 3)))
    return report([*updates, *makers, *_windows(128)], silent=silent)


# ----------------------------------------------------------------------
# The engine, scripted
# ----------------------------------------------------------------------


def staged(one, status="succeeded", detail=""):
    return StagedResult(
        entry=DownloadPlanEntry(
            update=one.update, device_name=one.driver.device_name,
            device_id=one.driver.device_id,
        ),
        status=status,
        detail=detail,
    )


def download_events(one, *percents):
    """What the engine says about one driver while it is fetched."""
    shared = dict(
        device_id=one.driver.device_id, device_name=one.driver.device_name,
        title=one.update.title,
    )
    yield Event(kind=EVENT_UPDATE_STARTED, **shared)
    for percent in percents:
        yield Event(kind=EVENT_UPDATE_PROGRESS, percent=percent, **shared)


def download_done(one, status="succeeded", message=""):
    return Event(
        kind=EVENT_UPDATE_COMPLETED, status=status, message=message,
        device_id=one.driver.device_id, device_name=one.driver.device_name,
        title=one.update.title,
    )


def crossing(one, status="", message=""):
    return Event(
        kind=EVENT_CROSSING_COMPLETED if status else EVENT_CROSSING_STARTED,
        status=status, message=message, device_id=one.driver.device_id,
        device_name=one.driver.device_name, title=one.update.title,
    )


def restart_event(count=1):
    return Event(
        kind=EVENT_REBOOT_REQUIRED, status="reboot_required",
        message=(
            f"{count} driver{'s need' if count != 1 else ' needs'} a restart "
            f"to finish. Restart your PC when it suits you. Charon never "
            f"restarts it for you."
        ),
    )


def applied(one, status="succeeded", detail="", restart=False):
    return ApplyResult(
        entry=StagedEntry(
            device_id=one.driver.device_id, device_name=one.driver.device_name,
            update_title=one.update.title, update_version=one.update.version,
        ),
        status=status, detail=detail, reboot_required=restart,
    )


def record():
    now = datetime(2026, 12, 31, 18, 42, tzinfo=timezone.utc)
    return TollRecord(
        sequence_number=41, description="CHARON.EXE crossing checkpoint test",
        marker="test", created_at=now, verified_at=now, computer="test-pc",
    )
