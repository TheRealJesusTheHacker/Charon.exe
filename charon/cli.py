"""CHARON.EXE — command line.

``python -m charon scan`` prints the passenger manifest: every
installed driver, and whether Windows Update, NVIDIA or the Microsoft
Update Catalog offers a newer one. ``--json <path>`` exports the full
report. Scan is read-only.

``python -m charon download`` runs Phase 2 of the Crossing: a fresh
scan (or ``--from-report`` with an exported one), a download plan, a
revalidation against a search run moments before the fetch, then the
staging itself — into the Windows Update cache, or for the makers'
own packages into Charon's folder — recorded in the download ledger. **Nothing is installed.**

``python -m charon toll`` runs Phase 3 of the Crossing: it creates
a System Restore point and **verifies** it exists — Windows
silently skips a requested point when a recent one already exists,
so a requested toll is not a paid toll. The verified toll is
written to the same ledger.

``python -m charon apply`` runs Phase 4 of the Crossing: it takes
exactly what the download step staged, re-checks every update
against its source, presents the toll at the
gate — re-verified against the PC at that moment, never taken on
trust — and installs one driver at a time, checking the device
after each crossing. A restart is reported, never forced.

``python -m charon manifest`` runs Phase 6: it writes the
passenger manifest — the keepable record of every driver the
scan found, plus the crossing record from the ledger — to the
file named by ``--out``, as JSON or readable text. Making the
manifest changes nothing on the PC.

Every failure a user can hit is a designed state with a
plain-language message; technical detail goes to the log
(``--debug``), never to a traceback on screen.
"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .applog import start_log_file
from .apply import (
    EVENT_APPLY_COMPLETED,
    EVENT_APPLY_HELD,
    EVENT_CROSSING_COMPLETED,
    EVENT_CROSSING_STARTED,
    EVENT_REBOOT_REQUIRED,
    ApplyResult,
    apply_staged,
    load_staged_set,
    summarize_apply_results,
)
from .com_scope import run_in_com
from .download import (
    EVENT_BATCH_COMPLETED,
    EVENT_UPDATE_COMPLETED,
    EVENT_UPDATE_PROGRESS,
    EVENT_UPDATE_STARTED,
    DownloadPlan,
    ProgressEvent,
    StagedResult,
    append_run_to_ledger,
    batch_completed_event,
    build_download_plan,
    completed_event,
    default_ledger_path,
    load_ledger,
    revalidate_plan,
    stage_plan,
    summarize_results,
)
from .inventory import merge_inventories, normalize_update
from .manifest import (
    ManifestExportError,
    PassengerManifest,
    export_manifest,
)
from .maker_packages import PackageSeam
from .matching import add_maker_answer, find_unmatched_updates, match_devices
from .model import (
    SOURCE_LABELS,
    SOURCE_WINDOWS_UPDATE,
    STATUS_UPDATE_AVAILABLE,
    MakerAnswer,
    ScanReport,
    SourceStatus,
    format_date,
    status_words,
)
from .platform_inventory import InventoryUnavailable, collect_inventory
from .sources import ask_makers, memory_path
from .toll import (
    EVENT_TOLL_CHECKING,
    EVENT_TOLL_CREATING,
    EVENT_TOLL_VERIFYING,
    TollRecord,
    TollUnpaid,
    pay_toll,
)
from .wua import WuaUnavailable, search_driver_updates
from .wua_download import WuaDownloadUnavailable, download_updates
from .wua_install import WuaInstallUnavailable

log = logging.getLogger("charon.cli")

EXIT_OK = 0
EXIT_DESIGNED_FAILURE = 2

EVENT_SCAN_PROGRESS = "scan_progress"

#: A search that takes longer than this counts as no answer.
_WINDOWS_UPDATE_SECONDS = 300


def build_report(
    cim_entries: list[dict],
    pnputil_entries: list[dict],
    raw_updates: list[dict] | None,
    *,
    computer: str = "",
    sources: list[str] | None = None,
    warnings: list[str] | None = None,
    source_status: list[SourceStatus] | None = None,
    maker_answers: list[MakerAnswer] | None = None,
) -> ScanReport:
    """Pure assembly: raw sources → classified report.

    ``raw_updates=None`` means Windows Update could not be asked; the
    manifest still builds and every device says it was not checked.
    ``maker_answers`` holds one answer per driver, in the order of
    :func:`merge_inventories`.
    """
    drivers = merge_inventories(cim_entries, pnputil_entries)
    updates = [normalize_update(u) for u in (raw_updates or [])]
    # Windows Update looks at the whole PC, so its answer covers
    # every device on the list.
    checked_by = (SOURCE_WINDOWS_UPDATE,) if raw_updates is not None else ()
    devices = match_devices(drivers, updates, checked_by)
    if maker_answers is not None:
        devices = [
            add_maker_answer(device, answer)
            for device, answer in zip(devices, maker_answers, strict=True)
        ]
    # Every offered update is accounted for: named on a device by
    # the matching above, or carried here as offered-but-unmatched
    # (an update for a device the inventory never saw).
    unmatched = find_unmatched_updates(drivers, updates)
    all_warnings = list(warnings or [])
    if unmatched:
        n = len(unmatched)
        all_warnings.append(
            f"Windows Update offered {n} driver "
            f"update{'s' if n != 1 else ''} Charon could not tie "
            f"to a driver in the list — "
            f"{'they are' if n != 1 else 'it is'} shown in this "
            f"report, not hidden."
        )
    return ScanReport(
        generated_at=datetime.now().astimezone(),
        computer=computer,
        sources=list(sources or []),
        warnings=all_warnings,
        devices=devices,
        unmatched_updates=unmatched,
        source_status=list(source_status or []),
    )


class _WindowsUpdateSearch:
    """Windows Update's search on a thread of its own.

    It takes longer than everything else together, so it starts first.
    The thread opens and closes its own COM session and hands back
    plain data, never an update object.
    """

    def __init__(self, searcher):
        self.updates: list[dict] | None = None
        self.detail = ""
        self.seconds = 0.0
        self._thread = threading.Thread(
            target=self._run, args=(searcher,), daemon=True
        )
        self._thread.start()

    def _run(self, searcher) -> None:
        began = time.monotonic()
        try:
            self.updates = run_in_com(search_driver_updates, searcher)
        except WuaUnavailable as exc:
            self.detail = exc.detail or str(exc)
        except Exception as exc:  # a thread's error is seen by nobody
            self.detail = f"{type(exc).__name__}: {exc}"
        self.seconds = time.monotonic() - began

    def wait(self, seconds: float) -> None:
        self._thread.join(seconds)
        if self._thread.is_alive():
            self.detail = f"no answer after {seconds:.0f} s"


def run_scan(
    emit=None, *, runner=None, searcher=None, fetcher=None
) -> ScanReport:
    """Collect → normalize → match. Raises designed-failure errors.

    ``emit`` receives ``scan_progress`` events: a message, and a
    percentage where one is known.
    """

    def tell(message: str, percent: int | None, status: str = "") -> None:
        if emit is not None:
            emit(
                ProgressEvent(
                    kind=EVENT_SCAN_PROGRESS,
                    message=message,
                    percent=percent,
                    status=status,
                )
            )

    began = time.monotonic()
    tell("Reading the drivers on this PC", 0)
    windows_update = _WindowsUpdateSearch(searcher)
    result = collect_inventory(runner=runner)
    log.info("inventory: %.1f s", time.monotonic() - began)
    warnings: list[str] = []
    for err in result.errors:
        log.warning("inventory source did not answer: %s", err)
        warnings.append(
            "One of the two driver lists Windows keeps didn't answer, so "
            "Charon worked with the other."
        )

    # Windows Update is still searching; the makers' sources are asked
    # in the meantime.
    makers = ask_makers(
        merge_inventories(result.cim_entries, result.pnputil_entries),
        system_maker=str(result.system.get("SystemManufacturer") or ""),
        fetcher=fetcher,
        tell=tell,
        memory=memory_path(),
    )
    statuses = makers.statuses
    for status in statuses:
        if not status.answered:
            warnings.append(f"{status.label}: {status.message}")

    tell("Waiting for Windows Update. On a busy PC this takes minutes", 80)
    windows_update.wait(_WINDOWS_UPDATE_SECONDS)
    raw_updates = windows_update.updates
    label = SOURCE_LABELS[SOURCE_WINDOWS_UPDATE]
    if raw_updates is None:
        log.warning("Windows Update: no answer: %s", windows_update.detail)
        warnings.append(
            "Windows Update didn't answer. Charon never guesses, so a "
            "driver nobody answered for is shown as not checked. Scan again "
            "when the PC is less busy."
        )
        message = "Windows Update didn't answer"
    else:
        log.info(
            "Windows Update: %d offers, %.1f s",
            len(raw_updates),
            windows_update.seconds,
        )
        message = "Windows Update answered"
    statuses.insert(
        0,
        SourceStatus(
            id=SOURCE_WINDOWS_UPDATE,
            label=label,
            answered=raw_updates is not None,
            message=f"{message}.",
        ),
    )
    tell(message, 90, "answered" if raw_updates is not None else "no_answer")

    report = build_report(
        result.cim_entries,
        result.pnputil_entries,
        raw_updates,
        computer=socket.gethostname(),
        sources=result.sources
        + (["Windows Update driver search"] if raw_updates is not None else []),
        warnings=warnings,
        source_status=statuses,
        maker_answers=makers.answers,
    )
    log.info(
        "scan: %.1f s. %s", time.monotonic() - began, report.summary_line()
    )
    tell("The list is ready", 100)
    return report


def render_report(report: ScanReport) -> str:
    """The readable table a human gets on screen."""
    lines: list[str] = []
    lines.append("CHARON.EXE — driver scan (Phase 1: scan only, nothing changes)")
    if report.computer:
        lines.append(f"PC: {report.computer}")
    lines.append(f"When: {report.generated_at.strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"Sources: {', '.join(report.sources) or 'none'}")
    for status in report.source_status:
        answer = "answered" if status.answered else "NO COMPLETE ANSWER"
        lines.append(f"  {status.label}: {answer}. {status.message}".rstrip())
    lines.append("")
    lines.append(report.summary_line())
    for warning in report.warnings:
        lines.append(f"Note: {warning}")
    lines.append("")

    name_w = max([len("DEVICE")] + [len(d.driver.device_name) for d in report.devices])
    ver_w = max([len("INSTALLED")] + [len(d.driver.version or "—") for d in report.devices])
    header = (
        f"{'DEVICE':<{name_w}}  {'CLASS':<10}  {'INSTALLED':<{ver_w}}  "
        f"{'STATUS':<28}  AVAILABLE"
    )
    lines.append(header)
    lines.append("-" * len(header))
    for d in report.devices:
        available = "—"
        if d.update and d.status == STATUS_UPDATE_AVAILABLE:
            available = d.update.version or (
                f"dated {format_date(d.update.driver_date)}"
            )
        lines.append(
            f"{d.driver.device_name:<{name_w}}  "
            f"{(d.driver.device_class or '—'):<10}  "
            f"{(d.driver.version or '—'):<{ver_w}}  "
            f"{status_words(d).upper():<28}  {available}"
        )

    attention = [
        d for d in report.devices if d.status == STATUS_UPDATE_AVAILABLE
    ]
    if attention:
        lines.append("")
        lines.append("What this means:")
        for d in attention:
            caution = d.update.caution if d.update else ""
            lines.append(f"- {d.explanation} {caution}".rstrip())

    if report.unmatched_updates:
        lines.append("")
        lines.append(
            "Also offered by Windows Update, but not tied to a "
            "driver in the list above:"
        )
        for u in report.unmatched_updates:
            label = u.driver_model or u.title or "Unnamed driver update"
            offered = u.version or f"dated {format_date(u.driver_date)}"
            lines.append(
                f"- {label}: version {offered}, offered by "
                f"{u.provider or 'Windows Update'}. Windows Update "
                f"offers this driver, but Charon could not match "
                f"it to a device in the list — it is counted here, "
                f"not hidden."
            )
    lines.append("")
    lines.append(
        "Charon only looked. Nothing was downloaded, installed, or "
        "changed — the crossing comes later, and the toll is paid first."
    )
    lines.append(
        "Charon asks official sources only: Windows Update, the "
        "Microsoft Update Catalog, and NVIDIA and Intel for their own "
        "devices. Other makers may have newer drivers on their own pages."
    )
    return "\n".join(lines)


def _scan_command(args) -> int:
    try:
        report = run_scan()
    except InventoryUnavailable as exc:
        log.error("inventory unavailable: %s", exc.detail or exc)
        print(exc.user_message)
        return EXIT_DESIGNED_FAILURE

    print(render_report(report))
    if args.json:
        path = Path(args.json)
        try:
            path.write_text(
                json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            log.error("report export failed: %s", exc)
            print(
                f"\nThe scan worked, but Charon couldn't write the "
                f"report file to {path}. Check the path is right "
                f"and the folder is writable, then run the scan again."
            )
            return EXIT_DESIGNED_FAILURE
        print(f"\nFull report written to {path}")
    return EXIT_OK


# ----------------------------------------------------------------------
# Phase 2 — download staging
# ----------------------------------------------------------------------


def load_report(path) -> ScanReport:
    """Load an exported scan report for ``download --from-report``."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InventoryUnavailable(
            "Charon couldn't read that scan report file. Export a "
            "fresh one with: python -m charon scan --json <file>",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc
    if not isinstance(data, dict) or not isinstance(
        data.get("devices"), list
    ):
        raise InventoryUnavailable(
            "That file doesn't look like a Charon scan report. "
            "Export one with: python -m charon scan --json <file>",
            detail="missing or non-list 'devices' in report JSON",
        )
    return ScanReport.from_dict(data)


