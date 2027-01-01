"""THE DOOR TO THE INTERNET — what may be asked, and what is refused.

A fake transport answers; nothing here leaves the PC.
"""

from __future__ import annotations

import pytest

from charon import fetch
from charon.fetch import FetchError, HttpsFetcher, check_address

PAGE = "https://www.catalog.update.microsoft.com/Search.aspx?q=x"
FILE = "https://us.download.nvidia.com/Windows/1.exe"


class Answer:
    def __init__(self, status=200, body=b"", headers=None, breaks_after=None):
        self.status = status
        self._body = body
        self._headers = {"Content-Length": str(len(body)), **(headers or {})}
        self._breaks_after = breaks_after
        self._sent = 0
        self.closed = False

    def header(self, name):
        return self._headers.get(name, "")

    def read(self, size):
        end = len(self._body)
        if self._breaks_after is not None:
            if self._sent >= self._breaks_after:
                raise fetch._Dropped("gone", detail="fake break")
            end = self._breaks_after
        chunk = self._body[self._sent : min(end, self._sent + size)]
        self._sent += len(chunk)
        return chunk

    def close(self):
        self.closed = True


class Line:
    """A transport that gives out prepared answers in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def request(self, method, url, headers, body):
        self.asked.append((method, url, headers, body))
        return self.answers.pop(0)


def fetcher(*answers):
    line = Line(*answers)
    return HttpsFetcher(line, sleep=lambda s: None), line


@pytest.mark.parametrize(
    "url",
    [
        "http://www.nvidia.com/x",
        "https://www.nvidia.com.evil.example/x",
        "https://evilwww.nvidia.com/x",
        "https://evildownload.nvidia.com/x",
        "https://www.nvidia.com@evil.example/x",
        "https://user@www.nvidia.com/x",
        "https://www.nvidia.com:8443/x",
        "https://driver-downloads.example/x",
        "file:///C:/Windows/x",
        "https://[broken/x",
    ],
)
def test_other_addresses_are_refused(url):
    with pytest.raises(FetchError):
        check_address(url)


@pytest.mark.parametrize(
    "url",
    [
        PAGE,
        FILE,
        "https://catalog.s.download.windowsupdate.com/d/x.cab",
        "https://gfwsl.geforce.com/x",
    ],
)
def test_official_addresses_pass(url):
    assert check_address(url).scheme == "https"


def test_a_redirect_passes_the_same_check():
    door, line = fetcher(
        Answer(302, headers={"Location": "https://evil.example/x.exe"})
    )
    with pytest.raises(FetchError):
        door.get_text(PAGE)
    assert len(line.asked) == 1  # the other address was never asked


def test_redirects_end():
    door, line = fetcher(
        *[Answer(302, headers={"Location": PAGE}) for _ in range(20)]
    )
    with pytest.raises(FetchError):
        door.get_text(PAGE)
    assert len(line.asked) == 6


def test_a_form_goes_to_one_address_only():
    door, line = fetcher(Answer(200, b"ok"))
    with pytest.raises(FetchError):
        door.post_form(PAGE, {"a": "b"})
    assert line.asked == []
    assert door.post_form(fetch.POST_ADDRESS, {"a": "b&c"}) == "ok"
    assert line.asked[0][0] == "POST" and line.asked[0][3] == b"a=b%26c"


def test_a_page_has_a_size_limit(monkeypatch):
    monkeypatch.setattr(fetch, "_TEXT_LIMIT", 10)
    door, _ = fetcher(Answer(200, b"x" * 50))
    with pytest.raises(FetchError, match="larger"):
        door.get_text(PAGE)


def test_a_busy_server_is_asked_again():
    door, _ = fetcher(Answer(503), Answer(200, b"ok"))
    assert door.get_text(PAGE) == "ok"


def test_a_broken_download_continues(tmp_path):
    body = bytes(range(256)) * 40
    door, line = fetcher(
        Answer(200, body, breaks_after=4000),
        Answer(
            206,
            body[4000:],
            headers={"Content-Range": f"bytes 4000-{len(body) - 1}/{len(body)}"},
        ),
    )
    target = tmp_path / "driver.exe"
    assert door.download(FILE, target, limit=10**6) == len(body)
    assert target.read_bytes() == body
    assert line.asked[1][2]["Range"] == "bytes=4000-"
    assert list(tmp_path.iterdir()) == [target]


def test_a_server_that_ignores_the_range_starts_over(tmp_path):
    door, _ = fetcher(
        Answer(200, b"a" * 100, breaks_after=50), Answer(200, b"b" * 100)
    )
    target = tmp_path / "driver.exe"
    door.download(FILE, target, limit=1000)
    assert target.read_bytes() == b"b" * 100


def test_a_short_download_never_gets_its_name(tmp_path):
    door, _ = fetcher(
        *[Answer(200, b"abc", headers={"Content-Length": "9"}) for _ in range(6)]
    )
    target = tmp_path / "driver.exe"
    with pytest.raises(FetchError):
        door.download(FILE, target, limit=1000)
    assert not target.exists()


def test_a_download_has_a_size_limit(tmp_path):
    door, _ = fetcher(Answer(200, b"x" * 100))
    with pytest.raises(FetchError, match="larger"):
        door.download(FILE, tmp_path / "driver.exe", limit=50)


def test_a_full_disk_is_said_before_the_download(tmp_path):
    with pytest.raises(FetchError, match="free space"):
        fetch.ensure_room(tmp_path, 10**18)
