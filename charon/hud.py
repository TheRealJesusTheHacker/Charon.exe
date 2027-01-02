"""The drawn parts of Charon's window.

Everything here shows what it is told and decides nothing. Colors,
distances and text sizes come from ``theme.py``.

Two rules hold for every part:

- Text that came from the PC, a source or a file is shown as plain
  text, never as markup, and is shortened with a tooltip instead of
  being cut off.
- A timer runs only while something moves and can be seen
  (:class:`Moving`). A window at rest uses no processor time.
"""

from __future__ import annotations

import html
import math
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from . import theme


def ink(hex_value: str, alpha: int = 255) -> QColor:
    color = QColor(hex_value)
    color.setAlpha(alpha)
    return color


def tip(text: str) -> str:
    """A tooltip that wraps and shows its text literally."""
    return f"<qt>{html.escape(text)}</qt>" if text else ""


def restyle(widget: QWidget, name: str, value) -> None:
    """Set a property the stylesheet looks at, and apply it."""
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def label(text: str = "", role: str = "", wrap: bool = False) -> QLabel:
    made = QLabel(text)
    made.setTextFormat(Qt.PlainText)
    if role:
        made.setObjectName(role)
    made.setWordWrap(wrap)
    return made


# ----------------------------------------------------------------------
# The emblem: one boat, one lantern
# ----------------------------------------------------------------------


def _hull() -> QPainterPath:
    hull = QPainterPath(QPointF(6, 27))
    hull.cubicTo(11, 43, 21, 49, 32, 49)
    hull.cubicTo(43, 49, 53, 43, 58, 27)
    hull.cubicTo(50, 36, 42, 39, 32, 39)
    hull.cubicTo(22, 39, 14, 36, 6, 27)
    hull.closeSubpath()
    return hull


def _ferryman() -> QPainterPath:
    robe = QPainterPath(QPointF(20, 41))
    robe.cubicTo(20, 32, 22, 26, 25, 22)
    robe.cubicTo(24, 17, 27, 13, 31, 13)
    robe.cubicTo(34, 14, 35, 17, 34, 20)
    robe.cubicTo(33, 21, 33, 22, 33, 23)
    robe.cubicTo(36, 28, 37, 34, 36, 41)
    robe.closeSubpath()
    return robe


def paint_boat(painter: QPainter, glow: bool = True) -> None:
    """The ferry on a 64 by 64 field, prow to the right."""
    lamp = QPointF(48, 20)
    if glow:
        light = QRadialGradient(lamp, 20)
        light.setColorAt(0, ink(theme.ACCENT, 120))
        light.setColorAt(1, ink(theme.ACCENT, 0))
        painter.fillRect(QRectF(28, 0, 40, 40), QBrush(light))
    painter.setPen(QPen(ink(theme.TEXT_FAINT), 1.6, c=Qt.RoundCap))
    painter.drawLine(QPointF(39, 10), QPointF(17, 57))
    painter.setPen(QPen(ink(theme.ACCENT), 1.5, c=Qt.RoundCap))
    painter.drawLine(QPointF(48, 37), QPointF(48, 24))
    painter.setPen(Qt.NoPen)
    painter.fillPath(_ferryman(), ink("#3f5763"))
    painter.setBrush(ink(theme.PRIMARY))
    painter.drawPath(_hull())
    painter.setBrush(ink("#f0d79a"))
    painter.drawEllipse(lamp, 4.2, 4.2)


