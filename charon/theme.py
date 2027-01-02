"""Charon's palette, scales and stylesheet.

Every tool in the medic kit wears the colors of what it was named
for. Charon is the ferryman of the Styx, so Charon wears the river:
a near-black night, the river's aqua for everything that can be
pressed or is moving, and the muted gold of the obol, the coin the
dead paid for passage, for the moments that ask for attention.
No light backgrounds anywhere. Every text color is chosen against
the surfaces it sits on, and the test suite holds each pairing at
WCAG 4.5:1 or better.

Red exists in exactly one treatment, shared with the whole kit:
white text on the danger red, used only when something needs the
owner. It is a fill, never a text color.

This module is data and stylesheet only. The widgets live in
``hud.py``, the window in ``gui.py``.
"""

from __future__ import annotations

# ----------------------------------------------------------------------
# Palette
# ----------------------------------------------------------------------

BG = "#07090b"               # the river at night, top of the window
DEPTH = "#0b1418"            # the same night near the water, bottom
PANEL = "#0d1216"            # cards and panels
PANEL_TOP = "#121b20"        # the lit upper edge of a card, hover
PANEL_BORDER = "#22303a"     # borders, tracks, the far shore
HAIRLINE = "#17212a"         # lines between rows
INPUT_BG = "#0a0e11"         # buttons, fields, chips
TEXT = "#e8eef0"             # primary text
TEXT_FAINT = "#93a7b1"       # secondary text
PRIMARY = "#2fbfa8"          # Styx aqua: action and motion
PRIMARY_HOVER = "#4ad0ba"    # the same, under the pointer
PRIMARY_DOWN = "#27a692"     # the same, pressed
PRIMARY_SOFT = "#0b211f"     # a quiet aqua fill behind aqua text
PRIMARY_DARK_TEXT = "#04120f"  # text on a primary fill
ACCENT = "#bfa05a"           # obol gold: attention
ACCENT_SOFT = "#1b170e"      # a quiet gold fill behind gold text
DISABLED_TEXT = "#7e939e"    # retired controls
RED = "#b03a2e"              # the danger red, a fill with white text
RED_TEXT = "#ffffff"
STAMP = "#2fbfa8"            # the toll stamp

#: Text and surface pairings the suite holds at 4.5:1 or better.
TEXT_PAIRINGS = {
    "body text on window": (TEXT, BG),
    "body text on window, low": (TEXT, DEPTH),
    "body text on panel": (TEXT, PANEL),
    "body text on lit panel": (TEXT, PANEL_TOP),
    "body text on raised surface": (TEXT, INPUT_BG),
    "body text on soft gold": (TEXT, ACCENT_SOFT),
    "faint text on window": (TEXT_FAINT, BG),
    "faint text on window, low": (TEXT_FAINT, DEPTH),
    "faint text on panel": (TEXT_FAINT, PANEL),
    "faint text on lit panel": (TEXT_FAINT, PANEL_TOP),
    "faint text on raised surface": (TEXT_FAINT, INPUT_BG),
    "primary text on window": (PRIMARY, BG),
    "primary text on window, low": (PRIMARY, DEPTH),
    "primary text on panel": (PRIMARY, PANEL),
    "primary text on lit panel": (PRIMARY, PANEL_TOP),
    "primary text on soft aqua": (PRIMARY, PRIMARY_SOFT),
    "link text under the pointer": (PRIMARY_HOVER, PANEL_TOP),
    "button text on primary aqua": (PRIMARY_DARK_TEXT, PRIMARY),
    "button text on hovered aqua": (PRIMARY_DARK_TEXT, PRIMARY_HOVER),
    "button text on pressed aqua": (PRIMARY_DARK_TEXT, PRIMARY_DOWN),
    "accent text on window": (ACCENT, BG),
    "accent text on window, low": (ACCENT, DEPTH),
    "accent text on panel": (ACCENT, PANEL),
    "accent text on lit panel": (ACCENT, PANEL_TOP),
    "accent text on soft gold": (ACCENT, ACCENT_SOFT),
    "danger text on danger red": (RED_TEXT, RED),
    "disabled text on window": (DISABLED_TEXT, BG),
    "disabled text on window, low": (DISABLED_TEXT, DEPTH),
    "disabled text on panel": (DISABLED_TEXT, PANEL),
}