def run_download(
    report: ScanReport,
    selection: list[str] | None = None,
    *,
    searcher=None,
    downloader=None,
    packages=None,
    emit=None,
    ledger_path=None,
    source: str = "scan",
) -> tuple[list[StagedResult], Path]:
    """Plan → revalidate against a fresh search → stage → ledger.

    Raises the designed-failure errors (``WuaUnavailable`` /
    ``WuaDownloadUnavailable``) when Windows Update can't be reached
    and nothing else was chosen; per-driver failures come back as
    results, never as exceptions.
    """
    return run_in_com(
        _download_in_com,
        report,
        selection,
        searcher=searcher,
        downloader=downloader,
        packages=packages,
        emit=emit,
        ledger_path=ledger_path,
        source=source,
    )


def _download_in_com(
    report,
    selection,
    *,
    searcher,
    downloader,
    packages,
    emit,
    ledger_path,
    source,
) -> tuple[list[StagedResult], Path]:
    started = datetime.now(timezone.utc)
    path = Path(ledger_path) if ledger_path else default_ledger_path()
    emit = emit or (lambda event: None)
    plan = build_download_plan(report, selection)
    if plan.empty:
        return [], path

    by_windows, by_makers = [], []
    for entry in plan.entries:
        ours = entry.update.source == SOURCE_WINDOWS_UPDATE
        (by_windows if ours else by_makers).append(entry)

    found: list[StagedResult] = []
    if by_windows:
        try:
            found += _stage_windows_update(
                by_windows, searcher, downloader, emit
            )
        except (WuaUnavailable, WuaDownloadUnavailable) as exc:
            if not by_makers:
                raise
            log.warning("Windows Update download: %s", exc.detail or exc)
            for entry in by_windows:
                result = StagedResult(
                    entry=entry,
                    status="failed",
                    detail="Windows Update didn't answer when Charon checked "
                    "again, so this driver was not downloaded.",
                )
                emit(completed_event(result))
                found.append(result)
    if by_makers:
        found += (packages or PackageSeam(path)).stage(by_makers, emit)
    # Reported in the order of the plan.
    by_entry = {id(result.entry): result for result in found}
    results = [by_entry[id(entry)] for entry in plan.entries]
    emit(batch_completed_event(results))
    for result in results:
        log.info(
            "download %s: %s %s",
            result.entry.update.title,
            result.status,
            result.detail,
        )
    append_run_to_ledger(
        path,
        results,
        source=source,
        started_at=started,
        finished_at=datetime.now(timezone.utc),
    )
    return results, path


