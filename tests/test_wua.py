"""WUA seam: the exact search criteria, result pass-through, and the
designed failure when Windows Update can't be asked."""

import sys
from types import SimpleNamespace

import pytest

from charon.model import version_from_title
from charon.wua import (
    WUA_SEARCH_CRITERIA,
    ComUpdateSearcher,
    WuaUnavailable,
    search_driver_updates,
)
from conftest import FakeComUpdate, FakeSearcher


@pytest.mark.parametrize(
    "title,version",
    [
        ("Intel - net - 22.40.0.7", "22.40.0.7"),
        (
            "Realtek Semiconductor Corp. MEDIA Driver Update (6.0.10023.1)",
            "6.0.10023.1",
        ),
        ("INTEL - System - 1/3/2017 12:00:00 AM - 10.1.1.40", "10.1.1.40"),
        # Ends in a model name: there is no version to read.
        ("Intel - Other hardware - Intel(R) 200 Series LPC Controller - A2C9", ""),
        ("Intel - System - 1/3/2017 12:00:00 AM", ""),
        ("", ""),
    ],
)
def test_the_version_is_read_from_every_title_shape(title, version):
    assert version_from_title(title) == version


def _session_offering(*updates):
    result = SimpleNamespace(Updates=list(updates), ResultCode=2)
    searcher = SimpleNamespace(Online=None, Search=lambda criteria: result)
    return SimpleNamespace(CreateUpdateSearcher=lambda: searcher)


def test_the_search_reads_version_and_identity_from_a_real_shaped_update():
    update = FakeComUpdate(
        title="Intel - net - 22.40.0.7",
        driver_model="Intel(R) Wi-Fi 6",
        hardware_ids=["PCI\\VEN_8086&DEV_34F0"],
        update_id="0123",
        max_download_size=5_000_000,
    )
    assert not hasattr(update, "DriverVersion")
    raw = ComUpdateSearcher(session=_session_offering(update)).search("x")[0]
    assert raw["version"] == "22.40.0.7"
    assert raw["update_id"] == "0123"
    assert raw["size_bytes"] == 5_000_000


@pytest.mark.skipif(
    not sys.platform.startswith("win"), reason="needs Windows' type library"
)
def test_the_fake_update_has_only_names_windows_knows():
    """A name that only the fake has would hide a broken seam."""
    pythoncom = pytest.importorskip("pythoncom")
    from charon.winsys import system32

    library = pythoncom.LoadTypeLib(system32("wuapi.dll"))
    known = set()
    for index in range(library.GetTypeInfoCount()):
        if library.GetDocumentation(index)[0] not in (
            "IUpdate",
            "IWindowsDriverUpdate",
        ):
            continue
        info = library.GetTypeInfo(index)
        for function in range(info.GetTypeAttr()[6]):
            known.add(info.GetNames(info.GetFuncDesc(function)[0])[0])
    fake = FakeComUpdate(title="x")
    names = {name for name in dir(fake) if name[0].isupper()}
    assert names
    assert names <= known
    assert "DriverVersion" not in known


def test_search_uses_exact_driver_criteria(wua_updates):
    searcher = FakeSearcher(updates=wua_updates)
    results = search_driver_updates(searcher)
    assert searcher.criteria_seen == ["IsInstalled=0 and Type='Driver'"]
    assert WUA_SEARCH_CRITERIA == "IsInstalled=0 and Type='Driver'"
    assert len(results) == 7
    assert results[0]["driver_model"] == "Intel(R) Wi-Fi 6 AX201 160MHz"


def test_search_failure_is_designed_error():
    searcher = FakeSearcher(error=RuntimeError("COM exploded"))
    with pytest.raises(WuaUnavailable) as excinfo:
        search_driver_updates(searcher)
    message = excinfo.value.user_message
    assert "Windows Update didn't answer" in message
    assert "Traceback" not in message
    # The technical cause is preserved for the log, not the screen.
    assert "COM exploded" in excinfo.value.detail


def test_no_searcher_on_non_windows(monkeypatch):
    import charon.wua as wua

    monkeypatch.setattr(wua.sys, "platform", "linux")
    with pytest.raises(WuaUnavailable):
        search_driver_updates(None)
