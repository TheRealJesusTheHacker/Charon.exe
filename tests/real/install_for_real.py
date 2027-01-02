"""Charon's download, checks and install commands, run for real.

Only for a throwaway machine: it puts real drivers into Windows. Not
collected by pytest, and it refuses to run outside GitHub Actions.

    python install_for_real.py catalog | intel | nvidia

The machine has none of the hardware. For the catalog a pretend device
is registered, and its driver is one that only describes a chip and
loads no code. The graphics installers look for a real card, so for
those this proves the switches: silent, no question, and a refusal.
"""

from __future__ import annotations

import ctypes
import faulthandler
import os
import sys
import tempfile
import time
import uuid
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from charon import intel, nvidia  # noqa: E402
from charon.apply import StagedEntry  # noqa: E402
from charon.download import DownloadPlanEntry  # noqa: E402
from charon.elevation import is_elevated  # noqa: E402
from charon.fetch import HttpsFetcher  # noqa: E402
from charon.inventory import merge_inventories  # noqa: E402
from charon.maker_packages import PackageSeam  # noqa: E402
from charon.model import InstalledDriver, UpdateCandidate  # noqa: E402
from charon.platform_inventory import collect_inventory  # noqa: E402
from charon.winsys import WindowsFacts, run_hidden, system32  # noqa: E402

CHIP = r"PCI\VEN_8086&DEV_A2A3"
SYSTEM_CLASS = "4d36e97d-e325-11ce-bfc1-08002be10318"
# The machine runs Windows Server. The makers' lists are asked as if it
# were a PC with the same build.
A_PC = WindowsFacts(build=26100, release="24H2")


def pretend_device(name: str, class_guid: str, hardware_id: str) -> None:
    """Register a device that is not there, so a driver has a target."""

    class Info(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("guid", ctypes.c_byte * 16),
            ("inst", wintypes.DWORD),
            ("reserved", ctypes.c_void_p),
        ]

    setup = ctypes.WinDLL("setupapi", use_last_error=True)
    setup.SetupDiCreateDeviceInfoList.restype = ctypes.c_void_p
    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(class_guid).bytes_le)
    devices = ctypes.c_void_p(setup.SetupDiCreateDeviceInfoList(guid, None))
    info = Info(size=ctypes.sizeof(Info))
    ids = (hardware_id + "\0\0").encode("utf-16-le")

    def must(worked) -> None:
        if not worked:
            raise ctypes.WinError(ctypes.get_last_error())

    must(
        setup.SetupDiCreateDeviceInfoW(
            devices, ctypes.c_wchar_p(name), guid, ctypes.c_wchar_p(name),
            None, 1, ctypes.byref(info),
        )
    )
    must(
        setup.SetupDiSetDeviceRegistryPropertyW(
            devices, ctypes.byref(info), 1, ids, len(ids)
        )
    )
    must(setup.SetupDiCallClassInstaller(0x19, devices, ctypes.byref(info)))


def through_charon(update: UpdateCandidate, hardware_ids: tuple[str, ...]):
    """Download, check, check again and install, with Charon's own code."""
    folder = Path(tempfile.mkdtemp())
    seam = PackageSeam(folder / "ledger.json", facts=A_PC)
    began = time.time()
    (got,) = seam.stage(
        [DownloadPlanEntry(update=update, device_name="it", device_id="it")],
        lambda event: None,
    )
    print("download:", got.status, got.detail, "signed by", got.signer,
          f"({time.time() - began:.0f} s)")
    assert got.status == "succeeded"
    ready = seam.prepare(
        [
            StagedEntry(
                "it", "it", update.title, update.version,
                source=update.source, update_id=update.update_id,
                sha256=got.sha256, hardware_ids=hardware_ids,
            )
        ]
    )
    rules = run_hidden([system32("icacls.exe"), str(ready.folder)], 30).stdout
    assert "Users:(OI)(CI)(RX)" in rules, rules
    began = time.time()
    outcome = ready.install()
    print("install:", outcome, f"({time.time() - began:.0f} s)")
    assert not outcome.still_running
    ready.close()
    assert not ready.folder.exists()
    return outcome


def catalog() -> None:
    pretend_device("CHARONTEST", SYSTEM_CLASS, CHIP)
    outcome = through_charon(
        UpdateCandidate(
            title="INTEL - System - 10.1.1.44",
            version="10.1.1.44",
            source="ms_catalog",
            update_id="2c87c18e-8142-43c4-a1cc-05089b0bc899",
            hardware_ids=(CHIP,),
        ),
        (CHIP,),
    )
    assert outcome.status == "succeeded"
    found = collect_inventory()
    (device,) = [
        d
        for d in merge_inventories(found.cim_entries, found.pnputil_entries)
        if "CHARONTEST" in d.device_id.upper()
    ]
    print("the device now:", device)
    assert device.version == "10.1.1.44" and not device.problem_code


def from_intel() -> None:
    service = intel.IntelService(HttpsFetcher())
    for device_class, hardware_id in (
        ("NET", r"PCI\VEN_8086&DEV_2725&SUBSYS_00248086"),
        ("BLUETOOTH", r"USB\VID_8087&PID_0026"),
    ):
        device = InstalledDriver(
            "it", device_class=device_class, hardware_ids=(hardware_id,)
        )
        offer = intel.find_driver(device, A_PC, service).candidate
        print("\noffer:", offer)
        assert through_charon(offer, ()).status == "succeeded"
        store = run_hidden([system32("pnputil.exe"), "/enum-drivers"], 60)
        assert offer.version in store.stdout
    for hardware_id in (
        r"PCI\VEN_8086&DEV_3E92",  # inside a processor
        r"PCI\VEN_8086&DEV_56A0",  # an Arc card
    ):
        device = InstalledDriver(
            "it", device_class="DISPLAY", hardware_ids=(hardware_id,)
        )
        offer = intel.find_driver(device, A_PC, service).candidate
        print("\noffer:", offer)
        # Intel's own code for "no matching device".
        assert through_charon(offer, ()).result_code == 8


def from_nvidia() -> None:
    card = InstalledDriver(
        "NVIDIA GeForce GTX 1050 Ti", device_class="DISPLAY",
        hardware_ids=(r"PCI\VEN_10DE&DEV_1C82",),
    )
    offer = nvidia.find_driver(
        card, A_PC, nvidia.NvidiaService(HttpsFetcher())
    ).candidate
    print("offer:", offer)
    # No card, so its installer has to refuse, and without a question.
    assert through_charon(offer, ()).status == "failed"


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("This installs real drivers. It only runs on GitHub's machines.")
    faulthandler.dump_traceback_later(900, exit=True)
    assert is_elevated()
    {"catalog": catalog, "intel": from_intel, "nvidia": from_nvidia}[sys.argv[1]]()
    print("\nAll of it worked.")
