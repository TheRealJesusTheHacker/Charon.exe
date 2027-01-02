"""CHARON.EXE — packages from NVIDIA, Intel and the Update Catalog.

Downloading them, and getting them ready to install. Both steps prove
the same things: the content, the signature and who signed it, and for
a catalog driver that its INF names the device. Days can lie between
the two, and the folder in between is one any program may write to, so
the second check never relies on the first. It works on a copy only
administrators can change.

Installing happens in ``package_install``, and only ``apply`` calls
it, behind the toll gate.
"""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import intel
from . import package_checks as checks
from .download import (
    EVENT_UPDATE_PROGRESS,
    RESULT_NO_LONGER_AVAILABLE,
    DownloadPlanEntry,
    ProgressEvent,
    StagedResult,
    completed_event,
    gone_note,
    started_event,
)
from .fetch import FetchError, HttpsFetcher, ensure_room
from .model import SOURCE_CATALOG, SOURCE_INTEL, SOURCE_NVIDIA
from .ms_catalog import Catalog
from .nvidia import NvidiaService, still_listed
from .package_checks import PackageRefused
from .package_install import install_inf, install_intel, install_nvidia
from .winsys import WindowsFacts, windows_facts
from .wua_install import InstallOutcome

log = logging.getLogger("charon.maker_packages")

#: No driver package is larger than this.
_SIZE_LIMIT = 3 * 1024**3
#: The download, the protected copy, and what the installer unpacks.
_ROOM_FACTOR = 4

_CATALOG_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_NVIDIA_ID = re.compile(r"\d{1,6}-\d{1,6}-\d{1,6}")
_NVIDIA_VERSION = re.compile(r"\d{3}\.\d{2}")
_INTEL_ID = re.compile(r"(graphics|wifi|bluetooth)-\d{1,9}")
_INTEL_VERSION = re.compile(r"\d{1,5}(\.\d{1,5}){3}")


def _package_name(source: str, update_id: str, version: str) -> str:
    """The file name for a package. Ids can come from a file a person
    or a program changed, so only the exact known forms pass."""
    if source == SOURCE_CATALOG and _CATALOG_ID.fullmatch(update_id.lower()):
        return f"catalog-{update_id.lower()}.cab"
    if (
        source == SOURCE_NVIDIA
        and _NVIDIA_ID.fullmatch(update_id)
        and _NVIDIA_VERSION.fullmatch(version)
    ):
        return f"nvidia-{update_id}-{version}.exe"
    if (
        source == SOURCE_INTEL
        and _INTEL_ID.fullmatch(update_id)
        and _INTEL_VERSION.fullmatch(version)
    ):
        return f"intel-{update_id}-{version}.exe"
    raise PackageRefused(
        "This record does not describe a package Charon knows.",
        detail=f"source {source!r}, id {update_id!r}, version {version!r}",
    )


@dataclass
class PreparedPackage:
    """A package that passed every check, in a protected folder."""

    folder: Path
    run: Callable[[], InstallOutcome]

    _in_use: bool = False

    def install(self, emit=None) -> InstallOutcome:
        # Neither installer reports progress.
        outcome = self.run()
        self._in_use = outcome.still_running
        return outcome

    def close(self) -> None:
        if self._in_use:
            # Taking the files from a running installer could leave the
            # device with half a driver.
            log.warning("an installer still uses %s", self.folder)
            return
        checks.remove_private_folder(self.folder)


