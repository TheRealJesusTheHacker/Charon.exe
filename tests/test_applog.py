"""The log file: small, readable, and without serial numbers."""

from __future__ import annotations

import logging

import pytest

from charon import applog


@pytest.fixture()
def log_folder(monkeypatch, tmp_path):
    applog.stop_log_file()
    monkeypatch.setattr(applog, "log_folders", lambda: [tmp_path / "logs"])
    yield tmp_path / "logs"
    applog.stop_log_file()


def test_failures_are_written_without_serials_or_account(log_folder):
    path = applog.start_log_file()
    assert path == log_folder / "charon.log"
    try:
        raise OSError(r"C:\Users\Jane Doe\x.cab and USB\VID_0CF3&PID_E301\5&1A2B3C&0&7")
    except OSError:
        logging.getLogger("charon.test").warning(
            "failed for %s", r"PCI\VEN_10DE&DEV_1C82&SUBSYS_1\4&2283F625&0&0019",
            exc_info=True,
        )
    applog.stop_log_file()
    text = path.read_text(encoding="utf-8")
    assert r"PCI\VEN_10DE&DEV_1C82&SUBSYS_1" in text  # the model stays
    assert "Traceback" in text
    for secret in ("2283F625", "1A2B3C", "Jane"):
        assert secret not in text


def test_starting_twice_writes_once(log_folder):
    applog.start_log_file()
    path = applog.start_log_file()
    logging.getLogger("charon.test").warning("only once")
    applog.stop_log_file()
    assert path.read_text(encoding="utf-8").count("only once") == 1


def test_an_unwritable_folder_falls_through_to_the_next(monkeypatch, tmp_path):
    applog.stop_log_file()
    blocked = tmp_path / "file"
    blocked.write_text("not a folder", encoding="utf-8")
    monkeypatch.setattr(
        applog, "log_folders", lambda: [blocked / "logs", tmp_path / "second"]
    )
    try:
        assert applog.start_log_file() == tmp_path / "second" / "charon.log"
    finally:
        applog.stop_log_file()
