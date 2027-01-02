"""The window, driven end to end without a real screen or engine.

Runs under PySide6 with ``QT_QPA_PLATFORM=offscreen``. Where PySide6
is missing the module skips, so the engine tests stay green there.

The engine is replaced at the window's own functions (``engine_scan``
and friends), with the invented PC and events of ``window_fakes``.
What must never break:

- installing starts locked and opens only behind a paid toll;
- a toll that fails later brings the owner back to the toll screen;
- only what this visit downloaded is ever passed on for installing;
- every chosen driver ends in a state the owner can see;
- the headline never claims more than the sources said.
"""

from __future__ import annotations

import os
import struct
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QFocusEvent, QKeyEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import window_fakes as fakes  # noqa: E402
from charon import gui, hud, theme, titlebar, toll  # noqa: E402
from charon.apply import EVENT_REBOOT_REQUIRED, ApplyResult, StagedEntry  # noqa: E402
from charon.download import (  # noqa: E402
    EVENT_UPDATE_COMPLETED,
    EVENT_UPDATE_STARTED,
    DownloadPlanEntry,
    ProgressEvent,
    StagedResult,
)
from charon.model import (  # noqa: E402
    STATUS_UNKNOWN,
    STATUS_UP_TO_DATE,
    STATUS_UPDATE_AVAILABLE,
    DeviceReport,
    InstalledDriver,
    ScanReport,
    UpdateCandidate,
)
from charon.platform_inventory import InventoryUnavailable  # noqa: E402
from charon.toll import (  # noqa: E402
    SystemProtectionOff,
    TollAdminRequired,
    TollUnpaid,
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    gui.prepare_app(app)
    return app


@pytest.fixture()
def window(qapp, monkeypatch):
    # The PC the tests run on may or may not be elevated. Unknown is
    # the neutral answer; the administrator tests set their own.
    monkeypatch.setattr(gui, "admin_state", lambda: None)
    win = gui.create_window()
    win.show()
    yield win
    win.close()
    win.deleteLater()
    qapp.processEvents()


def spin(qapp, seconds=0.3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)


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


# ----------------------------------------------------------------------
# An engine from before the 1.1.0 contract: no ids on events, no source
# ----------------------------------------------------------------------


def make_report(updates=True):
    devices = [
        DeviceReport(
            driver=InstalledDriver(
                device_name="Net Device", device_id="NET-1", version="1.0"
            ),
            status=STATUS_UPDATE_AVAILABLE,
            update=UpdateCandidate(title="Net Driver", version="2.0"),
        ),
        DeviceReport(
            driver=InstalledDriver(
                device_name="Audio Device", device_id="AUD-1", version="3.0"
            ),
            status=STATUS_UPDATE_AVAILABLE,
            update=UpdateCandidate(title="Audio Driver", version="3.1"),
        ),
        DeviceReport(
            driver=InstalledDriver(
                device_name="Chipset", device_id="CHI-1", version="9.0"
            ),
            status=STATUS_UP_TO_DATE,
        ),
    ]
    return ScanReport(
        generated_at=datetime.now().astimezone(),
        computer="test-pc",
        devices=devices if updates else devices[2:],
    )


def staged_result(device_id, name, title, version, status="succeeded"):
    return StagedResult(
        entry=DownloadPlanEntry(
            update=UpdateCandidate(title=title, version=version),
            device_name=name,
            device_id=device_id,
        ),
        status=status,
    )


def fake_download_ok(report, selection, emit):
    titles = {
        "NET-1": ("Net Device", "Net Driver", "2.0"),
        "AUD-1": ("Audio Device", "Audio Driver", "3.1"),
    }
    results = []
    for key in selection:
        name, title, version = titles[key]
        for kind, status in (
            (EVENT_UPDATE_STARTED, ""),
            (EVENT_UPDATE_COMPLETED, "succeeded"),
        ):
            emit(ProgressEvent(kind=kind, device_name=name, title=title, status=status))
        results.append(staged_result(key, name, title, version))
    return results, Path("ledger.json")


def fake_toll_ok(emit):
    return fakes.record()


def _net_and_audio(restart=False):
    return [
        ApplyResult(
            entry=StagedEntry(
                device_id=key, device_name=name, update_title=title,
                update_version=version,
            ),
            status="succeeded",
            reboot_required=restart and key == "NET-1",
        )
        for key, name, title, version in (
            ("NET-1", "Net Device", "Net Driver", "2.0"),
            ("AUD-1", "Audio Device", "Audio Driver", "3.1"),
        )
    ]


def fake_apply_ok(emit, only):
    emit(
        ProgressEvent(
            kind=EVENT_REBOOT_REQUIRED,
            message=(
                "Net Device is in, but needs a restart to finish. Charon "
                "won't restart your PC."
            ),
        )
    )
    return _net_and_audio(restart=True), fakes.record(), Path("ledger.json")


def scan(qapp, window, monkeypatch, report):
    monkeypatch.setattr(gui, "engine_scan", lambda: report)
    window.start_scan()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_MANIFEST


def drive_to_toll(qapp, window, monkeypatch):
    scan(qapp, window, monkeypatch, make_report())
    monkeypatch.setattr(gui, "engine_download", fake_download_ok)
    window.start_download()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_TOLL


def drive_to_paid(qapp, window, monkeypatch):
    drive_to_toll(qapp, window, monkeypatch)
    monkeypatch.setattr(gui, "engine_toll", fake_toll_ok)
    window.start_toll()
    assert settle(qapp, window)


def cross(qapp, window, monkeypatch, report, results, events=(), download=None):
    """The whole way with the contract fakes, to the summary."""
    devices = [d for d in report.devices if d.update]
    scan(qapp, window, monkeypatch, report)
    monkeypatch.setattr(
        gui, "engine_download",
        lambda r, s, emit: (download or [fakes.staged(d) for d in devices], None),
    )
    monkeypatch.setattr(gui, "engine_toll", fake_toll_ok)

    def engine(emit, only):
        for event in events:
            emit(event)
        return list(results), fakes.record() if results else None, None

    monkeypatch.setattr(gui, "engine_apply", engine)
    for step in (window.start_download, window.start_toll, window.start_apply):
        step()
        assert settle(qapp, window)


def states(rows):
    return [(row.token, row.chip.text()) for row in rows.rows]


# ----------------------------------------------------------------------
# The lock and the journey
# ----------------------------------------------------------------------


def test_window_starts_on_welcome_with_everything_functional(window):
    assert window.pages.currentIndex() == gui._PAGE_WELCOME
    assert window.btn_scan.isEnabled()
    assert window.btn_cross.isEnabled() is False  # locked from birth


def test_scan_populates_the_manifest(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, make_report())
    assert len(window._rows) == 3
    assert window.btn_download.isEnabled()
    # The button names the number it will fetch, in fewer words now.
    assert window.btn_download.text() == "Download 2 drivers"
    chipset = window._rows["CHI-1"]
    assert chipset.selectable is False
    # "UP TO DATE" claimed more than Charon knows. The line now says
    # which source answered for this driver, and nothing else.
    assert chipset.asked_label.text() == "Windows Update"


def test_unchecking_a_driver_excludes_it(window, monkeypatch, qapp):
    seen = {}

    def recording_download(report, selection, emit):
        seen["selection"] = list(selection)
        return fake_download_ok(report, selection, emit)

    scan(qapp, window, monkeypatch, make_report())
    monkeypatch.setattr(gui, "engine_download", recording_download)
    window._rows["AUD-1"].checkbox.setChecked(False)
    window.start_download()
    assert settle(qapp, window)
    assert seen["selection"] == ["NET-1"]


def test_toll_paid_unlocks_the_crossing(window, monkeypatch, qapp):
    drive_to_toll(qapp, window, monkeypatch)
    assert window.btn_cross.isEnabled() is False
    assert window.btn_cross.isVisible() is False  # one main action at a time
    monkeypatch.setattr(gui, "engine_toll", fake_toll_ok)
    window.start_toll()
    assert settle(qapp, window)
    assert window._toll_record.sequence_number == 41
    assert window.btn_cross.isEnabled() and window.btn_cross.isVisible()
    assert window.btn_pay.isVisible() is False
    assert "#41" in window.ticket.headline.text()


def test_toll_refusal_is_designed_and_the_lock_holds(window, monkeypatch, qapp):
    drive_to_toll(qapp, window, monkeypatch)

    def refused(emit):
        raise SystemProtectionOff(
            "System Protection is turned off on your system drive.",
            next_step="Open 'Create a restore point' and turn it on.",
        )

    monkeypatch.setattr(gui, "engine_toll", refused)
    window.start_toll()
    assert settle(qapp, window)
    assert window.toll_refusal.isHidden() is False
    assert "turned off" in window.toll_refusal.text()
    assert "Create a restore point" in window.toll_refusal.text()
    assert window.toll_refusal.button.isHidden()  # a restart would not help
    assert window.btn_cross.isEnabled() is False
    assert window.btn_pay.isEnabled() is True  # try again is real
    assert window.ticket.stamp_progress == 0.0


def test_gate_closing_at_the_crossing_returns_to_the_toll(window, monkeypatch, qapp):
    drive_to_paid(qapp, window, monkeypatch)
    assert window.btn_cross.isEnabled() is True

    def gate_closed(emit, only):
        raise TollUnpaid(
            "The restore point that paid this crossing's toll can't "
            "be found on this PC anymore."
        )

    monkeypatch.setattr(gui, "engine_apply", gate_closed)
    window.start_apply()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_TOLL
    assert window.toll_refusal.isHidden() is False
    assert "can't be found" in window.toll_refusal.text()
    assert window.btn_cross.isEnabled() is False


def test_apply_without_a_toll_in_this_visit_goes_nowhere(window, monkeypatch):
    called = []
    monkeypatch.setattr(gui, "engine_apply", lambda *a: called.append(a))
    window.start_apply()
    assert window.pages.currentIndex() == gui._PAGE_TOLL
    assert "hasn't been paid" in window.status_line.text()
    assert called == []


def test_full_journey_ends_on_a_designed_done_screen(window, monkeypatch, qapp):
    drive_to_paid(qapp, window, monkeypatch)
    monkeypatch.setattr(gui, "engine_apply", fake_apply_ok)
    window.start_apply()
    assert settle(qapp, window)
    # The end has a screen of its own now, with one row per driver.
    assert window.pages.currentIndex() == gui._PAGE_SUMMARY
    assert window.summary_title.text() == "The crossing is complete"
    assert "installed" in window.summary_body.text()
    assert states(window.summary_rows) == [
        ("NET-1", "INSTALLED"), ("AUD-1", "INSTALLED"),
    ]
    assert window.summary_restart.isHidden() is False
    assert "Net Device" in window.summary_restart.text()
    assert "will not do it for you" in window.summary_restart.text()
    assert "#41" in window.summary_point.text()
    # While the crossing ran, its own screen said so too.
    assert "won't restart" in window.reboot_banner.text()


def test_crossing_retires_the_picking_controls(window, monkeypatch, qapp):
    drive_to_paid(qapp, window, monkeypatch)
    release = threading.Event()

    def blocking_apply(emit, only):
        release.wait(10)
        return fake_apply_ok(emit, only)

    monkeypatch.setattr(gui, "engine_apply", blocking_apply)
    window.start_apply()
    spin(qapp, 0.2)
    # Installing has a screen without any picking controls...
    assert window.pages.currentIndex() == gui._PAGE_WORK
    assert window.btn_download.isVisible() is False
    assert window.btn_rescan.isVisible() is False
    # ...and no step can be entered again while the engine works.
    for step in (
        window.start_scan, window.start_download, window.start_toll,
        window.start_apply, window._back_to_drivers, window.restart_as_admin,
    ):
        step()
    assert window.pages.currentIndex() == gui._PAGE_WORK
    release.set()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_SUMMARY


def test_scan_failure_is_a_designed_screen(window, monkeypatch, qapp):
    def broken_scan():
        raise InventoryUnavailable(
            "Charon couldn't read this PC's driver list.",
            detail="fake seam detail",
        )

    monkeypatch.setattr(gui, "engine_scan", broken_scan)
    window.start_scan()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_MESSAGE
    assert window.message_title.text() == "The scan couldn't run"
    assert "couldn't read" in window.message_body.text()
    assert "Traceback" not in window.message_body.text()
    assert "fake seam detail" not in window.message_body.text()


def test_no_updates_shows_the_up_to_date_panel(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, make_report(updates=False))
    assert window.empty_panel.isHidden() is False
    assert window.btn_download.isVisible() is False
    assert window.btn_rescan_main.isVisible()


# ----------------------------------------------------------------------
# Scanning
# ----------------------------------------------------------------------


def test_scan_shows_the_engines_own_messages_and_share(window, monkeypatch, qapp):
    release = threading.Event()

    def engine(emit=None):
        for message, percent, status in (
            ("Reading the drivers", 5, ""),
            ("Windows Update answered", 60, "answered"),
            ("Asking NVIDIA", 40, ""),
            ("Asking the catalog", None, ""),
        ):
            emit(
                fakes.Event(
                    kind="scan_progress", message=message, percent=percent,
                    status=status,
                )
            )
        release.wait(10)
        return fakes.small_pc()

    monkeypatch.setattr(gui, "engine_scan", engine)
    window.start_scan()
    assert window.scan_bar.value is None  # working, amount unknown
    spin(qapp, 0.3)
    assert window.scan_log.lines()[1:] == [
        "Reading the drivers", "Windows Update answered", "Asking NVIDIA",
        "Asking the catalog",
    ]
    assert window.scan_bar.value == 60  # never runs backwards
    assert window.sweep.ticking
    assert window.scan_clock.text() == "0:00 so far"
    release.set()
    assert settle(qapp, window)
    assert window.sweep.ticking is False


def test_engine_scan_hands_over_emit_only_when_it_is_wanted(monkeypatch):
    seen = []
    monkeypatch.setattr(gui.cli, "run_scan", lambda emit=None: seen.append(emit))
    gui.engine_scan("sink")
    monkeypatch.setattr(gui.cli, "run_scan", lambda runner=None: seen.append("old"))
    gui.engine_scan("sink")
    assert seen == ["sink", "old"]


# ----------------------------------------------------------------------
# Results
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "report,headline",
    [
        (fakes.small_pc(), "3 updates found"),
        (fakes.report(fakes.three_updates()[:1]), "1 update found"),
        (fakes.small_pc(("nvidia",)), "3 updates found, but NVIDIA did not answer"),
        (
            fakes.no_updates(),
            "Nothing newer is offered by the sources that answered",
        ),
        (
            fakes.no_updates(("nvidia", "ms_catalog")),
            "Microsoft Update Catalog and NVIDIA did not answer, so this check is "
            "not complete",
        ),
        (
            fakes.no_updates(fakes.ALL_SOURCES),
            "No source answered, so this check is not complete",
        ),
        (
            fakes.report([], unmatched=[UpdateCandidate("Ghost", version="9")]),
            "1 update offered that Charon could not match to a device",
        ),
    ],
)
def test_headline_says_what_the_sources_said(report, headline):
    assert gui.scan_headline(report) == headline