def paint_icon(painter: QPainter, size: int) -> None:
    """The program icon. Below 40 pixels only the boat and its light
    are drawn, larger and without the ferryman, so 16 stays readable."""
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 64, size / 64)
    night = QLinearGradient(0, 0, 0, 64)
    night.setColorAt(0, ink("#16272e"))
    night.setColorAt(1, ink(theme.BG))
    edge = 64 / size
    painter.setBrush(QBrush(night))
    painter.setPen(QPen(ink("#35525d"), edge))
    half = edge / 2
    painter.drawRoundedRect(
        QRectF(half, half, 64 - edge, 64 - edge), 14, 14
    )
    if size < 40:
        painter.setPen(Qt.NoPen)
        painter.setBrush(ink("#f0cf85"))
        painter.drawEllipse(QPointF(32, 20), 8, 8)
        painter.setBrush(ink(theme.PRIMARY_HOVER))
        big = QPainterPath(QPointF(6, 28))
        big.cubicTo(10, 47, 20, 54, 32, 54)
        big.cubicTo(44, 54, 54, 47, 58, 28)
        big.cubicTo(50, 37, 42, 40, 32, 40)
        big.cubicTo(22, 40, 14, 37, 6, 28)
        big.closeSubpath()
        painter.drawPath(big)
        return
    painter.save()
    painter.translate(5, 2)
    painter.scale(0.84, 0.84)
    paint_boat(painter)
    painter.restore()
    for y, alpha in ((48.5, 200), (54, 110)):
        wave = QPainterPath(QPointF(13, y))
        wave.cubicTo(20, y - 3, 26, y + 3, 32, y)
        wave.cubicTo(38, y - 3, 44, y + 3, 51, y)
        painter.setPen(QPen(ink(theme.PRIMARY, alpha), 1.7, c=Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(wave)


def icon_pixmap(size: int) -> QPixmap:
    picture = QPixmap(size, size)
    picture.fill(Qt.transparent)
    painter = QPainter(picture)
    paint_icon(painter, size)
    painter.end()
    return picture


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 96, 256):
        icon.addPixmap(icon_pixmap(size))
    return icon


# ----------------------------------------------------------------------
# Motion
# ----------------------------------------------------------------------


class _Clock(QTimer):
    """One timer for everything that moves at the same pace, so a list
    of busy bars is painted once per beat and not once per bar. It
    stops when nobody listens."""

    _by_pace: dict[int, "_Clock"] = {}

    def __init__(self, pace: int):
        super().__init__()
        self.setInterval(pace)
        self.listeners: list[Moving] = []
        self.timeout.connect(self._beat)

    @classmethod
    def at(cls, pace: int) -> "_Clock":
        if pace not in cls._by_pace:
            cls._by_pace[pace] = cls(pace)
        return cls._by_pace[pace]

    def join(self, widget) -> None:
        if widget not in self.listeners:
            self.listeners.append(widget)
        if not self.isActive():
            self.start()

    def leave(self, widget) -> None:
        if widget in self.listeners:
            self.listeners.remove(widget)
        if not self.listeners:
            self.stop()

    def _beat(self) -> None:
        for widget in list(self.listeners):
            if isValid(widget):
                widget._tick()
            else:
                self.leave(widget)


class Moving(QWidget):
    """A widget that gets beats only while it moves and is seen."""

    INTERVAL = 40

    def __init__(self, parent=None):
        super().__init__(parent)
        self._moving = False

    @property
    def ticking(self) -> bool:
        return self in _Clock.at(self.INTERVAL).listeners

    def set_moving(self, moving: bool) -> None:
        self._moving = moving
        self.sync_timer()

    def sync_timer(self) -> None:
        seen = self.isVisible() and not self.window().isMinimized()
        clock = _Clock.at(self.INTERVAL)
        if self._moving and seen:
            clock.join(self)
        else:
            clock.leave(self)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        self.sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().hideEvent(event)
        _Clock.at(self.INTERVAL).leave(self)

    def _tick(self) -> None:
        raise NotImplementedError


class ThinBar(Moving):
    """Progress: a share from 0 to 100, or ``None`` for "working,
    amount unknown", which shows a light travelling along the bar."""

    def __init__(self, name: str = "Progress", parent=None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self.setMinimumWidth(60)
        self._name = name
        self._value: float | None = 0.0
        self._phase = 0.0
        self.set_value(0)

    @property
    def value(self) -> float | None:
        return self._value

    def set_value(self, value) -> None:
        self._value = (
            None if value is None else max(0.0, min(100.0, float(value)))
        )
        self.setAccessibleName(
            f"{self._name}: "
            + ("working" if value is None else f"{self._value:.0f} percent")
        )
        self.set_moving(self._value is None)
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.02) % 1.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        track = QRectF(self.rect())
        painter.setBrush(ink(theme.PANEL_BORDER))
        painter.drawRoundedRect(track, 3, 3)
        shape = QPainterPath()
        shape.addRoundedRect(track, 3, 3)
        painter.setClipPath(shape)
        if self._value is None:
            span = track.width() * 0.34
            x = -span + (track.width() + span) * self._phase
            light = QLinearGradient(x, 0, x + span, 0)
            light.setColorAt(0, ink(theme.PRIMARY, 0))
            light.setColorAt(0.6, ink(theme.PRIMARY))
            light.setColorAt(1, ink(theme.PRIMARY, 0))
            painter.fillRect(QRectF(x, 0, span, track.height()), QBrush(light))
        elif self._value > 0:
            done = QRectF(track)
            done.setWidth(track.width() * self._value / 100)
            painter.setBrush(ink(theme.PRIMARY))
            painter.drawRoundedRect(done, 3, 3)
        painter.end()


# ----------------------------------------------------------------------
# Small parts
# ----------------------------------------------------------------------


class ElidedLabel(QLabel):
    """One line that shortens itself to the room it has. ``text()``
    is always the whole text; the tooltip shows it when shortened."""

    def __init__(self, text: str = "", role: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setTextFormat(Qt.PlainText)
        if role:
            self.setObjectName(role)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self._full = " ".join(str(text).split())
        self.setAccessibleName(self._full)
        self._fit()
        self.updateGeometry()

    def text(self) -> str:
        return self._full

    def shortened(self) -> bool:
        return super().text() != self._full

    def _fit(self) -> None:
        metrics = self.fontMetrics()
        shown = self._full
        if self.width() < metrics.horizontalAdvance(shown):
            shown = metrics.elidedText(shown, Qt.ElideRight, self.width())
        if shown != super().text():
            super().setText(shown)
        self.setToolTip(tip(self._full) if shown != self._full else "")

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        metrics = self.fontMetrics()
        return QSize(
            metrics.horizontalAdvance(self._full) + 2, metrics.height()
        )

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        metrics = self.fontMetrics()
        return QSize(
            min(self.sizeHint().width(), metrics.horizontalAdvance("MMM")),
            metrics.height(),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._fit()


class Chip(QLabel):
    """A short state word in a colored frame."""

    def __init__(self, state: str, text: str, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.PlainText)
        self.setObjectName("chip")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.state = ""
        self.set_state(state, text)

    def set_state(self, state: str, text: str) -> None:
        self.state = state if state in theme.CHIP_STYLES else "info"
        self.setText(text)
        self.setAccessibleName(f"Status: {text.capitalize()}")
        restyle(self, "state", self.state)


class ActionButton(QPushButton):
    """A button that also answers Enter, and shows a focus ring when
    the keyboard brought the focus here."""

    def __init__(self, text: str = "", role: str = "", parent=None):
        super().__init__(text, parent)
        if role:
            self.setObjectName(role)
        self.setAutoDefault(True)
        self.setCursor(Qt.PointingHandCursor)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        # A held Enter must not press the next screen's button too.
        if event.isAutoRepeat() and event.key() in (
            Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space,
        ):
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusInEvent(event)
        restyle(
            self,
            "ring",
            event.reason()
            in (
                Qt.TabFocusReason,
                Qt.BacktabFocusReason,
                Qt.ShortcutFocusReason,
            ),
        )

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().focusOutEvent(event)
        restyle(self, "ring", False)


class Disclosure(ActionButton):
    """A heading that opens and closes the list under it."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, "disclosure", parent)
        self.setCheckable(True)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(16, self.height() / 2)
        if self.isChecked():
            painter.rotate(90)
        painter.setPen(
            QPen(ink(theme.PRIMARY), 2, c=Qt.RoundCap, j=Qt.RoundJoin)
        )
        painter.drawPolyline([QPointF(-2, -5), QPointF(3, 0), QPointF(-2, 5)])
        painter.end()


class Tick(QCheckBox):
    """The pick box, drawn with a real tick."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setCursor(Qt.PointingHandCursor)

    def hitButton(self, pos) -> bool:  # noqa: N802 (Qt naming)
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        box = QRectF(3, 3, 18, 18)
        if self.hasFocus():
            painter.setPen(QPen(ink(theme.TEXT), 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(QRectF(0.75, 0.75, 22.5, 22.5), 7, 7)
        on = self.isChecked()
        painter.setBrush(ink(theme.PRIMARY if on else theme.INPUT_BG))
        edge = theme.PRIMARY if on or self.underMouse() else "#4a616c"
        painter.setPen(QPen(ink(edge), 1.4))
        painter.drawRoundedRect(box, 5, 5)
        if on:
            _draw_check(painter, box.center(), 1.0)
        painter.end()


def _draw_check(painter: QPainter, center: QPointF, scale: float) -> None:
    painter.setPen(
        QPen(
            ink(theme.PRIMARY_DARK_TEXT), 2.2 * scale,
            c=Qt.RoundCap, j=Qt.RoundJoin,
        )
    )
    painter.drawPolyline(
        [
            center + QPointF(-4.4, 0.2) * scale,
            center + QPointF(-1.2, 3.4) * scale,
            center + QPointF(4.6, -3.4) * scale,
        ]
    )


class Notice(QFrame):
    """A framed sentence, with one button when there is a way out."""

    def __init__(self, tone: str = "info", slim: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("notice")
        self._tone = tone
        self.setProperty("tone", tone)
        row = QHBoxLayout(self)
        edge = theme.SPACE_1 + 1 if slim else theme.SPACE_3
        row.setContentsMargins(theme.SPACE_4 + 28, edge, theme.SPACE_4, edge)
        row.setSpacing(theme.SPACE_4)
        words = QVBoxLayout()
        words.setSpacing(theme.SPACE_1)
        words.addStretch(1)
        self._label = label(wrap=True)
        words.addWidget(self._label)
        self._more = label(role="note", wrap=True)
        self._more.setVisible(False)
        words.addWidget(self._more)
        words.addStretch(1)
        row.addLayout(words, 1)
        self.button = ActionButton("", "link" if slim else "")
        self.button.setVisible(False)
        row.addWidget(self.button, 0, Qt.AlignVCenter)

    def set_text(self, text: str, more: str = "") -> None:
        self._label.setText(text)
        self._more.setText(more)
        self._more.setVisible(bool(more))
        self.setAccessibleName(self.text())

    def text(self) -> str:
        more = self._more.text()
        return self._label.text() + (f"\n{more}" if more else "")

    def set_tone(self, tone: str) -> None:
        self._tone = tone
        restyle(self, "tone", tone)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        fill, mark = {
            "bad": (theme.RED, theme.RED_TEXT),
            "warn": (theme.ACCENT, theme.BG),
        }.get(self._tone, (theme.PANEL_BORDER, theme.TEXT))
        first_line = self._label.y() + self._label.fontMetrics().height() / 2
        center = QPointF(theme.SPACE_4 + 9, first_line + 1)
        painter.setPen(Qt.NoPen)
        painter.setBrush(ink(fill))
        painter.drawEllipse(center, 9, 9)
        painter.setPen(QPen(ink(mark), 2, c=Qt.RoundCap))
        up = -1 if self._tone in ("bad", "warn") else 1
        painter.drawLine(
            center + QPointF(0, 4.2 * up), center + QPointF(0, -0.6 * up)
        )
        painter.drawPoint(center + QPointF(0, -4.4 * up))
        painter.end()


class AdminLine(QWidget):
    """The quiet line that says whether Charon runs as administrator."""

    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.SPACE_2)
        self._elevated = False
        row.addStretch(1)
        row.addSpacing(18)
        self._label = ElidedLabel(role="note")
        row.addWidget(self._label)
        self.button = ActionButton("Restart as administrator", "link")
        row.addWidget(self.button)
        row.addStretch(1)

    def text(self) -> str:
        return self._label.text()

    def show_state(self, elevated: bool) -> None:
        self._elevated = elevated
        self._label.setText(
            "Running as administrator"
            if elevated
            else "Not running as administrator. Scanning works without it, "
            "installing needs it."
        )
        self.button.setVisible(not elevated)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(self._label.x() - 20, self.height() / 2 - 8)
        shield = QPainterPath(QPointF(7, 0.8))
        shield.cubicTo(9, 2.4, 11.5, 3, 13.4, 3)
        shield.cubicTo(13.6, 8.5, 11.5, 13, 7, 15.2)
        shield.cubicTo(2.5, 13, 0.4, 8.5, 0.6, 3)
        shield.cubicTo(2.5, 3, 5, 2.4, 7, 0.8)
        color = theme.PRIMARY if self._elevated else theme.TEXT_FAINT
        painter.setPen(QPen(ink(color), 1.3, j=Qt.RoundJoin))
        painter.setBrush(ink(color, 60) if self._elevated else Qt.NoBrush)
        painter.drawPath(shield)
        painter.end()


# ----------------------------------------------------------------------
# The night behind everything, and the ferry on the start screen
# ----------------------------------------------------------------------


class NightBackdrop(QWidget):
    """The window's ground: night above, water below."""

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        night = QLinearGradient(0, 0, 0, self.height())
        night.setColorAt(0, ink(theme.BG))
        night.setColorAt(0.55, ink(theme.BG))
        night.setColorAt(1, ink(theme.DEPTH))
        painter.fillRect(event.rect(), QBrush(night))
        painter.end()


class FerryScene(QWidget):
    """The emblem at rest on the river. A still picture."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setAccessibleName("A ferry with a lantern on a dark river")

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        return QSize(600, 190)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        width, height = self.width(), self.height()
        water = height * 0.76
        side = min(water * 1.18, 190.0)
        unit = side / 64
        middle = width / 2

        # A flat oval that ends inside the widget, so no edge shows.
        lamp = QPointF(middle + 16 * unit, water - 26 * unit)
        tall = min(lamp.y(), height - lamp.y())
        glow = QRadialGradient(QPointF(0, 0), tall)
        glow.setColorAt(0, ink(theme.ACCENT, 46))
        glow.setColorAt(0.45, ink(theme.ACCENT, 15))
        glow.setColorAt(1, ink(theme.ACCENT, 0))
        painter.save()
        painter.translate(lamp)
        painter.scale(2.1, 1)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(0, 0), tall, tall)
        painter.restore()

        reach = min(width * 0.5, 620.0)
        for i in range(5):
            y = water + i * (height - water) / 5.2
            fade = QLinearGradient(middle - reach, 0, middle + reach, 0)
            strength = 150 - i * 26
            fade.setColorAt(0, ink(theme.PRIMARY, 0))
            fade.setColorAt(0.5, ink(theme.PRIMARY, strength))
            fade.setColorAt(1, ink(theme.PRIMARY, 0))
            wave = QPainterPath()
            x = middle - reach
            while x <= middle + reach:
                point = QPointF(
                    x, y + math.sin(x / 31.0 + i * 1.9) * (2.4 - i * 0.25)
                )
                if wave.elementCount():
                    wave.lineTo(point)
                else:
                    wave.moveTo(point)
                x += 5
            painter.setPen(QPen(QBrush(fade), 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(wave)

        # The lantern on the water.
        lamp_x = middle + 16 * unit
        for i in range(4):
            y = water + 4 + i * (height - water) / 5.2
            half = (9 - i * 1.8) * unit / 2.4
            painter.setPen(
                QPen(ink(theme.ACCENT, 150 - i * 34), 2, c=Qt.RoundCap)
            )
            painter.drawLine(
                QPointF(lamp_x - half, y), QPointF(lamp_x + half, y)
            )

        painter.translate(middle - side / 2, water - 46 * unit)
        painter.scale(unit, unit)
        paint_boat(painter)
        painter.end()


# ----------------------------------------------------------------------
# The river journey
# ----------------------------------------------------------------------

STATIONS = ("Scan", "Download", "The toll", "Apply")
CAPTIONS = (
    "Looks at every driver. Changes nothing.",
    "Fetches what you pick. Installs nothing.",
    "Makes a restore point and checks it.",
    "Installs one driver at a time.",
)


class JourneyWidget(Moving):
    """The four steps on a river, and a light that travels between
    them. ``captions`` is the larger form on the start screen."""

    def __init__(self, captions: bool = False, parent=None):
        super().__init__(parent)
        self._captions = captions
        self.setFixedHeight(118 if captions else 62)
        self._current = 0
        self._completed = -1
        self._toll_paid = False
        self._ferry = 0.0
        self._describe()

    def set_journey(self, current: int, toll_paid: bool = False) -> None:
        """Point at a step; everything before it counts as done."""
        self._current = max(0, min(len(STATIONS) - 1, current))
        self._completed = self._current - 1
        self._toll_paid = toll_paid
        self._arrive()

    def rest_after_scan(self) -> None:
        """The scan is done and there is nothing to go on with."""
        self._current = self._completed = 0
        self._toll_paid = False
        self._arrive()

    def set_complete(self) -> None:
        self._completed = self._current = len(STATIONS) - 1
        self._arrive()

    def _arrive(self) -> None:
        self._describe()
        if not self.isVisible():
            self._ferry = float(self._current)
        self.set_moving(abs(self._ferry - self._current) > 0.004)
        self.update()

    def _describe(self) -> None:
        self.setAccessibleName(
            "The four steps: " + ", ".join(STATIONS)
            if self._captions
            else f"Step {self._current + 1} of {len(STATIONS)}: "
            f"{STATIONS[self._current]}"
        )

    def _tick(self) -> None:
        self._ferry += (self._current - self._ferry) * 0.14
        if abs(self._ferry - self._current) <= 0.004:
            self._ferry = float(self._current)
            self.set_moving(False)
        self.update()

    def _station_x(self, index: float) -> float:
        width = self.width()
        if self._captions:
            return width * (index + 0.5) / len(STATIONS)
        span = min(width - 120.0, 760.0)
        return (width - span) / 2 + span * index / (len(STATIONS) - 1)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        y = 20.0
        radius = 13.0

        def wave(x: float) -> float:
            return y + math.sin(x / 38.0) * 2.4

        def river(start: float, end: float, color: QColor) -> None:
            path = QPainterPath(QPointF(start, wave(start)))
            x = start
            while x < end:
                x = min(end, x + 5)
                path.lineTo(x, wave(x))
            painter.setPen(QPen(color, 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

        ferry_x = self._station_x(self._ferry)
        for i in range(len(STATIONS) - 1):
            left = self._station_x(i) + radius + 8
            right = self._station_x(i + 1) - radius - 8
            river(left, right, ink(theme.PANEL_BORDER))
            if not self._captions and ferry_x > left:
                river(left, min(right, ferry_x), ink(theme.PRIMARY, 190))

        if self._moving:
            light = QRadialGradient(QPointF(ferry_x, wave(ferry_x)), 16)
            light.setColorAt(0, ink(theme.ACCENT, 210))
            light.setColorAt(0.25, ink(theme.ACCENT, 110))
            light.setColorAt(1, ink(theme.ACCENT, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(light))
            painter.drawEllipse(QPointF(ferry_x, wave(ferry_x)), 16, 16)

        for i, name in enumerate(STATIONS):
            self._paint_station(painter, i, name, QPointF(self._station_x(i), y), radius)
        painter.end()

    def _paint_station(self, painter, i, name, center, radius) -> None:
        done = not self._captions and (
            i <= self._completed or (i == 2 and self._toll_paid)
        )
        active = not self._captions and i == self._current and not done
        if done:
            painter.setBrush(ink(theme.PRIMARY))
            painter.setPen(QPen(ink(theme.PRIMARY), 1.6))
        elif active:
            painter.setBrush(ink(theme.PRIMARY_SOFT))
            painter.setPen(QPen(ink(theme.PRIMARY), 2))
        else:
            painter.setBrush(ink(theme.PANEL))
            painter.setPen(QPen(ink("#34484f"), 1.6))
        painter.drawEllipse(center, radius, radius)

        font = self.font()
        if done:
            _draw_check(painter, center, 1.15)
        elif i == 2:
            # Drawn, so it does not depend on a font.
            color = theme.PRIMARY if active else theme.TEXT_FAINT
            painter.setPen(QPen(ink(color), 1.6))
            painter.setBrush(Qt.NoBrush)
            painter.drawArc(
                QRectF(center.x() - 3.6, center.y() - 6.6, 7.2, 8), 0, 180 * 16
            )
            painter.setPen(Qt.NoPen)
            painter.setBrush(ink(color))
            painter.drawRoundedRect(
                QRectF(center.x() - 5.2, center.y() - 2.4, 10.4, 7.6), 1.8, 1.8
            )
        else:
            font.setPixelSize(theme.SIZE_NOTE)
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            painter.setPen(ink(theme.PRIMARY if active else theme.TEXT_FAINT))
            painter.drawText(
                QRectF(center.x() - 12, center.y() - 12, 24, 23.4),
                Qt.AlignCenter, str(i + 1),
            )

        if self._captions:
            half = self.width() / len(STATIONS) / 2 - 12
            font.setPixelSize(15)
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            painter.setPen(ink(theme.TEXT))
            painter.drawText(
                QRectF(center.x() - half, 44, half * 2, 22), Qt.AlignCenter, name
            )
            font.setPixelSize(theme.SIZE_NOTE)
            font.setWeight(QFont.Normal)
            painter.setFont(font)
            painter.setPen(ink(theme.TEXT_FAINT))
            painter.drawText(
                QRectF(center.x() - half, 68, half * 2, 50),
                Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, CAPTIONS[i],
            )
            return
        font.setPixelSize(theme.SIZE_NOTE)
        font.setWeight(QFont.DemiBold if active else QFont.Normal)
        painter.setFont(font)
        painter.setPen(ink(theme.TEXT if active or done else theme.TEXT_FAINT))
        painter.drawText(
            QRectF(center.x() - 60, 40, 120, 20), Qt.AlignCenter, name
        )


# ----------------------------------------------------------------------
# The scan
# ----------------------------------------------------------------------


class SweepWidget(Moving):
    """A lantern beam over dark water, with the real share in the
    middle when the engine gives one."""

    INTERVAL = 60  # a slow beam needs no more, and a scan is long

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(216, 216)
        self._angle = 0.0
        self._percent: int | None = None
        self._water: QPixmap | None = None
        self.setAccessibleName("Scan in progress")

    def start(self) -> None:
        self._percent = None
        self.set_moving(True)

    def stop(self) -> None:
        self.set_moving(False)
        self.update()

    def set_percent(self, percent) -> None:
        self._percent = (
            None if percent is None else max(0, min(100, int(percent)))
        )
        self.update()

    def _tick(self) -> None:
        self._angle = (self._angle + 4.0) % 360.0
        self.update()

    def _still_water(self, center: QPointF, radius: float) -> QPixmap:
        """The part that never changes, drawn once per scaling."""
        scale = self.devicePixelRatioF()
        if self._water is not None and self._water.devicePixelRatio() == scale:
            return self._water
        self._water = QPixmap(self.size() * scale)
        self._water.setDevicePixelRatio(scale)
        self._water.fill(Qt.transparent)
        painter = QPainter(self._water)
        painter.setRenderHint(QPainter.Antialiasing)
        ground = QRadialGradient(center, radius)
        ground.setColorAt(0, ink(theme.PANEL_TOP))
        ground.setColorAt(1, ink(theme.PANEL))
        painter.setPen(QPen(ink(theme.PANEL_BORDER), 1.2))
        painter.setBrush(QBrush(ground))
        painter.drawEllipse(center, radius, radius)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(ink(theme.PANEL_BORDER, 170), 1))
        for share in (0.8, 0.6):
            painter.drawEllipse(center, radius * share, radius * share)
        painter.end()
        return self._water

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = min(self.width(), self.height()) / 2 - 6
        painter.drawPixmap(0, 0, self._still_water(center, radius))

        if self._moving:
            # The light fades out behind the beam.
            trail = QConicalGradient(center, -self._angle)
            trail.setColorAt(0, ink(theme.PRIMARY, 80))
            trail.setColorAt(0.2, ink(theme.PRIMARY, 0))
            trail.setColorAt(1, ink(theme.PRIMARY, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(trail))
            painter.drawPie(
                QRectF(
                    center.x() - radius, center.y() - radius,
                    radius * 2, radius * 2,
                ),
                int(-self._angle * 16), 72 * 16,
            )
            turn = math.radians(self._angle)
            edge = center + QPointF(math.cos(turn), math.sin(turn)) * radius
            painter.setPen(QPen(ink(theme.PRIMARY), 2))
            painter.drawLine(center, edge)
            painter.setPen(Qt.NoPen)
            painter.setBrush(ink("#f0d79a"))
            painter.drawEllipse(edge, 4, 4)

        painter.setPen(QPen(ink(theme.PANEL_BORDER), 1.2))
        painter.setBrush(ink(theme.BG))
        painter.drawEllipse(center, radius * 0.4, radius * 0.4)
        if self._percent is not None:
            font = self.font()
            font.setPixelSize(theme.SIZE_TITLE)
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            painter.setPen(ink(theme.TEXT))
            painter.drawText(
                QRectF(center.x() - 40, center.y() - 20, 80, 40),
                Qt.AlignCenter, f"{self._percent}%",
            )
        else:
            painter.translate(center.x() - 22, center.y() - 24)
            painter.scale(44 / 64, 44 / 64)
            paint_boat(painter, glow=False)
        painter.end()


class Elapsed(Moving):
    """How long the step has been running. Ticks once a second."""

    INTERVAL = 1000

    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self._label = label(role="note")
        row.addWidget(self._label)
        self._since = 0.0

    def text(self) -> str:
        return self._label.text()

    def start(self) -> None:
        self._since = time.monotonic()
        self._tick()
        self.set_moving(True)

    def stop(self) -> None:
        self.set_moving(False)

    def _tick(self) -> None:
        seconds = int(time.monotonic() - self._since)
        self._label.setText(f"{seconds // 60}:{seconds % 60:02d} so far")


class StepLog(QWidget):
    """What the scan has done so far, one line per real message. The
    last line is the one being worked on."""

    KEEP = 7
    _MARKS = {
        "past": theme.TEXT_FAINT,
        "now": theme.ACCENT,
        "answered": theme.PRIMARY,
        "silent": theme.ACCENT,
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lines: list[tuple[str, str]] = []
        self.setMinimumHeight(self.KEEP * 26)

    def clear(self) -> None:
        self._lines.clear()
        self.update()

    def lines(self) -> list[str]:
        return [text for text, _mark in self._lines]

    def add(self, text: str, mark: str = "now") -> None:
        text = " ".join(str(text).split())
        if not text or (self._lines and self._lines[-1][0] == text):
            return
        if self._lines and self._lines[-1][1] == "now":
            self._lines[-1] = (self._lines[-1][0], "past")
        self._lines.append((text, mark))
        del self._lines[: -self.KEEP]
        self.setAccessibleName(text)
        self.update()

    def finish(self) -> None:
        if self._lines and self._lines[-1][1] == "now":
            self._lines[-1] = (self._lines[-1][0], "past")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        font = self.font()
        font.setPixelSize(theme.SIZE_BODY)
        for i, (text, mark) in enumerate(self._lines):
            middle = i * 26 + 13
            painter.setPen(Qt.NoPen)
            painter.setBrush(ink(self._MARKS[mark]))
            painter.drawEllipse(QPointF(7, middle), 3.4, 3.4)
            last = i == len(self._lines) - 1
            font.setWeight(QFont.DemiBold if last else QFont.Normal)
            painter.setFont(font)
            painter.setPen(ink(theme.TEXT if last else theme.TEXT_FAINT))
            room = self.width() - 24
            painter.drawText(
                QRectF(22, i * 26, room, 26),
                Qt.AlignVCenter | Qt.AlignLeft,
                painter.fontMetrics().elidedText(text, Qt.ElideRight, room),
            )
        painter.end()


class SourceStrip(QWidget):
    """One mark per source: it answered, or it did not."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(theme.SPACE_2)
        self._items: list[tuple[str, bool]] = []

    def items(self) -> list[tuple[str, bool]]:
        return list(self._items)

    def show_sources(self, sources, partial=()) -> None:
        """``sources``: (label, answered, message) per source. ``partial``
        names those that answered only for some devices."""
        while self._row.count():
            item = self._row.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._items = [(name, answered) for name, answered, _ in sources]
        for name, answered, message in sources:
            self._row.addWidget(
                _SourceMark(name, answered, message, name in partial)
            )
        self._row.addStretch(1)
        self.setVisible(bool(self._items))


class _SourceMark(QWidget):
    def __init__(
        self,
        name: str,
        answered: bool,
        message: str,
        partial: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._answered = answered
        self._partial = partial
        row = QHBoxLayout(self)
        row.setContentsMargins(26, 5, 12, 5)
        row.setSpacing(theme.SPACE_1 + 1)
        said = (
            "answered"
            if answered
            else "answered in part"
            if partial
            else "did not answer"
        )
        row.addWidget(ElidedLabel(name))
        row.addWidget(label(said, "note"))
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setAccessibleName(f"{name} {said}")
        if message:
            self.setToolTip(tip(message))
            self.setAccessibleDescription(message)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setBrush(ink(theme.PANEL))
        edge = theme.PANEL_BORDER if self._answered else "#4d4226"
        painter.setPen(QPen(ink(edge), 1))
        painter.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        center = QPointF(14.5, self.height() / 2)
        color = ink(theme.PRIMARY if self._answered else theme.ACCENT)
        pen = QPen(color, 1.9, c=Qt.RoundCap, j=Qt.RoundJoin)
        painter.setPen(pen)
        if self._answered:
            painter.drawPolyline(
                [
                    center + QPointF(-3.8, 0.2),
                    center + QPointF(-1, 3),
                    center + QPointF(4, -3),
                ]
            )
        elif self._partial:
            painter.drawLine(center + QPointF(-3.5, 0), center + QPointF(3.5, 0))
        else:
            painter.drawLine(center + QPointF(-3, -3), center + QPointF(3, 3))
            painter.drawLine(center + QPointF(3, -3), center + QPointF(-3, 3))
        painter.end()


# ----------------------------------------------------------------------
# Drivers on the results screen
# ----------------------------------------------------------------------


class _Fact(QWidget):
    """A small caption, a value, and a quieter second line."""

    def __init__(self, caption: str, value: str, below: str, strong=False):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        for made in (
            ElidedLabel(caption, "small"),
            ElidedLabel(value, "valueNew" if strong else "value"),
            ElidedLabel(below, "small"),
        ):
            made.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            box.addWidget(made)
        self.setAccessibleName(f"{caption}: {value}, {below}")


class DriverCard(QFrame):
    """One update that is offered: what is installed, what is new,
    where it comes from, and whether the owner wants it."""

    toggled = Signal()
    notes_wanted = Signal(str)

    WIDE = 900

    def __init__(self, view: dict, selectable: bool = True, parent=None):
        """``view`` is plain text, prepared by the window: key, name,
        maker, version, date, new_version, new_date, source, size,
        security, notes_url, search, and caution where there is one."""
        super().__init__(parent)
        self.setObjectName("card")
        self.key = view["key"]
        self.name = view["name"]
        self.search_text = view["search"]
        self.selectable = selectable
        self._wide: bool | None = None

        self.checkbox = Tick()
        caution = view.get("caution", "")
        # What may cost the owner something is the owner's own choice.
        self.checkbox.setChecked(selectable and not caution)
        self.checkbox.setVisible(selectable)
        self.checkbox.setAccessibleName(
            f"Update {view['name']} to version {view['new_version']}"
        )
        self.checkbox.toggled.connect(self._on_toggled)

        self.name_label = ElidedLabel(view["name"], "driverName")
        self._maker = ElidedLabel(view["maker"], "note")
        self.security = Chip("security", "SECURITY")
        self.security.setToolTip(
            tip("The maker marks this update as a security fix.")
        )
        self.security.setVisible(bool(view["security"]))
        self.chip = Chip("info", "")
        self.chip.setVisible(False)

        self._installed = _Fact("Installed", view["version"], view["date"])
        self._offered = _Fact(
            "New", view["new_version"], view["new_date"], strong=True
        )
        self._origin = _Fact("From", view["source"], view["size"])
        self.notes = ActionButton("Release notes", "link")
        # Hidden or not, it holds its place, so the columns line up.
        keep = self.notes.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.notes.setSizePolicy(keep)
        self.notes.setVisible(bool(view["notes_url"]))
        self.notes.setAccessibleName(f"Release notes for {view['name']}")
        if view["notes_url"]:
            self.notes.setToolTip(tip(f"Opens {view['notes_url']}"))
            self.notes.clicked.connect(
                lambda: self.notes_wanted.emit(view["notes_url"])
            )

        self._title = QWidget()
        title = QVBoxLayout(self._title)
        title.setContentsMargins(0, 0, 0, 0)
        title.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(theme.SPACE_2)
        top.addWidget(self.name_label)
        top.addWidget(self.security)
        top.addWidget(self.chip)
        top.addStretch(1)
        title.addLayout(top)
        title.addWidget(self._maker)
        self.caution = label(caution, "caution", wrap=True)
        self.caution.setVisible(bool(caution))

        self._grid = QGridLayout(self)
        self._grid.setHorizontalSpacing(theme.SPACE_4)
        self._arrange(True)
        self.setAccessibleName(
            f"{view['name']}, installed {view['version']}, "
            f"new {view['new_version']} from {view['source']}"
            + (f". {caution}" if caution else "")
        )
        self._on_toggled()

    def _arrange(self, wide: bool) -> None:
        if wide == self._wide:
            return
        self._wide = wide
        grid = self._grid
        while grid.count():
            grid.takeAt(0)
        for column in range(6):
            grid.setColumnStretch(column, 0)
        grid.setContentsMargins(
            theme.SPACE_4, theme.SPACE_3, theme.SPACE_4, theme.SPACE_3
        )
        grid.setVerticalSpacing(theme.SPACE_2)
        if wide:
            grid.addWidget(self.checkbox, 0, 0, Qt.AlignVCenter)
            grid.addWidget(self._title, 0, 1, Qt.AlignVCenter)
            for column, part in enumerate(
                (self._installed, self._offered, self._origin), 2
            ):
                grid.addWidget(part, 0, column)
            grid.addWidget(self.notes, 0, 5, Qt.AlignVCenter)
            for column, share in ((1, 42), (2, 17), (3, 17), (4, 18)):
                grid.setColumnStretch(column, share)
            grid.addWidget(self.caution, 1, 1, 1, 5)
        else:
            grid.addWidget(self.checkbox, 0, 0, Qt.AlignTop)
            grid.addWidget(self._title, 0, 1, 1, 4)
            for column, part in enumerate(
                (self._installed, self._offered, self._origin), 1
            ):
                grid.addWidget(part, 1, column)
                grid.setColumnStretch(column, 1)
            grid.addWidget(self.notes, 1, 4, Qt.AlignRight | Qt.AlignVCenter)
            grid.addWidget(self.caution, 2, 1, 1, 4)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._arrange(self.width() >= self.WIDE)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if (
            self.selectable
            and event.button() == Qt.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.checkbox.toggle()
        super().mouseReleaseEvent(event)

    def _on_toggled(self, *_args) -> None:
        restyle(
            self,
            "chosen",
            "true" if self.selectable and self.checkbox.isChecked() else "false",
        )
        self.toggled.emit()

    def is_checked(self) -> bool:
        return self.selectable and self.checkbox.isChecked()

    def set_chip(self, state: str, text: str) -> None:
        self.chip.set_state(state, text)
        self.chip.setVisible(True)


class DriverLine(QFrame):
    """One installed driver with nothing offered for it."""

    SHARES = (36, 17, 15, 12, 34)
    selectable = False

    def __init__(self, view: dict, heading: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("line" if not heading else "")
        self.key = view["key"]
        self.search_text = view["search"]
        row = QHBoxLayout(self)
        row.setContentsMargins(theme.SPACE_4, 7, theme.SPACE_4, 7)
        row.setSpacing(theme.SPACE_4)
        self.name_label = ElidedLabel(view["name"], "small" if heading else "")
        self.asked_label = ElidedLabel(
            view["asked"], "small" if heading else "note"
        )
        quiet = "small" if heading else "note"
        for part, share in zip(
            (
                self.name_label,
                ElidedLabel(view["maker"], quiet),
                ElidedLabel(view["version"], quiet),
                ElidedLabel(view["date"], quiet),
                self.asked_label,
            ),
            self.SHARES,
        ):
            part.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            row.addWidget(part, share)
        self.setAccessibleName(
            f"{view['name']}, {view['maker']}, version {view['version']}, "
            f"{view['date']}, {view['asked']}"
        )

    def is_checked(self) -> bool:
        return False


# ----------------------------------------------------------------------
# Drivers on the download, toll, crossing and summary screens
# ----------------------------------------------------------------------


class WorkRow(QFrame):
    """One chosen driver on its way: progress while it moves, then a
    state that stays."""

    def __init__(
        self, token: str, name: str, facts: str, title: str = "",
        size: int | None = None, compact: bool = False, parent=None,
    ):
        """``compact`` puts name and facts on one line."""
        super().__init__(parent)
        self.setObjectName("card")
        self.token = token
        self.name = name
        self.title = title
        self.size_bytes = size
        self.settled = False
        self.counts = True  # part of the total of its screen
        box = QVBoxLayout(self)
        edge = theme.SPACE_2 - 1 if compact else theme.SPACE_3 - 2
        box.setContentsMargins(theme.SPACE_4, edge, theme.SPACE_4, edge)
        box.setSpacing(theme.SPACE_1)
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE_4)
        words = QHBoxLayout() if compact else QVBoxLayout()
        words.setSpacing(theme.SPACE_4 if compact else 1)
        self.name_label = ElidedLabel(name, "driverName")
        self._facts = ElidedLabel(facts, "note")
        for part in (self.name_label, self._facts):
            part.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            words.addWidget(part, 1)
        row.addLayout(words, 1)
        self._moving = QWidget()
        self._moving.setFixedWidth(210)
        motion = QVBoxLayout(self._moving)
        motion.setContentsMargins(0, 0, 0, 0)
        motion.setSpacing(theme.SPACE_1)
        self.amount = label(role="small")
        self.amount.setAlignment(Qt.AlignRight)
        motion.addWidget(self.amount)
        self.bar = ThinBar(name)
        motion.addWidget(self.bar)
        self._moving.setVisible(False)
        row.addWidget(self._moving, 0, Qt.AlignVCenter)
        self.chip = Chip("waiting", "WAITING")
        self.chip.setMinimumWidth(168)
        row.addWidget(self.chip, 0, Qt.AlignVCenter)
        box.addLayout(row)
        self.detail_label = label(role="note", wrap=True)
        self.detail_label.setVisible(False)
        box.addWidget(self.detail_label)
        self._describe()

    def _describe(self) -> None:
        words = [self.name, self._facts.text(), self.chip.text().capitalize()]
        if self.detail_label.text():
            words.append(self.detail_label.text())
        self.setAccessibleName(", ".join(words))

    @property
    def moving(self) -> bool:
        return not self._moving.isHidden()

    @property
    def percent(self) -> float | None:
        return self.bar.value

    def set_progress(self, percent, amount: str = "") -> None:
        """``percent`` of ``None``: working, amount unknown."""
        self._moving.setVisible(True)
        self.amount.setText(amount)
        self.bar.set_value(percent)

    def set_state(
        self, state: str, text: str, detail: str = "", settled: bool = False
    ) -> None:
        self.settled = settled
        if settled or state == "waiting":
            self._moving.setVisible(False)
            self.bar.set_value(100 if settled else 0)
        self.chip.set_state(state, text)
        self.detail_label.setText(detail)
        self.detail_label.setVisible(bool(detail))
        self._describe()


# ----------------------------------------------------------------------
# The toll ticket
# ----------------------------------------------------------------------

_UNPAID_HEADLINE = "The toll has not been paid yet."
_UNPAID_DETAIL = (
    "Before anything is installed, Charon makes a Windows restore point "
    "and checks that it is really there. If a new driver causes trouble, "
    "it is your way back."
)
_STUB = 232


class _Stamp(Moving):
    """The PAID stamp, above the ticket like ink on paper."""

    INTERVAL = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.progress = 0.0  # 0 is unstamped, 1 is landed
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def set_progress(self, value: float) -> None:
        self.progress = max(0.0, min(1.0, value))
        self.update()

    def _tick(self) -> None:
        self.set_progress(self.progress + 0.09)
        if self.progress >= 1.0:
            self.set_moving(False)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        center = QPointF(self.width() - _STUB / 2, self.height() / 2)
        if self.progress <= 0.0:
            painter.end()
            return
        painter.translate(center)
        painter.rotate(-9)
        scale = 1.3 - 0.3 * self.progress
        painter.scale(scale, scale)
        painter.setOpacity(self.progress)
        frame = QRectF(-88, -27, 176, 54)
        painter.setPen(QPen(ink(theme.STAMP), 3))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(frame, 8, 8)
        painter.setPen(QPen(ink(theme.STAMP), 1))
        painter.drawRoundedRect(frame.adjusted(5, 5, -5, -5), 5, 5)
        font = self.font()
        font.setPixelSize(21)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 3)
        painter.setFont(font)
        painter.drawText(frame, Qt.AlignCenter, "TOLL PAID")
        painter.end()


class TollTicketWidget(QFrame):
    """The ticket for this crossing.

    The stamp lands only when :meth:`show_paid` is called, and the
    window calls that only with a verified restore point.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(148)
        box = QVBoxLayout(self)
        box.setContentsMargins(
            theme.SPACE_6, theme.SPACE_4, _STUB + theme.SPACE_5, theme.SPACE_4
        )
        box.setSpacing(theme.SPACE_1 + 2)
        box.addStretch(1)
        box.addWidget(label("Crossing ticket", "small"))
        self.headline = label(role="leadStrong", wrap=True)
        box.addWidget(self.headline)
        self.detail = label(role="screenHint", wrap=True)
        box.addWidget(self.detail)
        self.bar = ThinBar("The toll")
        self.bar.setVisible(False)
        box.addSpacing(theme.SPACE_1)
        box.addWidget(self.bar)
        box.addStretch(1)
        self._stamp = _Stamp(self)
        self._paid = False
        self.reset()

    @property
    def stamp_progress(self) -> float:
        return self._stamp.progress

    @stamp_progress.setter
    def stamp_progress(self, value: float) -> None:
        self._stamp.set_progress(value)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._stamp.setGeometry(self.rect())
        self._stamp.raise_()

    def set_working(self, message: str | None) -> None:
        """Show a toll step in progress, or ``None`` when it ended."""
        self.bar.setVisible(message is not None)
        self.bar.set_value(None if message is not None else 0)
        if message:
            self.headline.setText(message)

    def show_paid(self, point_number: int, when_text: str) -> None:
        self.set_working(None)
        self._paid = True
        self.headline.setText(f"Restore point #{point_number} is ready.")
        self.detail.setText(
            f"Made {when_text}, and Windows confirmed that it is there. "
            f"The crossing can begin."
        )
        self._stamp.set_moving(self._stamp.progress < 1.0)
        self.update()

    def reset(self) -> None:
        self.set_working(None)
        self._paid = False
        self._stamp.set_moving(False)
        self._stamp.set_progress(0.0)
        self.headline.setText(_UNPAID_HEADLINE)
        self.detail.setText(_UNPAID_DETAIL)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        tear = box.right() - _STUB
        paper = QPainterPath()
        paper.addRoundedRect(box, 14, 14)
        for y in (box.top(), box.bottom()):
            notch = QPainterPath()
            notch.addEllipse(QPointF(tear, y), 11, 11)
            paper = paper.subtracted(notch)
        fill = QLinearGradient(box.topLeft(), box.bottomRight())
        fill.setColorAt(0, ink(theme.PANEL_TOP))
        fill.setColorAt(1, ink(theme.PANEL))
        painter.setPen(QPen(ink(theme.PANEL_BORDER), 1.2))
        painter.setBrush(QBrush(fill))
        painter.drawPath(paper)
        seam = QPen(ink("#34484f"), 1.4)
        seam.setDashPattern([3, 4])
        painter.setPen(seam)
        painter.drawLine(
            QPointF(tear, box.top() + 18), QPointF(tear, box.bottom() - 18)
        )
        if not self._paid:
            font = self.font()
            font.setPixelSize(theme.SIZE_SMALL)
            painter.setFont(font)
            painter.setPen(ink(theme.TEXT_FAINT))
            painter.drawText(
                QRectF(tear, box.top(), _STUB, box.height()),
                Qt.AlignCenter, "Not paid yet",
            )
        painter.end()
