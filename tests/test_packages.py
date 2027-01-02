"""PACKAGES FROM THE MAKERS — proven twice, installed behind the toll.

No installer runs here: the two commands are pinned through a fake,
and everything else works on small made-up files.
"""

from __future__ import annotations

import hashlib
import sys
from datetime import date
from pathlib import Path

import pytest

from charon import intel, maker_packages, package_checks, package_install, toll
from charon.apply import StagedEntry, apply_staged, load_staged_set
from charon.download import DownloadPlanEntry, append_run_to_ledger, load_ledger
from charon.maker_packages import PackageSeam
from charon.model import UpdateCandidate
from charon.ms_catalog import CatalogDetails, CatalogFile
from charon.package_checks import (
    PackageRefused,
    Signature,
    find_matching_inf,
    parse_inf,
    require_intel,
    require_microsoft_hardware,
    require_nvidia,
)
from charon.package_install import install_inf, install_intel, install_nvidia
from charon.winsys import ToolResult, ToolTimeout, WindowsFacts
from charon.wua_install import InstallOutcome
from test_apply import FakeGateBackend, record_and_point

WIN11 = WindowsFacts(build=26200, release="25H2")
CHIP = "PCI\\VEN_10EC&DEV_8168"
UPDATE_ID = "25ef364a-532e-4f95-9bd9-68dc20e78f61"
CONTENT = b"a made-up cabinet"

INF = """
[Version]
Class = Net ; the kind
Provider = %Maker%
DriverVer = 11/03/2026,11.0.2.0

[Manufacturer]
%Maker% = Models, NTamd64.10.0, NTamd64.10.0...99999, NTarm64.10.0

[Models.NTamd64.10.0]
%Name% = Install, pci\\ven_10ec&dev_8168

[Models.NTamd64.10.0...99999]
%Name% = Install, PCI\\VEN_10EC&DEV_FFFF

[Models.NTarm64.10.0]
%Name% = Install, PCI\\VEN_10EC&DEV_AAAA

[Strings]
Maker = "Realtek; the maker"
Name = "GbE"
"""


# ----------------------------------------------------------------------
# What an INF says
# ----------------------------------------------------------------------


def test_an_inf_is_read_for_this_windows_only():
    inf = parse_inf(INF, WIN11)
    assert inf.hardware_ids == (CHIP,)
    assert (inf.device_class, inf.provider) == ("Net", "Realtek; the maker")
    assert (inf.version, inf.driver_date) == ("11.0.2.0", date(2026, 11, 3))


@pytest.mark.parametrize("product", ["banana", "3", "0x3", "0xZZ", "08"])
def test_a_section_for_servers_or_nonsense_is_skipped(product):
    text = INF.replace("NTamd64.10.0,", f"NTamd64.10.0.{product},").replace(
        "[Models.NTamd64.10.0]", f"[Models.NTamd64.10.0.{product}]"
    )
    assert parse_inf(text, WIN11).hardware_ids == ()


def write_inf(folder: Path, text=INF, name="net.inf") -> Path:
    path = folder / name
    path.write_text(text, encoding="utf-16")
    return path


def test_the_inf_must_name_every_device(tmp_path):
    path = write_inf(tmp_path)
    assert find_matching_inf(tmp_path, [(CHIP,)], "11.0.2.0", WIN11) == path
    for devices in ([(CHIP,), ("PCI\\VEN_1&DEV_2",)], [()], []):
        with pytest.raises(PackageRefused, match="does not name this device"):
            find_matching_inf(tmp_path, devices, "11.0.2.0", WIN11)


def test_another_version_than_promised_is_refused(tmp_path):
    write_inf(tmp_path)
    with pytest.raises(PackageRefused, match="version 11.0.2.0"):
        find_matching_inf(tmp_path, [(CHIP,)], "12.0.0.0", WIN11)


@pytest.mark.parametrize("kind", ["Firmware", "Extension", "SoftwareComponent"])
def test_firmware_and_add_ons_are_never_installed(tmp_path, kind):
    write_inf(tmp_path, INF.replace("Class = Net", f"Class = {kind}"))
    with pytest.raises(PackageRefused):
        find_matching_inf(tmp_path, [(CHIP,)], "11.0.2.0", WIN11)


