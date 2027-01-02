"""CHARON.EXE — asking the makers' own sources during a scan.

Windows Update looks at the whole PC by itself. This module asks the
others about single devices: NVIDIA about its cards, Intel about its
graphics, Wi-Fi and Bluetooth, and the Microsoft Update Catalog about
devices that run on their maker's driver or do not work. The rules for
what may be offered live in ``nvidia``, ``intel`` and ``ms_catalog``;
here it is only decided who is asked, how long, and what to say when
nobody answers.

Lookups only. A source that fails never stops the others.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from datetime import date
from typing import Callable

from . import intel, ms_catalog, nvidia
from .download import default_ledger_path
from .fetch import FetchError, HttpsFetcher
from .model import (
    GROUP_MAKER,
    SOURCE_CATALOG,
    SOURCE_INTEL,
    SOURCE_LABELS,
    SOURCE_NVIDIA,
    InstalledDriver,
    MakerAnswer,
    SourceStatus,
    compare_versions,
    group_for,
)
from .winsys import WindowsFacts, windows_facts

log = logging.getLogger("charon.sources")

#: Time for all lookups of one scan together.
LOOKUP_SECONDS = 60
#: Lookups at the same time. The catalog is a public service.
_AT_ONCE = 4
#: So many failures in a row mean the service is down, not one page.
_FAILURES_UNTIL_SILENT = 3

# Official support pages, shown as information only. Charon never
# reads them.
_SUPPORT_PAGES = {
    "amd": ("AMD", "https://www.amd.com/en/support/download/drivers.html"),
    "asus": ("ASUS", "https://www.asus.com/support/download-center/"),
    "broadcom": ("Broadcom", "https://www.broadcom.com/support/download-search"),
    "dell": ("Dell", "https://www.dell.com/support/home"),
    "hp": ("HP", "https://support.hp.com/us-en/drivers"),
    "intel": (
        "Intel",
        "https://www.intel.com/content/www/us/en/download-center/home.html",
    ),
    "lenovo": ("Lenovo", "https://pcsupport.lenovo.com"),
    "logitech": ("Logitech", "https://support.logi.com"),
    "mediatek": ("MediaTek", "https://www.mediatek.com"),
    "qualcomm": ("Qualcomm", "https://www.qualcomm.com/support"),
    "razer": ("Razer", "https://support.razer.com"),
    "realtek": ("Realtek", "https://www.realtek.com/Download/Index"),
    "samsung": ("Samsung", "https://www.samsung.com/us/support/"),
    "western digital": (
        "Western Digital",
        "https://www.westerndigital.com/support",
    ),
}

TellFn = Callable[[str, "int | None", str], None]


@dataclass
class MakerLookup:
    """Answers in the order of the drivers, and who answered."""

    answers: list[MakerAnswer] = field(default_factory=list)
    statuses: list[SourceStatus] = field(default_factory=list)


def support_note(driver: InstalledDriver) -> str:
    """Where the maker of this driver offers its own downloads."""
    if group_for(driver) != GROUP_MAKER:
        return ""
    page = _SUPPORT_PAGES.get(ms_catalog.maker_key(driver.provider))
    if page is None:
        return ""
    if page[0] == "Intel":
        # Intel's list has graphics, Wi-Fi and Bluetooth only.
        return f"Intel's list does not cover this kind of device: {page[1]}"
    return (
        f"Charon cannot ask {page[0]} directly. Its own support page: {page[1]}"
    )


class _CatalogHealth:
    """Stops asking a catalog that is down, and counts what was done."""

    def __init__(self):
        self._lock = threading.Lock()
        self._in_a_row = 0
        self.silent = False
        self.busy = False

    def note(self, worked: bool) -> None:
        with self._lock:
            self._in_a_row = 0 if worked else self._in_a_row + 1
            if self._in_a_row >= _FAILURES_UNTIL_SILENT:
                self.silent = True

    def asked_to_wait(self) -> None:
        self.busy = self.silent = True


def memory_path() -> Path:
    """Where the catalog's answers wait for the next scan."""
    return default_ledger_path().parent / "catalog-answers.json"


