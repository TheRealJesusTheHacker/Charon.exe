"""The title bar seam: asks Windows to draw the frame in our colors.

This is the only thing the module can do. It is decoration: if
Windows refuses, or this is not Windows, the window opens as usual
with the normal frame.
"""

from __future__ import annotations

import logging
import sys

log = logging.getLogger("charon.titlebar")

# DWMWINDOWATTRIBUTE numbers from dwmapi.h. Dark mode exists from
# Windows 10 2004, the three colors from Windows 11.
_DARK_MODE = 20
_BORDER_COLOR = 34
_CAPTION_COLOR = 35
_TEXT_COLOR = 36


def _colorref(hex_color: str) -> int:
    """``#rrggbb`` as the 0x00bbggrr number Windows expects."""
    red, green, blue = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return red | green << 8 | blue << 16


def paint(window_handle: int, caption: str, text: str, border: str) -> bool:
    """Color one window's frame. True when Windows took all of it."""
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes

        set_attribute = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
        set_attribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        set_attribute.restype = ctypes.c_long
        taken = True
        for attribute, number in (
            (_DARK_MODE, 1),
            (_CAPTION_COLOR, _colorref(caption)),
            (_TEXT_COLOR, _colorref(text)),
            (_BORDER_COLOR, _colorref(border)),
        ):
            value = ctypes.c_uint(number)
            taken &= (
                set_attribute(
                    window_handle, attribute, ctypes.byref(value), 4
                )
                == 0
            )
        return taken
    except (OSError, AttributeError, ValueError) as exc:
        log.info("title bar left as it is: %s", exc)
        return False