# ----------------------------------------------------------------------
# Who signed it
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "found",
    [
        Signature(False, "NVIDIA Corporation", "NVIDIA Corporation"),
        Signature(True, "NVIDIA Corporation", "Somebody Else"),
        Signature(True, "NVIDIA Corporation Ltd", "NVIDIA Corporation"),
        Signature(True, package_checks.HARDWARE_SIGNER, "Microsoft Corporation"),
    ],
)
def test_a_wrong_signature_is_refused(monkeypatch, tmp_path, found):
    monkeypatch.setattr(package_checks, "read_signature", lambda path: found)
    with pytest.raises(PackageRefused):
        require_nvidia(tmp_path / "x")
    with pytest.raises(PackageRefused):
        require_intel(tmp_path / "x")
    with pytest.raises(PackageRefused):  # right name, wrong root
        require_microsoft_hardware(tmp_path / "x")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows checks signatures")
def test_windows_itself_refuses_an_unsigned_file(tmp_path):
    path = tmp_path / "x.exe"
    path.write_bytes(b"MZ not signed")
    assert not package_checks.read_signature(path).valid


# ----------------------------------------------------------------------
# The two commands
# ----------------------------------------------------------------------


@pytest.fixture()
def installer(monkeypatch):
    calls = []

    def answer(code):
        def run(args, timeout):
            calls.append(args)
            if isinstance(code, Exception):
                raise code
            return ToolResult(code)

        monkeypatch.setattr(package_install, "run_installer", run)
        return calls

    return answer


def test_pnputil_gets_exactly_one_inf(installer):
    calls = installer(0)
    outcome = install_inf(Path("C:/p/net.inf"))
    assert outcome.status == "succeeded" and not outcome.reboot_required
    ((program, *rest),) = calls
    assert program.lower().endswith("\\system32\\pnputil.exe")
    assert rest == ["/add-driver", str(Path("C:/p/net.inf")), "/install"]


@pytest.mark.parametrize("code,status,restart", [
    (3010, "succeeded", True), (259, "failed", False), (5, "failed", False),
])
def test_what_pnputil_answers(installer, code, status, restart):
    installer(code)
    outcome = install_inf(Path("net.inf"))
    assert (outcome.status, outcome.reboot_required) == (status, restart)


def test_nvidia_is_silent_and_never_restarts(installer):
    calls = installer(1)
    outcome = install_nvidia(Path("n.exe"))
    assert calls == [["n.exe", "-s", "-n", "Display.Driver"]]
    assert outcome.status == "succeeded" and outcome.reboot_required


def test_an_installer_that_does_not_start_changed_nothing(installer):
    installer(OSError("blocked"))
    assert install_nvidia(Path("n.exe")).status == "failed"


# ----------------------------------------------------------------------
# Download and check
# ----------------------------------------------------------------------


class FakeDoor:
    """Saves CONTENT; the catalog's answers are faked one level up."""

    def __init__(self, content=CONTENT):
        self.content = content
        self.downloads = []

    def download(self, url, target, *, limit, progress=None):
        self.downloads.append(url)
        if progress:
            progress(len(self.content), len(self.content))
        target.write_bytes(self.content)
        return len(self.content)


@pytest.fixture()
def seam(monkeypatch, tmp_path):
    """A seam whose catalog lists one package, with a good signature."""
    details = CatalogDetails(
        "t", "amd64", "Net", "m", "Realtek", "Realtek", "11.0.2.0",
        date(2026, 11, 3), (CHIP,),
    )
    files = [CatalogFile("https://x.download.windowsupdate.com/a.cab",
                         hashlib.sha256(CONTENT).hexdigest())]

    class FakeCatalog:
        def __init__(self, fetcher):
            pass

        def details(self, update_id):
            return details

        def files(self, update_id):
            return files

    monkeypatch.setattr(maker_packages, "Catalog", FakeCatalog)
    monkeypatch.setattr(
        package_checks, "read_signature",
        lambda path: Signature(True, package_checks.HARDWARE_SIGNER,
                               "Microsoft Corporation", microsoft_root=True),
    )
    monkeypatch.setattr(
        package_checks, "unpack_cabinet", lambda cab, folder: write_inf(folder)
    )
    private = tmp_path / "private"
    private.mkdir()
    counter = iter(range(99))

    def make():
        folder = private / str(next(counter))
        folder.mkdir()
        return folder

    monkeypatch.setattr(package_checks, "make_private_folder", make)
    built = PackageSeam(tmp_path / "ledger.json", fetcher=FakeDoor(), facts=WIN11)
    built.private = private
    return built