def test_a_silent_source_is_never_a_clean_result(window, monkeypatch, qapp):
    done = [
        fakes.device("Card reader", "CR-1", status=STATUS_UP_TO_DATE)
    ]
    scan(qapp, window, monkeypatch, fakes.report(done))
    assert window.empty_panel.isHidden() is False
    scan(qapp, window, monkeypatch, fakes.report(done, silent=("nvidia",)))
    assert window.empty_panel.isHidden() is True
    assert "NVIDIA" in window.unverified_panel.text()
    assert window.source_strip.items()[2] == ("NVIDIA", False)
    shown = " ".join(x.text() for x in window.findChildren(QLabel)).lower()
    assert "latest" not in shown and "newest" not in shown


def test_an_offer_charon_cannot_compare_is_shown_and_never_picked(
    window, monkeypatch, qapp
):
    unsure = fakes.Device(
        driver=InstalledDriver(device_name="Dock", device_id="DOCK-1"),
        status=STATUS_UNKNOWN,
        update=fakes.Update("Dock driver"),
        checked_by=("windows_update",),
    )
    asked = fakes.device("Camera", "CAM-1")  # asked, nothing newer offered
    scan(qapp, window, monkeypatch, fakes.report([unsure, asked]))
    assert window.manifest_title.text() == (
        "1 update offered that Charon could not compare"
    )
    row = window._rows["DOCK-1"]
    assert row.chip.text() == "NOT COMPARABLE" and row.selectable is False
    assert window._rows["CAM-1"].asked_label.text() == (
        "Windows Update, Microsoft Update Catalog"
    )
    assert window.empty_panel.isHidden()
    assert window.btn_download.isHidden()
    scan(qapp, window, monkeypatch, fakes.report([asked]))
    assert window.empty_panel.isHidden() is False


