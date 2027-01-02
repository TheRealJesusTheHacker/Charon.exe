"""WHO IS ASKED, and what is said when nobody answers."""

from __future__ import annotations

from datetime import date

import pytest

from charon import intel, ms_catalog, nvidia, sources
from charon.fetch import FetchError
from charon.model import InstalledDriver, UpdateCandidate
from charon.sources import ask_makers, support_note
from charon.winsys import WindowsFacts

WIN11 = WindowsFacts(build=26200)


def device(n=0, **changes):
    fields = dict(
        device_name=f"Device {n}", device_class="NET", provider="Realtek",
        version="1.0.0.0", driver_date=date(2024, 1, 1),
        hardware_ids=(f"PCI\\VEN_10EC&DEV_{n:04X}",),
    )
    return InstalledDriver(**{**fields, **changes})


CARD = device(
    device_name="NVIDIA GeForce GTX 1050 Ti", device_class="DISPLAY",
    provider="NVIDIA", version="32.0.15.8266",
    hardware_ids=("PCI\\VEN_10DE&DEV_1C82",),
)


def ask(drivers, **more):
    return ask_makers(
        drivers, facts=WIN11, fetcher=object(), sleep=lambda s: None, **more
    )


def by_id(lookup):
    return {s.id: s for s in lookup.statuses}


def test_answers_keep_the_order_of_the_drivers(monkeypatch):
    monkeypatch.setattr(
        ms_catalog, "find_driver",
        lambda d, *a, **k: UpdateCandidate(title=d.device_name),
    )
    lookup = ask([device(n) for n in range(20)])
    assert [a.candidate.title for a in lookup.answers] == [f"Device {n}" for n in range(20)]
    assert by_id(lookup)["ms_catalog"].answered


def test_a_silent_nvidia_does_not_stop_the_catalog(monkeypatch):
    def down(*a):
        raise FetchError("down")

    monkeypatch.setattr(nvidia, "find_driver", down)
    monkeypatch.setattr(ms_catalog, "find_driver", lambda *a, **k: None)
    status = by_id(ask([CARD, device()]))
    assert not status["nvidia"].answered and status["ms_catalog"].answered


def test_a_catalog_that_is_down_is_left_alone(monkeypatch):
    asked = []

    def down(d, *a, **k):
        asked.append(d)
        raise FetchError("down")

    monkeypatch.setattr(ms_catalog, "find_driver", down)
    lookup = ask([device(n) for n in range(40)])
    assert not by_id(lookup)["ms_catalog"].answered
    assert len(asked) < 10
    assert all(a.checked_by == () for a in lookup.answers)


def test_one_failed_lookup_is_an_incomplete_answer(monkeypatch):
    def once(d, *a, **k):
        if d.device_name == "Device 3":
            raise ValueError("odd page")

    monkeypatch.setattr(ms_catalog, "find_driver", once)
    lookup = ask([device(n) for n in range(8)])
    status = by_id(lookup)["ms_catalog"]
    assert not status.answered and "7 of 8" in status.message
    assert lookup.answers[3].checked_by == ()


def test_a_broken_lookup_does_not_hang_the_scan(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("a mistake of ours")

    monkeypatch.setattr(ms_catalog, "find_driver", broken)
    assert not by_id(ask([device()]))["ms_catalog"].answered


def test_a_maker_charon_cannot_ask_is_named():
    note = support_note(device(provider="Advanced Micro Devices, Inc."))
    assert "AMD" in note
    assert note.rpartition(" ")[2].startswith("https://www.amd.com/")
    assert support_note(device(provider="Microsoft")) == ""
    assert sources._SUPPORT_PAGES["intel"][1].startswith("https://www.intel.com/")


def test_when_the_catalog_asks_to_wait(monkeypatch):
    asked = []

    def soon_busy(d, *a, **k):
        asked.append(d)
        if len(asked) > 6:
            raise ms_catalog.CatalogBusy

    monkeypatch.setattr(ms_catalog, "find_driver", soon_busy)
    lookup = ask([device(n) for n in range(40)])
    status = by_id(lookup)["ms_catalog"]
    assert status.partial and not status.answered
    assert "6 of 40" in status.message and "five minutes" in status.message
    assert len(asked) < 12


def test_devices_with_a_problem_are_asked_about_first(monkeypatch):
    asked = []
    monkeypatch.setattr(sources, "_AT_ONCE", 1)
    monkeypatch.setattr(
        ms_catalog, "find_driver", lambda d, *a, **k: asked.append(d.device_name)
    )
    ask([
        device(1, driver_date=date(2025, 1, 1)),
        device(2, driver_date=date(2019, 1, 1)),
        device(3, problem_code=28),
    ])
    assert asked == ["Device 3", "Device 2", "Device 1"]


INTEL_WIFI = device(
    device_name="Intel Wi-Fi", provider="Intel", version="22.40.0.7",
    hardware_ids=("PCI\\VEN_8086&DEV_2725&SUBSYS_00248086",),
)


@pytest.mark.parametrize("offered,asks_catalog", [
    ("24.90.0.3", False),
    ("22.40.0.7", False),
    ("21.0.0.1", True),  # older than what runs, so somebody else may know
    (None, True),
])
def test_the_catalog_is_asked_when_intel_does_not_settle_it(
    monkeypatch, offered, asks_catalog
):
    asked = []
    monkeypatch.setattr(intel, "find_driver", lambda *a: intel.IntelAnswer(
        UpdateCandidate("Intel", version=offered, source="intel") if offered else None
    ))
    monkeypatch.setattr(ms_catalog, "find_driver", lambda d, *a, **k: asked.append(d))
    lookup = ask([INTEL_WIFI])
    assert bool(asked) == asks_catalog and by_id(lookup)["intel"].answered


def test_a_silent_intel_does_not_stop_the_others(monkeypatch):
    def down(*a):
        raise FetchError("down")

    monkeypatch.setattr(intel, "find_driver", down)
    monkeypatch.setattr(ms_catalog, "find_driver", lambda *a, **k: None)
    status = by_id(ask([INTEL_WIFI]))
    assert not status["intel"].answered and status["ms_catalog"].answered
