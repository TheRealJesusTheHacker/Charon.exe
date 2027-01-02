# CHARON.EXE

**The Windows driver updater that pays the toll first. By Sentinel Safeguard LLC.**

[![Version](https://img.shields.io/badge/version-v1.1.0-2ee06f?style=flat-square)](https://github.com/TheRealJesusTheHacker/Charon.exe/releases/latest)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6?style=flat-square)](https://github.com/TheRealJesusTheHacker/Charon.exe/releases/latest)
[![License](https://img.shields.io/badge/license-Proprietary-b03a2e?style=flat-square)](LICENSE)

In the old stories, Charon ferried souls across the river, and nobody
crossed without paying. This Charon ferries drivers, and the rule still
holds:

> **Nobody crosses without paying the toll.**
> The toll is a restore point, made and confirmed *before* any driver is
> installed. No restore point, no update. There is no switch to turn that off.

Charon finds newer drivers for your PC, including graphics drivers, gets
them from official sources only, installs them one at a time, checks each
device afterwards, and keeps the way back open.

## Get it

1. Download `CharonPortable.zip` from the
   [latest release](https://github.com/TheRealJesusTheHacker/Charon.exe/releases/latest).
2. Unzip it anywhere, a USB stick included.
3. Open the `Charon` folder and start `Charon.exe`.

Nothing is installed and nothing is registered. To remove Charon, delete the
folder, and `%PROGRAMDATA%\Charon` for its records. `SHA256SUMS.txt` in the
release lets you check the download. Charon.exe is not code-signed yet, so
Windows may warn at the first start.

## The crossing

| Step | What happens | What it can never do |
|---|---|---|
| 1. **Scan** | Lists every driver and asks the official sources what is newer | Change anything |
| 2. **Download** | Fetches the drivers you picked and proves where they came from | Install anything, or quietly take a different driver |
| 3. **The toll** | Makes a System Restore point and confirms Windows really has it | Be skipped or taken on trust |
| 4. **Apply** | Confirms the restore point again, then installs one driver at a time and checks each device | Install without the restore point, or restart your PC |

If a driver fails or a device comes up with a problem, Charon stops there,
leaves the rest alone, and tells you which restore point takes you back.

## Where drivers come from

| Source | Asked about |
|---|---|
| **Windows Update** | The whole PC |
| **NVIDIA** | NVIDIA graphics cards: the newest certified driver, security updates included |
| **Intel** | Intel graphics, Arc cards included, and Intel Wi-Fi and Bluetooth |
| **Microsoft Update Catalog** | Devices that run on their maker's driver, have none, or report a driver problem |

Third-party driver sites are never used. AMD and PC makers such as Dell or
HP cannot be asked directly yet. For those, Charon gives you
the maker's own support page.

**Charon would rather offer nothing than guess.** A catalog driver is only
offered when it is made for your Windows and processor, comes from the same
maker, is newer by version *and* date, and names your device at least as
exactly as the driver you have. Firmware, and storage drivers that work, are
left to Windows Update, because a wrong one can stop a PC from starting.

So "nothing newer offered" means exactly that: the sources Charon asked have
nothing newer. It is not proof that no newer driver exists. A source that did
not answer is named.

### How a download is proven

Packages from NVIDIA, Intel and the catalog are checked after the download, and
again from scratch right before the install:

- **Content:** it matches the checksum Intel or the catalog publishes, and
  has not changed since the download.
- **Signature:** Windows confirms it, and the signer is NVIDIA,
  Intel, or Microsoft's hardware program for catalog drivers.
- **Fit:** the catalog driver's own INF file names your device, and carries
  the promised version.

The second check works on a copy that only administrators can change.

## The toll, in detail

Windows quietly skips a new restore point when it made one recently. Asking
for one is therefore not enough. Charon lists the restore points and accepts
only one that carries this run's own mark and was made during this run. It
looks again right before every single install. If the point is gone, the
crossing stops.

If System Protection is off, Charon says so and explains how to turn it on.
It does not change that setting for you.

## Command line

The same crossing, without the window:

```
Charon.exe scan                    # list drivers and what is newer
Charon.exe scan --json scan.json   # and save the full report
Charon.exe download                # fetch what is offered, install nothing
Charon.exe download --only NAME    # one device, by id or name; repeatable
Charon.exe toll                    # make and confirm a restore point
Charon.exe apply                   # install what was downloaded
Charon.exe manifest --out list.txt --format text
```

`toll` and `apply` need an administrator terminal. `--ledger PATH` keeps the
records somewhere else, and `--debug` shows technical detail. Exit code `0`
means the run completed, `2` means Charon refused or could not go on, with
the reason in plain words.

## Privacy

Charon has no account, no ads and no telemetry. To look up drivers it sends
hardware ids to the Microsoft Update Catalog and a product number to NVIDIA,
like a visit to their websites. From Intel it reads one public list, and
compares it on your PC. Windows Update does its own search. Records
and the log stay on your PC in `%PROGRAMDATA%\Charon`.
[Full privacy page](https://sentinelsafeguard.net/privacy/charon)

## For developers

Every ability lives in exactly one module, and
`tests/test_safety_invariants.py` fails when it turns up anywhere else.

| Module | The only place that |
|---|---|
| `platform_inventory.py` | reads the installed drivers |
| `wua.py`, `wua_download.py`, `wua_install.py` | searches, downloads and installs through Windows Update |
| `fetch.py` | opens an internet connection: HTTPS, a fixed list of hosts |
| `package_install.py` | installs a package from NVIDIA, Intel or the catalog |
| `toll.py` | makes and confirms restore points |
| `elevation.py` | asks for administrator rights |
| `winsys.py` | starts a program |

The rest is logic without system access: `nvidia.py`, `intel.py`,
`ms_catalog.py` and `sources.py` look things up, `matching.py` decides what is newer,
`package_checks.py` and `maker_packages.py` prove packages, `download.py` and
`apply.py` run the steps, and `gui.py`, `hud.py` and `theme.py` draw the window.

```bat
git clone https://github.com/TheRealJesusTheHacker/Charon.exe.git
cd Charon.exe
pip install --require-hashes -r packaging/requirements-ci.lock.txt
python -m charon gui
python -m pytest
```

The tests use recorded data and stand-ins. They never install a driver, make
a restore point or reach the internet. `tests/real` does install drivers, and
runs only on GitHub's throwaway machines. Changes are in
[CHANGELOG.md](CHANGELOG.md), the build history in
[docs/ROADMAP.md](docs/ROADMAP.md).

## License

Proprietary software of Sentinel Safeguard LLC, see [LICENSE](LICENSE).
Copyright © 2026 Sentinel Safeguard LLC. Provided "as is", without warranty
of any kind.

*Sentinel Safeguard LLC, Kansas City, MO.*
