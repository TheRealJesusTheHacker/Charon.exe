"""Bug hunt 2026-11-25 — the false clean bill of health.

Owner report: Charon said every driver was fine; another product
then found and updated drivers. The hunt found the scan could
arrive at "all good" while parts of the truth were missing:

- updates Windows Update offered that matched no inventoried
  device were silently discarded (accounting);
- the window showed its "every driver is up to date" panel
  whenever zero updates were *matched* — even when Windows
  Update had no word on most devices, or never answered at all
  (verdict layer);
- a Windows Update search that finished WITH ERRORS — whose
  results Microsoft documents as possibly incomplete — was
  trusted as the whole truth (search integrity);
- hardware-ID matching demanded an exact string, where Plug
  and Play itself ranks IDs from most to least specific, so an
  offer carrying the less-specific form was missed (matching);
- when versions could not be compared and the driver dates
  tied, the tie was called "up to date" on no evidence at all
  (classification).

Every test here fails against the 1.0.5 code and pins the fixed
behavior. GUI cases skip where PySide6 is unavailable, by the
same rule as test_gui.
"""

from __future__ import annotations

import os
from datetime import date, datetime

import pytest

from charon.cli import build_report
from charon.inventory import merge_inventories, normalize_update
from charon.matching import match_device, match_devices
from charon.model import InstalledDriver, UpdateCandidate
from charon.platform_inventory import parse_pnputil_output
from charon.wua import ComUpdateSearcher, WuaUnavailable, search_driver_updates
from conftest import FakeComUpdate

BS = chr(92)  # one backslash, for building Windows-style IDs safely


def driver(**kw) -> InstalledDriver:
    base = dict(
        device_name="Intel(R) Wi-Fi 6 AX201 160MHz",
        device_class="Net",
        provider="Intel",
        version="22.40.0.7",
        driver_date=date(2021, 3, 15),
        hardware_ids=(f"PCI{BS}VEN_8086&DEV_34F0&SUBSYS_00748086",),
    )
    base.update(kw)
    return InstalledDriver(**base)


def update(**kw) -> UpdateCandidate:
    base = dict(
        title="Intel Net Driver Update (23.60.1.2)",
        driver_model="Intel(R) Wi-Fi 6 AX201 160MHz",
        driver_class="Net",
        provider="Intel",
        version="23.60.1.2",
        driver_date=date(2024, 5, 6),
        hardware_ids=(f"PCI{BS}VEN_8086&DEV_34F0",),
    )
    base.update(kw)
    return UpdateCandidate(**base)


# ----------------------------------------------------------------------
# Accounting: every offered update is accounted for
# ----------------------------------------------------------------------


def test_fixture_machine_accounts_for_every_offer(
    cim_entries, pnputil_text, wua_updates
):
    """The recorded fixture machine: Windows Update offers SEVEN
    driver updates. The 1.0.5 report only ever surfaces six — the
    Qualcomm Atheros offer matches no inventoried device and
    vanishes. The fixed report accounts for all seven: six named
    on their devices, the seventh listed as offered-but-unmatched.
    """
    report = build_report(
        cim_entries,
        parse_pnputil_output(pnputil_text),
        wua_updates,
    )
    offered_titles = {u["title"] for u in wua_updates}
    assert len(offered_titles) == 7
    named = {
        d.update.title for d in report.devices if d.update is not None
    }
    unmatched = {u.title for u in report.unmatched_updates}
    assert named | unmatched == offered_titles
    assert named & unmatched == set()
    assert unmatched == {"Qualcomm Atheros Net Driver Update (12.0.0.9)"}
    # The summary must say so — an offer Charon could not place is
    # part of the verdict, not a footnote that got lost.
    assert "could not tie" in report.summary_line()
    assert report.clean_bill is False


def test_offer_for_a_device_inventory_never_saw_is_not_dropped():
    """A device missing from the inventory (unsigned driver, a
    device the device query skipped) can still be offered a
    driver by Windows Update. The offer must surface."""
    report = build_report(
        [
            {
                "DeviceName": "Known Device",
                "DeviceClass": "Net",
                "DriverProviderName": "Intel",
                "DriverVersion": "1.0",
                "DriverDate": "2021-03-15",
                "InfName": "known.inf",
                "DeviceID": "KNOWN-1",
                "HardWareID": [f"PCI{BS}VEN_1111&DEV_2222"],
                "IsSigned": True,
            }
        ],
        [],
        [
            {
                "title": "Ghost Device Driver Update (9.9)",
                "driver_model": "Ghost Device",
                "driver_class": "Net",
                "provider": "Contoso",
                "version": "9.9",
                "driver_date": "2024-01-01T00:00:00",
                "hardware_ids": [f"PCI{BS}VEN_9999&DEV_8888"],
            }
        ],
    )
    assert [u.title for u in report.unmatched_updates] == [
        "Ghost Device Driver Update (9.9)"
    ]
    assert report.clean_bill is False