def test_results_come_in_groups_updates_first(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, fakes.big_pc())
    assert window.manifest_title.text() == "12 updates found"
    assert len(window._cards()) == 12
    lines = [r for r in window._rows.values() if isinstance(r, hud.DriverLine)]
    assert len(lines) == 41  # makers only; Windows' own are not made yet
    dates = [window._devices[r.key].driver.driver_date for r in lines]
    known = [d for d in dates if d]
    assert known == sorted(known)
    assert all(d is None for d in dates[len(known):])
    assert window.btn_windows.text() == "Built into Windows (128)"
    assert window._windows_panel.isHidden()
    window.btn_windows.setChecked(True)
    assert window._windows_panel.isHidden() is False
    assert len(window._rows) == 181


def test_a_card_shows_what_changes_and_where_it_comes_from(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, fakes.small_pc())
    card = window._rows["PCI-GPU"]
    words = [x.text() for x in card.findChildren(hud.ElidedLabel)]
    for expected in (
        # Both versions in the maker's own numbers.
        "GeForce GT 9999 Ti", "NVIDIA", "582.66", "Mar 12, 2026",
        "582.78", "Sep 30, 2026", "882 MB",
    ):
        assert expected in words
    assert card.security.isHidden() is False
    assert card.notes.isHidden() is False
    other = window._rows["PCI-NET"]
    assert other.security.isHidden() and other.notes.isHidden()
    assert "Windows Update" in [x.text() for x in other.findChildren(QLabel)]


def test_devices_without_name_or_id_still_get_their_own_row(window, monkeypatch, qapp):
    twins = [fakes.device("", "", kind="System") for _ in range(2)]
    scan(qapp, window, monkeypatch, fakes.report(twins))
    assert len(window._rows) == 2
    assert all(
        row.name_label.text() == "Device without a name (System)"
        for row in window._rows.values()
    )