# ----------------------------------------------------------------------
# Scales: one set of distances, one set of text sizes
# ----------------------------------------------------------------------

SPACE_1, SPACE_2, SPACE_3, SPACE_4, SPACE_5, SPACE_6, SPACE_7 = (
    4, 8, 12, 16, 24, 32, 48,
)
SIZE_SMALL, SIZE_NOTE, SIZE_BODY, SIZE_LEAD, SIZE_TITLE, SIZE_WORDMARK = (
    12, 13, 14, 16, 24, 40,
)
RADIUS = 12

# One family, and one that every Windows has. Naming a family that is
# missing makes Qt open every font on the PC to look for it, which
# cost most of the first start.
FONT_FAMILY = "Segoe UI"

# Chip states: (text, border, fill).
CHIP_STYLES = {
    "waiting": (TEXT_FAINT, PANEL_BORDER, INPUT_BG),
    "working": (PRIMARY, "#1d4f49", PRIMARY_SOFT),
    "done": (PRIMARY, "#1d4f49", PRIMARY_SOFT),
    "warn": (ACCENT, "#4d4226", ACCENT_SOFT),
    "held": (ACCENT, "#4d4226", ACCENT_SOFT),
    "security": (ACCENT, "#4d4226", ACCENT_SOFT),
    "bad": (RED_TEXT, RED, RED),
    "info": (TEXT, PANEL_BORDER, INPUT_BG),
}


def _chip_rules() -> str:
    return "\n".join(
        f'QLabel#chip[state="{state}"] {{ color: {fg}; '
        f"border: 1px solid {border}; background: {fill}; }}"
        for state, (fg, border, fill) in CHIP_STYLES.items()
    )