def _status(
    source: str, answered: bool, message: str, partial: bool = False
) -> SourceStatus:
    return SourceStatus(
        id=source,
        label=SOURCE_LABELS[source],
        answered=answered,
        message=message,
        partial=partial,
    )


def ask_makers(
    drivers: list[InstalledDriver],
    *,
    system_maker: str = "",
    facts: WindowsFacts | None = None,
    fetcher=None,
    tell: TellFn = lambda message, percent, status: None,
    seconds: float = LOOKUP_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    memory: Path | None = None,
) -> MakerLookup:
    """Ask NVIDIA, Intel and the catalog about these drivers."""
    facts = facts or windows_facts()
    fetcher = fetcher or HttpsFetcher()
    began = clock()

    def out_of_time() -> bool:
        return clock() - began > seconds

    answers = [MakerAnswer() for _ in drivers]
    lookup = MakerLookup(answers=answers)

    # NVIDIA first: two short lists and one question per card.
    settled: set[int] = set()
    cards = [i for i, d in enumerate(drivers) if nvidia.card_chip(d)]
    if cards:
        tell("Asking NVIDIA", 45, "")
        service = nvidia.NvidiaService(fetcher)
        try:
            for i in cards:
                found = nvidia.find_driver(drivers[i], facts, service)
                if found.candidate is not None:
                    settled.add(i)
                answers[i] = MakerAnswer(
                    candidate=found.candidate,
                    # A card NVIDIA's list does not settle was not
                    # really answered for.
                    checked_by=(SOURCE_NVIDIA,) if found.candidate else (),
                    notes=(found.note,) if found.note else (),
                )
            lookup.statuses.append(
                _status(SOURCE_NVIDIA, True, "NVIDIA answered.")
            )
            tell("NVIDIA answered", 50, "answered")
        except (FetchError, ValueError, KeyError) as exc:
            log.warning(
                "NVIDIA: no answer: %s %s", exc, getattr(exc, "detail", "")
            )
            lookup.statuses.append(
                _status(
                    SOURCE_NVIDIA,
                    False,
                    "NVIDIA didn't answer, so nothing is said about its "
                    "newest driver.",
                )
            )
            tell("NVIDIA didn't answer", 50, "no_answer")
        log.info("NVIDIA: %.1f s", clock() - began)

    # Intel: one small list answers for every device.
    ours = [i for i, d in enumerate(drivers) if intel.is_asked_about(d)]
    if ours:
        tell("Asking Intel", 50, "")
        intel_service = intel.IntelService(fetcher)
        try:
            for i in ours:
                offered = intel.find_driver(drivers[i], facts, intel_service)
                order = compare_versions(
                    offered.candidate.version if offered.candidate else "",
                    drivers[i].version,
                )
                if order is not None and order >= 0:
                    # Older than what runs: another source may know more.
                    settled.add(i)
                answers[i] = MakerAnswer(
                    candidate=offered.candidate,
                    checked_by=(SOURCE_INTEL,) if offered.candidate else (),
                    notes=offered.notes,
                )
            lookup.statuses.append(
                _status(SOURCE_INTEL, True, "Intel answered.")
            )
            tell("Intel answered", 50, "answered")
        except (FetchError, ValueError) as exc:
            log.warning(
                "Intel: no answer: %s %s", exc, getattr(exc, "detail", "")
            )
            lookup.statuses.append(
                _status(
                    SOURCE_INTEL,
                    False,
                    "Intel didn't answer, so nothing is said about its "
                    "newest drivers.",
                )
            )
            tell("Intel didn't answer", 50, "no_answer")
        log.info("Intel: %.1f s", clock() - began)

    # The catalog, for everything the makers did not settle.
    to_ask: list[int] = []
    for i, driver in enumerate(drivers):
        if i in settled:
            continue
        reason = ms_catalog.why_not_asked(driver, facts)
        if not reason:
            to_ask.append(i)
        elif group_for(driver) == GROUP_MAKER:
            answers[i] = _with_note(answers[i], reason)
    if to_ask:
        _ask_catalog(
            lookup, drivers, to_ask, facts, fetcher, system_maker, tell,
            out_of_time, max(1.0, seconds - (clock() - began)), sleep,
            ms_catalog.SearchMemory(memory) if memory else None,
        )
        log.info("makers' sources: %.1f s", clock() - began)

    for i, driver in enumerate(drivers):
        note = support_note(driver)
        if (
            note
            and answers[i].candidate is None
            and not nvidia.card_chip(driver)
            and not intel.is_asked_about(driver)
        ):
            answers[i] = _with_note(answers[i], note)
    return lookup