def test_search_filters_every_group_and_select_all_follows_it(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, fakes.small_pc())
    window.btn_none.click()
    assert window.btn_download.isEnabled() is False
    window.search.setText("fabrikam")
    shown = [r for r in window._rows.values() if not r.isHidden()]
    assert shown and all("fabrikam" in r.search_text for r in shown)
    window.btn_all.click()
    assert [c.key for c in window._cards() if c.is_checked()] == ["PCI-NET"]
    window.search.setText("nvidia")
    assert "1 hidden by the search" in window.choice_label.text()
    window.search.setText("hid keyboard")  # lives in the closed group
    assert window._windows_panel.isHidden() is False
    window.search.setText("zebra")
    assert window._no_match.isHidden() is False
    window.search.clear()
    assert window._windows_panel.isHidden()
    assert window._no_match.isHidden()


@pytest.mark.parametrize(
    "address",
    [
        "", None, "http://example.com/notes", "file:///C:/Windows/notepad.exe",
        "javascript:alert(1)", "ms-settings:about", "https://", "notes.html",
        "https://user:secret@example.com/", "C:\\Windows\\notepad.exe",
        "\\\\server\\share\\x.exe",
    ],
)
def test_only_plain_https_links_are_opened(window, monkeypatch, address):
    opened = []
    monkeypatch.setattr(gui, "open_link", lambda url: opened.append(url) or True)
    assert gui.safe_link(address) is None
    window.open_notes(address)
    assert opened == []


def test_release_notes_open_from_the_card(window, monkeypatch, qapp):
    opened = []
    monkeypatch.setattr(gui, "open_link", lambda url: opened.append(url) or True)
    scan(qapp, window, monkeypatch, fakes.small_pc())
    window._rows["PCI-GPU"].notes.click()
    assert [u.toString() for u in opened] == ["https://example.com/notes/582.78"]


def test_names_from_outside_are_text_never_markup(window, monkeypatch, qapp):
    name = '<img src="https://example.com/x.png"><b>Card</b>'
    odd = fakes.device(
        name, "ODD-1", maker="<i>Maker</i>",
        update=fakes.Update("<u>t</u>", version="2"),
    )
    scan(qapp, window, monkeypatch, fakes.report([odd], warnings=["<b>note</b>"]))
    for shown in window.findChildren(QLabel):
        assert shown.textFormat() == Qt.PlainText, shown.text()
    assert "<img" not in hud.tip(name) and "&lt;img" in hud.tip(name)


def test_long_names_shorten_with_a_tooltip_and_rows_stay_whole(window, monkeypatch, qapp):
    window.resize(window.minimumSize())
    scan(qapp, window, monkeypatch, fakes.big_pc())
    window.btn_windows.setChecked(True)
    spin(qapp, 0.1)
    room = window.rows_scroll.viewport().width()
    for row in window._rows.values():
        assert row.x() + row.width() <= room
        assert row.height() >= row.minimumSizeHint().height()
        for part in row.findChildren(hud.ElidedLabel):
            if part.shortened():
                assert part.toolTip() == hud.tip(part.text())
    assert window._rows["LONG-0"].name_label.shortened()


# ----------------------------------------------------------------------
# Download
# ----------------------------------------------------------------------


def _same_name(count=3, title="Shared driver"):
    """Devices that share a name, and one update for all of them."""
    update = fakes.Update(title, version="2.0", size_bytes=100 * fakes.MB)
    return [
        fakes.device("Volume", f"VOL-{i}", update=update) for i in range(count)
    ]


def test_progress_lands_on_the_device_not_on_its_name(window, monkeypatch, qapp):
    release = threading.Event()
    devices = _same_name()

    def engine(report, selection, emit):
        for event in fakes.download_events(devices[1], 25):
            emit(event)
        emit(fakes.download_done(devices[2], "failed", "The file was damaged."))
        release.wait(10)
        return [fakes.staged(d) for d in devices[:2]], None

    scan(qapp, window, monkeypatch, fakes.report(devices))
    monkeypatch.setattr(gui, "engine_download", engine)
    window.start_download()
    spin(qapp, 0.2)
    assert "Nothing is installed yet" in window.work_hint.text()
    assert states(window.work_rows) == [
        ("VOL-0", "WAITING"), ("VOL-1", "DOWNLOADING"), ("VOL-2", "NOT DOWNLOADED"),
    ]
    moving = window.work_rows.rows[1]
    assert moving.percent == 25 and moving.amount.text() == "25 MB of 100 MB"
    assert window.work_rows.rows[2].detail_label.text() == "The file was damaged."
    assert window.total_bar.value == pytest.approx(125 / 3)
    assert window.total_label.text() == "1 of 3 drivers finished"
    release.set()
    assert settle(qapp, window)


def test_an_event_without_id_speaks_for_every_device_of_its_update(window, qapp):
    window.work_rows.fill(_same_name(2) + _same_name(1, title="Other"))
    event = ProgressEvent(
        kind=EVENT_UPDATE_STARTED, device_name="Volume", title="Shared driver"
    )
    assert window.work_rows.for_event(event) == window.work_rows.rows[:2]
    nameless = ProgressEvent(kind=EVENT_UPDATE_STARTED, device_name="Volume")
    assert window.work_rows.for_event(nameless) == []  # never a guess


def test_every_chosen_driver_ends_in_a_state_without_any_event(window, monkeypatch, qapp):
    devices = _same_name()
    gone = "The source no longer offers this version."

    scan(qapp, window, monkeypatch, fakes.report(devices))
    monkeypatch.setattr(
        gui, "engine_download",
        lambda r, s, emit: (
            [fakes.staged(devices[0]),
             fakes.staged(devices[1], "no_longer_available", gone)],
            None,
        ),
    )
    window.start_download()
    assert settle(qapp, window)
    assert states(window.work_rows) == [
        ("VOL-0", "DOWNLOADED"), ("VOL-1", "NO LONGER OFFERED"), ("VOL-2", "NO RESULT"),
    ]
    assert window.pages.currentIndex() == gui._PAGE_TOLL
    assert states(window.toll_rows) == [
        ("VOL-0", "READY"), ("VOL-1", "NO LONGER OFFERED"), ("VOL-2", "NO RESULT"),
    ]
    assert window.crossing_title.text() == "This crossing installs 1 driver"
    assert gone in window.toll_rows.rows[1].detail_label.text()


