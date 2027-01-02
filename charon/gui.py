"""Charon's window: the Crossing as one guided journey.

One window, one flow, in a fixed order: Scan, Download, the Toll,
Apply. The engine underneath runs in that order, so the window does
not pretend otherwise:

- Installing cannot be reached until the toll was paid in this
  window. The button is only the visible half of the lock: the
  engine proves the restore point again when the crossing begins,
  and when that fails the owner comes back to the toll screen.
- Every engine call runs on a worker thread. The screen moves from
  the same events the command line prints, never ahead of the work.
- Every outcome has a screen of its own in plain words. Raw error
  text goes to the log only.
- The window holds no capability. It calls the engine functions
  below, which tests replace with fakes.
"""

from __future__ import annotations

import inspect
import logging
import sys

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import cli, hud, theme, titlebar, toll
from .apply import (
    EVENT_APPLY_HELD,
    EVENT_CROSSING_COMPLETED,
    EVENT_CROSSING_STARTED,
    EVENT_REBOOT_REQUIRED,
    StagedEntry,
)
from .download import (
    EVENT_UPDATE_COMPLETED,
    EVENT_UPDATE_PROGRESS,
    EVENT_UPDATE_STARTED,
)
from .hud import ActionButton, label
from .model import STATUS_UNKNOWN, STATUS_UP_TO_DATE, STATUS_UPDATE_AVAILABLE
from .theme import SPACE_1, SPACE_2, SPACE_3, SPACE_4, SPACE_5, SPACE_6
from .toll import EVENT_TOLL_PAID, TollAdminRequired, TollUnpaid

try:
    from . import elevation
except ImportError:  # an engine from before 1.1.0
    elevation = None

log = logging.getLogger("charon.gui")

EVENT_SCAN_PROGRESS = "scan_progress"


# ----------------------------------------------------------------------
# Engine functions (the real pipeline; tests replace them)
# ----------------------------------------------------------------------


def _accepts(fn, name: str) -> bool:
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters


def engine_scan(emit=None):
    """Which drivers are here, and what is offered for them."""
    if _accepts(cli.run_scan, "emit"):
        return cli.run_scan(emit=emit)
    return cli.run_scan()


def engine_download(report, selection, emit):
    """Fetch the chosen drivers. Installs nothing."""
    return cli.run_download(report, selection, emit=emit)


def engine_toll(emit):
    """Make the restore point and verify that it exists."""
    return toll.pay_toll(emit=emit)


def engine_apply(emit, only):
    """Install what this visit downloaded, one at a time. ``only`` is
    always passed: an engine that cannot limit itself to it must fail
    here, not install something the screen never showed."""
    return cli.run_apply(emit=emit, only=only)


def engine_manifest(report, emit=None):
    """Write the keepable list to the Documents folder."""
    from .manifest import default_manifest_path

    _manifest, path = cli.run_manifest(report, default_manifest_path())
    return path


def admin_state() -> bool | None:
    """Whether Charon runs as administrator, ``None`` if unknown."""
    if elevation is None:
        return None
    try:
        return bool(elevation.is_elevated())
    except Exception as exc:
        log.warning("administrator state unknown: %s", exc)
        return None


def admin_restart() -> bool:
    """Ask Windows to start Charon as administrator. True: it did."""
    return elevation is not None and bool(elevation.relaunch_elevated())


def open_link(url: QUrl) -> bool:
    return QDesktopServices.openUrl(url)


# ----------------------------------------------------------------------
# Words and numbers for the screen
# ----------------------------------------------------------------------

SOURCE_LABELS = {
    "windows_update": "Windows Update",
    "ms_catalog": "Microsoft Update Catalog",
    "nvidia": "NVIDIA",
    "intel": "Intel",
}

_NO_DRIVER_INSTALLED = 28  # Device Manager's problem code


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _join(names) -> str:
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _day(value) -> str:
    return f"{value:%b} {value.day}, {value.year}" if value else "No date"


def _size(count) -> str:
    if not count or count < 0:
        return ""
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20)):
        if count >= step:
            amount = count / step
            return f"{amount:.{1 if amount < 10 else 0}f} {unit}"
    return f"{max(1, round(count / 1024))} KB"


def _user_message(exc: Exception, fallback: str) -> str:
    """A designed failure's own words, or a plain fallback. Raw
    exception text is for the log, never the screen."""
    return getattr(exc, "user_message", "") or fallback


def safe_link(text) -> QUrl | None:
    """The address if it is a plain https one, otherwise ``None``.
    It came from the internet, so nothing else is ever opened."""
    url = QUrl(str(text or "").strip(), QUrl.StrictMode)
    if (
        url.isValid()
        and url.scheme().lower() == "https"
        and url.host()
        and not url.userInfo()
    ):
        return url
    return None


def source_label(update) -> str:
    return (
        getattr(update, "source_label", "")
        or SOURCE_LABELS.get(getattr(update, "source", ""), "")
        or "Windows Update"
    )


def scan_sources(report) -> list[tuple[str, str, bool, str]]:
    """(id, label, answered, message) for every source asked."""
    known = getattr(report, "source_status", None)
    if known:
        return [
            (s.id, s.label or SOURCE_LABELS.get(s.id, s.id), bool(s.answered),
             s.message or "")
            for s in known
        ]
    if not report.sources:
        return []
    answered = any("Windows Update" in s for s in report.sources)
    return [("windows_update", "Windows Update", answered, "")]


def partial_sources(report) -> list[str]:
    """Sources that answered for some devices and then no more."""
    return [
        s.label or SOURCE_LABELS.get(s.id, s.id)
        for s in getattr(report, "source_status", None) or []
        if not s.answered and getattr(s, "partial", False)
    ]


def _what_is_missing(report) -> str:
    """Which sources did not answer, or not completely; "" if none."""
    partial = partial_sources(report)
    silent = [
        name
        for _, name, answered, _ in scan_sources(report)
        if not answered and name not in partial
    ]
    said = []
    if silent:
        said.append(f"{_join(silent)} did not answer")
    if partial:
        said.append(f"{_join(partial)} answered only in part")
    return " and ".join(said)


def open_offers(report) -> list:
    """Devices with an offer that could not be compared. Charon does
    not pick these; the owner is told about them."""
    return [
        d for d in report.devices if d.status == STATUS_UNKNOWN and d.update
    ]


def not_checked(report) -> int:
    """Devices no source answered for."""
    return sum(
        1
        for d in report.devices
        if d.status == STATUS_UNKNOWN
        and not d.update
        and not getattr(d, "checked_by", ())
    )


def scan_headline(report) -> str:
    """One true sentence about the scan. It never says that a driver
    is the newest there is, only what the sources said."""
    missing = _what_is_missing(report)
    updates = report.updates_available
    if updates:
        found = f"{_plural(updates, 'update')} found"
        return found + (f", but {missing}" if missing else "")
    if missing:
        sources = scan_sources(report)
        if not partial_sources(report) and not any(s[2] for s in sources):
            missing = "No source answered"
        return f"{missing}, so this check is not complete"
    strays, unsure = len(report.unmatched_updates), len(open_offers(report))
    if strays or unsure:
        problem = (
            "match or compare" if strays and unsure
            else "compare" if unsure
            else "match to a device"
        )
        return (
            f"{_plural(strays + unsure, 'update')} offered that Charon "
            f"could not {problem}"
        )
    return "Nothing newer is offered by the sources that answered"


