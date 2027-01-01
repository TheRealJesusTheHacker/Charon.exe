"""THE UPDATE CATALOG — thousands of hits, and only proven ones count."""

from __future__ import annotations

import base64
from dataclasses import replace
from datetime import date
from html import escape

import pytest

from charon import ms_catalog
from charon.ms_catalog import (
    Catalog,
    find_driver,
    lookup_ids,
    parse_download_dialog,
    parse_search_page,
    why_not_asked,
)
from charon.model import InstalledDriver
from charon.winsys import WindowsFacts

WIN11 = WindowsFacts(build=26200, release="25H2")
ID = "25ef364a-532e-4f95-9bd9-68dc20e78f61"
OTHER = "06a66973-dbf1-49b2-b290-4fd1883a1cad"
BOARD = "PCI\\VEN_10EC&DEV_8168&SUBSYS_08581028"
CHIP = "PCI\\VEN_10EC&DEV_8168"


def row(update_id=ID, title="Realtek - Net - 11.0.2.0",
        products="Windows 11 Client, version 24H2 and later, Servicing Drivers",
        kind="Drivers (Networking)", day="11/3/2026", size=1000):
    cells = ["", f"<a href='x'>{escape(title)}</a>", products, kind, day, "n/a"]
    body = "".join(f'<td class="c">{c}</td>' for c in cells)
    return (
        f'<tr id="{update_id}_R0">{body}<td><span>1 KB</span>'
        f'<span class="noDisplay" id="{update_id}_originalSize">{size}</span></td></tr>'
    )


def search_page(*rows, total=None):
    if not rows:
        return '<span id="ctl00_catalogBody_noResultText">none</span>'
    return (
        f'<span id="ctl00_catalogBody_searchDuration">1 - 25 of {total or len(rows)} '
        f"(page 1 of 1)</span><table>{''.join(rows)}</table>"
    )


def details_page(title="Realtek - Net - 11.0.2.0", arch="AMD64", company="Realtek",
                 provider="Realtek", version="11.0.2.0", day="11/3/2026",
                 kind="Networking", ids=(CHIP,)):
    fields = {"titleText": title, "driverClass": kind, "driverModel": "Realtek GbE",
              "company": company, "driverProvider": provider, "version": version,
              "versionDate": day}
    return (
        "".join(f'<span id="ScopedViewHandler_{k}">{escape(v)}</span>' for k, v in fields.items())
        + f'<div id="archDiv"><span>Architecture:</span> {arch} </div>'
        + '<div class="t" id="driverhwIDs" TABINDEX="1">'
        + "".join(f"<div style='x'> {escape(i.lower())} </div>" for i in ids)
        + "</div>"
    )


class FakeCatalog:
    def __init__(self, rows=None, details=None):
        self.rows = [row()] if rows is None else rows
        self.details = details or {ID: details_page()}
        self.asked = []

    def get_text(self, url, **_):
        self.asked.append(url)
        if "Search.aspx" in url:
            return search_page(*self.rows)
        return self.details[url.rpartition("=")[2]]


NET = InstalledDriver(
    device_name="Realtek PCIe GbE Family Controller",
    device_class="NET",
    provider="Realtek",
    version="10.0.1.0",
    driver_date=date(2024, 1, 5),
    hardware_ids=(BOARD + "&REV_15", BOARD, CHIP),
    matching_id=CHIP,
)


def offer(driver=NET, fake=None, facts=WIN11, system_maker=""):
    return find_driver(
        driver, facts, Catalog(fake or FakeCatalog(), sleep=lambda s: None),
        system_maker=system_maker,
    )


def test_a_newer_driver_from_the_same_maker():
    found = offer()
    assert (found.version, found.source, found.update_id) == ("11.0.2.0", "ms_catalog", ID)
    assert found.hardware_ids == (CHIP,) and found.size_bytes == 1000