def _stage_windows_update(
    entries, searcher, downloader, emit
) -> list[StagedResult]:
    fresh_raw = search_driver_updates(searcher, keep_objects=True)
    resolved = revalidate_plan(DownloadPlan(entries=entries), fresh_raw)

    def fetch(objects, emit=None):
        return download_updates(objects, downloader=downloader, emit=emit)

    return stage_plan(resolved, fetch, emit=emit, finish=False)


def _render_event(event: ProgressEvent) -> str | None:
    """One transcript line per event; progress notes stay quiet
    unless a percentage is known."""
    if event.kind == EVENT_UPDATE_STARTED:
        return f"  Loading aboard: {event.device_name} — {event.title}"
    if event.kind == EVENT_UPDATE_PROGRESS:
        if event.percent is not None:
            return f"    …{event.title}: {event.percent}%"
        return None
    if event.kind == EVENT_UPDATE_COMPLETED:
        if event.status in ("succeeded", "succeeded_with_errors"):
            extra = (
                " (staged, with warnings from Windows Update)"
                if event.status == "succeeded_with_errors"
                else ""
            )
            return f"  Aboard: {event.device_name}{extra}"
        return f"  Not aboard: {event.device_name} — {event.message}"
    if event.kind == EVENT_BATCH_COMPLETED:
        return None  # the summary block speaks for the batch
    return None