def _unverified_text(report) -> str:
    """What could not be checked, in numbers."""
    parts = []
    silent = [name for _, name, answered, _ in scan_sources(report) if not answered]
    if silent:
        parts.append(f"Scan again later to ask {_join(silent)}.")
    unheard = not_checked(report)
    if unheard:
        parts.append(
            f"No source answered for {_plural(unheard, 'driver')}. That does "
            f"not mean a driver is old. Its maker may offer a newer one on "
            f"its own site."
        )
    offers = len(report.unmatched_updates) + len(open_offers(report))
    if offers:
        parts.append(
            f"Charon could not place {_plural(offers, 'offered update')}, so "
            f"it will not install {'it' if offers == 1 else 'them'}. The list "
            f"shows {'it' if offers == 1 else 'them'}."
        )
    return " ".join(parts) or "Charon could not check everything."


def _clean_text(report) -> str:
    asked = [name for _, name, answered, _ in scan_sources(report) if answered]
    return (
        f"Charon asked {_join(asked) or 'Windows Update'}, and got an answer "
        f"for each driver in the list. A maker may still offer a newer one "
        f"on its own site."
    )


def is_maker_driver(device) -> bool:
    group = getattr(device, "group", "")
    if group:
        return group != "windows"
    return not device.driver.provider.strip().lower().startswith("microsoft")


def _asked(device, labels: dict) -> str:
    checked = getattr(device, "checked_by", None)
    if checked:
        return ", ".join(labels.get(s, s) for s in checked)
    if device.status == STATUS_UP_TO_DATE:
        return "Windows Update"  # the only source there was before 1.1.0
    return "No answer"


def driver_view(device, key: str, labels: dict = SOURCE_LABELS) -> dict:
    """Everything one driver shows, as plain text."""
    driver, update = device.driver, device.update
    missing = getattr(driver, "problem_code", None) == _NO_DRIVER_INSTALLED
    version = driver.version.strip() or ("None yet" if missing else "Unknown")
    name = driver.device_name.strip()
    if not name:
        kind = driver.device_class.strip()
        name = f"Device without a name ({kind})" if kind else "Device without a name"
    view = {
        "key": key,
        "name": name,
        "maker": driver.provider.strip() or "Maker not given",
        "version": version,
        "date": _day(driver.driver_date),
        "asked": _asked(device, labels),
    }
    if update is not None:
        link = safe_link(getattr(update, "release_notes_url", ""))
        view |= {
            # Some makers count differently from Windows. Both numbers on
            # a card must be of one kind, or nobody can compare them.
            "version": getattr(update, "installed_as", "") or version,
            "new_version": update.version or "Not given",
            "new_date": _day(update.driver_date),
            "source": source_label(update),
            "size": _size(getattr(update, "size_bytes", None)) or "Size not given",
            "security": bool(getattr(update, "is_security", False)),
            "notes_url": link.toString(QUrl.FullyEncoded) if link else "",
            "caution": getattr(update, "caution", ""),
        }
    view["search"] = " ".join(
        (name, driver.provider, driver.version, driver.device_class,
         update.title if update else "", view.get("source", ""))
    ).casefold()
    return view


# Result word -> chip state and text.
DOWNLOAD_STATES = {
    "succeeded": ("done", "DOWNLOADED"),
    "succeeded_with_errors": ("warn", "WITH WARNINGS"),
    "no_longer_available": ("warn", "NO LONGER OFFERED"),
    "skipped": ("held", "SKIPPED"),
}
APPLY_STATES = {
    "succeeded": ("done", "INSTALLED"),
    "succeeded_with_errors": ("warn", "WITH WARNINGS"),
    "no_longer_available": ("warn", "NO LONGER OFFERED"),
    "eula_not_accepted": ("warn", "TERMS NOT ACCEPTED"),
    "skipped": ("held", "HELD BACK"),
}
NO_RESULT = (
    "warn",
    "NO RESULT",
    "Charon got no result for this driver, so it counts as not done.",
)

#: What the window is waiting for when it refuses to close.
WAITING_FOR = {
    "scan": "the scan to finish",
    "download": "the downloads to finish",
    "toll": "Windows to finish the restore point",
    "apply": "Windows to finish installing your drivers",
    "manifest": "the list to finish saving",
}


# ----------------------------------------------------------------------
# The engine on a thread, its events on the window's thread
# ----------------------------------------------------------------------


class EngineWorker(QThread):
    """Runs one engine call, forwards its events, and ends with
    exactly one of ``succeeded`` or ``failed``."""

    event_emitted = Signal(object)
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        # Let go of the callable first: the worker outlives its step,
        # and must not keep the scan's live objects alive with it.
        fn, self._fn = self._fn, None
        try:
            result = fn(self.event_emitted.emit)
        except Exception as exc:
            log.warning("engine step failed: %s", exc, exc_info=True)
            self.failed.emit(exc)
            return
        self.succeeded.emit(result)


# ----------------------------------------------------------------------
# A list of chosen drivers
# ----------------------------------------------------------------------


class RowList(QWidget):
    """One :class:`hud.WorkRow` per chosen driver. Rows are found by
    device id; many devices share a name."""

    def __init__(self, name: str, compact: bool = False, parent=None):
        super().__init__(parent)
        self._compact = compact
        self.setAccessibleName(name)
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(SPACE_2)
        self.rows: list[hud.WorkRow] = []

    def fill(self, devices) -> None:
        for row in self.rows:
            row.hide()
            self._box.removeWidget(row)
            row.deleteLater()
        self.rows = []
        for device in devices:
            view = driver_view(device, "")
            size = getattr(device.update, "size_bytes", None)
            facts = f"Version {view['new_version']} from {view['source']}"
            row = hud.WorkRow(
                device.driver.device_id or device.driver.device_name,
                view["name"],
                facts + (f", {_size(size)}" if size else ""),
                device.update.title,
                size,
                self._compact,
            )
            self._box.addWidget(row)
            self.rows.append(row)

    def by_token(self, token: str) -> list[hud.WorkRow]:
        token = (token or "").lower()
        return [r for r in self.rows if token and r.token.lower() == token]

    def for_event(self, event) -> list[hud.WorkRow]:
        device_id = getattr(event, "device_id", "")
        if device_id:
            return self.by_token(device_id)
        # An event without an id speaks for its update, so for every
        # device that shares it. A name counts only if it is unique.
        shared = [r for r in self.rows if event.title and r.title == event.title]
        if shared:
            return shared
        named = [r for r in self.rows if r.name == event.device_name]
        return named if len(named) == 1 else []


# ----------------------------------------------------------------------
# The window
# ----------------------------------------------------------------------

_PAGE_WELCOME = 0
_PAGE_SCANNING = 1
_PAGE_MANIFEST = 2
_PAGE_WORK = 3
_PAGE_TOLL = 4
_PAGE_SUMMARY = 5
_PAGE_MESSAGE = 6


