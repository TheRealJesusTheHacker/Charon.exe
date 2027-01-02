"""INTEL — one list, and only entries that name this chip and Windows."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import replace
from datetime import date

import pytest

from charon import intel
from charon.intel import IntelService, find_driver, is_asked_about, listed
from charon.model import InstalledDriver
from charon.winsys import WindowsFacts

WIN11 = WindowsFacts(build=26200, release="25H2")


def entry(number=932855, name="Intel® Wireless Wi-Fi Drivers", category="Wireless",
          version="24.90.0.3", chips=("VEN_8086&DEV_2725&SUBSYS_*8086",), dch=False,
          systems=("windows-10-22h2-64", "windows-11-25h2-64"), file="WiFi.exe", **changes):
    return {
        "Id": number, "Name": name, "IsBeta": False, "IntelSystemOnly": False,
        "BoardNumbers": [], "ModelNumbers": [], "Url": "https://www.intel.com/x",
        "DisplayReleaseDate": "2026-12-08T07:00:00Z",
        "Files": [{"Url": f"https://downloadmirror.intel.com/{number}/{file}",
                   "Hash": "AB" * 20, "Size": 1000, "OperatingSystems": list(systems)}],
        "Components": [{"Category": category, "Version": version, "DchDriver": dch,
                        "DetectionValues": list(chips)}],
        **changes,
    }


def graphics(number, version, name="Intel® Arc™ Graphics - Windows*", **more):
    return entry(number, name, "Graphics", version, ("VEN_8086&DEV_56A0",), True, **more)


def packed(rows, name="software-configurations.json"):
    box = io.BytesIO()
    with zipfile.ZipFile(box, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, json.dumps(rows))
    return box.getvalue()


class FakeIntel:
    def __init__(self, *rows):
        self.data, self.asked = packed(list(rows)), 0

    def get_bytes(self, url):
        self.asked += 1
        return self.data


WIFI = InstalledDriver(
    "Intel(R) Wi-Fi 6E AX210", device_class="NET", provider="Intel", version="22.40.0.7",
    hardware_ids=("PCI\\VEN_8086&DEV_2725&SUBSYS_00248086&REV_1A",),
)
CARD = InstalledDriver(
    "Intel(R) Arc(TM) A770", device_class="DISPLAY", version="31.0.101.4146",
    hardware_ids=("PCI\\VEN_8086&DEV_56A0&SUBSYS_10208086",),
)


def ask(driver, *rows, facts=WIN11):
    return find_driver(driver, facts, IntelService(FakeIntel(*rows)))


def test_the_driver_for_this_chip():
    offer = ask(WIFI, entry()).candidate
    assert (offer.version, offer.source, offer.update_id) == ("24.90.0.3", "intel", "wifi-932855")
    assert offer.driver_date == date(2026, 12, 8) and "®" not in offer.title


@pytest.mark.parametrize("hardware_id", [
    "PCI\\VEN_8086&DEV_2725&SUBSYS_00241028",  # another maker's board
    "PCI\\VEN_8086&DEV_27250&SUBSYS_00248086",
    "PCI\\VEN_8086&DEV_9999&SUBSYS_00248086",
    "USB\\VID_8087&PID_0026",
])
def test_another_device_gets_nothing(hardware_id):
    answer = ask(replace(WIFI, hardware_ids=(hardware_id,)), entry())
    assert answer.candidate is None and answer.notes


@pytest.mark.parametrize("facts", [
    WindowsFacts(build=26200, release="27H2"),
    WindowsFacts(build=26200, release="25H2", arch="arm64"),
    WindowsFacts(build=26100, release="25H2", is_server=True),
    WindowsFacts(build=10240),
])
def test_another_windows_gets_nothing(facts):
    assert ask(WIFI, entry(), facts=facts).candidate is None


@pytest.mark.parametrize("changes", [
    {"IsBeta": True}, {"IntelSystemOnly": True}, {"BoardNumbers": ["X"]},
    {"Files": []}, {"version": "24.90"}, {"file": "WiFi.zip"},
    {"name": "Wi-Fi for HP* Laptops"}, {"number": "../1"}, {"Components": None},
])
def test_entries_charon_cannot_use_are_left_out(changes):
    with pytest.raises(ValueError):  # the only entry, so nothing is left
        ask(WIFI, entry(**changes))
    assert ask(WIFI, entry(**changes), entry(7)).candidate.update_id == "wifi-7"


def test_a_gaming_and_a_pro_driver_is_the_owners_choice():
    answer = ask(CARD, graphics(1, "32.0.101.9261"),
                 graphics(2, "32.0.101.8976", "Intel® Arc™ Pro Graphics - Windows*"))
    assert answer.candidate is None and "choice is yours" in answer.notes[0]


def test_old_numbering_is_never_compared():
    with pytest.raises(ValueError):
        ask(CARD, graphics(1, "15.45.34.5174"))


def test_a_driver_adapted_by_the_pc_maker_is_said():
    theirs = replace(CARD, matching_id="PCI\\VEN_8086&DEV_56A0&SUBSYS_08581028")
    assert "adapted" in ask(theirs, graphics(1, "32.0.101.9261")).candidate.caution
    assert ask(CARD, graphics(1, "32.0.101.9261")).candidate.caution == ""


@pytest.mark.parametrize("data", [b"", b"<html>", packed([]), packed({}), packed([1], "other.json")])
def test_an_unreadable_list_is_an_error_and_no_answer(data):
    with pytest.raises(ValueError):
        intel.read_list(data)


def test_a_list_that_unpacks_to_far_too_much(monkeypatch):
    monkeypatch.setattr(intel, "_LIST_LIMIT", 100)
    with pytest.raises(ValueError, match="larger"):
        intel.read_list(packed([entry()]))


def test_the_list_is_read_once_and_a_changed_offer_is_noticed():
    fake = FakeIntel(entry())
    service = IntelService(fake)
    offer = find_driver(WIFI, WIN11, service).candidate
    assert listed(service, offer) and fake.asked == 1
    assert listed(IntelService(FakeIntel(entry(version="24.91.0.1"))), offer) is None


def test_who_is_asked_about():
    assert is_asked_about(WIFI) and is_asked_about(CARD)
    assert is_asked_about(replace(WIFI, device_class=""))  # no driver yet
    assert not is_asked_about(replace(WIFI, device_class="SYSTEM"))