def _download_command(args) -> int:
    if args.from_report:
        try:
            report = load_report(args.from_report)
        except InventoryUnavailable as exc:
            log.error("report load failed: %s", exc.detail or exc)
            print(exc.user_message)
            return EXIT_DESIGNED_FAILURE
        source = "report"
        print(
            "CHARON.EXE — download staging (Phase 2: nothing is installed)"
        )
        print(
            f"Scan report from {report.generated_at.strftime('%Y-%m-%d %H:%M')} "
            f"({report.computer or 'unknown PC'}): {report.summary_line()}"
        )
    else:
        try:
            report = run_scan()
        except InventoryUnavailable as exc:
            log.error("inventory unavailable: %s", exc.detail or exc)
            print(exc.user_message)
            return EXIT_DESIGNED_FAILURE
        source = "scan"
        print(
            "CHARON.EXE — download staging (Phase 2: nothing is installed)"
        )
        print(f"Fresh scan: {report.summary_line()}")

    plan = build_download_plan(report, args.only)
    for token in plan.not_found:
        print(f"Note: no outdated driver matched '{token}' — skipped.")
    for entry in plan.left_out:
        print(
            f"Note: {entry.device_name} was left out. {entry.update.caution} "
            f"To take it anyway, name it with --only."
        )
    if plan.empty:
        if args.only:
            print(
                "Nothing to download: none of the selected drivers "
                "has an update waiting."
            )
        elif not plan.left_out:
            print(
                "Nothing to download: nobody Charon asked offers a newer "
                "driver for this PC right now."
            )
        return EXIT_OK

    print(f"Download plan: {len(plan.entries)} driver(s) selected.")
    for entry in plan.entries:
        print(
            f"  - {entry.device_name}: version "
            f"{entry.update.version or 'unknown'} from "
            f"{entry.update.source_label}"
        )
    print("Checking the source once more before loading…")

    def emit(event: ProgressEvent) -> None:
        line = _render_event(event)
        if line:
            print(line)

    try:
        results, ledger = run_download(
            report,
            args.only,
            emit=emit,
            ledger_path=args.ledger,
            source=source,
        )
    except WuaUnavailable as exc:
        log.error("WUA unavailable at download time: %s", exc.detail or exc)
        print(
            "Windows Update didn't answer when Charon checked again, "
            "so nothing was downloaded. A download is never staged "
            "from a stale scan — try again in a few minutes."
        )
        return EXIT_DESIGNED_FAILURE
    except WuaDownloadUnavailable as exc:
        log.error("download unavailable: %s", exc.detail or exc)
        print(exc.user_message)
        return EXIT_DESIGNED_FAILURE
    except OSError as exc:
        # The remaining way a run can fail in the open is writing
        # its records (the ledger) — a full disk or a folder Charon
        # can't write to. Designed failure, not a traceback; and
        # still nothing was installed.
        log.error("download run records failed: %s", exc)
        print(
            "Charon couldn't finish writing its download records, "
            "so this run counts as not completed. Nothing was "
            "installed — check the disk has room and try again."
        )
        return EXIT_DESIGNED_FAILURE

    print("")
    print(summarize_results(results))
    for result in results:
        if result.status == "no_longer_available":
            print(f"Note: {result.detail}")
    print(f"Download ledger updated: {ledger}")
    return EXIT_OK