def test_nothing_downloaded_never_reaches_the_toll(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, make_report())
    monkeypatch.setattr(
        gui, "engine_download",
        lambda r, s, emit: (
            [staged_result("NET-1", "Net Device", "Net Driver", "2.0", "failed")],
            None,
        ),
    )
    window.start_download()
    assert settle(qapp, window)
    assert window.message_title.text() == "Nothing was downloaded"
    window.btn_message_primary.click()
    assert window.pages.currentIndex() == gui._PAGE_MANIFEST
    assert window.btn_download.isEnabled()


# ----------------------------------------------------------------------
# The crossing
# ----------------------------------------------------------------------


def test_only_what_this_visit_downloaded_is_passed_on(window, monkeypatch, qapp):
    devices = fakes.three_updates()
    seen = {}
    scan(qapp, window, monkeypatch, fakes.report(devices))
    window._rows["HDA-1"].checkbox.setChecked(False)
    monkeypatch.setattr(
        gui, "engine_download",
        lambda r, s, emit: (
            [fakes.staged(devices[0]), fakes.staged(devices[1], "failed")], None
        ),
    )
    monkeypatch.setattr(gui, "engine_toll", fake_toll_ok)
    monkeypatch.setattr(
        gui, "engine_apply",
        lambda emit, only: (
            seen.update(only=only) or [fakes.applied(devices[0])],
            fakes.record(), None,
        ),
    )
    for step in (window.start_download, window.start_toll, window.start_apply):
        step()
        assert settle(qapp, window)
    assert seen["only"] == [fakes.applied(devices[0]).entry.identity]
    assert window.summary_title.text() == (
        "1 of 2 drivers were installed successfully"
    )
    assert states(window.summary_rows) == [
        ("PCI-GPU", "INSTALLED"), ("PCI-NET", "NOT DOWNLOADED"),
    ]


def test_engine_apply_always_limits_the_engine(monkeypatch):
    seen = {}
    monkeypatch.setattr(gui.cli, "run_apply", lambda **kw: seen.update(kw))
    gui.engine_apply("sink", ["a|b|c"])
    assert seen == {"emit": "sink", "only": ["a|b|c"]}


def test_devices_that_share_one_update_all_get_their_result(window, monkeypatch, qapp):
    devices = _same_name()
    # Only the first device is spoken for while it runs.
    events = [fakes.crossing(devices[0]), fakes.crossing(devices[0], "succeeded")]
    cross(
        qapp, window, monkeypatch, fakes.report(devices),
        [fakes.applied(d) for d in devices], events,
    )
    assert states(window.summary_rows) == [
        (f"VOL-{i}", "INSTALLED") for i in range(3)
    ]
    assert window.summary_body.text() == "All 3 new drivers are installed."


def test_held_skipped_and_withdrawn_drivers_are_all_named(window, monkeypatch, qapp):
    devices = fakes.three_updates()
    cross(
        qapp, window, monkeypatch, fakes.report(devices),
        [
            fakes.applied(devices[0], "no_longer_available", "It was withdrawn."),
            fakes.applied(devices[1], "failed", "The device check failed."),
            fakes.applied(devices[2], "skipped", "Held back."),
        ],
    )
    assert states(window.summary_rows) == [
        ("PCI-GPU", "NO LONGER OFFERED"), ("PCI-NET", "FAILED"), ("HDA-1", "HELD BACK"),
    ]
    assert window.summary_title.text() == "No driver was installed successfully"
    assert "complete" not in window.summary_title.text()
    # A failed install may still have changed the device.
    assert "#41" in window.summary_point.text()
    assert window.summary_point.isHidden() is False
    assert window.summary_restart.isHidden()


def test_an_empty_result_is_not_a_complete_crossing(window, monkeypatch, qapp):
    cross(qapp, window, monkeypatch, fakes.small_pc(), [])
    assert window.pages.currentIndex() == gui._PAGE_SUMMARY
    assert window.summary_title.text() == "Nothing was installed"
    assert {text for _, text in states(window.summary_rows)} == {"NO RESULT"}


def test_a_crossing_that_stops_midway_shows_what_was_done(window, monkeypatch, qapp):
    drive_to_paid(qapp, window, monkeypatch)

    def engine(emit, only):
        emit(ProgressEvent(kind="crossing_started", device_name="Net Device", title="Net Driver"))
        emit(ProgressEvent(kind="crossing_completed", device_name="Net Device",
                           title="Net Driver", status="succeeded"))
        raise RuntimeError("raw words")

    monkeypatch.setattr(gui, "engine_apply", engine)
    window.start_apply()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_SUMMARY
    assert states(window.summary_rows) == [
        ("NET-1", "INSTALLED"), ("AUD-1", "NOT INSTALLED"),
    ]
    assert "raw words" not in window.summary_body.text()
    assert window.summary_point.isHidden() is False


def test_a_second_crossing_needs_a_second_toll(window, monkeypatch, qapp):
    cross(
        qapp, window, monkeypatch, fakes.small_pc(),
        [fakes.applied(d) for d in fakes.three_updates()],
    )
    window.start_apply()
    assert window.pages.currentIndex() == gui._PAGE_TOLL
    assert window._busy() is False


# ----------------------------------------------------------------------
# Administrator
# ----------------------------------------------------------------------


@pytest.fixture()
def plain_window(qapp, monkeypatch):
    """Charon on an engine with the administrator seam, not elevated."""
    monkeypatch.setattr(gui, "elevation", object())
    monkeypatch.setattr(gui, "admin_state", lambda: False)
    win = gui.create_window()
    win.show()
    yield win
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_the_start_screen_says_how_charon_runs(window, plain_window, monkeypatch):
    assert window.admin_line.isHidden()  # unknown is not claimed
    assert "Not running as administrator" in plain_window.admin_line.text()
    assert plain_window.admin_line.button.isHidden() is False
    plain_window.admin_line.show_state(True)
    assert plain_window.admin_line.text() == "Running as administrator"
    assert plain_window.admin_line.button.isHidden()