@pytest.mark.parametrize(
    "changes",
    [
        {"ids": ("PCI\\VEN_10EC&DEV_9999",)},  # another device
        {"ids": ("PCI\\VEN_10EC&DEV_8168&SUBSYS_11112222",)},  # another board
        {"arch": "ARM64"},
        {"provider": "Microsoft", "company": "Microsoft"},
        {"company": "Lenovo"},  # another PC maker's own variant
        {"version": "9.9.9.9"},
        {"day": "1/1/2020"},
        {"kind": "Video"},
    ],
)
def test_an_entry_that_does_not_fit_is_no_offer(changes):
    assert offer(fake=FakeCatalog(details={ID: details_page(**changes)})) is None


def test_the_makers_of_this_pc_may_publish_for_it():
    fake = lambda: FakeCatalog(details={ID: details_page(company="Dell Inc.")})
    assert offer(fake=fake(), system_maker="Alienware")
    assert offer(fake=fake(), system_maker="LENOVO") is None


@pytest.mark.parametrize(
    "changes",
    [
        {"products": "Windows 11 Client, version 26H1 and later, Servicing Drivers"},
        {"products": "Windows 7"},
        {"products": "Windows 10 S and later"},
        {"title": "Realtek - Firmware - 11.0.2.0"},
        {"title": "Realtek - Extension - 11.0.2.0"},
        {"title": "Realtek network driver"},  # no version anywhere
        {"day": "6/21/2006"},
    ],
)
def test_a_row_that_cannot_fit_is_not_even_opened(changes):
    fake = FakeCatalog(rows=[row(**changes)])
    assert offer(fake=fake) is None
    assert not any("ScopedView" in url for url in fake.asked)


def test_the_newest_that_fits_wins():
    fake = FakeCatalog(
        rows=[row(OTHER, "Realtek - Net - 12.0.0.0", day="12/1/2026"), row()],
        details={
            OTHER: details_page(version="12.0.0.0", day="12/1/2026", ids=("PCI\\VEN_1&DEV_2",)),
            ID: details_page(),
        },
    )
    assert offer(fake=fake).update_id == ID


def test_a_vaguer_match_than_the_installed_one_is_never_offered():
    exact = replace(NET, matching_id=BOARD)
    assert lookup_ids(exact) == [BOARD + "&REV_15", BOARD]
    assert offer(exact) is None


def test_a_device_without_a_driver_gets_one():
    bare = InstalledDriver("Network Controller", hardware_ids=(BOARD, CHIP), problem_code=28)
    assert offer(bare).version == "11.0.2.0"


@pytest.mark.parametrize(
    "changes",
    [
        {"device_class": "FIRMWARE"},
        {"device_class": "SCSIADAPTER"},
        {"provider": "Microsoft"},
        {"driver_date": date(1968, 7, 18)},
        {"version": ""},
        {"hardware_ids": ("ROOT\\VIRTUAL",)},
    ],
)
def test_who_is_never_asked_about(changes):
    assert why_not_asked(replace(NET, **changes), WIN11)


def test_an_error_page_is_asked_again_and_is_never_an_answer():
    class Busy(FakeCatalog):
        errors = 2

        def get_text(self, url, **more):
            if self.errors:
                self.errors -= 1
                return "<html>Something went wrong</html>"
            return super().get_text(url, **more)

    fake = Busy()
    assert offer(fake=fake)
    fake.errors = 99
    with pytest.raises(ValueError):
        offer(fake=fake)


def test_no_results_is_an_answer():
    assert parse_search_page(search_page()).rows == ()


def test_time_runs_out_with_a_word():
    with pytest.raises(TimeoutError):
        find_driver(NET, WIN11, Catalog(FakeCatalog(), lambda s: None), out_of_time=lambda: True)


def test_a_file_without_a_checksum_is_left_out():
    good = base64.b64encode(b"k" * 32).decode()
    page = (
        "downloadInformation[0].files[0].url = 'https://a/x.cab';\n"
        f"downloadInformation[0].files[0].sha256 = '{good}';\n"
        "downloadInformation[0].files[1].url = 'https://a/y.cab';\n"
    )
    (only,) = parse_download_dialog(page)
    assert only.address == "https://a/x.cab" and only.sha256 == (b"k" * 32).hex()


def test_maker_names():
    key = ms_catalog.maker_key
    assert key("Intel(R) Corporation") == key("INTEL")
    assert key("Advanced Micro Devices, Inc.") == "amd"
    assert key("Silicon Labs") != key("Silicon Motion")