def test_fully_checked_machine_is_a_clean_bill():
    """The honest counterpart: every device classified up to
    date, every offer named on a device — only then may the
    report call itself a clean bill."""
    report = build_report(
        [
            {
                "DeviceName": "Net Device",
                "DeviceClass": "Net",
                "DriverProviderName": "Intel",
                "DriverVersion": "23.60.1.2",
                "DriverDate": "2024-05-06",
                "InfName": "net.inf",
                "DeviceID": "NET-1",
                "HardWareID": [f"PCI{BS}VEN_8086&DEV_34F0"],
                "IsSigned": True,
            }
        ],
        [],
        [
            {
                "title": "Intel Net Driver Update (23.60.1.2)",
                "driver_model": "Net Device",
                "driver_class": "Net",
                "provider": "Intel",
                "version": "23.60.1.2",
                "driver_date": "2024-05-06T00:00:00",
                "hardware_ids": [f"PCI{BS}VEN_8086&DEV_34F0"],
            }
        ],
    )
    assert report.unmatched_updates == []
    assert report.unknown == 0
    assert report.clean_bill is True


def test_report_round_trips_unmatched_updates():
    report = build_report(
        [],
        [],
        [
            {
                "title": "Orphan Update (1.0)",
                "driver_model": "Orphan",
                "driver_class": "Net",
                "provider": "Contoso",
                "version": "1.0",
                "driver_date": "2024-01-01T00:00:00",
                "hardware_ids": [],
            }
        ],
    )
    from charon.model import ScanReport

    clone = ScanReport.from_dict(report.to_dict())
    assert [u.title for u in clone.unmatched_updates] == ["Orphan Update (1.0)"]


# ----------------------------------------------------------------------
# Matching: hardware IDs rank from most to least specific
# ----------------------------------------------------------------------


def test_hwid_match_accepts_the_less_specific_form():
    """Plug and Play ranks a device's hardware IDs most-specific
    first; Windows Update's single DriverHardwareID is commonly
    the less-specific form (no SUBSYS). When the device query
    reports only the specific form, the 1.0.5 exact-string
    intersection misses the match entirely — with a model name
    that does not rescue it, the device reads "no word" while
    its update sits in the results."""
    d = driver()  # only the SUBSYS form is reported
    u = update(driver_model="Contoso Wireless Thing")  # no model rescue
    report = match_device(d, [u])
    assert report.status == "update_available"
    assert report.basis == "hardware_id"
    assert report.confidence == "high"


def test_hwid_prefix_must_stop_at_a_field_boundary():
    """The prefix rule is not a substring rule: DEV_34F0 must not
    match DEV_34F00 — a different device that merely starts the
    same way."""
    d = driver(hardware_ids=(f"PCI{BS}VEN_8086&DEV_34F00&SUBSYS_1",))
    u = update(driver_model="Contoso Wireless Thing")
    report = match_device(d, [u])
    assert report.status == "unknown"
    assert report.basis == "none"


# ----------------------------------------------------------------------
# Classification: a date tie is no evidence
# ----------------------------------------------------------------------


def test_date_tie_with_uncomparable_versions_is_unknown():
    """WUA offers a driver (it only offers ones it judges not
    installed); neither version can be compared and the dates
    are identical. 1.0.5 called that "up to date" — a verdict
    with zero evidence under it. A tie is a human look."""
    d = driver(version="", driver_date=date(2023, 2, 14))
    u = update(version="", driver_date=date(2023, 2, 14))
    report = match_device(d, [u])
    assert report.status == "unknown"
    assert report.update is u


# ----------------------------------------------------------------------
# Search integrity: the result code is part of the answer
# ----------------------------------------------------------------------


class _FakeSearchResult:
    def __init__(self, updates, result_code):
        self.Updates = updates
        self.ResultCode = result_code


class _FakeSearcherObject:
    """The IUpdateSearcher stand-in: records its Online property."""

    def __init__(self, result):
        self._result = result
        self.Online = None
        self.criteria_seen = []

    def Search(self, criteria):
        self.criteria_seen.append(criteria)
        return self._result


class _FakeSession:
    def __init__(self, searcher):
        self._searcher = searcher

    def CreateUpdateSearcher(self):
        return self._searcher


def _com_searcher(result_code, updates=()):
    searcher = _FakeSearcherObject(_FakeSearchResult(list(updates), result_code))
    return ComUpdateSearcher(session=_FakeSession(searcher)), searcher


def test_search_is_pinned_online():
    """The search must be a live scan, pinned — not whatever the
    ambient default gives. 1.0.5 never set Online at all."""
    searcher, fake = _com_searcher(2)
    searcher.search("IsInstalled=0 and Type='Driver'")
    assert fake.Online is True


def test_search_succeeded_with_errors_is_not_trusted():
    """OperationResultCode 3 (SucceededWithErrors): Microsoft
    documents the results as possibly incomplete. 1.0.5 returned
    the (empty) collection as the whole truth — every device
    then read "no word" and the window called it up to date."""
    searcher, _ = _com_searcher(3)
    with pytest.raises(WuaUnavailable) as excinfo:
        search_driver_updates(searcher)
    assert "incomplete" in excinfo.value.user_message