def test_scanning_works_without_administrator_and_offers_it_before_download(
    plain_window, monkeypatch, qapp
):
    scan(qapp, plain_window, monkeypatch, fakes.small_pc())
    assert plain_window.admin_notice.isHidden() is False
    assert plain_window.btn_download.isEnabled()  # offered, not forced
    scan(qapp, plain_window, monkeypatch, fakes.no_updates())
    assert plain_window.admin_notice.isHidden()


@pytest.mark.parametrize("answer", [False, OSError("raw")])
def test_saying_no_to_windows_changes_nothing(plain_window, monkeypatch, qapp, answer):
    def asked():
        if isinstance(answer, Exception):
            raise answer
        return answer

    scan(qapp, plain_window, monkeypatch, fakes.small_pc())
    monkeypatch.setattr(gui, "admin_restart", asked)
    plain_window.admin_notice.button.click()
    assert "Windows asks" in plain_window.status_line.text()
    spin(qapp, 0.2)
    assert plain_window.isVisible()
    assert plain_window.pages.currentIndex() == gui._PAGE_MANIFEST
    assert "not restarted" in plain_window.status_line.text()
    assert "raw" not in plain_window.status_line.text()
    assert len(plain_window._cards()) == 3


def test_this_window_closes_when_the_administrator_copy_started(
    plain_window, monkeypatch, qapp
):
    monkeypatch.setattr(gui, "admin_restart", lambda: True)
    plain_window.admin_line.button.click()
    spin(qapp, 0.2)
    assert plain_window.isVisible() is False


def test_a_toll_refused_for_rights_offers_the_restart(plain_window, monkeypatch, qapp):
    drive_to_toll(qapp, plain_window, monkeypatch)
    assert plain_window.toll_admin.isHidden() is False

    def refused(emit):
        raise TollAdminRequired(toll._ADMIN_MESSAGE, next_step=toll._ADMIN_NEXT_STEP)

    monkeypatch.setattr(gui, "engine_toll", refused)
    plain_window.start_toll()
    assert settle(qapp, plain_window)
    assert plain_window.toll_refusal.button.isHidden() is False
    assert plain_window.toll_admin.isHidden()  # said once, not twice
    assert "Right-click" not in plain_window.toll_refusal.text()


# ----------------------------------------------------------------------
# Closing, keyboard, rest
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "step,waiting",
    [
        ("scan", "the scan to finish"),
        ("download", "the downloads to finish"),
        ("toll", "the restore point"),
        ("apply", "finish installing"),
        ("manifest", "the list to finish saving"),
    ],
)
def test_close_while_engine_is_working_is_refused(window, qapp, step, waiting):
    """Destroying a running worker thread makes Qt end the process, so
    the close is refused, and says what it is waiting for."""
    release = threading.Event()
    window._run_worker(
        step, lambda emit: release.wait(10), lambda _r: None, lambda _e: None
    )
    spin(qapp, 0.1)
    assert window.close() is False, "closed while its worker was running"
    assert window.isVisible()
    assert waiting in window.status_line.text()
    release.set()
    assert settle(qapp, window)
    assert window.close() is True


def test_enter_presses_the_main_action(window, monkeypatch, qapp):
    monkeypatch.setattr(gui, "engine_scan", lambda: fakes.small_pc())
    QTest.keyClick(window.focusWidget(), Qt.Key_Return)
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_MANIFEST
    started = []
    monkeypatch.setattr(
        gui, "engine_download",
        lambda r, s, emit: started.append(s) or ([], None),
    )
    window.search.setFocus()
    QTest.keyClick(window.search, Qt.Key_Return)  # typing, not choosing
    spin(qapp, 0.05)
    assert started == []
    window._rows["PCI-GPU"].checkbox.setFocus()
    QTest.keyClick(window._rows["PCI-GPU"].checkbox, Qt.Key_Return)
    assert settle(qapp, window)
    assert len(started) == 1


def test_a_held_enter_does_not_press_the_next_button(window, monkeypatch, qapp):
    drive_to_paid(qapp, window, monkeypatch)
    monkeypatch.setattr(gui, "engine_apply", fake_apply_ok)
    held = QKeyEvent(
        QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, "\r", True, 1
    )
    for target in (window.btn_cross, window):
        QApplication.sendEvent(target, held)
    assert window.pages.currentIndex() == gui._PAGE_TOLL
    assert window._busy() is False


def test_tab_visits_the_results_in_reading_order(window, monkeypatch, qapp):
    window.activateWindow()
    scan(qapp, window, monkeypatch, fakes.small_pc())
    window.search.setFocus(Qt.TabFocusReason)
    visited = []
    for _ in range(40):
        visited.append(window.focusWidget())
        window.focusNextPrevChild(True)
        if window.focusWidget() is window.search:
            break
    gpu = window._rows["PCI-GPU"]
    expected = [
        window.search, window.btn_all, window.btn_none, gpu.checkbox, gpu.notes,
        window._rows["PCI-NET"].checkbox, window._rows["HDA-1"].checkbox,
        window.btn_windows, window.btn_rescan, window.btn_manifest,
        window.btn_download,
    ]
    assert [w for w in visited if w in expected] == expected
    QApplication.sendEvent(
        window.btn_rescan, QFocusEvent(QEvent.FocusIn, Qt.TabFocusReason)
    )
    assert window.btn_rescan.property("ring") is True  # focus can be seen


def test_rows_and_chips_have_names_for_screen_readers(window, monkeypatch, qapp):
    scan(qapp, window, monkeypatch, fakes.small_pc())
    window.btn_windows.setChecked(True)
    for row in window._rows.values():
        assert row.accessibleName()
    gpu = window._rows["PCI-GPU"]
    assert gpu.checkbox.accessibleName() == (
        "Update GeForce GT 9999 Ti to version 582.78"
    )
    window.work_rows.fill(fakes.three_updates())
    row = window.work_rows.rows[0]
    row.set_state("warn", "NO LONGER OFFERED", "Gone.", settled=True)
    assert row.chip.accessibleName() == "Status: No longer offered"
    assert "No longer offered" in row.accessibleName()


def running_timers(window):
    return [w for w in window.findChildren(hud.Moving) if w.ticking]