# ----------------------------------------------------------------------
# Phase 3 — the toll
# ----------------------------------------------------------------------


def _render_toll_event(event: ProgressEvent) -> str | None:
    """One transcript line per toll beat; the paid/unpaid verdicts
    speak for themselves in the receipt and the refusal."""
    if event.kind in (
        EVENT_TOLL_CHECKING,
        EVENT_TOLL_CREATING,
        EVENT_TOLL_VERIFYING,
    ):
        return event.message or None
    return None


def _toll_command(args) -> int:
    print(
        "CHARON.EXE — the toll (Phase 3: a restore point, created "
        "and verified)"
    )

    def emit(event: ProgressEvent) -> None:
        line = _render_toll_event(event)
        if line:
            print(line)

    try:
        record = pay_toll(emit=emit, ledger_path=args.ledger)
    except TollUnpaid as exc:
        log.error("toll unpaid: %s", exc.detail or exc.user_message)
        print(exc.user_message)
        if exc.next_step:
            print(exc.next_step)
        return EXIT_DESIGNED_FAILURE

    created_local = record.created_at.astimezone().strftime(
        "%Y-%m-%d %H:%M %Z"
    )
    print(
        f"Toll paid — restore point #{record.sequence_number} "
        f"created at {created_local}, verified ✓"
    )
    path = Path(args.ledger) if args.ledger else default_ledger_path()
    print(f"Recorded in the ledger: {path}")
    print(
        "The ferry may cross — nothing has been applied; the apply "
        "step only ever runs behind this verified toll."
    )
    return EXIT_OK