def test_search_failed_result_code_is_unavailable():
    searcher, _ = _com_searcher(4)
    with pytest.raises(WuaUnavailable):
        search_driver_updates(searcher)


def test_search_clean_result_still_returns_updates():
    offered = FakeComUpdate(
        title="Intel Net Driver Update (23.60.1.2)",
        driver_model="Intel(R) Wi-Fi 6 AX201 160MHz",
        version="23.60.1.2",
        hardware_ids=[f"PCI{BS}VEN_8086&DEV_34F0"],
    )
    searcher, _ = _com_searcher(2, updates=[offered])
    results = search_driver_updates(searcher)
    assert [r["title"] for r in results] == [offered.Title]


# ----------------------------------------------------------------------
# The window: the headline may not overclaim
# ----------------------------------------------------------------------

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import PySide6  # noqa: F401

    HAVE_QT = True
except ImportError:
    HAVE_QT = False

needs_qt = pytest.mark.skipif(not HAVE_QT, reason="PySide6 unavailable")

if HAVE_QT:
    import time  # noqa: E402
    from datetime import timezone  # noqa: E402

    from PySide6.QtWidgets import QApplication  # noqa: E402

    from charon import gui, theme  # noqa: E402
    from charon.model import (  # noqa: E402
        STATUS_UNKNOWN,
        STATUS_UP_TO_DATE,
        DeviceReport,
        InstalledDriver,
        ScanReport,
    )


@pytest.fixture(scope="session")
def qapp():
    if not HAVE_QT:
        pytest.skip("PySide6 unavailable")
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.stylesheet())
    return app


@pytest.fixture()
def window(qapp):
    win = gui.create_window()
    win.show()
    yield win
    win.close()
    win.deleteLater()
    qapp.processEvents()


def settle(qapp, window, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        worker = window._worker
        if worker is None or not worker.isRunning():
            qapp.processEvents()
            return True
        time.sleep(0.01)
    return False


def _report(devices, unmatched=(), warnings=()):
    return ScanReport(
        generated_at=datetime.now(timezone.utc),
        computer="test-pc",
        devices=devices,
        unmatched_updates=list(unmatched),
        warnings=list(warnings),
    )


def _device(name, status):
    return DeviceReport(
        driver=InstalledDriver(device_name=name, device_id=name, version="1.0"),
        status=status,
    )


@needs_qt
def test_window_never_calls_unchecked_drivers_up_to_date(
    window, monkeypatch, qapp
):
    """Two devices Windows Update had no word on, zero updates
    matched: 1.0.5 showed "Every driver on this PC is up to
    date." The fixed window shows the could-not-verify panel and
    keeps the clean panel hidden."""
    report = _report(
        [_device("A", STATUS_UNKNOWN), _device("B", STATUS_UNKNOWN)]
    )
    monkeypatch.setattr(gui, "engine_scan", lambda: report)
    window.start_scan()
    assert settle(qapp, window)
    assert window.empty_panel.isHidden() is True
    assert window.unverified_panel.isHidden() is False
    text = window.unverified_panel.text()
    assert "Every driver" not in text
    assert "2" in text  # the unchecked count is named, not hidden


@needs_qt
def test_window_clean_bill_panel_only_when_fully_checked(
    window, monkeypatch, qapp
):
    report = _report([_device("A", STATUS_UP_TO_DATE)])
    monkeypatch.setattr(gui, "engine_scan", lambda: report)
    window.start_scan()
    assert settle(qapp, window)
    assert window.empty_panel.isHidden() is False
    assert window.unverified_panel.isHidden() is True
    text = window.empty_panel.text()
    # Scoped honesty: the claim is about what Windows Update
    # offers, and says Charon checks nowhere else.
    assert "Windows Update" in text
    assert "Every driver on this PC is up to date" not in text


@needs_qt
def test_window_shows_unmatched_offers_and_warnings(
    window, monkeypatch, qapp
):
    """An offered-but-unmatched update gets its own visible row,
    and scan warnings (e.g. a source that did not answer) reach
    the window at all — 1.0.5 never rendered report.warnings."""
    orphan = UpdateCandidate(
        title="Ghost Driver Update (9.9)",
        driver_model="Ghost Device",
        version="9.9",
    )
    report = _report(
        [_device("A", STATUS_UP_TO_DATE)],
        unmatched=[orphan],
        warnings=["Windows Update didn't answer, so nothing here is marked outdated — Charon never guesses."],
    )
    monkeypatch.setattr(gui, "engine_scan", lambda: report)
    window.start_scan()
    assert settle(qapp, window)
    assert window.empty_panel.isHidden() is True
    assert window.unverified_panel.isHidden() is False
    ghost_rows = [
        row
        for row in window._rows.values()
        if "Ghost Device" in row.name_label.text()
    ]
    assert len(ghost_rows) == 1
    assert ghost_rows[0].chip.text() == "UNMATCHED"
    assert ghost_rows[0].selectable is False
    assert window.warnings_label.isHidden() is False
    assert "never guesses" in window.warnings_label.text()