class MainWindow(QMainWindow):
    """Charon's one window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("CHARON.EXE - Sentinel Safeguard Driver Updater")
        self._report = None
        self._worker: EngineWorker | None = None
        self._active_step = ""
        self._rows: dict[str, QWidget] = {}
        self._devices: dict[str, object] = {}
        self._windows_drivers: list = []
        self._makers_count = 0
        self._labels = dict(SOURCE_LABELS)
        self._choice: list = []
        self._download_results: list = []
        self._toll_record = None
        self._message_primary_action = None
        self._elevated = admin_state()
        self._framed = False

        ground = hud.NightBackdrop()
        self.setCentralWidget(ground)
        root = QVBoxLayout(ground)
        root.setContentsMargins(SPACE_5, SPACE_4, SPACE_5, SPACE_3)
        root.setSpacing(SPACE_3)
        self.journey = hud.JourneyWidget()
        root.addWidget(self.journey)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self.status_line = hud.ElidedLabel("", "statusLine")
        self.status_line.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.status_line.setMinimumHeight(18)
        root.addWidget(self.status_line)

        self._build_welcome_page()
        self._build_scanning_page()
        self._build_manifest_page()
        self._build_work_page()
        self._build_toll_page()
        self._build_summary_page()
        self._build_message_page()
        self._show_admin_state()
        self._show_page(_PAGE_WELCOME)
        self._open_at_a_good_size()

    def _open_at_a_good_size(self) -> None:
        """Fit the free part of the screen, whatever its scaling."""
        self.setMinimumSize(760, 540)
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1120, 720)
            return
        free = screen.availableGeometry()
        frame = 40  # the title bar and borders around the client area
        width = min(1160, int(free.width() * 0.94))
        height = min(780, free.height() - frame - SPACE_3)
        self.setMinimumSize(min(760, width), min(540, height))
        self.resize(width, height)
        self.move(
            free.x() + (free.width() - width) // 2,
            free.y() + max(0, (free.height() - height - frame) // 2),
        )

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------

    def _page(self, widest: int) -> QVBoxLayout:
        """A page with one centered column, so lines stay readable on
        a large screen."""
        page = QWidget()
        sides = QHBoxLayout(page)
        sides.setContentsMargins(0, 0, 0, 0)
        column = QWidget()
        column.setMaximumWidth(widest)
        sides.addStretch(1)
        sides.addWidget(column, 1000)
        sides.addStretch(1)
        box = QVBoxLayout(column)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(SPACE_3)
        self.pages.addWidget(page)
        return box

    @staticmethod
    def _scroller(box, name: str) -> tuple[QScrollArea, QVBoxLayout]:
        """The part of a page that scrolls when the window is small."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setAccessibleName(name)
        body = QWidget()
        body.setObjectName("scrollBody")
        inner = QVBoxLayout(body)
        inner.setContentsMargins(0, 0, 0, SPACE_2)
        inner.setSpacing(SPACE_3)
        area.setWidget(body)
        box.addWidget(area, 1)
        return area, inner

    @staticmethod
    def _heading(box, title: str = "", hint: str = ""):
        words = QVBoxLayout()
        words.setSpacing(SPACE_1)
        title_label = label(title, "screenTitle", wrap=True)
        hint_label = label(hint, "screenHint", wrap=True)
        words.addWidget(title_label)
        words.addWidget(hint_label)
        box.addLayout(words)
        return title_label, hint_label

    def _build_welcome_page(self) -> None:
        box = self._page(1180)
        box.setSpacing(0)
        box.addStretch(2)
        box.addWidget(hud.FerryScene(), 5)
        box.addSpacing(SPACE_2)
        wordmark = QHBoxLayout()
        wordmark.setSpacing(0)
        wordmark.addStretch(1)
        wordmark.addWidget(label("CHARON", "wordmark"))
        wordmark.addWidget(label(".EXE", "wordmarkEnd"))
        wordmark.addStretch(1)
        box.addLayout(wordmark)
        box.addSpacing(SPACE_2)
        for text, role in (
            (
                "Charon asks Windows Update, Microsoft's driver catalog and "
                "the hardware makers NVIDIA and Intel for newer drivers.",
                "lead",
            ),
            (
                "It installs only what you pick, and only after making a "
                "restore point you can go back to.",
                "screenHint",
            ),
        ):
            line = label(text, role, wrap=True)
            line.setAlignment(Qt.AlignCenter)
            box.addWidget(line)
            box.addSpacing(SPACE_1)
        box.addSpacing(SPACE_4)
        self.btn_scan = ActionButton("Scan for driver updates", "primary")
        self.btn_scan.setProperty("big", "true")
        self.btn_scan.clicked.connect(self.start_scan)
        box.addWidget(self.btn_scan, 0, Qt.AlignHCenter)
        box.addSpacing(SPACE_3)
        self.admin_line = hud.AdminLine()
        self.admin_line.button.clicked.connect(self.restart_as_admin)
        box.addWidget(self.admin_line)
        box.addStretch(3)
        box.addSpacing(SPACE_4)
        box.addWidget(hud.JourneyWidget(captions=True))
        box.addStretch(1)

    def _build_scanning_page(self) -> None:
        box = self._page(820)
        box.addStretch(1)
        sides = QHBoxLayout()
        sides.setSpacing(SPACE_6 + SPACE_3)
        self.sweep = hud.SweepWidget()
        sides.addWidget(self.sweep, 0, Qt.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(SPACE_3)
        self._heading(
            words,
            "Scanning this PC",
            "This can take two minutes. Nothing changes during a scan.",
        )
        self.scan_bar = hud.ThinBar("Scan")
        words.addWidget(self.scan_bar)
        self.scan_clock = hud.Elapsed()
        words.addWidget(self.scan_clock)
        self.scan_log = hud.StepLog()
        words.addWidget(self.scan_log)
        sides.addLayout(words, 1)
        box.addLayout(sides)
        box.addStretch(2)

    def _build_manifest_page(self) -> None:
        box = self._page(1240)
        top = QHBoxLayout()
        top.setSpacing(SPACE_5)
        words = QVBoxLayout()
        self.manifest_title, self.manifest_hint = self._heading(words)
        top.addLayout(words, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search your drivers")
        self.search.setAccessibleName("Search your drivers")
        self.search.setMaxLength(100)
        self.search.setFixedWidth(250)
        self.search.textChanged.connect(self._filter_rows)
        top.addWidget(self.search, 0, Qt.AlignTop)
        box.addLayout(top)
        self.source_strip = hud.SourceStrip()
        box.addWidget(self.source_strip)

        self.rows_scroll, rows = self._scroller(box, "Your drivers")
        self.empty_panel = hud.Notice("info")
        self.unverified_panel = hud.Notice("info")
        rows.addWidget(self.empty_panel)
        rows.addWidget(self.unverified_panel)

        self._updates_head = QWidget()
        head = QHBoxLayout(self._updates_head)
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(label("Updates", "sectionTitle"))
        head.addStretch(1)
        self.btn_all = ActionButton("Select all", "link")
        self.btn_all.clicked.connect(lambda: self._pick_all(True))
        self.btn_none = ActionButton("Select none", "link")
        self.btn_none.clicked.connect(lambda: self._pick_all(False))
        head.addWidget(self.btn_all)
        head.addWidget(self.btn_none)
        rows.addWidget(self._updates_head)
        self._updates_box = QVBoxLayout()
        self._updates_box.setSpacing(SPACE_2)
        rows.addLayout(self._updates_box)

        self._unmatched_head = hud.ElidedLabel(
            "Offered, but Charon could not place it", "sectionTitle"
        )
        rows.addWidget(self._unmatched_head)
        self._unmatched_box = QVBoxLayout()
        self._unmatched_box.setSpacing(SPACE_2)
        rows.addLayout(self._unmatched_box)

        self._makers_head = QWidget()
        head = QHBoxLayout(self._makers_head)
        head.setContentsMargins(0, SPACE_2, 0, 0)
        self._makers_title = hud.ElidedLabel(role="sectionTitle")
        head.addWidget(self._makers_title)
        head.addWidget(label("Oldest first", "note"))
        head.addStretch(1)
        rows.addWidget(self._makers_head)
        self._makers_panel, self._makers_box = self._line_panel()
        rows.addWidget(self._makers_panel)

        self.btn_windows = hud.Disclosure()
        self.btn_windows.toggled.connect(self._filter_rows)
        rows.addWidget(self.btn_windows, 0, Qt.AlignLeft)
        self._windows_panel, self._windows_box = self._line_panel()
        rows.addWidget(self._windows_panel)

        self._no_match = label(role="screenHint")
        self._no_match.setAlignment(Qt.AlignCenter)
        rows.addWidget(self._no_match)
        # Notes from the scan belong on the screen, never only in the
        # log: a scan that is half blind must not look complete.
        self.warnings_label = label(role="note", wrap=True)
        rows.addWidget(self.warnings_label)
        rows.addStretch(1)

        self.admin_notice = hud.Notice("warn", slim=True)
        self.admin_notice.set_text(
            "Installing needs administrator rights. Restart Charon now, so "
            "you do not have to start over after the download."
        )
        self._give_admin_button(self.admin_notice)
        box.addWidget(self.admin_notice)

        footer = QHBoxLayout()
        footer.setSpacing(SPACE_2)
        self.btn_rescan = ActionButton("Scan again")
        self.btn_rescan.clicked.connect(self.start_scan)
        footer.addWidget(self.btn_rescan)
        self.btn_manifest = ActionButton("Save this list")
        self.btn_manifest.setToolTip(
            hud.tip("Saves a list of your drivers in your Documents folder.")
        )
        self.btn_manifest.clicked.connect(self.start_manifest_export)
        footer.addWidget(self.btn_manifest)
        footer.addStretch(1)
        self.choice_label = label(role="note")
        footer.addWidget(self.choice_label)
        footer.addSpacing(SPACE_2)
        self.btn_download = ActionButton("Download", "primary")
        self.btn_download.clicked.connect(self.start_download)
        footer.addWidget(self.btn_download)
        # With nothing to download, scanning again is the main action.
        self.btn_rescan_main = ActionButton("Scan again", "primary")
        self.btn_rescan_main.clicked.connect(self.start_scan)
        self.btn_rescan_main.setVisible(False)
        footer.addWidget(self.btn_rescan_main)
        box.addLayout(footer)

    @staticmethod
    def _line_panel():
        panel = QFrame()
        panel.setObjectName("panel")
        lines = QVBoxLayout(panel)
        lines.setContentsMargins(1, SPACE_1, 1, SPACE_1)
        lines.setSpacing(0)
        lines.addWidget(
            hud.DriverLine(
                {
                    "key": "", "search": "", "name": "Device", "maker": "Maker",
                    "version": "Version", "date": "Driver date",
                    "asked": "Answered by",
                },
                heading=True,
            )
        )
        return panel, lines

    def _build_work_page(self) -> None:
        """Downloading and installing share one page: a total, and a
        row for every chosen driver."""
        box = self._page(1000)
        self.work_title, self.work_hint = self._heading(box)
        box.addSpacing(SPACE_1)
        self.total_bar = hud.ThinBar("All drivers")
        box.addWidget(self.total_bar)
        self.total_label = label(role="note")
        box.addWidget(self.total_label)
        box.addSpacing(SPACE_1)
        self._work_scroll, inner = self._scroller(box, "Chosen drivers")
        self.work_rows = RowList("Chosen drivers")
        inner.addWidget(self.work_rows)
        inner.addStretch(1)
        self.reboot_banner = hud.Notice("warn")
        self.reboot_banner.setVisible(False)
        box.addWidget(self.reboot_banner)

    def _build_toll_page(self) -> None:
        box = self._page(1000)
        self._heading(
            box,
            "The toll",
            "The toll is a restore point. Without one that Windows confirms, "
            "nothing is installed.",
        )
        _area, inner = self._scroller(box, "The toll")
        self.ticket = hud.TollTicketWidget()
        inner.addWidget(self.ticket)
        self.toll_admin = hud.Notice("warn")
        self.toll_admin.set_text(
            "Making a restore point needs administrator rights, and Charon "
            "does not have them now.",
            "After the restart Charon begins with a new scan.",
        )
        self._give_admin_button(self.toll_admin)
        inner.addWidget(self.toll_admin)
        self.toll_refusal = hud.Notice("bad")
        self._give_admin_button(self.toll_refusal)
        self.toll_refusal.setVisible(False)
        inner.addWidget(self.toll_refusal)
        self.crossing_title = label(role="sectionTitle")
        inner.addWidget(self.crossing_title)
        self.toll_rows = RowList("Drivers in this crossing", compact=True)
        inner.addWidget(self.toll_rows)
        inner.addStretch(1)

        footer = QHBoxLayout()
        self.btn_back_drivers = ActionButton("Back to the drivers")
        self.btn_back_drivers.clicked.connect(self._back_to_drivers)
        footer.addWidget(self.btn_back_drivers)
        footer.addStretch(1)
        self.btn_pay = ActionButton("Pay the toll", "primary")
        self.btn_pay.clicked.connect(self.start_toll)
        footer.addWidget(self.btn_pay)
        self.btn_cross = ActionButton("Begin the crossing", "primary")
        self.btn_cross.clicked.connect(self.start_apply)
        footer.addWidget(self.btn_cross)
        box.addLayout(footer)
        self._lock_crossing(True)

    def _build_summary_page(self) -> None:
        box = self._page(1000)
        self.summary_title, self.summary_body = self._heading(box)
        _area, inner = self._scroller(box, "What happened")
        self.summary_restart = hud.Notice("warn")
        inner.addWidget(self.summary_restart)
        self.summary_point = hud.Notice("info")
        inner.addWidget(self.summary_point)
        self.summary_rows = RowList("What happened to each driver", compact=True)
        inner.addWidget(self.summary_rows)
        inner.addStretch(1)
        footer = QHBoxLayout()
        self.btn_summary_close = ActionButton("Close Charon")
        self.btn_summary_close.clicked.connect(self.close)
        footer.addWidget(self.btn_summary_close)
        footer.addStretch(1)
        self.btn_summary_scan = ActionButton("Scan again", "primary")
        self.btn_summary_scan.clicked.connect(self.start_scan)
        footer.addWidget(self.btn_summary_scan)
        box.addLayout(footer)

    def _build_message_page(self) -> None:
        box = self._page(640)
        box.addStretch(2)
        box.addWidget(hud.FerryScene(), 2)
        box.addSpacing(SPACE_4)
        self.message_title = label(role="screenTitle", wrap=True)
        self.message_title.setAlignment(Qt.AlignCenter)
        box.addWidget(self.message_title)
        self.message_body = label(role="screenHint", wrap=True)
        self.message_body.setAlignment(Qt.AlignCenter)
        box.addWidget(self.message_body)
        box.addSpacing(SPACE_3)
        self.btn_message_primary = ActionButton("", "primary")
        self.btn_message_primary.clicked.connect(self._on_message_primary)
        box.addWidget(self.btn_message_primary, 0, Qt.AlignHCenter)
        box.addStretch(3)

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    def _main_button(self):
        """The one main action of the screen being shown."""
        page = self.pages.currentIndex()
        if page == _PAGE_TOLL:
            return self.btn_pay if self._toll_record is None else self.btn_cross
        return {
            _PAGE_WELCOME: self.btn_scan,
            _PAGE_MANIFEST: (
                self.btn_rescan_main
                if self.btn_download.isHidden()
                else self.btn_download
            ),
            _PAGE_SUMMARY: self.btn_summary_scan,
            _PAGE_MESSAGE: self.btn_message_primary,
        }.get(page)

    def _show_page(self, index: int) -> None:
        before = self.focusWidget()
        by_keyboard = before is not None and before.property("ring") is True
        self._set_status("")
        self.journey.setVisible(index != _PAGE_WELCOME)
        self.pages.setCurrentIndex(index)
        self._focus_main(by_keyboard)

    def _focus_main(self, by_keyboard: bool = False) -> None:
        button = self._main_button()
        if button is not None and button.isEnabled():
            button.setFocus(
                Qt.TabFocusReason if by_keyboard else Qt.OtherFocusReason
            )
        else:
            self.setFocus(Qt.OtherFocusReason)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        """Enter presses the main action, unless someone is typing."""
        button = self._main_button()
        if (
            event.key() in (Qt.Key_Return, Qt.Key_Enter)
            and not event.isAutoRepeat()
            and not isinstance(self.focusWidget(), QLineEdit)
            and button is not None
            and button.isVisible()
            and button.isEnabled()
        ):
            button.click()
            return
        super().keyPressEvent(event)

    def _set_status(self, text: str, urgent: bool = False) -> None:
        hud.restyle(self.status_line, "urgent", "true" if urgent else "false")
        self.status_line.setText(text)

    def _busy(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        # The native window exists now and is not on screen yet, so
        # the frame is never seen in another color.
        if not self._framed and QGuiApplication.platformName() == "windows":
            self._framed = True
            titlebar.paint(
                int(self.winId()), theme.BG, theme.TEXT, theme.PANEL_BORDER
            )
        super().showEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            for part in self.findChildren(hud.Moving):
                part.sync_timer()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        """Refuse to close during a step: ending a window whose worker
        still runs ends the whole process, which looks like a crash
        and could stop an install halfway."""
        if self._busy():
            self._set_status(
                f"Charon cannot close yet. It is waiting for "
                f"{WAITING_FOR.get(self._active_step, 'a step to finish')}. "
                f"After that, close it again.",
                urgent=True,
            )
            event.ignore()
            return
        super().closeEvent(event)

    def _run_worker(self, step: str, fn, on_success, on_failure) -> None:
        if self._busy():
            return
        if self._worker is not None:
            self._worker.deleteLater()
        self._active_step = step
        self._worker = EngineWorker(fn, parent=self)
        self._worker.event_emitted.connect(self._on_engine_event)
        self._worker.succeeded.connect(on_success)
        self._worker.failed.connect(on_failure)
        self._worker.start()

    def _on_engine_event(self, event) -> None:
        handle = {
            "scan": self._on_scan_event,
            "download": self._on_download_event,
            "toll": self._on_toll_event,
            "apply": self._on_apply_event,
        }.get(self._active_step)
        if handle is not None:
            handle(event)

    def _show_message(self, title: str, body: str, primary: str, action) -> None:
        self.message_title.setText(title)
        self.message_body.setText(body)
        self.btn_message_primary.setText(primary)
        self._message_primary_action = action
        self._show_page(_PAGE_MESSAGE)

    def _on_message_primary(self) -> None:
        (self._message_primary_action or self.start_scan)()

    def _back_to_drivers(self) -> None:
        if self._busy():
            return
        self._point_at_results()
        self._refresh_choice()
        self._show_page(_PAGE_MANIFEST)

    def open_notes(self, address: str) -> None:
        url = safe_link(address)
        if url is not None and not open_link(url):
            self._set_status("Windows could not open the release notes.")

    # ------------------------------------------------------------------
    # Administrator
    # ------------------------------------------------------------------

    def _give_admin_button(self, notice) -> None:
        notice.button.setText("Restart as administrator")
        notice.button.clicked.connect(self.restart_as_admin)
        notice.button.setVisible(True)

    def _show_admin_state(self) -> None:
        """Unknown stays unsaid: the toll itself will find out."""
        self.admin_line.setVisible(self._elevated is not None)
        self.admin_line.show_state(bool(self._elevated))
        self.toll_admin.setVisible(self._elevated is False)

    def restart_as_admin(self) -> None:
        if self._busy():
            return
        self._set_status(
            "Windows asks if Charon may make changes. Choose Yes to go on."
        )
        # The line above must be on the screen before Windows asks.
        QTimer.singleShot(60, self._ask_windows_for_admin)

    def _ask_windows_for_admin(self) -> None:
        if self._busy():
            return
        try:
            started = admin_restart()
        except Exception as exc:
            log.warning("restart as administrator failed: %s", exc)
            started = False
        if started:
            self.close()
            return
        self._set_status(
            "Charon was not restarted, so nothing changed. You can go on here."
        )

    # ------------------------------------------------------------------
    # Step 1: scan
    # ------------------------------------------------------------------

    def start_scan(self) -> None:
        if self._busy():
            return
        self._choice, self._download_results = [], []
        self._toll_record = None
        self.journey.set_journey(0)
        self.scan_log.clear()
        self.scan_log.add("Starting the scan")
        self.scan_bar.set_value(None)
        self.scan_clock.start()
        self.sweep.start()
        self._show_page(_PAGE_SCANNING)
        scan = engine_scan
        self._run_worker(
            "scan",
            (lambda emit: scan(emit)) if _accepts(scan, "emit")
            else (lambda emit: scan()),
            self._on_scan_done,
            self._on_scan_failed,
        )

    def _on_scan_event(self, event) -> None:
        if event.kind != EVENT_SCAN_PROGRESS:
            return
        mark = {"answered": "answered", "no_answer": "silent"}.get(
            event.status, "now"
        )
        self.scan_log.add(event.message, mark)
        if event.percent is not None:
            # A later step may know less than an earlier one. The bar
            # must not run backwards because of that.
            share = max(event.percent, self.scan_bar.value or 0)
            self.scan_bar.set_value(share)
            self.sweep.set_percent(share)

    def _point_at_results(self) -> None:
        if self._report.updates_available:
            self.journey.set_journey(1)
        else:
            self.journey.rest_after_scan()

    def _stop_scan_motion(self) -> None:
        self.sweep.stop()
        self.scan_clock.stop()
        self.scan_bar.set_value(100)

    def _on_scan_done(self, report) -> None:
        self._stop_scan_motion()
        self._report = report
        self._build_rows(report)
        self._point_at_results()
        self._show_page(_PAGE_MANIFEST)

    def _on_scan_failed(self, exc: Exception) -> None:
        self._stop_scan_motion()
        self._show_message(
            "The scan couldn't run",
            _user_message(
                exc,
                "Charon could not read this PC's drivers this time. "
                "Nothing was changed.",
            )
            + " Try again in a moment. If it keeps failing, restarting the "
            "PC usually helps.",
            "Try the scan again",
            self.start_scan,
        )

    # -- results -------------------------------------------------------

    def _forget_rows(self) -> None:
        for row in self._rows.values():
            row.hide()
            row.deleteLater()
        self._rows.clear()
        self._devices.clear()

    def _new_key(self, driver) -> str:
        """The device id. Devices without one may share a name, and
        each still needs a row of its own."""
        key = base = driver.device_id or driver.device_name or "device"
        copy = 2
        while key in self._rows or key in self._devices:
            key = f"{base} #{copy}"
            copy += 1
        return key

    def _build_rows(self, report) -> None:
        self.rows_scroll.setUpdatesEnabled(False)
        self._forget_rows()
        self.search.blockSignals(True)
        self.btn_windows.blockSignals(True)
        self.search.clear()
        self.btn_windows.setChecked(False)
        self.search.blockSignals(False)
        self.btn_windows.blockSignals(False)

        sources = scan_sources(report)
        self._labels = SOURCE_LABELS | {key: name for key, name, _, _ in sources}
        makers, self._windows_drivers = [], []
        for device in report.devices:
            key = self._new_key(device.driver)
            self._devices[key] = device
            if device.status == STATUS_UPDATE_AVAILABLE and device.update:
                card = hud.DriverCard(driver_view(device, key, self._labels))
                card.toggled.connect(self._refresh_choice)
                card.notes_wanted.connect(self.open_notes)
                self._updates_box.addWidget(card)
                self._rows[key] = card
            elif device.status == STATUS_UNKNOWN and device.update:
                card = hud.DriverCard(
                    driver_view(device, key, self._labels), selectable=False
                )
                card.set_chip("waiting", "NOT COMPARABLE")
                card.notes_wanted.connect(self.open_notes)
                self._unmatched_box.addWidget(card)
                self._rows[key] = card
            elif is_maker_driver(device):
                makers.append((key, device))
            else:
                self._windows_drivers.append((key, device))

        for index, offer in enumerate(report.unmatched_updates):
            key = f"unmatched:{index}:{offer.title}"
            name = offer.driver_model or offer.title or "Driver update"
            card = hud.DriverCard(
                {
                    "key": key, "name": name,
                    "maker": offer.provider or "Maker not given",
                    "version": "Not known", "date": "No device found",
                    "new_version": offer.version or "Not given",
                    "new_date": _day(offer.driver_date),
                    "source": source_label(offer),
                    "size": _size(getattr(offer, "size_bytes", None)),
                    "security": False, "notes_url": "",
                    "search": f"{name} {offer.title}".casefold(),
                },
                selectable=False,
            )
            card.set_chip("waiting", "UNMATCHED")
            self._unmatched_box.addWidget(card)
            self._rows[key] = card

        makers.sort(
            key=lambda item: (
                item[1].driver.driver_date is None,
                str(item[1].driver.driver_date),
                item[1].driver.device_name.casefold(),
            )
        )
        for key, device in makers:
            self._add_line(self._makers_box, key, device)
        self._windows_drivers.sort(
            key=lambda item: (
                not item[1].driver.device_name.strip(),
                item[1].driver.device_name.casefold(),
            )
        )

        self._makers_count = len(makers)
        self.btn_windows.setText(
            f"Built into Windows ({len(self._windows_drivers)})"
        )
        self.btn_windows.setAccessibleName(
            f"Show the {_plural(len(self._windows_drivers), 'driver')} built "
            f"into Windows"
        )

        updates = report.updates_available
        self.manifest_title.setText(scan_headline(report))
        checked = f"{_plural(report.total, 'driver')} checked on this PC."
        self.manifest_hint.setText(
            f"{checked} Nothing is installed until you have a restore point."
            if updates
            else checked
        )
        self.source_strip.show_sources(
            [source[1:] for source in sources], partial_sources(report)
        )
        complete = (
            all(answered for _, _, answered, _ in sources)
            and not not_checked(report)
            and not open_offers(report)
            and not report.unmatched_updates
        )
        self.empty_panel.set_text(_clean_text(report))
        self.empty_panel.setVisible(not updates and complete)
        self.unverified_panel.set_text(_unverified_text(report))
        self.unverified_panel.setVisible(not updates and not complete)
        self.warnings_label.setText(
            "\n".join(f"Note: {text}" for text in report.warnings)
        )
        self.warnings_label.setVisible(bool(report.warnings))

        self.btn_rescan.setVisible(bool(updates))
        self.btn_rescan_main.setVisible(not updates)
        self.btn_download.setVisible(bool(updates))
        self.choice_label.setVisible(bool(updates))
        self.admin_notice.setVisible(bool(updates) and self._elevated is False)
        self._filter_rows()
        self._refresh_choice()
        self._order_tabs()
        self.rows_scroll.verticalScrollBar().setValue(0)
        self.rows_scroll.setUpdatesEnabled(True)

    def _add_line(self, box, key, device) -> None:
        line = hud.DriverLine(driver_view(device, key, self._labels))
        box.addWidget(line)
        self._rows[key] = line

    def _build_windows_lines(self) -> None:
        """Most PCs have over a hundred of these and few people look,
        so they are made when they are first wanted."""
        for key, device in self._windows_drivers:
            if key not in self._rows:
                self._add_line(self._windows_box, key, device)

    def _filter_rows(self, *_args) -> None:
        wanted = self.search.text().strip().casefold()
        open_windows = self.btn_windows.isChecked() or bool(wanted)
        if open_windows:
            self._build_windows_lines()
        shown = {"card": 0, "unmatched": 0, "maker": 0, "windows": 0}
        windows_keys = {key for key, _ in self._windows_drivers}
        for key, row in self._rows.items():
            hit = all(word in row.search_text for word in wanted.split())
            row.setVisible(hit)
            if not hit:
                continue
            if isinstance(row, hud.DriverCard):
                shown["card" if row.selectable else "unmatched"] += 1
            else:
                shown["windows" if key in windows_keys else "maker"] += 1
        self._updates_head.setVisible(shown["card"] > 0)
        self._unmatched_head.setVisible(shown["unmatched"] > 0)
        self._makers_head.setVisible(shown["maker"] > 0)
        self._makers_panel.setVisible(shown["maker"] > 0)
        some = f"{shown['maker']} of " if wanted else ""
        self._makers_title.setText(
            f"Drivers from hardware makers ({some}{self._makers_count})"
        )
        self._windows_panel.setVisible(open_windows and shown["windows"] > 0)
        self.btn_windows.setVisible(
            bool(self._windows_drivers)
            and (not wanted or shown["windows"] > 0)
        )
        nothing = bool(wanted) and not any(shown.values())
        self._no_match.setText(f'No driver matches "{self.search.text().strip()}".')
        self._no_match.setVisible(nothing)
        self._refresh_choice()

    def _cards(self) -> list:
        return [
            row
            for row in self._rows.values()
            if isinstance(row, hud.DriverCard) and row.selectable
        ]

    def _pick_all(self, on: bool) -> None:
        """Acts on the updates the search shows."""
        for card in self._cards():
            if not card.isHidden():
                card.checkbox.setChecked(on)

    def _refresh_choice(self) -> None:
        chosen = [card for card in self._cards() if card.is_checked()]
        count = len(chosen)
        self.btn_download.setText(
            f"Download {_plural(count, 'driver')}" if count else "Download"
        )
        self.btn_download.setEnabled(count > 0)
        sizes = [
            getattr(self._devices[card.key].update, "size_bytes", None)
            for card in chosen
        ]
        words = [] if count else ["Pick at least one update"]
        if count and all(sizes):
            words.append(_size(sum(sizes)))
        hidden = sum(1 for card in chosen if card.isHidden())
        if hidden:
            words.append(f"{hidden} hidden by the search")
        self.choice_label.setText(", ".join(words))

    def _order_tabs(self) -> None:
        chain = [self.search, self.btn_all, self.btn_none]
        for card in self._cards():
            chain += [card.checkbox, card.notes]
        chain += [
            self.btn_windows, self.admin_notice.button, self.btn_rescan,
            self.btn_manifest, self.btn_download, self.btn_rescan_main,
        ]
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

    # -- save the list -------------------------------------------------

    def start_manifest_export(self) -> None:
        """Saving the list is a record, not a step of the crossing:
        the owner stays on this screen."""
        if self._busy() or self._report is None:
            return
        self.btn_manifest.setEnabled(False)
        self._set_status("Saving the list")
        report = self._report
        self._run_worker(
            "manifest",
            lambda emit: engine_manifest(report, emit),
            self._on_manifest_saved,
            self._on_manifest_failed,
        )

    def _on_manifest_saved(self, path) -> None:
        self.btn_manifest.setEnabled(True)
        self._set_status(f"Passenger manifest saved: {path}")

    def _on_manifest_failed(self, exc: Exception) -> None:
        self.btn_manifest.setEnabled(True)
        self._show_message(
            "The passenger manifest couldn't be saved",
            _user_message(
                exc,
                "Charon could not write the file this time. Nothing on this "
                "PC was changed.",
            ),
            "Back to your drivers",
            self._back_to_drivers,
        )

    # ------------------------------------------------------------------
    # Step 2: download (installs nothing)
    # ------------------------------------------------------------------

    def start_download(self) -> None:
        if self._busy() or self._report is None:
            return
        self._choice = [
            self._devices[card.key] for card in self._cards() if card.is_checked()
        ]
        if not self._choice:
            return
        # Two devices without an id can share one token.
        selection = list(
            dict.fromkeys(
                d.driver.device_id or d.driver.device_name for d in self._choice
            )
        )
        self._download_results = []
        self.work_title.setText(
            f"Downloading {_plural(len(self._choice), 'driver')}"
        )
        self.work_hint.setText(
            "Nothing is installed yet. That comes after the restore point."
        )
        self.reboot_banner.setVisible(False)
        self.work_rows.fill(self._choice)
        self.journey.set_journey(1)
        self._refresh_total()
        self._show_page(_PAGE_WORK)
        report = self._report
        self._run_worker(
            "download",
            lambda emit: engine_download(report, selection, emit),
            self._on_download_done,
            self._on_download_failed,
        )

    def _on_download_event(self, event) -> None:
        rows = self.work_rows.for_event(event)
        for row in rows:
            if event.kind == EVENT_UPDATE_STARTED:
                row.set_state("working", "DOWNLOADING")
                row.set_progress(None, _size(row.size_bytes))
            elif event.kind == EVENT_UPDATE_PROGRESS and not row.settled:
                row.set_state("working", "DOWNLOADING")
                percent = event.percent
                total = _size(row.size_bytes)
                amount = total
                if percent is not None:
                    done = _size((row.size_bytes or 0) * percent / 100)
                    amount = f"{done or '0 KB'} of {total}" if total else f"{percent}%"
                row.set_progress(percent, amount)
            elif event.kind == EVENT_UPDATE_COMPLETED:
                self._settle(row, DOWNLOAD_STATES, event.status, event.message,
                             "NOT DOWNLOADED")
        if rows:
            self._refresh_total()

    @staticmethod
    def _settle(row, states, status, detail, otherwise) -> None:
        state, text = states.get(status, ("bad", otherwise))
        row.set_state(
            state, text, detail if status != "succeeded" else "", settled=True
        )

    def _refresh_total(self) -> None:
        """All drivers of this step together. In a download sizes
        weigh in when every one is known, otherwise each driver counts
        the same."""
        rows = [row for row in self.work_rows.rows if row.counts]
        if not rows:
            return
        sized = self._active_step == "download" and all(
            row.size_bytes for row in rows
        )
        weights = [row.size_bytes if sized else 1 for row in rows]
        shares = [1.0 if row.settled else (row.percent or 0) / 100 for row in rows]
        done = sum(1 for row in rows if row.settled)
        total = sum(w * s for w, s in zip(weights, shares)) / sum(weights) * 100
        self.total_bar.set_value(total if total else None)
        self.total_label.setText(
            f"{done} of {_plural(len(rows), 'driver')} finished"
        )

    def _settle_from_results(
        self, rows, results, states, otherwise, missing=NO_RESULT
    ) -> None:
        """The results have the last word: every row ends in a state,
        also one that no event spoke for."""
        for result in results:
            entry = result.entry
            for row in rows.by_token(entry.device_id or entry.device_name):
                self._settle(row, states, result.status, result.detail, otherwise)
                if getattr(result, "reboot_required", False):
                    row.set_state(
                        row.chip.state, row.chip.text(),
                        " ".join(
                            filter(None, (result.detail, "Needs a restart to finish."))
                        ),
                        settled=True,
                    )
        for row in rows.rows:
            if missing and not row.settled:
                row.set_state(*missing, settled=True)

    def _on_download_done(self, payload) -> None:
        results, _ledger = payload
        self._download_results = list(results)
        self._settle_from_results(
            self.work_rows, results, DOWNLOAD_STATES, "NOT DOWNLOADED"
        )
        self._refresh_total()
        if any(r.staged for r in results):
            self._enter_toll_page()
            return
        reasons = list(dict.fromkeys(r.detail for r in results if r.detail))
        self._show_message(
            "Nothing was downloaded",
            " ".join(reasons[:2] + ["Nothing was installed or changed."]),
            "Back to your drivers",
            self._back_to_drivers,
        )

    def _on_download_failed(self, exc: Exception) -> None:
        self._show_message(
            "The download couldn't begin",
            _user_message(
                exc,
                "The sources did not answer, so nothing was downloaded and "
                "nothing was installed. Try again in a few minutes.",
            ),
            "Back to your drivers",
            self._back_to_drivers,
        )

    # ------------------------------------------------------------------
    # Step 3: the toll
    # ------------------------------------------------------------------

    def _lock_crossing(self, locked: bool) -> None:
        self.btn_cross.setEnabled(not locked)
        self.btn_cross.setVisible(not locked)
        self.btn_pay.setVisible(locked)

    def _enter_toll_page(self) -> None:
        self._toll_record = None
        self.ticket.reset()
        self.toll_refusal.setVisible(False)
        self._lock_crossing(True)
        self.btn_pay.setEnabled(True)
        self.btn_pay.setText("Pay the toll")
        self.btn_back_drivers.setEnabled(True)
        self._show_admin_state()
        self.toll_rows.fill(self._choice)
        staged = 0
        for result in self._download_results:
            rows = self.toll_rows.by_token(
                result.entry.device_id or result.entry.device_name
            )
            for row in rows:
                if result.staged:
                    staged += 1
                    row.set_state("done", "READY", result.detail, settled=True)
                else:
                    self._settle(
                        row, DOWNLOAD_STATES, result.status, result.detail,
                        "NOT DOWNLOADED",
                    )
        for row in self.toll_rows.rows:
            if not row.settled:
                row.set_state(*NO_RESULT, settled=True)
        self.crossing_title.setText(
            f"This crossing installs {_plural(staged, 'driver')}"
        )
        self.journey.set_journey(2)
        self._show_page(_PAGE_TOLL)

    def start_toll(self) -> None:
        if self._busy():
            return
        self.btn_pay.setEnabled(False)
        self.btn_back_drivers.setEnabled(False)
        self.toll_refusal.setVisible(False)
        self._set_status("")
        self.ticket.set_working("Paying the toll")
        self._run_worker(
            "toll",
            lambda emit: engine_toll(emit),
            self._on_toll_paid,
            self._on_toll_refused,
        )

    def _on_toll_event(self, event) -> None:
        if event.kind != EVENT_TOLL_PAID and event.message and event.status != "unpaid":
            self.ticket.set_working(event.message)

    def _on_toll_paid(self, record) -> None:
        by_keyboard = self.btn_pay.property("ring") is True
        self._toll_record = record
        when = record.created_at.astimezone()
        self.ticket.show_paid(
            record.sequence_number, f"{_day(when)} at {when:%H:%M}"
        )
        self.toll_admin.setVisible(False)
        self.btn_back_drivers.setEnabled(True)
        self.journey.set_journey(2, toll_paid=True)
        self._lock_crossing(False)
        self._focus_main(by_keyboard)

    def _on_toll_refused(self, exc: Exception) -> None:
        self.ticket.reset()
        self.btn_back_drivers.setEnabled(True)
        self.btn_pay.setEnabled(True)
        self.btn_pay.setText("Try again")
        needs_admin = isinstance(exc, TollAdminRequired)
        can_restart = needs_admin and elevation is not None
        self.toll_refusal.set_text(
            _user_message(exc, "The toll could not be paid, so nothing is installed."),
            "Restart Charon as administrator. It begins with a new scan."
            if can_restart
            else getattr(exc, "next_step", ""),
        )
        self.toll_refusal.button.setVisible(can_restart)
        self.toll_refusal.setVisible(True)
        self.toll_admin.setVisible(False)
        self._focus_main()

    # ------------------------------------------------------------------
    # Step 4: the crossing
    # ------------------------------------------------------------------

    def _only(self) -> list[str]:
        """What this visit downloaded, in the engine's own terms."""
        return [
            StagedEntry(
                device_id=r.entry.device_id,
                device_name=r.entry.device_name,
                update_title=r.entry.update.title,
                update_version=r.entry.update.version,
            ).identity
            for r in self._download_results
            if r.staged
        ]

    def start_apply(self) -> None:
        """Begin installing. The engine proves the restore point again
        before it touches anything."""
        if self._busy():
            return
        if self._toll_record is None:
            self._show_page(_PAGE_TOLL)
            self._set_status(
                "The toll hasn't been paid in this visit. Nothing is "
                "installed until it is.",
                urgent=True,
            )
            return
        only = self._only()
        self.work_title.setText("The crossing")
        self.work_hint.setText(
            "Charon installs one driver at a time and checks each device. If "
            "one fails, the rest wait. Please leave the PC on."
        )
        self.reboot_banner.setVisible(False)
        self.work_rows.fill(self._choice)
        # What could not be downloaded stays on the list as it ended.
        self._settle_from_results(
            self.work_rows,
            [r for r in self._download_results if not r.staged],
            DOWNLOAD_STATES, "NOT DOWNLOADED", missing=None,
        )
        staged = {token.split("|", 1)[0] for token in only}
        for row in self.work_rows.rows:
            row.counts = row.token.strip().lower() in staged
            if not row.counts and not row.settled:
                row.set_state(*NO_RESULT, settled=True)
        self.journey.set_journey(3, toll_paid=True)
        self._refresh_total()
        self._show_page(_PAGE_WORK)
        self._run_worker(
            "apply",
            lambda emit: engine_apply(emit, only),
            self._on_apply_done,
            self._on_apply_failed,
        )

    def _on_apply_event(self, event) -> None:
        if event.kind == EVENT_REBOOT_REQUIRED:
            if event.message:
                self.reboot_banner.set_text(event.message)
                self.reboot_banner.setVisible(True)
            return
        if event.kind == EVENT_APPLY_HELD:
            self._set_status(event.message)
            return
        rows = self.work_rows.for_event(event)
        for row in rows:
            if event.kind == EVENT_CROSSING_STARTED:
                row.set_state("working", "INSTALLING")
                row.set_progress(None)
                self._work_scroll.ensureWidgetVisible(row)
            elif event.kind == EVENT_UPDATE_PROGRESS and not row.settled:
                percent = event.percent
                row.set_progress(
                    percent, "" if percent is None else f"{percent}%"
                )
            elif event.kind == EVENT_CROSSING_COMPLETED:
                self._settle(row, APPLY_STATES, event.status, event.message,
                             "FAILED")
        if rows:
            self._refresh_total()

    def _on_apply_done(self, payload) -> None:
        results, toll_record, _path = payload
        record = toll_record or self._toll_record
        self._show_summary(list(results), record)

    def _on_apply_failed(self, exc: Exception) -> None:
        if isinstance(exc, TollUnpaid):
            # The restore point went missing between toll and install.
            self._enter_toll_page()
            self._on_toll_refused(exc)
            return
        begun = any(
            row.chip.state == "working"
            or (row.settled and row.counts)
            for row in self.work_rows.rows
        )
        if begun:
            self._show_summary(
                [], self._toll_record,
                stopped=_user_message(
                    exc, "Charon could not go on with the installation."
                ),
            )
            return
        self._show_message(
            "The crossing couldn't begin",
            _user_message(
                exc,
                "Charon could not check the downloaded drivers again, so "
                "nothing was installed. Try again in a few minutes.",
            ),
            "Back to the toll",
            self._enter_toll_page,
        )

    def _show_summary(self, results, record, stopped: str = "") -> None:
        """Every chosen driver with its result, the way back, and a
        restart if one is needed. Charon never restarts the PC."""
        finished = {row.token: row for row in self.work_rows.rows if row.settled}
        self.summary_rows.fill(self._choice)
        for row in self.summary_rows.rows:
            earlier = finished.get(row.token)
            if earlier is not None:
                row.set_state(
                    earlier.chip.state, earlier.chip.text(),
                    earlier.detail_label.text(), settled=True,
                )
        self._settle_from_results(
            self.summary_rows, results, APPLY_STATES, "FAILED",
            ("held", "NOT INSTALLED", "The installation stopped before this "
             "driver was finished.") if stopped else NO_RESULT,
        )
        for row in self.work_rows.rows:
            if not row.settled:
                row.set_state("held", "STOPPED", settled=True)

        total = len(self.summary_rows.rows)
        good = {APPLY_STATES["succeeded"][1], APPLY_STATES["succeeded_with_errors"][1]}
        applied = sum(row.chip.text() in good for row in self.summary_rows.rows)
        if applied == 0:
            title = "No driver was installed successfully"
            body = "The list shows why."
            if not results and not stopped:
                title = "Nothing was installed"
                body = (
                    "Charon found no downloaded driver waiting, so this PC "
                    "was not changed. Scan again to start over."
                )
        elif applied == total:
            title = "The crossing is complete"
            body = (
                "The new driver is installed."
                if total == 1
                else f"All {total} new drivers are installed."
            )
        else:
            title = f"{applied} of {total} drivers were installed successfully"
            body = "The list shows what happened to each one."
        self.summary_title.setText(title)
        self.summary_body.setText(f"{stopped} {body}".strip())

        waiting = [
            r.entry.device_name or "a device" for r in results if r.reboot_required
        ]
        needs_restart = bool(waiting) or not self.reboot_banner.isHidden()
        names = _join(dict.fromkeys(waiting[:4]))
        if len(waiting) > 4:
            names = f"{len(waiting)} drivers"
        self.summary_restart.set_text(
            f"A restart is needed to finish {names}." if waiting
            else "A restart is needed to finish.",
            "Restart your PC when it suits you. Charon will not do it for you.",
        )
        self.summary_restart.setVisible(needs_restart)
        if record is not None:
            made = record.created_at.astimezone()
            self.summary_point.set_text(
                f"Your way back is restore point #{record.sequence_number}, "
                f"made {_day(made)} at {made:%H:%M}.",
                "If a new driver causes trouble, search the Start menu for "
                "System Restore and choose this point.",
            )
        # Also after a failure: a driver can be in and still be unwell.
        self.summary_point.setVisible(
            record is not None and bool(results or stopped)
        )
        self._toll_record = None
        if applied:
            self.journey.set_complete()
        self._show_page(_PAGE_SUMMARY)


def create_window() -> MainWindow:
    """Build the window (used by main() and by the tests)."""
    return MainWindow()


def prepare_app(app: QApplication) -> None:
    app.setStyle("Fusion")  # the same on every Windows
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyleSheet(theme.stylesheet())
    app.setWindowIcon(hud.app_icon())


def main(argv: list[str] | None = None) -> int:
    """Open the window. Returns the program's exit code."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    prepare_app(app)
    window = create_window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
