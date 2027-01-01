"""CHARON.EXE — matching: installed drivers ↔ offered updates.

Pure logic. For every installed driver, find the best update that is
offered for it and classify honestly:

- ``update_available`` — a newer driver is offered.
- ``up_to_date`` — what's installed is at least as new as what's offered.
- ``unknown`` — nothing is offered, or the offer cannot be compared.
  ``checked_by`` says who was really asked, so "asked, nothing newer
  offered" and "nobody answered" stay two different things.

Matching prefers hardware IDs (they identify the actual device).
Falling back to the device-model name is allowed only when one side
names no ID, and is labeled with a lower confidence. Version
comparison is preferred over dates: driver dates lie (vendors
post-date releases), so a difference visible only in dates is
reported at low confidence, with the caveat in the notes.

Windows Update's answers are matched first. :func:`add_maker_answer`
then weighs in what the maker's own source said about the same device,
so each device ends with one offer.
"""

from __future__ import annotations

import re
from dataclasses import replace

from .model import (
    BASIS_DATE,
    BASIS_HARDWARE_ID,
    BASIS_MODEL,
    BASIS_NONE,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    CONFIDENCE_NONE,
    NO_DRIVER_INSTALLED,
    SOURCE_LABELS,
    SOURCE_NVIDIA,
    STATUS_UNKNOWN,
    STATUS_UP_TO_DATE,
    STATUS_UPDATE_AVAILABLE,
    DeviceReport,
    InstalledDriver,
    MakerAnswer,
    UpdateCandidate,
    compare_versions,
    format_date,
    group_for,
    normalize_hardware_id,
    nvidia_version,
    parse_version,
)