def plan(version="11.0.2.0", ids=(CHIP,), update_id=UPDATE_ID, device="net0"):
    return DownloadPlanEntry(
        update=UpdateCandidate(
            title="Realtek - Net", version=version, source="ms_catalog",
            update_id=update_id, hardware_ids=ids,
        ),
        device_name="GbE", device_id=device,
    )


def stage(seam, *entries):
    events = []
    return seam.stage(list(entries), events.append), events


def test_a_proven_package_is_kept(seam):
    (result,), events = stage(seam, plan())
    assert result.status == "succeeded"
    assert result.sha256 == hashlib.sha256(CONTENT).hexdigest()
    assert Path(result.package_path).read_bytes() == CONTENT
    assert [e.kind for e in events][0] == "update_started"
    assert not list(seam.private.iterdir())


def test_devices_that_share_a_package_share_one_download(seam):
    results, _ = stage(seam, plan(), plan(device="net1"))
    assert [r.status for r in results] == ["succeeded"] * 2
    assert len(seam._fetcher.downloads) == 1


def test_changed_content_is_refused_and_removed(seam, tmp_path):
    seam._fetcher.content = b"something else"
    (result,), _ = stage(seam, plan())
    assert result.status == "failed" and "checksum" in result.detail
    assert not list((tmp_path / "packages").iterdir())


def test_a_package_for_another_device_is_refused(seam):
    (result,), _ = stage(seam, plan(ids=("PCI\\VEN_1&DEV_2",)))
    assert result.status == "failed" and "name this device" in result.detail


def test_a_changed_offer_is_gone_not_replaced(seam):
    (result,), _ = stage(seam, plan(version="10.9.9.9"))
    assert result.status == "no_longer_available"
    assert seam._fetcher.downloads == []


@pytest.mark.parametrize("bad", ["../../evil", "", UPDATE_ID + "/..", "C:\\x"])
def test_a_forged_id_never_becomes_a_path(seam, bad):
    (result,), _ = stage(seam, plan(update_id=bad))
    assert result.status == "failed" and seam._fetcher.downloads == []


# ----------------------------------------------------------------------
# The crossing
# ----------------------------------------------------------------------


@pytest.fixture()
def staged(seam, tmp_path):
    results, _ = stage(seam, plan())
    ledger = tmp_path / "ledger.json"
    append_run_to_ledger(ledger, results, source="scan")
    return ledger


@pytest.fixture(autouse=True)
def _clean_session():
    toll.clear_session_toll()
    yield
    toll.clear_session_toll()


@pytest.fixture()
def paid_point():
    def pay(ledger):
        _record, point = record_and_point(ledger)
        return FakeGateBackend(points=[point])

    return pay


def healthy(entries, candidate):
    return True, ""


def test_a_makers_package_crosses_behind_the_toll(seam, staged, installer, paid_point):
    calls = installer(0)
    backend = paid_point(staged)
    results, _ = apply_staged(
        staged, toll_backend=backend, packages=seam, verify=healthy
    )
    assert [r.status for r in results] == ["succeeded"]
    assert len(calls) == 1 and calls[0][-1] == "/install"
    assert backend.list_calls >= 2  # the gate, and again before the install
    assert not list(seam.private.iterdir())
    assert not list((staged.parent / "packages").iterdir())
    assert load_staged_set(load_ledger(staged)) == []


def test_without_a_toll_nothing_is_installed(seam, staged, installer):
    calls = installer(0)
    with pytest.raises(toll.TollUnpaid):
        apply_staged(
            staged, toll_backend=FakeGateBackend(), packages=seam, verify=healthy
        )
    assert calls == []


def test_a_package_swapped_after_the_download_is_refused(
    seam, staged, installer, paid_point
):
    calls = installer(0)
    (package,) = (staged.parent / "packages").iterdir()
    package.write_bytes(b"swapped")
    results, _ = apply_staged(
        staged, toll_backend=paid_point(staged), packages=seam, verify=healthy
    )
    assert results[0].status == "failed" and calls == []


def test_a_running_installer_keeps_its_files(seam, staged, installer, paid_point):
    installer(ToolTimeout("slow"))
    results, _ = apply_staged(
        staged, toll_backend=paid_point(staged), packages=seam, verify=healthy
    )
    assert results[0].status == "failed" and "still running" in results[0].detail
    assert len(list(seam.private.iterdir())) == 1