def _with_note(answer: MakerAnswer, note: str) -> MakerAnswer:
    return MakerAnswer(
        candidate=answer.candidate,
        checked_by=answer.checked_by,
        notes=answer.notes + (note,),
    )


def _ask_catalog(
    lookup, drivers, to_ask, facts, fetcher, system_maker, tell,
    out_of_time, seconds_left, sleep, memory,
) -> None:
    label = SOURCE_LABELS[SOURCE_CATALOG]
    tell(f"Asking the {label}", 50, "")
    catalog = ms_catalog.Catalog(fetcher, sleep, memory)
    health = _CatalogHealth()

    def ask(i: int):
        if health.silent or out_of_time():
            raise TimeoutError
        try:
            offer = ms_catalog.find_driver(
                drivers[i],
                facts,
                catalog,
                system_maker=system_maker,
                out_of_time=lambda: health.silent or out_of_time(),
            )
        except ms_catalog.CatalogBusy:
            log.warning("the catalog asks to wait")
            health.asked_to_wait()
            raise TimeoutError from None
        except (FetchError, ValueError) as exc:
            log.warning(
                "catalog lookup failed: %s %s", exc, getattr(exc, "detail", "")
            )
            health.note(False)
            raise
        health.note(True)
        return offer

    waiting: queue.SimpleQueue = queue.SimpleQueue()
    answered: queue.SimpleQueue = queue.SimpleQueue()
    # Devices with a problem first, then the oldest drivers: if the
    # catalog stops answering, the ones that matter most are done.
    for i in sorted(
        to_ask,
        key=lambda i: (
            not ms_catalog.has_problem(drivers[i]),
            drivers[i].driver_date or date.min,
        ),
    ):
        waiting.put(i)

    def work() -> None:
        while True:
            try:
                i = waiting.get_nowait()
            except queue.Empty:
                return
            try:
                answered.put((i, True, ask(i)))
            except (FetchError, ValueError, TimeoutError):
                answered.put((i, False, None))
            except Exception:  # a thread's error is seen by nobody
                log.exception("catalog lookup broke")
                answered.put((i, False, None))

    # Daemon threads: a lookup that hangs must not keep Charon open.
    for number in range(min(_AT_ONCE, len(to_ask))):
        threading.Thread(
            target=work, name=f"catalog-{number}", daemon=True
        ).start()
    done = 0
    # A few seconds of grace: a request on its way may still land.
    deadline = time.monotonic() + seconds_left + 5
    try:
        for _ in to_ask:
            i, worked, offer = answered.get(
                timeout=max(0.0, deadline - time.monotonic())
            )
            if not worked:
                continue
            done += 1
            before = lookup.answers[i]
            lookup.answers[i] = MakerAnswer(
                candidate=offer,
                checked_by=before.checked_by + (SOURCE_CATALOG,),
                notes=before.notes,
            )
            tell(
                f"Asking the {label}: {done} of {len(to_ask)} devices",
                50 + 30 * done // len(to_ask),
                "",
            )
    except queue.Empty:
        log.warning("catalog: the time ran out")

    if memory is not None:
        memory.save()
    complete = done == len(to_ask)
    if complete:
        message = f"Looked up {done} devices."
    elif health.busy:
        message = (
            f"Microsoft allows only so many questions in a few minutes. "
            f"{done} of {len(to_ask)} devices were looked up. Scan again in "
            f"about five minutes for the rest."
        )
    elif done:
        message = (
            f"Not finished: {done} of {len(to_ask)} devices were looked up "
            f"before the time ran out or the connection failed."
        )
    else:
        message = f"The {label} didn't answer."
    lookup.statuses.append(
        _status(SOURCE_CATALOG, complete, message, partial=0 < done < len(to_ask))
    )
    tell(
        f"{label}: {message}",
        80,
        "answered" if complete else "no_answer",
    )