# ----------------------------------------------------------------------
# Phase 4 — the crossing (apply)
# ----------------------------------------------------------------------


def run_apply(
    *,
    toll_backend=None,
    searcher=None,
    installer=None,
    packages=None,
    verify=None,
    emit=None,
    ledger_path=None,
    only: list[str] | None = None,
) -> tuple[list[ApplyResult], TollRecord | None, Path]:
    """Gate → revalidate → cross one at a time → ledger.

    Thin composition over :func:`charon.apply.apply_staged`, shaped
    like :func:`run_download` so the CLI and the Phase 5 UI drive
    the same pipeline. ``only`` limits the crossing to these
    ``StagedEntry.identity`` values; ``None`` means everything that is
    staged. Raises the designed failures (``TollUnpaid``,
    ``WuaUnavailable``, ``WuaInstallUnavailable``); per-driver outcomes
    come back as results.
    """
    return run_in_com(
        _apply_in_com,
        toll_backend=toll_backend,
        searcher=searcher,
        installer=installer,
        packages=packages,
        verify=verify,
        emit=emit,
        ledger_path=ledger_path,
        only=only,
    )


def _apply_in_com(
    *, ledger_path, **options
) -> tuple[list[ApplyResult], TollRecord | None, Path]:
    results, toll_record = apply_staged(ledger_path, **options)
    for result in results:
        log.info(
            "install %s %s: %s %s",
            result.entry.update_title,
            result.entry.update_version,
            result.status,
            result.detail,
        )
    path = Path(ledger_path) if ledger_path else default_ledger_path()
    return results, toll_record, path


def _render_apply_event(event: ProgressEvent) -> str | None:
    if event.kind == EVENT_CROSSING_STARTED:
        return f"  Crossing: {event.device_name} — {event.title}"
    if event.kind == EVENT_CROSSING_COMPLETED:
        if event.status in ("succeeded", "succeeded_with_errors"):
            extra = (
                " (across, with warnings from Windows Update)"
                if event.status == "succeeded_with_errors"
                else ""
            )
            return f"  Across: {event.device_name}{extra}"
        return f"  Not across: {event.device_name} — {event.message}"
    if event.kind in (EVENT_APPLY_HELD, EVENT_REBOOT_REQUIRED):
        return f"  {event.message}" if event.message else None
    if event.kind == EVENT_APPLY_COMPLETED:
        return None  # the summary block speaks for the batch
    return None