def test_no_timer_runs_while_the_window_rests(window, monkeypatch, qapp):
    """The old window kept a 50 ms timer for life, which cost 7 percent
    of a processor core while nothing happened."""
    assert running_timers(window) == []
    scan(qapp, window, monkeypatch, fakes.small_pc())
    spin(qapp, 2.0)  # the light travels to the next step, then rests
    assert running_timers(window) == []
    monkeypatch.setattr(gui, "engine_toll", fake_toll_ok)
    monkeypatch.setattr(
        gui, "engine_download",
        lambda r, s, emit: ([fakes.staged(d) for d in fakes.three_updates()], None),
    )
    window.start_download()
    assert settle(qapp, window)
    window.start_toll()
    assert settle(qapp, window)
    spin(qapp, 2.0)
    assert window.ticket.stamp_progress == 1.0
    assert running_timers(window) == []
    assert not any(c.isActive() for c in hud._Clock._by_pace.values())


def test_motion_stops_while_the_window_is_minimized(window, monkeypatch, qapp):
    release = threading.Event()
    monkeypatch.setattr(
        gui, "engine_scan", lambda: release.wait(10) and fakes.small_pc()
    )
    window.start_scan()
    spin(qapp, 0.05)
    assert window.sweep in running_timers(window)
    window.showMinimized()
    spin(qapp, 0.05)
    assert running_timers(window) == []
    window.showNormal()
    spin(qapp, 0.05)
    assert window.sweep in running_timers(window)
    release.set()
    assert settle(qapp, window)


@pytest.mark.parametrize("free", [(1280, 672), (1366, 720), (3840, 2080)])
def test_the_window_fits_small_and_large_screens(window, monkeypatch, free):
    class Screen:
        def availableGeometry(self):
            return QRect(0, 0, *free)

    monkeypatch.setattr(window, "screen", lambda: Screen())
    window._open_at_a_good_size()
    assert window.width() <= free[0] and window.height() + 40 <= free[1]
    assert window.minimumHeight() <= window.height()
    assert window.width() >= 1100 and window.height() >= 600


def test_no_screen_needs_more_than_the_smallest_window(window, monkeypatch, qapp):
    assert window.centralWidget().minimumSizeHint().width() <= 760
    scan(qapp, window, monkeypatch, fakes.big_pc())
    window.resize(window.minimumSize())
    spin(qapp, 0.1)
    bottom = window.btn_download.mapTo(window, QPoint(0, window.btn_download.height()))
    assert bottom.y() <= window.height()
    assert window.rows_scroll.viewport().height() >= 120


# ----------------------------------------------------------------------
# Title bar, icon, package
# ----------------------------------------------------------------------


def test_title_bar_colors_are_cosmetic():
    assert titlebar._colorref("#07090b") == 0x0B0907
    assert titlebar.paint(0, theme.BG, theme.TEXT, theme.PANEL_BORDER) is False


def test_the_icon_file_holds_every_size_and_matches_its_source(qapp):
    data = (ROOT / "packaging" / "charon.ico").read_bytes()
    _zero, kind, count = struct.unpack_from("<HHH", data)
    sizes = [data[6 + 16 * i] or 256 for i in range(count)]
    assert kind == 1
    assert sizes == [16, 20, 24, 32, 40, 48, 64, 128, 256]
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "make_icon", ROOT / "packaging" / "make_icon.py"
    )
    maker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(maker)
    assert maker.SIZES == tuple(sizes)
    small = hud.icon_pixmap(16).toImage()
    light = small.pixelColor(8, 5)
    boat = small.pixelColor(8, 11)
    assert light.red() > 180 and boat.green() > 140  # a light over a boat


def test_the_version_is_written_in_one_place():
    spec = (ROOT / "packaging" / "Charon.spec").read_text(encoding="utf-8")
    from charon import __version__

    assert __version__ not in spec
    assert "__init__.py" in spec


# ----------------------------------------------------------------------
# Brand pins: contrast and the no-purple law
# ----------------------------------------------------------------------


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))

    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _ratio(fg: str, bg: str) -> float:
    la, lb = _luminance(fg), _luminance(bg)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("name,pair", sorted(theme.TEXT_PAIRINGS.items()))
def test_text_pairings_meet_wcag_contrast(name, pair):
    fg, bg = pair
    assert _ratio(fg, bg) >= 4.5, f"{name}: {_ratio(fg, bg):.2f}:1"


def test_palette_is_charons_own_styx_palette():
    """The namesake pin: these exact values ARE Charon's identity
    — the Styx palette (charcoal-slate, river aqua, obol gold),
    design-proven for contrast before it landed. A drive-by
    recolor, including back to the shared house green, fails
    here on purpose. The danger red is the fleet constant."""
    expected = {
        "BG": "#07090b",
        "PANEL": "#0d1216",
        "PANEL_BORDER": "#22303a",
        "INPUT_BG": "#0a0e11",
        "TEXT": "#e8eef0",
        "TEXT_FAINT": "#93a7b1",
        "PRIMARY": "#2fbfa8",
        "PRIMARY_DARK_TEXT": "#04120f",
        "ACCENT": "#bfa05a",
        "DISABLED_TEXT": "#7e939e",
        "RED": "#b03a2e",
        "RED_TEXT": "#ffffff",
    }
    for name, value in expected.items():
        assert getattr(theme, name) == value, name
    assert theme.STAMP == theme.PRIMARY


@pytest.mark.parametrize("state", sorted(theme.CHIP_STYLES))
def test_chip_text_meets_wcag_contrast(state):
    text, _edge, fill = theme.CHIP_STYLES[state]
    assert _ratio(text, fill) >= 4.5


def test_palette_contains_no_purple():
    import colorsys

    palette = {
        name: getattr(theme, name)
        for name in dir(theme)
        if name.isupper() and isinstance(getattr(theme, name), str)
        and getattr(theme, name).startswith("#")
    }
    assert palette, "palette constants not found"
    for name, hex_value in palette.items():
        h = hex_value.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
        hue, _light, sat = colorsys.rgb_to_hls(r, g, b)
        degrees = hue * 360
        if sat > 0.08:
            assert not (240 <= degrees <= 320), (
                f"{name}={hex_value} sits in the purple band "
                f"({degrees:.0f}°)"
            )


# ----------------------------------------------------------------------
# Every main state can be drawn
# ----------------------------------------------------------------------


