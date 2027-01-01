"""CHARON.EXE — one COM session per engine call.

Windows wants every thread that talks to Windows Update to open COM
first and to close it again, and the window runs each step on a new
thread. :func:`run_in_com` does both around one call and makes sure
that every update object is gone before COM closes: an object
released after that crashes the process.

Nothing that holds a COM object may leave the call it was made in.
"""

from __future__ import annotations

import gc
import logging
import sys
import traceback

log = logging.getLogger("charon.com_scope")

#: The thread already runs in the other COM mode. COM works there,
#: and whoever opened it closes it.
_RPC_E_CHANGED_MODE = -2147417850


def _forget_frames(exc: BaseException) -> None:
    """Empty the finished frames an error carries.

    A traceback keeps the local variables of every function it
    passed through, and with them the update objects.
    """
    seen: set[int] = set()
    queue: list[BaseException | None] = [exc]
    while queue:
        item = queue.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        traceback.clear_frames(item.__traceback__)
        queue += [item.__cause__, item.__context__]


def run_in_com(fn, *args, **kwargs):
    """Call ``fn`` with COM open on this thread; close it afterwards.

    Without pywin32 (or off Windows) ``fn`` simply runs: the seams
    refuse in their own plain words there.
    """
    if not sys.platform.startswith("win"):
        return fn(*args, **kwargs)
    try:
        import pythoncom
    except ImportError:
        return fn(*args, **kwargs)

    opened = True
    try:
        pythoncom.CoInitialize()
    except pythoncom.com_error as exc:
        if exc.hresult != _RPC_E_CHANGED_MODE:
            raise
        opened = False
    try:
        return fn(*args, **kwargs)
    except BaseException as exc:
        _forget_frames(exc)
        raise
    finally:
        # Objects in a reference cycle outlive the call until the
        # collector runs, which must be now and not after COM closed.
        gc.collect()
        if opened:
            pythoncom.CoUninitialize()