class PackageSeam:
    """Everything Charon does with packages it fetched itself."""

    def __init__(
        self,
        ledger_path: Path,
        *,
        fetcher=None,
        facts: WindowsFacts | None = None,
    ):
        self._folder = Path(ledger_path).parent / "packages"
        self._fetcher = fetcher or HttpsFetcher()
        self._facts = facts or windows_facts()

    # -- download ------------------------------------------------------

    def stage(
        self, entries: list[DownloadPlanEntry], emit
    ) -> list[StagedResult]:
        """Fetch and check; one result per entry, in order."""
        groups: dict[tuple[str, str, str], list[DownloadPlanEntry]] = {}
        for entry in entries:
            u = entry.update
            key = (u.source, u.update_id, u.version)
            groups.setdefault(key, []).append(entry)
        nvidia = NvidiaService(self._fetcher)
        intel_service = intel.IntelService(self._fetcher)
        catalog = Catalog(self._fetcher)
        results: dict[int, StagedResult] = {}
        for group in groups.values():
            for entry in group:
                emit(started_event(entry))
            try:
                fields = self._fetch_one(
                    group, nvidia, intel_service, catalog, emit
                )
            except (PackageRefused, FetchError) as exc:
                log.warning(
                    "%s not downloaded: %s",
                    group[0].update.title,
                    exc.detail or exc,
                )
                fields = {
                    "status": "failed",
                    "detail": f"Not downloaded. {exc.user_message}",
                }
            except (OSError, ValueError) as exc:
                log.warning("%s not downloaded: %r", group[0].update.title, exc)
                fields = {
                    "status": "failed",
                    "detail": "Not downloaded. The answer could not be read "
                    "or the file could not be saved.",
                }
            for entry in group:
                detail = fields.get("detail", "")
                if fields["status"] == RESULT_NO_LONGER_AVAILABLE:
                    detail = gone_note(entry)
                result = StagedResult(
                    entry=entry, **{**fields, "detail": detail}
                )
                results[id(entry)] = result
                emit(completed_event(result))
        return [results[id(entry)] for entry in entries]

    def _fetch_one(self, group, nvidia, intel_service, catalog, emit) -> dict:
        update = group[0].update
        target = self._folder / _package_name(
            update.source, update.update_id, update.version
        )
        gone = {"status": RESULT_NO_LONGER_AVAILABLE}
        if update.source == SOURCE_NVIDIA:
            if not still_listed(nvidia, update):
                return gone
            address, expected = update.download_url, ""
        elif update.source == SOURCE_INTEL:
            package = intel.listed(intel_service, update)
            if package is None:
                return gone
            address, expected = package.address, package.sha1
        else:
            details = catalog.details(update.update_id)
            if details.version != update.version:
                return gone
            files = catalog.files(update.update_id)
            if not files:
                return gone
            if len(files) != 1 or not files[0].address.lower().endswith(".cab"):
                raise PackageRefused(
                    "This package is built in a way Charon does not handle.",
                    detail=f"catalog files: {files}",
                )
            address, expected = files[0].address, files[0].sha256
        self._folder.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            ensure_room(self._folder, (update.size_bytes or 0) * _ROOM_FACTOR)
            self._fetcher.download(
                address,
                target,
                limit=_SIZE_LIMIT,
                progress=_progress_for(group, update.size_bytes, emit),
            )
        try:
            signer = self._check(
                target,
                update.source,
                expected,
                [e.update.hardware_ids for e in group],
                update.version,
            )
        except PackageRefused:
            # A broken file would be found again next time.
            target.unlink(missing_ok=True)
            raise
        return {
            "status": "succeeded",
            # The catalog's own sum was just confirmed; the makers
            # publish none of this kind.
            "sha256": expected
            if update.source == SOURCE_CATALOG
            else checks.file_sha256(target),
            "signer": signer,
            "package_path": str(target),
            "size_bytes": target.stat().st_size,
        }

    def _check(self, package, source, expected, devices, version) -> str:
        if source == SOURCE_NVIDIA:
            return checks.require_nvidia(package)
        if source == SOURCE_INTEL:
            checks.require_sha1(package, expected)
            return checks.require_intel(package)
        checks.require_sha256(package, expected)
        signer = checks.require_microsoft_hardware(package)
        with checks.private_folder() as folder:
            checks.unpack_cabinet(package, folder)
            checks.find_matching_inf(folder, devices, version, self._facts)
        return signer

    # -- install -------------------------------------------------------

    def prepare(self, entries) -> PreparedPackage:
        """Check a downloaded package again, right before its install.

        ``entries`` are :class:`~charon.apply.StagedEntry` rows that
        share one package. Raises :class:`PackageRefused`.
        """
        first = entries[0]
        package = self._folder / _package_name(
            first.source, first.update_id, first.update_version
        )
        if not package.is_file() or not first.sha256:
            raise PackageRefused(
                "The downloaded copy of this driver is no longer there. Run "
                "the download step again, then cross."
            )
        try:
            folder = checks.make_private_folder()
        except OSError as exc:
            raise PackageRefused(
                "Charon could not make a protected folder for this driver.",
                detail=repr(exc),
            ) from exc
        try:
            ensure_room(folder, package.stat().st_size * (_ROOM_FACTOR - 1))
            copy = folder / package.name
            shutil.copyfile(package, copy)
            checks.require_sha256(copy, first.sha256)
            if first.source == SOURCE_NVIDIA:
                checks.require_nvidia(copy)
                return PreparedPackage(folder, lambda: install_nvidia(copy))
            if first.source == SOURCE_INTEL:
                checks.require_intel(copy)
                kind = first.update_id.partition("-")[0]
                return PreparedPackage(
                    folder, lambda: install_intel(copy, kind)
                )
            checks.require_microsoft_hardware(copy)
            unpacked = folder / "driver"
            unpacked.mkdir()
            checks.unpack_cabinet(copy, unpacked)
            inf = checks.find_matching_inf(
                unpacked,
                [e.hardware_ids for e in entries],
                first.update_version,
                self._facts,
            )
            return PreparedPackage(folder, lambda: install_inf(inf))
        except (FetchError, OSError, ValueError) as exc:
            checks.remove_private_folder(folder)
            raise PackageRefused(
                getattr(
                    exc,
                    "user_message",
                    "The downloaded driver could not be read.",
                ),
                detail=getattr(exc, "detail", "") or repr(exc),
            ) from exc
        except BaseException:
            checks.remove_private_folder(folder)
            raise

    def forget(self, entries) -> None:
        """Remove an installed package; it would only fill the disk."""
        first = entries[0]
        try:
            (
                self._folder
                / _package_name(
                    first.source, first.update_id, first.update_version
                )
            ).unlink(missing_ok=True)
        except (OSError, PackageRefused) as exc:
            log.info("package stays on the disk: %r", exc)


def _progress_for(group, size, emit):
    last = -1

    def progress(have: int, total: int | None) -> None:
        nonlocal last
        whole = total or size
        if not whole:
            return
        # 100 belongs to the finished checks, not to the last byte.
        percent = min(99, have * 100 // whole)
        if percent == last:
            return
        last = percent
        for entry in group:
            emit(
                ProgressEvent(
                    kind=EVENT_UPDATE_PROGRESS,
                    device_name=entry.device_name,
                    title=entry.update.title,
                    percent=percent,
                    device_id=entry.device_id,
                )
            )

    return progress
