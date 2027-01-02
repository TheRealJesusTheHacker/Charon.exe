"""CHARON.EXE — Windows platform seam for the driver inventory.

This is the ONLY module in the package that talks to the operating
system about installed drivers, and it is strictly query-only:

- PowerShell ``Get-CimInstance Win32_PnPSignedDriver`` (read-only query)
- ``pnputil /enum-drivers`` (read-only enumeration, cross-check/fallback)

There is deliberately no code path here that adds, removes, stages, or
modifies a driver — this seam only looks. The exact commands are
pinned by the test suite.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass, field

from .winsys import (
    PS_UTF8,
    ToolTimeout,
    powershell_args,
    run_hidden,
    system32,
)

log = logging.getLogger("charon.platform_inventory")

# The one pnputil invocation of this seam: enumerate, nothing else.
PNPUTIL_ENUM_ARGS = [system32("pnputil.exe"), "/enum-drivers"]

# The one PowerShell query, read-only by design and by test. It
# answers one row per device. Win32_PnPSignedDriver alone is not
# enough: it knows a single hardware id, nothing about a problem code,
# and it leaves out devices that have no driver at all. The ids are
# joined with a comma, the one character Windows forbids in them.
# MatchingID is the id the installed driver was chosen by.
CIM_QUERY_SCRIPT = (
    PS_UTF8
    + "$devices = @{}; "
    "Get-CimInstance Win32_PnPEntity | "
    "ForEach-Object { $devices[$_.DeviceID] = $_ }; "
    "$rows = @(Get-CimInstance Win32_PnPSignedDriver | "
    "Select-Object DeviceName, DeviceClass, DriverProviderName, "
    "DriverVersion, DriverDate, InfName, DeviceID, HardWareID, IsSigned); "
    "$known = @{}; "
    "foreach ($row in $rows) "
    "{ if ($row.DeviceID) { $known[$row.DeviceID] = $true } }; "
    "$driverless = @($devices.Values | Where-Object "
    "{ $_.ConfigManagerErrorCode -and -not $known[$_.DeviceID] } | "
    "Select-Object @{n='DeviceName';e={$_.Name}}, "
    "@{n='DeviceClass';e={$_.PNPClass}}, DeviceID); "
    "$all = foreach ($row in ($rows + $driverless)) { "
    "$device = $null; $matching = $null; "
    "if ($row.DeviceID) { "
    "$device = $devices[$row.DeviceID]; "
    "$link = (Get-ItemProperty -LiteralPath "
    "('HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\' + $row.DeviceID) "
    "-ErrorAction SilentlyContinue).Driver; "
    "if ($link) { $matching = (Get-ItemProperty -LiteralPath "
    "('HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\' + $link) "
    "-ErrorAction SilentlyContinue).MatchingDeviceId } }; "
    "$row | Select-Object *, "
    "@{n='HardwareIDs';e={$device.HardwareID -join ','}}, "
    "@{n='CompatibleIDs';e={$device.CompatibleID -join ','}}, "
    "@{n='MatchingID';e={$matching}}, "
    "@{n='ProblemCode';e={$device.ConfigManagerErrorCode}} }; "
    "$pc = Get-CimInstance Win32_ComputerSystem | Select-Object "
    "@{n='SystemManufacturer';e={$_.Manufacturer}}, "
    "@{n='SystemType';e={$_.PCSystemType}}; "
    "ConvertTo-Json -Depth 4 -InputObject (@($pc) + @($all))"
)

POWERSHELL_ARGS = powershell_args(CIM_QUERY_SCRIPT)


class InventoryUnavailable(Exception):
    """The inventory could not be collected at all (designed failure).

    Carries a plain-language message safe to show a non-technical user;
    the technical detail belongs in the log, not on screen.
    """

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail


@dataclass
class InventoryResult:
    """Raw (not yet normalized) inventory entries plus provenance."""

    cim_entries: list[dict] = field(default_factory=list)
    pnputil_entries: list[dict] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # {"SystemManufacturer": ..., "SystemType": ...} when Windows said.
    system: dict = field(default_factory=dict)


def is_windows() -> bool:
    return sys.platform.startswith("win")


class SubprocessRunner:
    """Default runner: executes the pinned read-only commands.

    Kept behind a tiny interface so tests can substitute a recording
    fake and pin exactly what Charon asks the OS to do.
    """

    def run(self, args: list[str]) -> str:
        try:
            proc = run_hidden(args, timeout=120)
        except (OSError, ToolTimeout) as exc:
            # A missing tool or a hung query is this seam's designed
            # failure, same as the toll seam's runner converts it —
            # not a raw exception for callers to trip over.
            raise InventoryUnavailable(
                "Windows didn't answer the driver inventory query.",
                detail=f"{type(exc).__name__}: {exc}",
            ) from exc
        if proc.returncode != 0:
            raise InventoryUnavailable(
                "Windows didn't answer the driver inventory query.",
                detail=f"{args[0]} exited {proc.returncode}: "
                f"{proc.stderr.strip()[:400]}",
            )
        return proc.stdout


# ----------------------------------------------------------------------
# Pure parsers (testable anywhere)
# ----------------------------------------------------------------------


def parse_cim_json(text: str) -> list[dict]:
    """Parse the ConvertTo-Json output of the CIM query.

    PowerShell emits a bare object (not an array) when exactly one
    driver exists; both shapes are accepted.
    """
    text = (text or "").strip()
    if not text:
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []


_PNPUTIL_FIELD_MAP = {
    "published name": "inf_name",
    "original name": "original_name",
    "provider name": "provider",
    "class name": "device_class",
    "driver version": "version_and_date",
    "signer name": "signer",
}

_INF_RE = re.compile(r"^[^\\/:]+\.inf$", re.IGNORECASE)
_PUBLISHED_RE = re.compile(r"^oem\d+\.inf$", re.IGNORECASE)
_GUID_RE = re.compile(r"^\{[0-9a-f-]{36}\}$", re.IGNORECASE)
_DATE_VERSION_RE = re.compile(r"^(\d{1,4}[./-]\d{1,2}[./-]\d{1,4})\s+(\d+(?:\.\d+)+)$")


def _block_by_position(values: list[str]) -> dict:
    """One pnputil block read without its labels.

    Windows translates the labels, so on a German or Russian PC the
    English names never appear. The order of the lines is the same
    everywhere: published name, original name, provider, class, class
    GUID, version, signer.
    """
    if not values or not _PUBLISHED_RE.match(values[0]):
        return {}
    block = {"inf_name": values[0]}
    rest = values[1:]
    if rest and _INF_RE.match(rest[0]):
        block["original_name"] = rest.pop(0)
    for name in ("provider", "device_class"):
        if rest and not _GUID_RE.match(rest[0]):
            block[name] = rest.pop(0)
    for index, value in enumerate(rest):
        found = _DATE_VERSION_RE.match(value)
        if found:
            block["driver_date_text"], block["version"] = found.groups()
            if index + 1 < len(rest):
                block["signer"] = rest[-1]
            break
    return block


def parse_pnputil_output(text: str) -> list[dict]:
    """Parse ``pnputil /enum-drivers`` text into raw entry dicts.

    The output is a series of blocks separated by blank lines, preceded
    by a "Microsoft PnP Utility" banner line. ``Driver Version`` packs
    date and version together ("03/15/2021 22.40.0.7"); they are split
    here into ``driver_date_text`` and ``version``.
    """
    entries: list[dict] = []
    block: dict = {}
    values: list[str] = []

    def flush() -> None:
        nonlocal block, values
        if not block:
            block = _block_by_position(values)
        if block.get("inf_name"):
            entries.append(block)
        block, values = {}, []

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            flush()
            continue
        if ":" not in line:
            continue  # banner and other noise
        key, _, value = line.partition(":")
        target = _PNPUTIL_FIELD_MAP.get(key.strip().lower())
        value = value.strip()
        if target is None:
            if value:
                values.append(value)
            continue
        if target == "version_and_date":
            parts = value.split()
            if len(parts) >= 2:
                block["driver_date_text"] = parts[0]
                block["version"] = parts[1]
            elif parts:
                block["version"] = parts[0]
        else:
            block[target] = value
    flush()
    return entries


# ----------------------------------------------------------------------
# Collection
# ----------------------------------------------------------------------


def collect_inventory(runner=None) -> InventoryResult:
    """Collect raw driver entries from both query sources.

    The CIM device query is the primary source. pnputil is collected as
    a cross-check and becomes the fallback if the CIM query fails. If
    both fail, raises :class:`InventoryUnavailable` with a plain-
    language message — a designed failure state, not a traceback.
    """
    if runner is None:
        if not is_windows():
            raise InventoryUnavailable(
                "Charon scans Windows PCs, and this device isn't "
                "running Windows.",
                detail=f"sys.platform={sys.platform}",
            )
        runner = SubprocessRunner()

    result = InventoryResult()
    cim_error = ""

    try:
        raw = runner.run(list(POWERSHELL_ARGS))
        rows = parse_cim_json(raw)
        result.system = next(
            (row for row in rows if "SystemManufacturer" in row), {}
        )
        result.cim_entries = [
            row for row in rows if "SystemManufacturer" not in row
        ]
        result.sources.append("device query (Win32_PnPSignedDriver)")
    except InventoryUnavailable as exc:
        cim_error = exc.detail or str(exc)
        log.warning("CIM inventory query failed: %s", cim_error)
    except Exception as exc:  # malformed JSON etc. — fall back, don't die
        cim_error = f"{type(exc).__name__}: {exc}"
        log.warning("CIM inventory parse failed: %s", cim_error)

    try:
        raw = runner.run(list(PNPUTIL_ENUM_ARGS))
        result.pnputil_entries = parse_pnputil_output(raw)
        result.sources.append("driver store enumeration (pnputil)")
    except Exception as exc:
        detail = getattr(exc, "detail", "") or str(exc)
        log.warning("pnputil enumeration failed: %s", detail)
        result.errors.append(f"pnputil: {detail}")

    if not result.cim_entries and not result.pnputil_entries:
        raise InventoryUnavailable(
            "Charon couldn't read this PC's driver list. This can "
            "happen when Windows blocks the query — try running "
            "Charon as an administrator.",
            detail=f"CIM: {cim_error or 'no entries'}; "
            f"errors: {'; '.join(result.errors) or 'none'}",
        )
    if cim_error:
        result.errors.append(f"device query: {cim_error}")
    return result
