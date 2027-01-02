"""CHARON.EXE — the apply engine: pure logic for the crossing.

Phase 4 of the Crossing: Apply. Everything before this module was
preparation — the scan (Phase 1) listed the passengers, the
download (Phase 2) brought them aboard, the toll (Phase 3) proved
the way back exists. This module drives the two install seams —
``wua_install`` for Windows Update, ``maker_packages`` for packages
from the maker's own sources — and keeps the apply record in the same
ledger.

The order is enforced here, by construction, not by politeness:

1. **The staged set comes from the ledger** — exactly what Phase 2
   staged, minus what was applied since. ``only`` narrows it to the
   drivers a person chose. Nothing else can be applied; there is no
   other source of candidates.
2. **Administrator rights are confirmed** with the toll seam's probe
   — installing drivers is administrator work.
3. **A fresh search re-validates every staged update** moments
   before the crossing (Phase 2's revalidation discipline, applied
   again): an update Windows Update no longer offers — withdrawn,
   replaced, superseded — is marked ``no_longer_available`` and
   skipped, and *nothing is installed in its place*. A swapped
   staged set is caught here, never crossed on. A package from a
   maker's own source is checked again from scratch instead: its
   signature, its content, and that it fits this device.
4. **THE GATE, FRESH.** Only then — with installs about to begin —
   :func:`charon.toll.require_paid_toll` re-verifies the toll
   against the live PC. Not a cached "paid" flag from earlier in
   the session: the gate enumerates the PC's restore points at
   apply time and the record must still prove out. This is the
   design answer to the gate→apply gap the Phase 3 audit recorded:
   the check and the crossing are one breath apart, and the gate
   runs inside it.
5. **One crossing at a time — and the gate is re-proved before
   each one.** Each update installs alone, and immediately before
   each install the toll is verified again against the live PC:
   a crossing can take minutes per driver, and a restore point
   pruned or replaced inside that window (Windows itself prunes
   the oldest points when disk space runs short) closes the
   crossing from that driver on — it and everything behind it
   are recorded held back, never installed on a way back that
   can no longer be proved. After each install, the device is
   checked (still reporting in? carrying the new version? no
   longer offered as not-installed?). A driver whose install
   fails — or whose device doesn't come up healthy — **stops
   the line**: the remaining drivers are recorded as held back,
   not attempted. The way back (the toll's restore point) is
   named in the summary.

Further laws of the crossing:

- An update whose license terms Phase 2 did not record as accepted
  is never installed — it is recorded ``eula_not_accepted`` and
  reported. Paperwork first, always.
- A restart Windows Update asks for is **reported, never forced**.
  No code path here can restart a PC.
- Every verdict lands in the ledger through the same locked,
  atomic writer the download and toll records use — per update,
  never as a blanket claim.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .download import (
    EVENT_UPDATE_PROGRESS,
    LEDGER_FORMAT_VERSION,
    ProgressEvent,
    RESULT_NO_LONGER_AVAILABLE,
    STAGED_STATUSES,
    _atomic_write_ledger,
    _iso,
    _ledger_lock,
    _same_update,
    _utc_now,
    default_ledger_path,
    load_ledger,
)
from .inventory import merge_inventories, normalize_update
from .model import (
    SOURCE_LABELS,
    SOURCE_NVIDIA,
    SOURCE_WINDOWS_UPDATE,
    UpdateCandidate,
    compare_versions,
    nvidia_version,
)
from .platform_inventory import InventoryUnavailable, collect_inventory
from .package_checks import PackageRefused
from .toll import (
    TollAdminRequired,
    TollBackendError,
    TollRecord,
    TollUnpaid,
    _ADMIN_MESSAGE,
    _ADMIN_NEXT_STEP,
    _default_backend,
    require_paid_toll,
)
from .wua import WuaUnavailable, search_driver_updates
from .wua_install import (
    WuaInstallUnavailable,
    install_update,
    update_is_downloaded,
    update_requires_eula,
)

log = logging.getLogger("charon.apply")

# ----------------------------------------------------------------------
# Result vocabulary (the apply ledger's)
# ----------------------------------------------------------------------

RESULT_SUCCEEDED = "succeeded"
RESULT_SUCCEEDED_WITH_ERRORS = "succeeded_with_errors"
RESULT_FAILED = "failed"
RESULT_ABORTED = "aborted"
RESULT_SKIPPED = "skipped"
RESULT_EULA_NOT_ACCEPTED = "eula_not_accepted"

#: Statuses that mean the driver genuinely crossed.
APPLIED_STATUSES = frozenset({RESULT_SUCCEEDED, RESULT_SUCCEEDED_WITH_ERRORS})

APPLY_STATUSES = APPLIED_STATUSES | {
    RESULT_FAILED,
    RESULT_ABORTED,
    RESULT_SKIPPED,
    RESULT_EULA_NOT_ACCEPTED,
    RESULT_NO_LONGER_AVAILABLE,
}

# ----------------------------------------------------------------------
# Progress events (Phase 5's animated UI consumes these)
# ----------------------------------------------------------------------

EVENT_CROSSING_STARTED = "crossing_started"
EVENT_CROSSING_COMPLETED = "crossing_completed"
EVENT_APPLY_HELD = "apply_held"
EVENT_REBOOT_REQUIRED = "reboot_required"
EVENT_APPLY_COMPLETED = "apply_completed"

EmitFn = Callable[[ProgressEvent], None]

# A device check: given the group's staged entries and the update
# that just crossed, answer (healthy, note). Injected so tests
# never touch a real inventory; the default is below.
VerifyFn = Callable[["list[StagedEntry]", UpdateCandidate], "tuple[bool, str]"]


def _noop_emit(event: ProgressEvent) -> None:
    pass


# ----------------------------------------------------------------------
# The staged set (from the ledger — the only source of candidates)
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class StagedEntry:
    """One staged driver, as the download ledger recorded it."""

    device_id: str
    device_name: str
    update_title: str
    update_version: str
    eula_accepted: bool = False
    source: str = SOURCE_WINDOWS_UPDATE
    update_id: str = ""
    address: str = ""
    sha256: str = ""
    signer: str = ""
    # The ids of this device the package was offered for.
    hardware_ids: tuple[str, ...] = ()

    @property
    def source_label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)

    @property
    def identity(self) -> str:
        """Stable identity across download and apply records."""
        device = (self.device_id or self.device_name).strip().lower()
        return (
            f"{device}|{self.update_title.strip().lower()}|"
            f"{self.update_version or ''}"
        )

    @property
    def group_key(self) -> str:
        """Updates are crossed once per distinct update, however
        many devices ride on the same driver package. Makers reuse
        title and version for different hardware, so the update's own
        id decides where there is one."""
        if self.update_id:
            return f"{self.source}|{self.update_id.lower()}|{self.update_version}"
        return (
            f"{self.update_title.strip().lower()}|{self.update_version or ''}"
        )


def _text(row: dict, name: str) -> str:
    return str(row.get(name) or "")


def _staged_from_row(row) -> StagedEntry | None:
    if not isinstance(row, dict):
        return None
    # A non-string result (a hand-edited or corrupted ledger) is
    # simply not a staged row — and an unhashable one must not be
    # allowed to crash the membership test itself.
    if not isinstance(row.get("result"), str):
        return None
    if row.get("result") not in STAGED_STATUSES:
        return None
    ids = row.get("hardware_ids")
    return StagedEntry(
        device_id=_text(row, "device_id"),
        device_name=_text(row, "device_name"),
        update_title=_text(row, "update_title"),
        update_version=_text(row, "update_version"),
        # Only a real JSON true counts as acceptance — a string
        # like "false" must never read as accepted paperwork.
        eula_accepted=row.get("eula_accepted") is True,
        source=_text(row, "source") or SOURCE_WINDOWS_UPDATE,
        update_id=_text(row, "update_id"),
        address=_text(row, "address"),
        sha256=_text(row, "sha256"),
        signer=_text(row, "signer"),
        hardware_ids=tuple(str(i) for i in ids)
        if isinstance(ids, list)
        else (),
    )


def _rows(ledger: dict, runs_name: str):
    """Every readable row of these runs, with the time it was written."""
    runs = ledger.get(runs_name)
    for run in runs if isinstance(runs, list) else []:
        entries = run.get("entries") if isinstance(run, dict) else None
        for row in entries if isinstance(entries, list) else []:
            if isinstance(row, dict):
                moment = (
                    row.get("downloaded_at")
                    or row.get("applied_at")
                    or run.get("finished_at")
                )
                yield row, _moment(moment)


def _moment(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def load_staged_set(ledger: dict) -> list[StagedEntry]:
    """What Phase 2 staged and no crossing has applied since.

    Later stagings refresh earlier ones for the same driver, and for
    one device the latest staging is the only one: installing last
    week's driver over this week's would be a step back. A crossing
    takes a driver off the list only when it came after the staging,
    so a driver that was undone with System Restore and downloaded
    again can cross again.
    """
    staged: dict[str, tuple[StagedEntry, datetime | None]] = {}
    for row, moment in _rows(ledger, "runs"):
        entry = _staged_from_row(row)
        if entry is None:
            continue
        if entry.device_id:
            for key, (earlier, _) in list(staged.items()):
                if earlier.device_id.lower() == entry.device_id.lower():
                    del staged[key]
        staged[entry.identity] = (entry, moment)
    for row, moment in _rows(ledger, "apply_runs"):
        if not isinstance(row.get("result"), str):
            continue
        if row.get("result") not in APPLIED_STATUSES:
            continue
        key = StagedEntry(
            device_id=_text(row, "device_id"),
            device_name=_text(row, "device_name"),
            update_title=_text(row, "update_title"),
            update_version=_text(row, "update_version"),
        ).identity
        if key not in staged:
            continue
        staged_at = staged[key][1]
        # Without both times nobody knows which came first. Not
        # installing twice is the safer reading.
        if staged_at is None or moment is None or moment >= staged_at:
            del staged[key]
    return [entry for entry, _ in staged.values()]


# ----------------------------------------------------------------------
# Results
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ApplyResult:
    """The final word on one staged driver for this crossing."""

    entry: StagedEntry
    status: str  # an APPLY_STATUSES member
    detail: str = ""
    reboot_required: bool = False
    result_code: int | None = None
    hresult: int | None = None

    @property
    def applied(self) -> bool:
        return self.status in APPLIED_STATUSES


# ----------------------------------------------------------------------
# The device check (default verification after a crossing)
# ----------------------------------------------------------------------


#: Said when a driver only takes over at the next start of Windows.
_AFTER_RESTART = (
    "Windows finishes this driver at the next restart, so Charon could "
    "not check the device yet."
)
#: Device Manager: "this device cannot work properly until you restart".
_NEEDS_RESTART = 14


def _find_device(drivers, entry: StagedEntry):
    """The staged device in a fresh list: by its id, and by name only
    when no id was recorded. Many devices share a name; judging one by
    a namesake would be a guess."""
    for driver in drivers:
        if entry.device_id:
            if driver.device_id.lower() == entry.device_id.lower():
                return driver
        elif driver.device_name == entry.device_name:
            return driver
    return None


def _default_verify(searcher, runner) -> VerifyFn:
    """Build the standard post-crossing device check.

    Healthy means all of it, for every device that rode on the
    package: Windows Update no longer offers its update as
    not-installed (the install landed), the device still appears in
    the PC's driver list without a problem, and — where versions can
    be compared — it reports the new version. Anything Charon cannot
    confirm counts as NOT healthy: after a crossing, an unanswered
    question stops the line just as a bad answer does.
    """

    def verify(entries: list[StagedEntry], candidate: UpdateCandidate):
        if candidate.source == SOURCE_WINDOWS_UPDATE:
            try:
                fresh_raw = search_driver_updates(searcher, keep_objects=False)
            except WuaUnavailable:
                return (
                    False,
                    "Charon couldn't ask Windows Update to confirm the "
                    "install.",
                )
            plan_view = UpdateCandidate(
                title=candidate.title,
                version=candidate.version,
                update_id=candidate.update_id,
            )
            for raw in fresh_raw:
                if _same_update(plan_view, normalize_update(raw)):
                    return (
                        False,
                        "Windows Update still offers this driver as not "
                        "installed, so the install did not land.",
                    )
        try:
            collected = collect_inventory(runner=runner)
        except InventoryUnavailable:
            return (
                False,
                "Charon couldn't read this PC's driver list to "
                "confirm the device is healthy.",
            )
        drivers = merge_inventories(
            collected.cim_entries, collected.pnputil_entries
        )
        for entry in entries:
            device = _find_device(drivers, entry)
            if device is None:
                return (
                    False,
                    f"the {entry.device_name} no longer appears in this "
                    f"PC's driver list.",
                )
            if device.problem_code == _NEEDS_RESTART:
                continue
            if device.problem_code:
                return (
                    False,
                    f"Windows reports a problem with the "
                    f"{entry.device_name} (code {device.problem_code}).",
                )
            reported = device.version
            if candidate.source == SOURCE_NVIDIA:
                reported = nvidia_version(reported)
            order = compare_versions(reported, candidate.version)
            if order is not None and order < 0:
                return (
                    False,
                    f"the {entry.device_name} still reports the "
                    f"older driver version {reported}.",
                )
        return True, ""

    return verify


# ----------------------------------------------------------------------
# The crossing
# ----------------------------------------------------------------------


_HELD_MESSAGE = (
    "The ferry is holding position — the remaining drivers were not "
    "attempted."
)


def apply_staged(
    ledger_path: Path | None = None,
    *,
    toll_backend=None,
    searcher=None,
    installer=None,
    packages=None,
    verify: VerifyFn | None = None,
    inventory_runner=None,
    emit: EmitFn | None = None,
    record: TollRecord | None = None,
    only: list[str] | None = None,
) -> tuple[list[ApplyResult], TollRecord | None]:
    """Apply what Phase 2 staged, behind the toll gate.

    ``only`` holds :attr:`StagedEntry.identity` values and limits the
    crossing to them; ``None`` means everything that is staged.

    Returns ``(results, toll_record)`` — one result per staged
    driver, in manifest order, and the toll the gate verified.
    ``results`` is empty when nothing is staged. Raises the
    designed failures: :class:`TollUnpaid` (the gate — including
    :class:`TollAdminRequired`), :class:`WuaUnavailable` (the
    fresh search couldn't run and nothing else was staged),
    :class:`WuaInstallUnavailable` (an install couldn't begin; the
    partial truth is already in the ledger by then).
    """
    emit = emit or _noop_emit
    path = Path(ledger_path) if ledger_path else default_ledger_path()
    started = _utc_now()
    staged = load_staged_set(load_ledger(path))
    if only is not None:
        chosen = set(only)
        staged = [e for e in staged if e.identity in chosen]
    if not staged:
        return [], None

    backend = toll_backend if toll_backend is not None else _default_backend()

    # Precondition: administrator rights (the toll seam's probe is
    # the package's one elevation check).
    try:
        probe = backend.probe()
    except TollBackendError as exc:
        raise TollUnpaid(
            "Charon couldn't check this PC's settings, so the "
            "crossing stays closed.",
            detail=exc.detail,
        ) from exc
    if not probe.is_admin:
        raise TollAdminRequired(
            _ADMIN_MESSAGE,
            detail="backend probe reports the process is not elevated",
            next_step=_ADMIN_NEXT_STEP,
        )

    # Revalidation: a fresh search, run moments before the crossing.
    fresh: list[tuple[UpdateCandidate, Any]] | None = []
    if any(e.source == SOURCE_WINDOWS_UPDATE for e in staged):
        try:
            fresh = [
                (normalize_update(raw), raw.get("com_update"))
                for raw in search_driver_updates(searcher, keep_objects=True)
            ]
        except WuaUnavailable as exc:
            if all(e.source == SOURCE_WINDOWS_UPDATE for e in staged):
                raise
            log.warning("Windows Update: no answer: %s", exc.detail or exc)
            fresh = None  # the makers' packages can still cross
    if packages is None:
        from .maker_packages import PackageSeam

        packages = PackageSeam(path)

    # THE GATE — fresh, here, with installs about to begin. The
    # record from an earlier step is never taken on trust: the gate
    # enumerates this PC's restore points now and the toll must
    # still prove out, or the ferry doesn't move.
    toll_record = require_paid_toll(
        backend, ledger_path=path, record=record
    )

    if verify is None:
        verify = _default_verify(searcher, inventory_runner)

    # Group by update: one crossing per distinct update, however
    # many devices ride on the same package (mirroring Phase 2's
    # documented shared-download design).
    groups: dict[str, list[StagedEntry]] = {}
    for entry in staged:
        groups.setdefault(entry.group_key, []).append(entry)

    results: dict[str, ApplyResult] = {}
    held_from: str | None = None  # device whose crossing stopped the line

    def settle(entries, status, detail="", **fields):
        """The final word on these devices: recorded, and told once
        per device."""
        for entry in entries:
            results[entry.identity] = ApplyResult(
                entry=entry, status=status, detail=detail, **fields
            )
            emit(
                ProgressEvent(
                    kind=EVENT_CROSSING_COMPLETED,
                    device_name=entry.device_name,
                    title=entry.update_title,
                    status=status,
                    message=detail,
                    device_id=entry.device_id,
                )
            )

    def hold(entry, message=_HELD_MESSAGE):
        nonlocal held_from
        held_from = entry.device_name
        emit(
            ProgressEvent(
                kind=EVENT_APPLY_HELD,
                device_name=entry.device_name,
                title=entry.update_title,
                status="held",
                message=message,
                device_id=entry.device_id,
            )
        )

    def cross(entries, candidate, install):
        """One install, with the gate directly before it and the
        device check directly after it."""
        first = entries[0]
        # THE GATE, AGAIN — the toll is re-proved before every
        # single crossing, not only once when the run began. A
        # crossing can take minutes per driver, and a restore
        # point can vanish inside that window: Windows itself
        # prunes the oldest points when disk space runs short.
        # If the point can no longer be proved, the line stops:
        # this driver and everything behind it are held, and what
        # already crossed keeps its record.
        try:
            require_paid_toll(backend, ledger_path=path, record=toll_record)
        except TollUnpaid:
            settle(
                entries,
                RESULT_SKIPPED,
                detail=(
                    "Held back: before installing this driver, "
                    "Charon checked the toll again, and the "
                    "restore point could no longer be confirmed "
                    "on this PC — it may have been removed or "
                    "replaced since the crossing began. Nothing "
                    "more was installed. Pay the toll again to "
                    "make a fresh restore point, then cross."
                ),
            )
            hold(
                first,
                "The ferry is holding position — the restore point could "
                "no longer be confirmed, so the remaining drivers were "
                "not attempted.",
            )
            return

        for entry in entries:
            emit(
                ProgressEvent(
                    kind=EVENT_CROSSING_STARTED,
                    device_name=entry.device_name,
                    title=entry.update_title,
                    device_id=entry.device_id,
                )
            )

        def emit_for_each(event: ProgressEvent) -> None:
            # An install seam knows the package, not the devices.
            if event.kind != EVENT_UPDATE_PROGRESS:
                emit(event)
                return
            for entry in entries:
                emit(
                    replace(
                        event,
                        device_name=entry.device_name,
                        device_id=entry.device_id,
                    )
                )

        outcome = install(emit_for_each)
        fields = {
            "reboot_required": outcome.reboot_required,
            "result_code": outcome.result_code,
            "hresult": outcome.hresult,
        }
        if outcome.status not in APPLIED_STATUSES:
            settle(entries, outcome.status, outcome.detail, **fields)
            hold(first)
            return
        healthy, note = verify(entries, candidate)
        if healthy:
            settle(entries, outcome.status, outcome.detail, **fields)
        elif outcome.reboot_required:
            # The old driver keeps running until Windows restarts, so
            # the check cannot pass yet. That is no failure.
            log.info("device check waits for a restart: %s", note)
            settle(
                entries,
                outcome.status,
                f"{outcome.detail} {_AFTER_RESTART}".strip(),
                **fields,
            )
        else:
            settle(
                entries,
                RESULT_FAILED,
                detail=(
                    "The driver was installed, but the "
                    f"device check failed — {note} Charon "
                    "stopped the line here; the restore "
                    "point from the toll is the way back."
                ),
                **fields,
            )
            hold(first)

    def cross_windows_update(entries):
        first = entries[0]
        if fresh is None:
            settle(
                entries,
                RESULT_SKIPPED,
                detail=(
                    "Windows Update didn't answer when Charon checked this "
                    "driver again, so it was not installed. Try again in a "
                    "few minutes."
                ),
            )
            return
        plan_view = UpdateCandidate(
            title=first.update_title,
            version=first.update_version,
            update_id=first.update_id,
        )
        hit = next(
            (
                (cand, obj)
                for cand, obj in fresh
                if _same_update(plan_view, cand)
            ),
            None,
        )
        if hit is None:
            settle(
                entries,
                RESULT_NO_LONGER_AVAILABLE,
                detail=(
                    f"Windows Update no longer offers version "
                    f"{first.update_version or 'unknown'} of the "
                    f"{first.device_name} driver. It may have "
                    f"been withdrawn or replaced since it was "
                    f"downloaded. Charon installed nothing in "
                    f"its place."
                ),
            )
            return
        candidate, com_update = hit
        if com_update is None:
            settle(
                entries,
                RESULT_FAILED,
                detail=(
                    "Windows Update offered this driver but gave "
                    "Charon nothing to install for it."
                ),
            )
            hold(first)
            return
        # Paperwork first: terms the download step did not
        # record as accepted are never installed behind.
        if update_requires_eula(com_update) and not any(
            e.eula_accepted for e in entries
        ):
            settle(
                entries,
                RESULT_EULA_NOT_ACCEPTED,
                detail=(
                    "This driver's license terms were not "
                    "accepted when it was downloaded, so it was "
                    "not installed. Run the download step again "
                    "so the terms can be accepted and recorded, "
                    "then cross."
                ),
            )
            return
        if not update_is_downloaded(com_update):
            settle(
                entries,
                RESULT_FAILED,
                detail=(
                    "The downloaded copy of this driver is no "
                    "longer in the Windows Update cache, so "
                    "there is nothing staged to install. Run "
                    "the download step again, then cross."
                ),
            )
            return
        cross(
            entries,
            candidate,
            lambda tell: install_update(
                com_update, installer=installer, emit=tell
            ),
        )

    def cross_package(entries):
        first = entries[0]
        try:
            # Checked again from scratch: days can lie between
            # download and install.
            prepared = packages.prepare(entries)
        except PackageRefused as exc:
            log.warning("package refused before install: %s", exc.detail)
            settle(entries, RESULT_FAILED, detail=exc.user_message)
            return
        try:
            cross(
                entries,
                UpdateCandidate(
                    title=first.update_title,
                    version=first.update_version,
                    source=first.source,
                    update_id=first.update_id,
                ),
                prepared.install,
            )
        finally:
            prepared.close()
        if all(results[e.identity].applied for e in entries):
            packages.forget(entries)

    try:
        for entries in groups.values():
            if held_from is not None:
                settle(
                    entries,
                    RESULT_SKIPPED,
                    detail=(
                        f"Held back: the crossing stopped at the "
                        f"{held_from} driver, so this one was not "
                        f"attempted. Nothing is wrong with this "
                        f"driver — Charon stops the line when a "
                        f"crossing fails, and the way back is open."
                    ),
                )
            elif entries[0].source == SOURCE_WINDOWS_UPDATE:
                cross_windows_update(entries)
            else:
                cross_package(entries)
    except WuaInstallUnavailable:
        # An install that couldn't begin: the crossings already
        # made still get their ledger record before the designed
        # failure reaches the user.
        settle(
            [e for e in staged if e.identity not in results],
            RESULT_FAILED,
            detail=(
                "Windows Update couldn't start this "
                "install, so the driver was not crossed."
            ),
        )
        append_apply_run_to_ledger(
            path,
            [results[e.identity] for e in staged],
            toll_record=toll_record,
            started_at=started,
            finished_at=_utc_now(),
        )
        raise

    ordered = [results[e.identity] for e in staged]
    append_apply_run_to_ledger(
        path,
        ordered,
        toll_record=toll_record,
        started_at=started,
        finished_at=_utc_now(),
    )
    reboot_count = sum(1 for r in ordered if r.reboot_required)
    if reboot_count:
        emit(
            ProgressEvent(
                kind=EVENT_REBOOT_REQUIRED,
                status="reboot_required",
                message=(
                    f"{reboot_count} driver"
                    f"{'s' if reboot_count != 1 else ''} need"
                    f"{'s' if reboot_count == 1 else ''} a restart "
                    f"to finish. Restart your PC when it suits "
                    f"you — Charon never restarts it for you."
                ),
            )
        )
    applied = sum(1 for r in ordered if r.applied)
    emit(
        ProgressEvent(
            kind=EVENT_APPLY_COMPLETED,
            status="complete",
            message=(
                f"{applied} of {len(ordered)} drivers crossed"
                + (
                    f"; the line stopped at the {held_from} driver"
                    if held_from
                    else ""
                )
                + "."
            ),
        )
    )
    return ordered, toll_record


# ----------------------------------------------------------------------
# The apply ledger (same file, same locked writer)
# ----------------------------------------------------------------------


def _apply_row(result: ApplyResult, moment: datetime) -> dict:
    return {
        "device_id": result.entry.device_id,
        "device_name": result.entry.device_name,
        "update_title": result.entry.update_title,
        "update_version": result.entry.update_version,
        "source": result.entry.source,
        "update_id": result.entry.update_id,
        "address": result.entry.address,
        "sha256": result.entry.sha256,
        "signer": result.entry.signer,
        "result": result.status,
        "reboot_required": result.reboot_required,
        "result_code": result.result_code,
        "hresult": result.hresult,
        "applied_at": _iso(moment) if result.applied else None,
        "detail": result.detail,
    }


def append_apply_run_to_ledger(
    path: Path,
    results: list[ApplyResult],
    *,
    toll_record: TollRecord | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> dict:
    """Append one apply run to the ledger, atomically, under the
    same OS-level lock the download and toll writers hold — an
    interleaved record is never erased by this rewrite."""
    finished = finished_at or _utc_now()
    started = started_at or finished
    run = {
        "started_at": _iso(started),
        "finished_at": _iso(finished),
        "source": "apply",
        "toll_sequence": (
            toll_record.sequence_number if toll_record else None
        ),
        "counts": {
            "planned": len(results),
            "applied": sum(1 for r in results if r.applied),
            "failed": sum(
                1
                for r in results
                if r.status in (RESULT_FAILED, RESULT_ABORTED)
            ),
            "skipped": sum(
                1 for r in results if r.status == RESULT_SKIPPED
            ),
            "no_longer_available": sum(
                1
                for r in results
                if r.status == RESULT_NO_LONGER_AVAILABLE
            ),
            "eula_not_accepted": sum(
                1
                for r in results
                if r.status == RESULT_EULA_NOT_ACCEPTED
            ),
            "reboot_required": sum(
                1 for r in results if r.reboot_required
            ),
        },
        "entries": [_apply_row(r, finished) for r in results],
    }
    path = Path(path)
    with _ledger_lock(path):
        ledger = load_ledger(path)
        ledger.setdefault("format", LEDGER_FORMAT_VERSION)
        apply_runs = ledger.get("apply_runs")
        if not isinstance(apply_runs, list):
            apply_runs = []
            ledger["apply_runs"] = apply_runs
        apply_runs.append(run)
        _atomic_write_ledger(path, ledger)
    return run


# ----------------------------------------------------------------------
# The honest summary
# ----------------------------------------------------------------------


def summarize_apply_results(
    results: list[ApplyResult],
    toll_record: TollRecord | None = None,
) -> str:
    """One honest sentence-set about a finished crossing."""
    if not results:
        return (
            "Nothing was staged to apply. Run the download step "
            "first — the ferry only carries what's aboard."
        )
    total = len(results)
    applied = [r for r in results if r.applied]
    lines: list[str] = []
    if len(applied) == total:
        lines.append(
            f"All {total} driver{'s' if total != 1 else ''} crossed "
            f"safely — the new drivers are installed."
        )
    else:
        parts = []
        for r in results:
            if r.applied:
                continue
            if r.status == RESULT_NO_LONGER_AVAILABLE:
                parts.append(
                    f"the {r.entry.device_name} driver is no "
                    f"longer offered by {r.entry.source_label}"
                )
            elif r.status == RESULT_EULA_NOT_ACCEPTED:
                parts.append(
                    f"the {r.entry.device_name} driver's license "
                    f"terms weren't accepted at download time"
                )
            elif r.status == RESULT_SKIPPED:
                parts.append(
                    f"the {r.entry.device_name} driver was held "
                    f"back when the line stopped"
                )
            else:
                parts.append(
                    f"the {r.entry.device_name} driver didn't cross"
                )
        lines.append(
            f"{len(applied)} of {total} drivers crossed; "
            + "; ".join(parts)
            + "."
        )
    needs_reboot = [r for r in results if r.reboot_required]
    if needs_reboot:
        names = ", ".join(r.entry.device_name for r in needs_reboot)
        lines.append(
            f"A restart is needed to finish: {names}. Restart "
            f"your PC when it suits you — Charon never restarts "
            f"it for you."
        )
    failed = [r for r in results if r.status in (RESULT_FAILED, RESULT_ABORTED)]
    if failed and toll_record is not None:
        lines.append(
            f"The way back is open: restore point "
            f"#{toll_record.sequence_number} was created and "
            f"verified before this crossing. If a crossed driver "
            f"misbehaves, open System Restore and choose that "
            f"point to undo the changes."
        )
    return " ".join(lines)
