"""NVIDIA — the right card, the right package, or no offer at all."""

from __future__ import annotations

import json
from datetime import date
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from charon.model import InstalledDriver
from charon.nvidia import NvidiaService, card_chip, find_driver, still_listed
from charon.winsys import WindowsFacts

WIN11 = WindowsFacts(build=26200, release="25H2")

FAMILIES = [("1", "101", "GeForce 10 Series"), ("1", "102", "GeForce 10 Series (Notebooks)")]
PRODUCTS = [
    ("101", "825", "GeForce GTX 1050 Ti"),
    ("102", "836", "GeForce GTX 1050 Ti"),
    ("101", "816", "NVIDIA GeForce GTX 1060"),
]


def xml(rows):
    return (
        '<?xml version="1.0" encoding="UTF-8"?><LookupValueSearch><LookupValues>'
        + "".join(
            f'<LookupValue ParentID="{p}"><Name>{n}</Name><Value>{v}</Value></LookupValue>'
            for p, v, n in rows
        )
        + "</LookupValues></LookupValueSearch>"
    )


def listing(version="582.78", kind="desktop", **changes):
    info = {
        "Version": version,
        "Name": quote("GeForce Security Update Driver"),
        "ReleaseDateTime": "Wed Sep 30, 2026",
        "IsBeta": "0",
        "IsWHQL": "1",
        "DetailsURL": "https://www.nvidia.com/en-us/drivers/details/280034/",
        "DownloadURL": f"https://us.download.nvidia.com/Windows/{version}/"
        f"{version}-{kind}-win10-win11-64bit-international-dch-whql.exe",
        "DownloadURLFileSize": "912.74 MB",
        **changes,
    }
    return {"downloadInfo": info}


class FakeNvidia:
    def __init__(self, listed=None, families=None, products=None):
        self.listed = listed if listed is not None else {"825": [listing()], "836": [listing(kind="notebook")]}
        self.families = families or xml(FAMILIES)
        self.products = products or xml(PRODUCTS)
        self.asked = []

    def get_text(self, url, **_):
        question = parse_qs(urlsplit(url).query)
        if "TypeID" in question:
            return self.families if question["TypeID"] == ["2"] else self.products
        self.asked.append(question)
        rows = self.listed.get(question["pfid"][0])
        return json.dumps({"IDS": rows} if rows else {"Success": "0"})


def card(name="NVIDIA GeForce GTX 1050 Ti", chip="1C82", version="32.0.15.8266", **more):
    return InstalledDriver(
        device_name=name,
        device_class="DISPLAY",
        provider="NVIDIA",
        version=version,
        driver_date=date(2026, 6, 9),
        hardware_ids=(f"PCI\\VEN_10DE&DEV_{chip}&SUBSYS_35121028&REV_A1",),
        **more,
    )


def ask(driver, fake=None, facts=WIN11):
    return find_driver(driver, facts, NvidiaService(fake or FakeNvidia()))


def test_the_newest_driver_for_a_desktop_card():
    fake = FakeNvidia({"825": [listing("582.70"), listing("582.78")]})
    offer = ask(card(), fake).candidate
    assert offer.version == "582.78" and offer.installed_as == "582.66"
    assert offer.is_security and offer.driver_date == date(2026, 9, 30)
    assert "-desktop-" in offer.download_url
    assert offer.size_bytes == int(912.74 * 1024**2)
    assert fake.asked[0]["osID"] == ["135"]


def test_a_shared_name_is_settled_by_the_chip():
    assert "-notebook-" in ask(card(chip="1C8C")).candidate.download_url


def test_an_unknown_chip_with_a_shared_name_gets_no_guess():
    answer = ask(card(chip="FFFF"))
    assert answer.candidate is None and "guess" in answer.note


def test_memory_size_in_the_name_is_no_obstacle():
    fake = FakeNvidia({"816": [listing()]})
    assert ask(card("NVIDIA GeForce GTX 1060 6GB", "1C03"), fake).candidate


def test_an_unlisted_card_gets_no_guess():
    answer = ask(card("NVIDIA GeForce RTX 9999"))
    assert answer.candidate is None and answer.note


@pytest.mark.parametrize(
    "changes",
    [
        {"IsBeta": "1"},
        {"IsWHQL": "0"},
        {"DownloadURL": "https://us.download.nvidia.com/a-dch-b.zip"},
        {"DownloadURL": "https://us.download.nvidia.com/old-standard.exe"},
        {"Version": "../../evil"},
    ],
)
def test_unfinished_or_odd_entries_are_left_out(changes):
    assert ask(card(), FakeNvidia({"825": [listing(**changes)]})).candidate is None


@pytest.mark.parametrize(
    "facts",
    [
        WindowsFacts(build=26200, arch="arm64"),
        WindowsFacts(build=20348, is_server=True),
        WindowsFacts(build=14393),
    ],
)
def test_other_windows_kinds_get_no_offer(facts):
    fake = FakeNvidia()
    assert ask(card(), fake, facts).candidate is None and not fake.asked


def test_windows_10_is_asked_for_by_its_own_number():
    fake = FakeNvidia()
    assert ask(card(), fake, WindowsFacts(build=19045)).candidate
    assert fake.asked[0]["osID"] == ["57"]


def test_a_list_with_entities_is_refused():
    bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    with pytest.raises(ValueError):
        ask(card(), FakeNvidia(products=bomb))


def test_only_graphics_cards_are_asked_about():
    assert card_chip(card()) == "1C82"
    sound = InstalledDriver(
        "NVIDIA High Definition Audio",
        device_class="MEDIA",
        hardware_ids=("HDAUDIO\\FUNC_01&VEN_10DE&DEV_0080",),
    )
    assert card_chip(sound) == ""


def test_an_offer_that_was_withdrawn_is_noticed():
    offer = ask(card()).candidate
    assert still_listed(NvidiaService(FakeNvidia()), offer)
    assert not still_listed(
        NvidiaService(FakeNvidia({"825": [listing("590.10")]})), offer
    )
