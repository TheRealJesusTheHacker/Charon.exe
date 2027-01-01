"""Asking for administrator rights, with Windows played by fakes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from charon import elevation


@pytest.fixture()
def shell(monkeypatch):
    calls = []
    answers = {"value": 42}

    def fake(program, arguments, folder):
        calls.append((program, arguments, folder))
        if isinstance(answers["value"], Exception):
            raise answers["value"]
        return answers["value"]

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(elevation, "_shell_execute_as_admin", fake)
    return calls, answers


def test_the_built_program_starts_itself(shell, monkeypatch, tmp_path):
    exe = tmp_path / "Charon" / "Charon.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    calls, _ = shell
    assert elevation.relaunch_elevated() is True
    assert calls == [(str(exe.resolve()), "", str(exe.resolve().parent))]


def test_from_source_the_interpreter_opens_the_window(shell, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    calls, _ = shell
    assert elevation.relaunch_elevated() is True
    program, arguments, folder = calls[0]
    assert program == str(Path(sys.executable).resolve())
    assert arguments == "-m charon gui"
    assert (Path(folder) / "charon" / "__main__.py").exists()


@pytest.mark.parametrize("answer", [5, 0, 32, OSError("no")])
def test_no_means_false(shell, answer):
    _, answers = shell
    answers["value"] = answer
    assert elevation.relaunch_elevated() is False


def test_off_windows_nothing_is_asked(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        elevation,
        "_shell_execute_as_admin",
        lambda *a: pytest.fail("must not be called"),
    )
    assert elevation.is_elevated() is False
    assert elevation.relaunch_elevated() is False