def stylesheet() -> str:
    """The application-wide stylesheet. One sheet, every screen."""
    return f"""
QWidget {{
    color: {TEXT};
    font-family: "{FONT_FAMILY}";
    font-size: {SIZE_BODY}px;
}}
QMainWindow {{ background: {BG}; }}
QLabel {{ background: transparent; }}
QLabel#wordmark {{
    font-size: {SIZE_WORDMARK}px;
    font-weight: 700;
    letter-spacing: 9px;
}}
QLabel#wordmarkEnd {{
    font-size: {SIZE_WORDMARK}px;
    font-weight: 300;
    letter-spacing: 5px;
    color: {TEXT_FAINT};
}}
QLabel#screenTitle {{ font-size: {SIZE_TITLE}px; font-weight: 600; }}
QLabel#lead {{ font-size: {SIZE_LEAD}px; }}
QLabel#leadStrong {{ font-size: {SIZE_LEAD}px; font-weight: 600; }}
QLabel#sectionTitle {{ font-size: {SIZE_LEAD}px; font-weight: 600; }}
QLabel#driverName {{ font-size: 15px; font-weight: 600; }}
QLabel#caution {{ color: {ACCENT}; font-size: {SIZE_BODY}px; }}
QLabel#screenHint {{ color: {TEXT_FAINT}; font-size: {SIZE_BODY}px; }}
QLabel#note {{ color: {TEXT_FAINT}; font-size: {SIZE_NOTE}px; }}
QLabel#small {{ color: {TEXT_FAINT}; font-size: {SIZE_SMALL}px; }}
QLabel#value {{ font-size: {SIZE_BODY}px; }}
QLabel#valueNew {{
    color: {PRIMARY}; font-size: {SIZE_BODY}px; font-weight: 600;
}}
QLabel#statusLine {{ color: {TEXT_FAINT}; font-size: {SIZE_NOTE}px; }}
QLabel#statusLine[urgent="true"] {{ color: {ACCENT}; font-weight: 600; }}
QLabel#chip {{
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
}}
{_chip_rules()}
QFrame#panel {{
    background: {PANEL};
    border: 1px solid {PANEL_BORDER};
    border-radius: {RADIUS}px;
}}
QFrame#card {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {PANEL_TOP}, stop:1 {PANEL});
    border: 1px solid {PANEL_BORDER};
    border-radius: {RADIUS}px;
}}
QFrame#card[chosen="true"] {{ border-color: #2a6f66; }}
QFrame#line {{ border: none; border-top: 1px solid {HAIRLINE}; }}
QFrame#notice {{
    background: {PANEL};
    border: 1px solid {PANEL_BORDER};
    border-radius: {RADIUS}px;
}}
QFrame#notice[tone="warn"] {{
    background: {ACCENT_SOFT}; border-color: #4d4226;
}}
QFrame#notice[tone="bad"] {{ border-color: {RED}; }}
QPushButton {{
    background: {INPUT_BG};
    border: 1px solid {PANEL_BORDER};
    border-radius: 9px;
    padding: 8px 16px;
    font-size: {SIZE_BODY}px;
}}
QPushButton:hover {{ background: {PANEL_TOP}; border-color: #33505a; }}
QPushButton:pressed {{ background: {PANEL}; }}
QPushButton:disabled {{
    color: {DISABLED_TEXT}; background: {PANEL}; border-color: {HAIRLINE};
}}
QPushButton[ring="true"] {{ border: 2px solid {TEXT}; padding: 7px 15px; }}
QPushButton#primary {{
    background: {PRIMARY};
    color: {PRIMARY_DARK_TEXT};
    border: 1px solid {PRIMARY};
    font-weight: 600;
    padding: 9px 22px;
}}
QPushButton#primary:hover {{
    background: {PRIMARY_HOVER}; border-color: {PRIMARY_HOVER};
}}
QPushButton#primary:pressed {{
    background: {PRIMARY_DOWN}; border-color: {PRIMARY_DOWN};
}}
QPushButton#primary:disabled {{
    background: {PANEL}; color: {DISABLED_TEXT}; border-color: {PANEL_BORDER};
}}
QPushButton#primary[ring="true"] {{
    border: 2px solid {TEXT}; padding: 8px 21px;
}}
QPushButton#primary[big="true"] {{
    font-size: {SIZE_LEAD}px; padding: 12px 32px;
}}
QPushButton#primary[big="true"][ring="true"] {{ padding: 11px 31px; }}
QPushButton#link {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: {PRIMARY};
    padding: 2px 6px;
    font-size: {SIZE_NOTE}px;
}}
QPushButton#link:hover {{
    color: {PRIMARY_HOVER}; background: {PANEL_TOP};
}}
QPushButton#link[ring="true"] {{
    border: 1px solid {TEXT}; padding: 2px 6px;
}}
QPushButton#disclosure {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px 8px 6px 30px;
    font-size: {SIZE_LEAD}px;
    font-weight: 600;
    text-align: left;
}}
QPushButton#disclosure:hover {{ background: {PANEL_TOP}; }}
QPushButton#disclosure[ring="true"] {{
    border: 1px solid {TEXT}; padding: 6px 8px 6px 30px;
}}
QLineEdit {{
    background: {INPUT_BG};
    border: 1px solid {PANEL_BORDER};
    border-radius: 9px;
    padding: 7px 12px;
    selection-background-color: {PRIMARY};
    selection-color: {PRIMARY_DARK_TEXT};
    placeholder-text-color: {TEXT_FAINT};
}}
QLineEdit:focus {{ border-color: {PRIMARY}; }}
QScrollArea, QScrollArea > QWidget > QWidget#scrollBody {{
    background: transparent; border: none;
}}
QScrollArea {{ border: 1px solid transparent; border-radius: 8px; }}
QScrollArea:focus {{ border: 1px solid {PANEL_BORDER}; }}
QScrollBar:vertical {{
    background: transparent; width: 18px; margin: 0 0 0 8px;
}}
QScrollBar::handle:vertical {{
    background: {PANEL_BORDER}; border-radius: 4px; min-height: 32px;
    margin: 0 1px;
}}
QScrollBar::handle:vertical:hover {{ background: #33505a; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    height: 0; background: transparent;
}}
QToolTip {{
    background: {PANEL_TOP};
    color: {TEXT};
    border: 1px solid {PANEL_BORDER};
    padding: 6px 8px;
    font-size: {SIZE_NOTE}px;
}}
"""