def test_a_restart_is_reported(seam, staged, installer, paid_point):
    installer(3010)
    results, _ = apply_staged(
        staged, toll_backend=paid_point(staged), packages=seam,
        verify=lambda e, c: (False, "old version"),
    )
    assert results[0].status == "succeeded" and results[0].reboot_required


def test_a_sick_device_stops_the_line(seam, staged, installer, paid_point):
    installer(0)
    results, _ = apply_staged(
        staged, toll_backend=paid_point(staged), packages=seam,
        verify=lambda e, c: (False, "code 10."),
    )
    assert results[0].status == "failed" and "way back" in results[0].detail


# ----------------------------------------------------------------------
# Intel
# ----------------------------------------------------------------------


@pytest.mark.parametrize("kind,switches", [
    ("graphics", ["--silent", "--noExtras"]),
    ("wifi", ["-q"]),
    ("bluetooth", ["/qn", "/norestart"]),
])
def test_each_intel_package_gets_its_own_switches(installer, kind, switches):
    calls = installer(0)
    assert install_intel(Path("i.exe"), kind).status == "succeeded"
    assert calls == [["i.exe", *switches]]


@pytest.mark.parametrize("kind,code,status,restart", [
    ("graphics", 14, "succeeded", True),
    ("graphics", 1014, "succeeded", True),
    ("graphics", 1008, "failed", False),
    ("graphics", 13, "failed", False),
    ("graphics", 1, "failed", False),
    ("bluetooth", 3010, "succeeded", True),
    ("wifi", 1603, "failed", False),
])
def test_what_intels_installers_answer(installer, kind, code, status, restart):
    installer(code)
    outcome = install_intel(Path("i.exe"), kind)
    assert (outcome.status, outcome.reboot_required) == (status, restart)


@pytest.fixture()
def intel_plan(monkeypatch):
    """An offer Intel still lists, for a package holding CONTENT."""
    package = intel.IntelPackage(
        number="9", name="Intel Wi-Fi", kind="wifi", version="24.90.0.3", day=None,
        address="https://downloadmirror.intel.com/9/w.exe",
        sha1=hashlib.sha1(CONTENT).hexdigest(), size=None, page="",
        systems=frozenset(), chips=(),
    )
    monkeypatch.setattr(intel.IntelService, "packages", lambda self: [package])
    monkeypatch.setattr(
        package_checks, "read_signature",
        lambda path: Signature(True, "Intel Corporation", "Intel Corporation"),
    )

    def make(**changes):
        fields = dict(title="Intel Wi-Fi", version="24.90.0.3", source="intel",
                      update_id="wifi-9", download_url=package.address)
        return DownloadPlanEntry(
            update=UpdateCandidate(**{**fields, **changes}),
            device_name="Wi-Fi", device_id="net0",
        )

    return make


def test_an_intel_package_crosses_behind_the_toll(
    seam, intel_plan, installer, paid_point, tmp_path
):
    calls = installer(0)
    (got,), _ = stage(seam, intel_plan())
    assert got.sha256 == hashlib.sha256(CONTENT).hexdigest()
    ledger = tmp_path / "ledger.json"
    append_run_to_ledger(ledger, [got], source="scan")
    results, _ = apply_staged(
        ledger, toll_backend=paid_point(ledger), packages=seam, verify=healthy
    )
    assert [r.status for r in results] == ["succeeded"]
    assert calls[0][1:] == ["-q"]


@pytest.mark.parametrize("changes", [
    {"version": "24.91.0.1"},
    {"update_id": "graphics-9"},
    {"download_url": "https://downloadmirror.intel.com/other.exe"},
])
def test_an_intel_offer_that_changed_is_gone(seam, intel_plan, changes):
    (got,), _ = stage(seam, intel_plan(**changes))
    assert got.status == "no_longer_available" and not seam._fetcher.downloads


@pytest.mark.parametrize("bad", ["lan-9", "wifi-9/../x", "wifi-", "9"])
def test_a_forged_intel_id_never_becomes_a_path(seam, intel_plan, bad):
    (got,), _ = stage(seam, intel_plan(update_id=bad))
    assert got.status == "failed" and not seam._fetcher.downloads


def test_an_intel_file_with_other_content_is_refused(seam, intel_plan, tmp_path):
    seam._fetcher.content = b"something else"
    (got,), _ = stage(seam, intel_plan())
    assert got.status == "failed" and "checksum" in got.detail
    assert not list((tmp_path / "packages").iterdir())
