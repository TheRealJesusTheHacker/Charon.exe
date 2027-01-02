"""CHARON.EXE — the one door to the internet (HTTPS only).

Every lookup and every maker download goes through here. The rules
of the door:

- HTTPS only, and only to the hosts on :data:`ALLOWED_HOSTS`. A
  redirect is followed by hand, so its target passes the same check.
- Pages are read with ``GET``. The single ``POST`` is the Update
  Catalog's own download question; nothing else may be posted.
- Every answer has a size limit and a time limit.
- A download continues where a broken connection left it, and it only
  gets its final name when it is complete.

Windows' own web library (WinHTTP) does the talking. It uses the
proxy the PC uses, and it fetches a missing root certificate the way
a browser does; Python's own library can do neither, and fails on a
freshly installed Windows.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import SplitResult, urlencode, urljoin, urlsplit

from . import __version__

log = logging.getLogger("charon.fetch")

#: A name starting with a dot allows every host below it.
ALLOWED_HOSTS = (
    "www.catalog.update.microsoft.com",
    ".download.windowsupdate.com",
    "www.nvidia.com",
    "gfwsl.geforce.com",
    ".download.nvidia.com",
    "dsadata.intel.com",
    "downloadmirror.intel.com",
)

#: The Microsoft Update Catalog.
CATALOG_SITE = "https://www.catalog.update.microsoft.com/"

#: The one address a form may be sent to.
POST_ADDRESS = CATALOG_SITE + "DownloadDialog.aspx"

USER_AGENT = f"Charon/{__version__} (Windows driver updater)"

_MAX_REDIRECTS = 5
_CHUNK = 256 * 1024
_TEXT_LIMIT = 8 * 1024 * 1024
_TEXT_TRIES = 2
_DOWNLOAD_TRIES = 6

ProgressFn = Callable[[int, "int | None"], None]


class FetchError(Exception):
    """An address could not be read (designed failure)."""

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail


class _Dropped(FetchError):
    """The connection broke; trying again may help."""


class Response(Protocol):
    status: int

    def header(self, name: str) -> str: ...

    def read(self, size: int) -> bytes: ...

    def close(self) -> None: ...


class Transport(Protocol):
    """Sends one request and follows nothing. Tests put a fake here."""

    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes
    ) -> Response: ...


def check_address(url: str) -> SplitResult:
    """``url`` split up, or :class:`FetchError` when it is not allowed."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise FetchError("That address is not valid.", detail=url) from exc
    allowed = any(
        host.endswith(name) if name.startswith(".") else host == name
        for name in ALLOWED_HOSTS
    )
    if (
        parts.scheme != "https"
        or port not in (None, 443)
        or parts.username is not None
        or not allowed
    ):
        raise FetchError(
            "Charon only talks to Microsoft, NVIDIA and Intel over a secure "
            "connection, and this address is none of them.",
            detail=f"refused address: {url}",
        )
    return parts


def ensure_room(folder: Path, needed: int) -> None:
    """Refuse before a download that would fill the disk."""
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise FetchError(
            f"There is not enough free space: {_gigabytes(needed)} are "
            f"needed on this drive and {_gigabytes(free)} are free.",
            detail=f"needed {needed}, free {free}",
        )


def _gigabytes(size: int) -> str:
    return f"{size / 1024**3:.1f} GB"