def _apply_command(args) -> int:
    print(
        "CHARON.EXE — the crossing (Phase 4: staged updates, "
        "applied behind the toll)"
    )

    def emit(event: ProgressEvent) -> None:
        line = _render_apply_event(event)
        if line:
            print(line)

    # Said before anything is installed: the list can hold drivers that
    # were downloaded days ago.
    waiting = load_staged_set(
        load_ledger(Path(args.ledger) if args.ledger else default_ledger_path())
    )
    if waiting:
        print(f"Waiting to cross: {len(waiting)} driver(s).")
        for entry in waiting:
            print(
                f"  - {entry.device_name}: version "
                f"{entry.update_version or 'unknown'} from "
                f"{entry.source_label}"
            )

    try:
        results, toll_record, ledger = run_apply(
            emit=emit, ledger_path=args.ledger
        )
    except TollUnpaid as exc:
        log.error("apply refused at the gate: %s", exc.detail or exc.user_message)
        print(exc.user_message)
        if exc.next_step:
            print(exc.next_step)
        return EXIT_DESIGNED_FAILURE
    except WuaUnavailable as exc:
        log.error("apply revalidation unavailable: %s", exc.detail or exc)
        print(
            "Windows Update didn't answer when Charon checked the "
            "staged drivers again, so nothing was installed. An "
            "update is never applied from a stale check — try "
            "again in a few minutes."
        )
        return EXIT_DESIGNED_FAILURE
    except WuaInstallUnavailable as exc:
        log.error("apply unavailable: %s", exc.detail or exc)
        print(exc.user_message)
        return EXIT_DESIGNED_FAILURE
    except OSError as exc:
        log.error("apply run records failed: %s", exc)
        print(
            "Charon couldn't finish writing its apply records, so "
            "this run counts as not completed. Check the disk has "
            "room and run Charon again — the toll gate will be "
            "checked fresh, as always."
        )
        return EXIT_DESIGNED_FAILURE

    if not results:
        print(
            "Nothing to apply: no downloaded drivers are waiting. "
            "Run the download step first — the ferry only carries "
            "what's aboard."
        )
        return EXIT_OK

    print("")
    print(summarize_apply_results(results, toll_record))
    for result in results:
        if not result.applied and result.detail:
            print(f"Note: {result.entry.device_name} — {result.detail}")
    print(f"Apply record written to the ledger: {ledger}")
    return EXIT_OK


# ----------------------------------------------------------------------
# Phase 6 — the passenger manifest (a record to keep)
# ----------------------------------------------------------------------


def run_manifest(
    report: ScanReport,
    out_path,
    *,
    fmt: str = "json",
    ledger_path=None,
) -> tuple[PassengerManifest, Path]:
    """Build the keepable manifest for ``report`` and write it.

    Thin composition over :func:`charon.manifest.export_manifest`,
    shaped like :func:`run_download` so the CLI and the window
    drive the same export. Raises :class:`ManifestExportError`
    when the file can't be written — a designed failure, and no
    partial file is left behind.
    """
    path = Path(out_path)
    manifest = export_manifest(
        report, path, fmt=fmt, ledger_path=ledger_path
    )
    return manifest, path


def _manifest_command(args) -> int:
    if not args.out:
        print(
            "Tell Charon where to save the passenger manifest: "
            "python -m charon manifest --out <file>"
        )
        return EXIT_DESIGNED_FAILURE
    if args.from_report:
        try:
            report = load_report(args.from_report)
        except InventoryUnavailable as exc:
            log.error("report load failed: %s", exc.detail or exc)
            print(exc.user_message)
            return EXIT_DESIGNED_FAILURE
    else:
        try:
            report = run_scan()
        except InventoryUnavailable as exc:
            log.error("inventory unavailable: %s", exc.detail or exc)
            print(exc.user_message)
            return EXIT_DESIGNED_FAILURE

    try:
        manifest, path = run_manifest(
            report,
            args.out,
            fmt=args.format,
            ledger_path=args.ledger,
        )
    except ManifestExportError as exc:
        log.error("manifest export failed: %s", exc.detail or exc)
        print(exc.user_message)
        return EXIT_DESIGNED_FAILURE

    print(
        "CHARON.EXE — passenger manifest (Phase 6: a record to "
        "keep; nothing on this PC was changed)"
    )
    print(report.summary_line())
    if not manifest.complete or not manifest.crossing["complete"]:
        print(
            "Note: this manifest is marked not complete — see the "
            "warnings written into the file itself."
        )
    print(f"Passenger manifest written to {path}")
    return EXIT_OK