def test_every_screen_draws(window, monkeypatch, qapp, tmp_path):
    """Kept in the test's own folder: pictures do not belong in the
    repository, and the old folder was left behind after each run."""

    def grab(name):
        spin(qapp, 0.05)
        path = tmp_path / f"{name}.png"
        assert window.grab().save(str(path))
        assert path.stat().st_size > 4000, f"{name} looks blank"

    grab("start")
    release = threading.Event()
    monkeypatch.setattr(
        gui, "engine_scan", lambda: release.wait(10) and fakes.big_pc()
    )
    window.start_scan()
    grab("scanning")
    release.set()
    assert settle(qapp, window)
    grab("results")
    devices = [d for d in fakes.big_pc().devices if d.update]
    cross(
        qapp, window, monkeypatch, fakes.big_pc(),
        [fakes.applied(d) for d in devices],
        [fakes.crossing(devices[0]), fakes.restart_event()],
    )
    grab("summary")
    for page, name in ((gui._PAGE_WORK, "work"), (gui._PAGE_TOLL, "toll")):
        window._show_page(page)
        grab(name)


# ----------------------------------------------------------------------
# The engine thread
# ----------------------------------------------------------------------


@pytest.mark.skipif(
    not os.sys.platform.startswith("win"),
    reason="COM apartment behaviour is Windows-only",
)
def test_engine_worker_can_use_com_on_windows(window, qapp):
    """Every step gets a new thread, and each must reach the real
    Windows Update session. The first thread of a process always
    could; the second never did without a COM session of its own, so
    one worker proves nothing."""
    from charon.com_scope import run_in_com

    outcomes = []

    def engine():
        import win32com.client

        session = win32com.client.Dispatch("Microsoft.Update.Session")
        return session.CreateUpdateSearcher() is not None

    for _step in range(3):
        worker = gui.EngineWorker(lambda emit: run_in_com(engine))
        worker.succeeded.connect(outcomes.append)
        worker.failed.connect(outcomes.append)
        worker.start()
        assert worker.wait(15000), "worker thread did not finish"
        qapp.processEvents()
    assert outcomes == [True] * 3


@pytest.mark.skipif(
    not os.sys.platform.startswith("win"),
    reason="real WUA API shape is Windows-only",
)
def test_real_session_shape_and_update_collection_coclass():
    """Probe/guard, Windows-only: pin the two WUA shapes the kit
    hunt found the seams getting wrong, against the real API.

    1. IUpdateSession has NO CreateUpdateCollection member — both
       batch seams asked it for one, which fails on a real PC
       before any download or install can begin.
    2. A collection is its own coclass: Dispatch of
       Microsoft.Update.UpdateColl yields an empty collection —
       the shape both seams now build through their collection
       factory.

    The objects live inside the COM scope, which frees them before it
    closes COM. Freed later, they crash the process.
    """
    from charon.com_scope import run_in_com

    def probe():
        import win32com.client

        session = win32com.client.Dispatch("Microsoft.Update.Session")
        with pytest.raises(Exception):
            session.CreateUpdateCollection()
        collection = win32com.client.Dispatch(
            "Microsoft.Update.UpdateColl"
        )
        assert int(collection.Count) == 0

    run_in_com(probe)


def test_engine_worker_drops_its_callable_after_running(qapp):
    """Sweep #3: a finished worker must not keep its callable —
    and whatever the callable closed over — alive. The worker
    stays a child of the window after its step; the closure must
    not stay with it."""
    seen = {}

    def fn(emit):
        return 41

    worker = gui.EngineWorker(fn)
    worker.succeeded.connect(lambda result: seen.update(result=result))
    worker.start()
    assert worker.wait(10000)
    qapp.processEvents()
    assert seen.get("result") == 41
    assert worker._fn is None


# ----------------------------------------------------------------------
# Phase 6 — the passenger manifest button (B-5)
# ----------------------------------------------------------------------


def test_manifest_button_saves_the_current_report(window, monkeypatch, qapp):
    monkeypatch.setattr(gui, "engine_scan", lambda: make_report())
    seen = {}

    def fake_manifest(report, emit=None):
        seen["report"] = report
        return Path("charon-passenger-manifest.json")

    monkeypatch.setattr(gui, "engine_manifest", fake_manifest)
    window.start_scan()
    assert settle(qapp, window)
    assert window.btn_manifest.isEnabled()
    window.start_manifest_export()
    assert settle(qapp, window)
    assert seen["report"] is window._report
    assert "Passenger manifest saved" in window.status_line.text()
    assert "charon-passenger-manifest.json" in window.status_line.text()
    # Saving a record never moves the owner off the manifest page.
    assert window.pages.currentIndex() == gui._PAGE_MANIFEST


def test_manifest_button_failure_is_a_designed_screen(window, monkeypatch, qapp):
    from charon.manifest import ManifestExportError

    monkeypatch.setattr(gui, "engine_scan", lambda: make_report())

    def refused(report, emit=None):
        raise ManifestExportError(
            "Charon couldn't write the passenger manifest file.",
            detail="fake disk detail",
        )

    monkeypatch.setattr(gui, "engine_manifest", refused)
    window.start_scan()
    assert settle(qapp, window)
    window.start_manifest_export()
    assert settle(qapp, window)
    assert window.pages.currentIndex() == gui._PAGE_MESSAGE
    assert window.message_title.text() == "The passenger manifest couldn't be saved"
    assert "couldn't write the passenger manifest" in window.message_body.text()
    assert "fake disk detail" not in window.message_body.text()


def test_headline_when_a_source_answered_only_in_part():
    from charon.model import SourceStatus

    report = fakes.small_pc(("ms_catalog",))
    report.source_status = [
        SourceStatus(s.id, s.label, s.answered, partial=not s.answered)
        for s in report.source_status
    ]
    said = "Microsoft Update Catalog answered only in part"
    assert gui.scan_headline(report) == f"3 updates found, but {said}"


def test_an_offer_with_a_caution_says_so_and_is_not_picked(
    qapp, window, monkeypatch
):
    from dataclasses import replace

    devices = fakes.three_updates()
    careful = replace(devices[0].update, caution="Something can go missing.")
    devices[0] = replace(devices[0], update=careful)
    scan(qapp, window, monkeypatch, fakes.report(devices))
    careful, *others = window._cards()
    assert not careful.is_checked() and all(c.is_checked() for c in others)
    assert careful.caution.text() == "Something can go missing."
    assert not careful.caution.isHidden() and others[0].caution.isHidden()
    assert window.btn_download.text() == "Download 2 drivers"