class HttpsFetcher:
    """Reads allowed addresses, with limits, over one transport."""

    def __init__(
        self,
        transport: Transport | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._transport = transport
        self._sleep = sleep
        self._clock = clock

    # -- pages ---------------------------------------------------------

    def get_text(self, url: str, *, seconds: float = 30) -> str:
        return self._text("GET", url, b"", seconds)

    def get_bytes(self, url: str, *, seconds: float = 30) -> bytes:
        return self._read("GET", url, b"", seconds)

    def post_form(
        self, url: str, fields: dict[str, str], *, seconds: float = 30
    ) -> str:
        if url != POST_ADDRESS:
            raise FetchError(
                "Charon does not send forms to this address.",
                detail=f"refused POST: {url}",
            )
        return self._text("POST", url, urlencode(fields).encode(), seconds)

    def _text(self, method: str, url: str, body: bytes, seconds: float) -> str:
        return self._read(method, url, body, seconds).decode(
            "utf-8", errors="replace"
        )

    def _read(
        self, method: str, url: str, body: bytes, seconds: float
    ) -> bytes:
        deadline = self._clock() + seconds
        for attempt in range(1, _TEXT_TRIES + 1):
            try:
                return self._read_once(method, url, body, deadline)
            except _Dropped as exc:
                log.info("attempt %d for %s: %s", attempt, url, exc.detail)
                if attempt == _TEXT_TRIES or self._clock() >= deadline:
                    raise
                self._sleep(1)
        raise AssertionError("unreachable")

    def _read_once(
        self, method: str, url: str, body: bytes, deadline: float
    ) -> bytes:
        response = self._open(method, url, {}, body)
        try:
            if response.status != 200:
                raise _status_error(response.status, url)
            data = bytearray()
            while chunk := response.read(_CHUNK):
                data += chunk
                if len(data) > _TEXT_LIMIT:
                    raise FetchError(
                        "The answer was far larger than it should be.",
                        detail=f"over {_TEXT_LIMIT} bytes from {url}",
                    )
                if self._clock() > deadline:
                    raise _Dropped(
                        "The answer took too long.", detail=f"deadline: {url}"
                    )
            return bytes(data)
        finally:
            response.close()

    # -- files ---------------------------------------------------------

    def download(
        self,
        url: str,
        target: Path,
        *,
        limit: int,
        progress: ProgressFn | None = None,
    ) -> int:
        """Save ``url`` as ``target``; returns its size in bytes.

        The bytes collect in ``<target>.part``. What is already there
        is continued, also after Charon was closed in between; the
        caller checks the finished file either way.
        """
        part = target.with_name(target.name + ".part")
        for attempt in range(1, _DOWNLOAD_TRIES + 1):
            before = _size_of(part)
            try:
                size = self._download_once(url, part, limit, progress)
                os.replace(part, target)
                return size
            except _Dropped as exc:
                log.info("download attempt %d: %s", attempt, exc.detail)
                if attempt == _DOWNLOAD_TRIES:
                    raise
                # Wait longer only while nothing arrives at all.
                self._sleep(1 if _size_of(part) > before else 2 * attempt)
            except OSError as exc:
                raise FetchError(
                    "The download could not be written to the disk.",
                    detail=f"{type(exc).__name__}: {exc}",
                ) from exc
        raise AssertionError("unreachable")

    def _download_once(
        self, url: str, part: Path, limit: int, progress: ProgressFn | None
    ) -> int:
        have = _size_of(part)
        headers = {"Range": f"bytes={have}-"} if have else {}
        response = self._open("GET", url, headers, b"")
        try:
            if response.status == 416:
                # Nothing left to send, or a part that fits nothing:
                # start over rather than guess which.
                part.unlink(missing_ok=True)
                raise _Dropped("The download starts over.", detail="HTTP 416")
            if response.status == 206 and _range_start(response) == have:
                mode = "ab"
            elif response.status == 200:
                have, mode = 0, "wb"
            else:
                raise _status_error(response.status, url)
            length = response.header("Content-Length")
            total = have + int(length) if length.isdigit() else None
            if total is not None and total > limit:
                raise _too_large(url)
            if total is not None:
                ensure_room(part.parent, total - have)
            with open(part, mode) as out:
                while chunk := response.read(_CHUNK):
                    have += len(chunk)
                    if have > limit:
                        raise _too_large(url)
                    out.write(chunk)
                    if progress is not None:
                        progress(have, total)
            if total is not None and have != total:
                raise _Dropped(
                    "The connection ended before the file was complete.",
                    detail=f"{have} of {total} bytes",
                )
            return have
        finally:
            response.close()

    # -- one request, redirects checked --------------------------------

    def _open(
        self, method: str, url: str, headers: dict[str, str], body: bytes
    ) -> Response:
        transport = self._transport
        if transport is None:
            transport = self._transport = _default_transport()
        for _hop in range(_MAX_REDIRECTS + 1):
            check_address(url)
            response = transport.request(
                method, url, {"User-Agent": USER_AGENT, **headers}, body
            )
            if response.status not in (301, 302, 303, 307, 308):
                return response
            target = urljoin(url, response.header("Location"))
            response.close()
            if method != "GET":
                raise FetchError(
                    "The address moved, so the form was not sent again.",
                    detail=f"{url} -> {target}",
                )
            url = target
        raise FetchError(
            "The address kept pointing somewhere else.", detail=url
        )


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _range_start(response: Response) -> int:
    # "bytes 1000-1999/2000"
    value = response.header("Content-Range").partition(" ")[2]
    start = value.partition("-")[0]
    return int(start) if start.isdigit() else -1


def _too_large(url: str) -> FetchError:
    return FetchError(
        "The file is larger than a driver should be, so Charon stopped.",
        detail=f"size limit reached: {url}",
    )


def _status_error(status: int, url: str) -> FetchError:
    kind = _Dropped if status >= 500 or status == 429 else FetchError
    return kind(
        "The service answered with an error.", detail=f"HTTP {status}: {url}"
    )


# ----------------------------------------------------------------------
# WinHTTP
# ----------------------------------------------------------------------


def _default_transport() -> Transport:
    if not sys.platform.startswith("win"):
        raise FetchError(
            "Driver sources can only be asked on a Windows PC.",
            detail=f"sys.platform={sys.platform}",
        )
    return WinHttpTransport()


_ERRORS = {
    12002: "The service did not answer in time.",
    12007: "The service could not be found. Is this PC online?",
    12029: "The service could not be reached. Is this PC online?",
    12175: "A secure connection to the service could not be made.",
}


class WinHttpTransport:
    """One HTTPS request at a time through Windows' own web library."""

    _AUTOMATIC_PROXY = 4
    _SECURE = 0x00800000
    _OPTION_PROTOCOLS = 84
    _OPTION_REDIRECTS = 88
    _OPTION_DISABLE = 63
    _TLS12, _TLS13 = 0x800, 0x2000
    _NO_REDIRECTS = 0
    _NO_COOKIES = 1
    _CONNECT_MS, _ANSWER_MS = 15_000, 45_000

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self._ct = ctypes
        self._dll = dll = ctypes.WinDLL("winhttp", use_last_error=True)
        handle, text = ctypes.c_void_p, wintypes.LPCWSTR
        number, flag = wintypes.DWORD, wintypes.BOOL
        pointer = ctypes.c_void_p
        for name, result, arguments in (
            ("WinHttpOpen", handle, [text, number, text, text, number]),
            ("WinHttpConnect", handle, [handle, text, wintypes.WORD, number]),
            (
                "WinHttpOpenRequest",
                handle,
                [handle, text, text, text, text, pointer, number],
            ),
            ("WinHttpSetOption", flag, [handle, number, pointer, number]),
            ("WinHttpSetTimeouts", flag, [handle] + [ctypes.c_int] * 4),
            (
                "WinHttpSendRequest",
                flag,
                [handle, text, number, pointer, number, number, ctypes.c_size_t],
            ),
            ("WinHttpReceiveResponse", flag, [handle, pointer]),
            (
                "WinHttpQueryHeaders",
                flag,
                [handle, number, text, pointer, pointer, pointer],
            ),
            ("WinHttpReadData", flag, [handle, pointer, number, pointer]),
            ("WinHttpCloseHandle", flag, [handle]),
        ):
            call = getattr(dll, name)
            call.restype, call.argtypes = result, arguments
        self._session = dll.WinHttpOpen(
            USER_AGENT, self._AUTOMATIC_PROXY, None, None, 0
        )
        if not self._session:
            raise self._error("WinHttpOpen")
        dll.WinHttpSetTimeouts(
            self._session,
            self._CONNECT_MS,
            self._CONNECT_MS,
            self._ANSWER_MS,
            self._ANSWER_MS,
        )
        # Windows 10 knows no TLS 1.3 here and refuses the pair.
        if not self._set(
            self._session, self._OPTION_PROTOCOLS, self._TLS12 | self._TLS13
        ):
            self._set(self._session, self._OPTION_PROTOCOLS, self._TLS12)

    def __del__(self):
        session = getattr(self, "_session", None)
        if session:
            self._dll.WinHttpCloseHandle(session)

    def _set(self, handle, option: int, value: int) -> bool:
        number = self._ct.c_uint32(value)
        return bool(
            self._dll.WinHttpSetOption(
                handle, option, self._ct.byref(number), 4
            )
        )

    def _error(self, step: str) -> FetchError:
        code = self._ct.get_last_error()
        return _Dropped(
            _ERRORS.get(code, "The connection to the service failed."),
            detail=f"{step} failed with {code}",
        )

    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes
    ) -> "_WinHttpResponse":
        parts = check_address(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        lines = dict(headers)
        if body:
            lines["Content-Type"] = "application/x-www-form-urlencoded"
        head = "".join(f"{name}: {value}\r\n" for name, value in lines.items())
        dll = self._dll
        connection = request = None
        try:
            connection = dll.WinHttpConnect(self._session, parts.hostname, 443, 0)
            if not connection:
                raise self._error("connect")
            request = dll.WinHttpOpenRequest(
                connection, method, path, None, None, None, self._SECURE
            )
            if not request:
                raise self._error("open request")
            # Both must hold, or an address could go unchecked.
            if not (
                self._set(request, self._OPTION_REDIRECTS, self._NO_REDIRECTS)
                and self._set(request, self._OPTION_DISABLE, self._NO_COOKIES)
            ):
                raise self._error("set options")
            if not dll.WinHttpSendRequest(
                request,
                head,
                0xFFFFFFFF,
                body or None,
                len(body),
                len(body),
                0,
            ):
                raise self._error("send")
            if not dll.WinHttpReceiveResponse(request, None):
                raise self._error("receive")
            response = _WinHttpResponse(self, connection, request)
        except BaseException:
            for handle in (request, connection):
                if handle:
                    dll.WinHttpCloseHandle(handle)
            raise
        return response


class _WinHttpResponse:
    _BY_NAME = 65535
    _STATUS = 19

    def __init__(self, transport: WinHttpTransport, connection, request):
        # Keeps the session open for as long as this answer is read.
        self._transport = transport
        self._ct = transport._ct
        self._dll = transport._dll
        self._handles = [request, connection]
        self.status = int(self._query(self._STATUS, None) or 0)

    def _query(self, what: int, name: str | None) -> str:
        size = self._ct.c_uint32(8192)
        buffer = self._ct.create_unicode_buffer(4096)
        found = self._dll.WinHttpQueryHeaders(
            self._handles[0],
            what,
            name,
            buffer,
            self._ct.byref(size),
            None,
        )
        return buffer.value if found else ""

    def header(self, name: str) -> str:
        return self._query(self._BY_NAME, name)

    def read(self, size: int) -> bytes:
        buffer = self._ct.create_string_buffer(size)
        got = self._ct.c_uint32()
        if not self._dll.WinHttpReadData(
            self._handles[0], buffer, size, self._ct.byref(got)
        ):
            raise self._transport._error("read")
        return buffer.raw[: got.value]

    def close(self) -> None:
        for handle in self._handles:
            self._dll.WinHttpCloseHandle(handle)
        self._handles = []