# ----------------------------------------------------------------------
# Phase 5 — the window
# ----------------------------------------------------------------------


def _gui_command(args) -> int:
    """Launch the HUD. The import is deliberately lazy: the engine
    commands must work on a PC (or a test box) with no Qt at all,
    and a missing GUI library is a designed message, not a crash."""
    try:
        from .gui import main as gui_main
    except ImportError as exc:
        log.error("GUI unavailable: %s", exc)
        print(
            "Charon's window needs the PySide6 interface library, "
            "which isn't installed on this PC. The commands still "
            "work: scan, download, toll, and apply run the same "
            "crossing from here."
        )
        return EXIT_DESIGNED_FAILURE
    return gui_main()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="charon",
        description="CHARON.EXE — Sentinel Safeguard driver updater. "
        "Scan, download (staged only), the toll (a restore point, "
        "created and verified), then apply — one driver at a time, "
        "behind the gate. Nobody crosses without paying it. The "
        "manifest command writes the keepable record of it all.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--debug",
        action="store_true",
        help="show technical detail in the log output",
    )
    sub = parser.add_subparsers(dest="command")
    scan = sub.add_parser(
        "scan", help="list installed drivers and flag outdated ones"
    )
    scan.add_argument(
        "--json",
        metavar="PATH",
        help="also write the full report as JSON to PATH",
    )
    download = sub.add_parser(
        "download",
        help="download outdated drivers and stage them (installs nothing)",
    )
    download.add_argument(
        "--from-report",
        metavar="PATH",
        help="stage from an exported scan report instead of scanning now "
        "(every driver is still re-checked with its source first)",
    )
    download.add_argument(
        "--only",
        metavar="DEVICE",
        action="append",
        default=None,
        help="download only this device's driver (by device ID or name); "
        "repeat for several",
    )
    download.add_argument(
        "--ledger",
        metavar="PATH",
        help="download ledger location (default: Charon's app-state folder)",
    )
    toll = sub.add_parser(
        "toll",
        help="pay the toll: create a System Restore point and verify "
        "it exists (applies nothing)",
    )
    toll.add_argument(
        "--ledger",
        metavar="PATH",
        help="ledger location (default: Charon's app-state folder)",
    )
    apply_parser = sub.add_parser(
        "apply",
        help="apply the downloaded drivers, one at a time, behind "
        "the verified toll (the crossing)",
    )
    apply_parser.add_argument(
        "--ledger",
        metavar="PATH",
        help="ledger location (default: Charon's app-state folder)",
    )
    manifest = sub.add_parser(
        "manifest",
        help="write the passenger manifest — the keepable record "
        "of this PC's drivers and Charon's crossings — to a file",
    )
    manifest.add_argument(
        "--out",
        metavar="PATH",
        help="where to write the manifest file",
    )
    manifest.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="json (the full record) or text (the readable document); "
        "default: json",
    )
    manifest.add_argument(
        "--from-report",
        metavar="PATH",
        help="build the manifest from an exported scan report instead "
        "of scanning now",
    )
    manifest.add_argument(
        "--ledger",
        metavar="PATH",
        help="ledger location for the crossing record (default: "
        "Charon's app-state folder)",
    )
    sub.add_parser(
        "gui",
        help="open Charon's window — the whole crossing as one "
        "guided journey (scan, download, toll, apply)",
    )
    for stream in (sys.stdout, sys.stderr):
        # An old console or a redirected file cannot show every sign;
        # a question mark is better than a crash halfway.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser.parse_args(argv)

    # Its own level, because the log file wants more than the screen.
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if args.debug else logging.WARNING)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        handlers=[console],
    )
    if args.command:
        start_log_file()
        log.info("Charon %s: %s", __version__, args.command)

    if args.command == "scan":
        return _scan_command(args)
    if args.command == "download":
        return _download_command(args)
    if args.command == "toll":
        return _toll_command(args)
    if args.command == "apply":
        return _apply_command(args)
    if args.command == "manifest":
        return _manifest_command(args)
    if args.command == "gui":
        return _gui_command(args)
    parser.print_help()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