def _model_key(text: str) -> str:
    """Loose key for model-name matching: lowercase alphanumerics only."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _models_match(device_name: str, update_model: str) -> bool:
    a, b = _model_key(device_name), _model_key(update_model)
    if not a or not b:
        return False
    if a == b:
        return True
    # Containment counts only at word boundaries: "net" must not
    # match inside "network", nor "audio" inside "audiophile". A
    # shared fragment of a word is not a shared model — keys are
    # space-separated words, so padding both sides makes the
    # boundary test exact.
    return f" {a} " in f" {b} " or f" {b} " in f" {a} "


def _hwid_matches(device_id: str, update_id: str) -> bool:
    """Does this device answer to the ID an update names?

    A device's hardware IDs run most-specific first
    (``PCI\\VEN_8086&DEV_34F0&SUBSYS_00748086``) down to the bare
    form (``PCI\\VEN_8086&DEV_34F0``), and an update often names the
    bare one. So the IDs match when they are equal, or when the
    device's extends the update's at a ``&`` field boundary. Never
    the other way round: an update for one board's SUBSYS is not an
    update for every board with the same chip. A bare prefix is no
    match either: DEV_34F0 must never claim DEV_34F00.
    """
    device_id = normalize_hardware_id(device_id)
    update_id = normalize_hardware_id(update_id)
    if not device_id or not update_id:
        return False
    return device_id == update_id or device_id.startswith(update_id + "&")


def _hwids_match(driver: InstalledDriver, update: UpdateCandidate) -> bool:
    if any(
        _hwid_matches(d, u)
        for d in driver.hardware_ids
        for u in update.hardware_ids
    ):
        return True
    # Compatible IDs name a whole family, so only the exact one counts.
    return bool(
        set(driver.compatible_ids)
        & {normalize_hardware_id(u) for u in update.hardware_ids}
    )


def _candidacy(driver: InstalledDriver, update: UpdateCandidate) -> str | None:
    """The basis on which ``update`` could belong to ``driver``
    (hardware ID beats model name), or None when it could not.
    Shared by matching and by the offer accounting, so the two
    can never drift into disagreeing about what "matched" means.
    """
    if _hwids_match(driver, update):
        return BASIS_HARDWARE_ID
    if driver.hardware_ids and update.hardware_ids:
        # Both say exactly what they are, and they disagree. Many
        # devices share a name; the name must not overrule that.
        return None
    if _models_match(driver.device_name, update.driver_model):
        return BASIS_MODEL
    return None


def _best(candidates: list[UpdateCandidate]) -> UpdateCandidate:
    """Pick the newest candidate; unparseable versions sort last."""

    def key(u: UpdateCandidate):
        parsed = parse_version(u.version)
        return (parsed is not None, parsed or ())

    return max(candidates, key=key)


def _classify(
    driver: InstalledDriver,
    update: UpdateCandidate,
    basis: str,
    confidence: str,
) -> DeviceReport:
    source = update.source_label
    # In the numbering the offer uses.
    installed = update.installed_as or driver.version
    cmp = compare_versions(update.version, installed)
    notes: list[str] = []
    if basis == BASIS_HARDWARE_ID:
        notes.append("Matched to this exact device by its hardware ID.")
    elif basis == BASIS_MODEL:
        notes.append(
            f"Matched by device name only — {source} did not tie "
            "this update to the device's hardware ID."
        )

    def verdict(status: str, explanation: str, **changes) -> DeviceReport:
        fields = {"confidence": confidence, "basis": basis, **changes}
        return DeviceReport(
            driver=driver,
            status=status,
            update=update,
            explanation=explanation,
            notes=tuple(notes),
            group=group_for(driver),
            **fields,
        )

    if driver.problem_code == NO_DRIVER_INSTALLED:
        return verdict(
            STATUS_UPDATE_AVAILABLE,
            f"Your {driver.device_name} has no driver, so it can't "
            f"work. {source} offers version "
            f"{update.version or 'unknown'} from "
            f"{format_date(update.driver_date)} for it.",
        )

    if cmp is not None:
        if cmp > 0:
            return verdict(
                STATUS_UPDATE_AVAILABLE,
                f"Your {driver.device_name} driver is version "
                f"{installed or 'unknown'} from "
                f"{format_date(driver.driver_date)}. A newer one — "
                f"version {update.version} from "
                f"{format_date(update.driver_date)} — is available "
                f"from {source}.",
            )
        if cmp < 0:
            notes.append(
                f"The installed driver is newer than the one {source} "
                "offers — this happens when a driver was "
                "installed directly from the manufacturer."
            )
        return verdict(
            STATUS_UP_TO_DATE,
            f"Your {driver.device_name} driver (version "
            f"{installed or 'unknown'}) is the newest one "
            f"{source} offers for this device.",
        )

    # Versions could not be compared — fall back to dates, cautiously.
    if driver.driver_date and update.driver_date:
        if update.driver_date > driver.driver_date:
            notes.append(
                "Decided by driver dates alone, because the version "
                "numbers could not be compared. Driver dates can be "
                "misleading — vendors sometimes date a release later "
                "than it is — so treat this one as a maybe."
            )
            return verdict(
                STATUS_UPDATE_AVAILABLE,
                f"Your {driver.device_name} driver is dated "
                f"{format_date(driver.driver_date)}, and {source} "
                f"offers one dated "
                f"{format_date(update.driver_date)}. The version "
                f"numbers could not be compared, so this is based on "
                f"dates alone.",
                confidence=CONFIDENCE_LOW,
                basis=BASIS_DATE,
            )
        if update.driver_date == driver.driver_date:
            # A tie is no evidence at all: the versions could not
            # be compared and the dates are identical, yet Windows
            # Update only offers drivers it judges not installed.
            # Calling this "up to date" would be a guess wearing a
            # verdict's clothes — it goes to the human-look pile.
            notes.append(
                "The version numbers could not be compared and the "
                "driver dates are identical, so there is no evidence "
                "either way — but Windows Update does not offer "
                "drivers it believes are already installed."
            )
            return verdict(
                STATUS_UNKNOWN,
                f"{source} offers a driver for your "
                f"{driver.device_name}, but Charon couldn't compare "
                f"it with the installed one — the versions would "
                f"not parse and both are dated "
                f"{format_date(driver.driver_date)} — so this one "
                f"needs a human look before anyone acts on it.",
                confidence=CONFIDENCE_LOW,
                basis=BASIS_DATE,
            )
        return verdict(
            STATUS_UP_TO_DATE,
            f"Your {driver.device_name} driver (dated "
            f"{format_date(driver.driver_date)}) is at least as new "
            f"as the one {source} offers.",
            confidence=CONFIDENCE_LOW,
            basis=BASIS_DATE,
        )

    # An update exists for this device but nothing can be compared.
    notes.append(
        f"{source} offers a driver for this device, but neither "
        "its version nor its date could be compared with the "
        "installed one."
    )
    return verdict(
        STATUS_UNKNOWN,
        f"{source} offers a driver for your "
        f"{driver.device_name}, but Charon couldn't compare it with "
        f"the installed version {driver.version or 'unknown'}, so "
        f"this one needs a human look before anyone acts on it.",
        confidence=CONFIDENCE_LOW,
    )


def _labels(sources: tuple[str, ...]) -> str:
    names = [SOURCE_LABELS.get(s, s) for s in sources]
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _nothing_explanation(
    driver: InstalledDriver, checked_by: tuple[str, ...]
) -> str:
    """What "no offer" means for this device, in plain words."""
    if not checked_by:
        return (
            f"Nobody answered when Charon asked about your "
            f"{driver.device_name}, so it can't tell whether a newer "
            f"driver exists — and Charon never guesses."
        )
    return (
        f"Charon asked {_labels(checked_by)} about your "
        f"{driver.device_name}, and nothing newer is offered there. "
        f"That is not proof that no newer driver exists — Charon "
        f"never guesses."
    )


def _unknown(
    driver: InstalledDriver, checked_by: tuple[str, ...]
) -> DeviceReport:
    return DeviceReport(
        driver=driver,
        status=STATUS_UNKNOWN,
        update=None,
        confidence=CONFIDENCE_NONE,
        basis=BASIS_NONE,
        explanation=_nothing_explanation(driver, checked_by),
        group=group_for(driver),
        checked_by=checked_by,
    )


def match_device(
    driver: InstalledDriver,
    updates: list[UpdateCandidate],
    checked_by: tuple[str, ...] = (),
) -> DeviceReport:
    """Classify one installed driver against all offered updates.

    ``checked_by`` names the sources that answered for this device.
    """
    by_hwid = [
        u for u in updates if _candidacy(driver, u) == BASIS_HARDWARE_ID
    ]
    by_model = [
        u for u in updates if _candidacy(driver, u) == BASIS_MODEL
    ]
    if by_hwid:
        report = _classify(
            driver, _best(by_hwid), BASIS_HARDWARE_ID, CONFIDENCE_HIGH
        )
    elif by_model:
        report = _classify(
            driver, _best(by_model), BASIS_MODEL, CONFIDENCE_MEDIUM
        )
    else:
        return _unknown(driver, checked_by)
    return replace(report, checked_by=checked_by)


def match_devices(
    drivers: list[InstalledDriver],
    updates: list[UpdateCandidate],
    checked_by: tuple[str, ...] = (),
) -> list[DeviceReport]:
    """Classify every installed driver. Order follows the manifest."""
    return [match_device(d, updates, checked_by) for d in drivers]


def find_unmatched_updates(
    drivers: list[InstalledDriver], updates: list[UpdateCandidate]
) -> list[UpdateCandidate]:
    """The offered updates no inventoried device could claim.

    Every update Windows Update offers must be accounted for in
    the report: named on a device, or listed here. Order follows
    the offer list.
    """
    return [
        u
        for u in updates
        if all(_candidacy(d, u) is None for d in drivers)
    ]


# ----------------------------------------------------------------------
# One device, several sources
# ----------------------------------------------------------------------


def _at_least_as_new(ours: UpdateCandidate, makers: UpdateCandidate) -> bool:
    """Is Windows Update's offer as new as the maker's?"""
    version = ours.version
    if makers.source == SOURCE_NVIDIA:
        version = nvidia_version(version)
    order = compare_versions(version, makers.version)
    if order is not None:
        return order >= 0
    if ours.driver_date and makers.driver_date:
        return ours.driver_date >= makers.driver_date
    # Nothing to compare: prefer the offer Windows itself checked
    # against this PC.
    return True


def add_maker_answer(device: DeviceReport, answer: MakerAnswer) -> DeviceReport:
    """Weigh the maker's own source into one device's verdict.

    Windows Update's offer stays when it is at least as new as the
    maker's; otherwise the maker's own is shown. One offer, never two.
    """
    driver = device.driver
    checked_by = device.checked_by + tuple(
        s for s in answer.checked_by if s not in device.checked_by
    )
    offer = answer.candidate
    if offer is not None:
        theirs = _classify(driver, offer, BASIS_HARDWARE_ID, CONFIDENCE_HIGH)
        windows_offers_newer = (
            device.status == STATUS_UPDATE_AVAILABLE
            and device.update is not None
        )
        if not windows_offers_newer or (
            theirs.status == STATUS_UPDATE_AVAILABLE
            and not _at_least_as_new(device.update, offer)
        ):
            return replace(
                theirs,
                checked_by=checked_by,
                notes=theirs.notes + answer.notes,
            )
    changed = replace(
        device, checked_by=checked_by, notes=device.notes + answer.notes
    )
    if device.update is None:
        changed = replace(
            changed, explanation=_nothing_explanation(driver, checked_by)
        )
    return changed
