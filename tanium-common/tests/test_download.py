"""Tests for the checked downloads, with the HTTP session replaced."""

import hashlib
import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import requests
import urllib3
from requests.adapters import HTTPAdapter

from tanium_common import download as module
from tanium_common.download import download, fetch

URL = "https://a.example/setup.exe"
SHA256 = hashlib.sha256(b"abc").digest()


def make_session(*locations: str) -> mock.Mock:
    """A session that redirects to each location in turn, and then sends abc."""
    hops = [mock.Mock(headers={"location": to}, is_redirect=True) for to in locations]
    response = mock.Mock(headers={"content-length": "3"}, is_redirect=False)
    response.iter_content.return_value = [b"ab", b"c"]
    session = mock.Mock(response=response, hops=hops)
    session.get.side_effect = [*hops, response]
    return session


def save(session: mock.Mock, folder: Path, expected: bytes = SHA256, allowed: bool = True) -> None:
    path = folder / "setup.exe"
    download(session, URL, path, algorithm="sha256", expected=expected, allowed=lambda url: allowed)


def test_a_matching_download_is_kept(tmp_path: Path) -> None:
    progress = mock.Mock()
    path = tmp_path / "setup.exe"
    download(
        make_session(),
        URL,
        path,
        algorithm="sha256",
        expected=SHA256,
        allowed=lambda url: False,
        progress=progress,
    )
    assert path.read_bytes() == b"abc"
    assert progress.call_args_list == [mock.call(2, 3), mock.call(3, 3)]


def test_a_download_that_does_not_match_is_not_kept(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not match its sha256 digest: https"):
        save(make_session(), tmp_path, b"other")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("error", [OSError("connection lost"), KeyboardInterrupt()])
@pytest.mark.parametrize("earlier", [b"an earlier good file", None])
def test_an_interrupted_download_changes_nothing(
    tmp_path: Path, error: BaseException, earlier: bytes | None
) -> None:
    def cut_off(chunk_size: int) -> Iterator[bytes]:
        yield b"ab"
        raise error

    session = make_session()
    session.response.iter_content = cut_off
    if earlier:
        (tmp_path / "setup.exe").write_bytes(earlier)
    with pytest.raises(type(error)):
        save(session, tmp_path)
    assert [path.read_bytes() for path in tmp_path.iterdir()] == ([earlier] if earlier else [])


def test_overlapping_downloads_do_not_share_a_file(tmp_path: Path) -> None:
    """A second run into the same folder must not change what the first one checked."""
    second = make_session()
    second.response.iter_content.return_value = [b"changed"]

    def overlapped(chunk_size: int) -> Iterator[bytes]:
        yield b"abc"
        with pytest.raises(ValueError, match="does not match"):
            save(second, tmp_path)

    first = make_session()
    first.response.iter_content = overlapped
    save(first, tmp_path)
    assert [(p.name, p.read_bytes()) for p in tmp_path.iterdir()] == [("setup.exe", b"abc")]


def test_a_name_taken_by_another_download_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "uuid4", lambda: mock.Mock(hex="same"))
    other = tmp_path / "setup.exe.same.partial"
    other.write_bytes(b"another download")
    with pytest.raises(FileExistsError):
        save(make_session(), tmp_path)
    assert [path.read_bytes() for path in tmp_path.iterdir()] == [b"another download"]


def test_allowed_redirects_are_followed_by_hand(tmp_path: Path) -> None:
    session = make_session("/b", "https://c.example/d")
    save(session, tmp_path)
    calls = session.get.call_args_list
    assert [call.args[0] for call in calls] == [URL, "https://a.example/b", "https://c.example/d"]
    assert all(call.kwargs["allow_redirects"] is False for call in calls)


def test_the_body_of_a_redirect_is_not_read() -> None:
    """With the real session: Requests reads it all unless the answer is closed before."""
    body = mock.Mock(wraps=io.BytesIO(b"x" * 1000), closed=False)
    body.close.side_effect = lambda: setattr(body, "closed", True)

    class Server(HTTPAdapter):
        def send(self, request: requests.PreparedRequest, *_: Any, **__: Any) -> requests.Response:
            raw = urllib3.HTTPResponse(
                body, {"location": "http://b.example/"}, 302, preload_content=False
            )
            return self.build_response(request, raw)

    session = requests.Session()
    session.mount("https://", Server())
    with pytest.raises(ValueError, match="redirected to http://b"):
        fetch(session, URL, lambda url: False, 3)
    assert body.close.called
    assert not body.read.called


@pytest.mark.parametrize(
    ("locations", "allowed", "message", "requests"),
    [
        (["//b.example/x"], False, "redirected to https://b.example/x", 1),
        (["/again"] * 6, True, "too many times", 6),
    ],
)
def test_other_redirects_are_refused(
    tmp_path: Path, locations: list[str], allowed: bool, message: str, requests: int
) -> None:
    session = make_session(*locations)
    with pytest.raises(ValueError, match=message):
        save(session, tmp_path, allowed=allowed)
    assert session.get.call_count == requests
    assert list(tmp_path.iterdir()) == []


def test_every_answer_is_closed_and_none_is_awaited_forever(tmp_path: Path) -> None:
    session = make_session("/b")
    save(session, tmp_path)
    for response in (*session.hops, session.response):
        response.close.assert_called_once_with()
    assert all(call.kwargs["timeout"] == 60 for call in session.get.call_args_list)


def test_an_error_page_is_not_a_file(tmp_path: Path) -> None:
    session = make_session()
    session.response.raise_for_status.side_effect = requests.HTTPError("404")
    with pytest.raises(requests.HTTPError):
        save(session, tmp_path)
    assert list(tmp_path.iterdir()) == []
    session.response.close.assert_called_once_with()
    session = make_session()
    session.response.raise_for_status.side_effect = requests.HTTPError("404")
    with pytest.raises(requests.HTTPError):
        fetch(session, URL, lambda url: True, 3)


def test_a_file_has_a_size_limit(tmp_path: Path) -> None:
    options: Any = {"algorithm": "sha256", "expected": SHA256, "allowed": lambda url: True}
    path = tmp_path / "setup.exe"
    with pytest.raises(ValueError, match="larger than 2 bytes"):
        download(make_session(), URL, path, limit=2, **options)
    assert list(tmp_path.iterdir()) == []
    download(make_session(), URL, path, limit=3, **options)
    assert path.read_bytes() == b"abc"


@pytest.mark.parametrize("size", ["", "3, 3", "abc", "-1", "\u0663"])
def test_a_strange_size_is_an_unknown_one(tmp_path: Path, size: str) -> None:
    session, progress = make_session(), mock.Mock()
    session.response.headers = {"content-length": size}
    path = tmp_path / "setup.exe"
    options: Any = {"algorithm": "sha256", "expected": SHA256, "allowed": lambda url: True}
    download(session, URL, path, progress=progress, **options)
    assert progress.call_args == mock.call(3, 0)


def test_a_small_file_is_returned() -> None:
    assert fetch(make_session("/b"), URL, lambda url: True, 3) == b"abc"
    with pytest.raises(ValueError, match="larger than 2 bytes"):
        fetch(make_session(), URL, lambda url: True, 2)
    with pytest.raises(ValueError, match="redirected to http://c"):
        fetch(make_session("http://c.example"), URL, lambda url: url.startswith("https"), 3)
