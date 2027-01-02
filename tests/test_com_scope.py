"""COM is opened and closed around each engine call, on any thread."""

from __future__ import annotations

import gc
import sys
import threading
import types

import pytest

from charon import cli
from charon.com_scope import run_in_com

windows_only = pytest.mark.skipif(
    not sys.platform.startswith("win"), reason="needs real Windows COM"
)


class FakePythoncom(types.ModuleType):
    """Records the order of open, close and object release."""

    class com_error(Exception):
        hresult = 0

    def __init__(self, changed_mode=False):
        super().__init__("pythoncom")
        self.events = []
        self._changed_mode = changed_mode

    def CoInitialize(self):
        if self._changed_mode:
            error = self.com_error("other mode")
            error.hresult = -2147417850
            raise error
        self.events.append("open")

    def CoUninitialize(self):
        self.events.append("close")


class Update:
    """Stands for an update object: says when it is released."""

    def __init__(self, events):
        self._events = events

    def __del__(self):
        self._events.append("released")


@pytest.fixture()
def fake_com(monkeypatch):
    com = FakePythoncom()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pythoncom", com)
    return com


def test_objects_are_released_before_com_closes(fake_com):
    def call():
        update = Update(fake_com.events)
        update.itself = update  # a cycle only the collector can free
        return "done"

    assert run_in_com(call) == "done"
    assert fake_com.events == ["open", "released", "close"]


def test_an_error_does_not_carry_objects_past_the_close(fake_com):
    def inner():
        update = Update(fake_com.events)
        raise ValueError(str(update is None))

    def call():
        try:
            inner()
        except ValueError as exc:
            raise RuntimeError("outer") from exc

    with pytest.raises(RuntimeError) as caught:
        run_in_com(call)
    assert caught.value.__cause__ is not None
    assert fake_com.events == ["open", "released", "close"]


def test_a_thread_already_open_in_the_other_mode_is_left_alone(monkeypatch):
    com = FakePythoncom(changed_mode=True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pythoncom", com)
    assert run_in_com(lambda: 7) == 7
    assert com.events == []


@pytest.mark.parametrize("step", ["download", "apply"])
def test_engine_steps_run_with_com_open(fake_com, monkeypatch, tmp_path, step):
    monkeypatch.setattr(
        cli, f"_{step}_in_com", lambda *a, **k: list(fake_com.events)
    )
    if step == "download":
        seen = cli.run_download(None, ledger_path=tmp_path / "l.json")
    else:
        seen = cli.run_apply(ledger_path=tmp_path / "l.json")
    assert seen == ["open"]
    assert fake_com.events == ["open", "close"]


@windows_only
def test_every_new_thread_reaches_windows_update():
    """Four engine threads in a row, each with its own COM session and
    no object left over when that session closes."""
    pythoncom = pytest.importorskip("pythoncom")
    outcomes = []

    def reach():
        import win32com.client

        session = win32com.client.Dispatch("Microsoft.Update.Session")
        searcher = session.CreateUpdateSearcher()
        collection = win32com.client.Dispatch("Microsoft.Update.UpdateColl")
        return bool(searcher) and collection.Count == 0

    def worker():
        try:
            outcomes.append(run_in_com(reach))
        except Exception as exc:  # the test reports it below
            outcomes.append(repr(exc))

    gc.collect()
    before = pythoncom._GetInterfaceCount()
    for _ in range(4):
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(60)
    assert outcomes == [True] * 4
    assert pythoncom._GetInterfaceCount() == before
