"""Programs are started by full path, without a window, in UTF-8."""

from __future__ import annotations

import subprocess
import sys
from pathlib import PureWindowsPath

import pytest

from charon import winsys
from charon.platform_inventory import PNPUTIL_ENUM_ARGS, POWERSHELL_ARGS

windows_only = pytest.mark.skipif(
    not sys.platform.startswith("win"), reason="needs Windows"
)


def test_tools_are_named_by_full_path():
    for args in (POWERSHELL_ARGS, PNPUTIL_ENUM_ARGS):
        tool = PureWindowsPath(args[0])
        assert tool.is_absolute()
        assert "system32" in [part.lower() for part in tool.parts]


@windows_only
def test_the_windows_folder_does_not_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\somewhere\else")
    monkeypatch.setenv("windir", r"C:\somewhere\else")
    assert "somewhere" not in winsys.windows_directory()
    assert "somewhere" not in winsys.powershell_path()


def test_child_gets_only_the_module_path_of_windows(monkeypatch):
    monkeypatch.setenv("PSModulePath", r"C:\Users\x\Documents\Modules")
    env = winsys._child_environment()
    assert "Users" not in env["PSModulePath"]


def test_no_window_is_opened(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(winsys, "is_windows", lambda: True)
    monkeypatch.setattr(winsys.subprocess, "run", fake_run)
    winsys.run_hidden(["tool"], timeout=5)
    assert seen["creationflags"] == 0x08000000
    assert seen["stdin"] is subprocess.DEVNULL


def test_output_survives_every_alphabet(monkeypatch):
    text = "Intel® Müller Звук"
    assert winsys.decode_output(text.encode("utf-8")) == text
    monkeypatch.setattr(winsys, "_oem_encoding", lambda: "cp850")
    assert winsys.decode_output("Müller".encode("cp850")) == "Müller"
    monkeypatch.setattr(winsys, "_oem_encoding", lambda: "cp866")
    assert winsys.decode_output("Звук".encode("cp866")) == "Звук"


@windows_only
def test_real_powershell_answers_in_utf8():
    script = winsys.PS_UTF8 + "[string][char]0x00AE + [char]0x00FC + [char]0x0417"
    result = winsys.run_hidden(winsys.powershell_args(script), timeout=60)
    assert result.returncode == 0
    assert result.stdout.strip() == "\u00ae\u00fc\u0417"


def test_a_tool_that_hangs_is_reported(monkeypatch):
    def hang(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(winsys.subprocess, "run", hang)
    with pytest.raises(winsys.ToolTimeout):
        winsys.run_hidden(["tool"], timeout=1)


def test_an_installer_is_never_killed_halfway(monkeypatch):
    class Process:
        killed = False

        def wait(self, timeout):
            raise subprocess.TimeoutExpired("setup", timeout)

        def kill(self):
            Process.killed = True

        terminate = kill

    monkeypatch.setattr(winsys.subprocess, "Popen", lambda *a, **k: Process())
    with pytest.raises(winsys.ToolTimeout):
        winsys.run_installer(["setup.exe"], timeout=1)
    assert Process.killed is False


@windows_only
def test_facts_about_this_windows():
    facts = winsys.windows_facts()
    assert facts.build > 10000
    assert facts.arch in ("amd64", "arm64", "x86")
    assert winsys.documents_folder().is_absolute()


def test_manifest_goes_where_documents_really_is(monkeypatch, tmp_path):
    from charon import manifest

    monkeypatch.setattr(
        manifest, "documents_folder", lambda: tmp_path / "OneDrive" / "Documents"
    )
    assert manifest.default_manifest_path().parent == (
        tmp_path / "OneDrive" / "Documents"
    )
