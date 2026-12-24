"""Tests for the file list API client, with the network replaced by a fake session."""

import hashlib
from pathlib import Path
from typing import Any

import pytest

from m365_apps_packager.filelist_client import FileListClient

VERSION = "16.0.20625.20206"
BASE = "http://officecdn.microsoft.com/pr/492350f6-3a01-4f97-b9c0-c7c6ddf67d60"
FOLDER = f"/office/data/{VERSION}/"


def entry(name: str, folder: str = FOLDER, source: str = "", **fields: str) -> dict[str, str]:
    """One file as the API describes it."""
    url = f"{BASE}{folder}{source or name}"
    return {
        "url": url,
        "name": name,
        "relativePath": folder,
        "hashLocation": "",
        "hashAlgorithm": "",
        **fields,
    }


def stream(name: str, cab: str, **fields: str) -> dict[str, str]:
    """A .dat file, which has its hash in a cabinet."""
    location = f"{cab}/{name.removesuffix('.dat')}.hash"
    return entry(name, hashLocation=location, hashAlgorithm="Sha256", **fields)


def make_answer(**changes: Any) -> dict[str, Any]:
    """The API's answer for Current, x64 and English, cut to one file of each kind."""
    return {
        "channel": "Current",
        "version": VERSION,
        "architecture": "x64",
        "baseUrl": BASE,
        "files": [
            entry("v64.cab", "/office/data/", f"v64_{VERSION}.cab"),
            stream("stream.x64.x-none.dat", "s640.cab"),
            entry("s640.cab"),
            entry("s641033.cab"),
            stream("stream.x64.en-us.dat", "s641033.cab", languageType="core"),
            entry("stream.x64.en-us.dat.cat"),
        ],
        **changes,
    }


class FakeResponse:
    def __init__(self, answer: Any = None, status_code: int = 200) -> None:
        self.answer = self.content = answer
        self.status_code = status_code
        self.headers = {"Content-Length": "10"}

    def raise_for_status(self) -> None:
        assert self.status_code < 400

    def json(self) -> Any:
        return self.answer


class FakeSession:
    """Gives one answer to every GET, and finds every file except those in ``missing``."""

    def __init__(self, answer: Any, missing: str = "nothing", status: int = 400) -> None:
        self.answer = answer
        self.status = status
        self.missing = missing
        self.headers: dict[str, str] = {}
        self.requests: list[tuple[str, Any]] = []

    def get(
        self, url: str, timeout: int, allow_redirects: bool, params: Any = None
    ) -> FakeResponse:
        assert not allow_redirects
        self.requests.append((url, params))
        return FakeResponse(self.answer, 302 if self.missing in url else 200)

    def head(self, url: str, timeout: int) -> FakeResponse:
        self.requests.append((url, None))
        return FakeResponse(status_code=self.status if self.missing in url else 200)


def make_client(answer: Any, missing: str = "nothing") -> tuple[FileListClient, FakeSession]:
    session = FakeSession(answer, missing)
    return FileListClient(session), session  # type: ignore[arg-type]


def test_the_request_names_everything_that_was_asked_for() -> None:
    client, session = make_client(make_answer())
    client.get_file_list("Current", "x64", ["en-us"], VERSION)
    assert session.requests[0] == (
        FileListClient.API_URL,
        {"channel": "Current", "arch": "x64", "lid": ["en-us"], "version": VERSION},
    )


def test_the_client_names_itself() -> None:
    """The API refuses the default name of the requests library."""
    client, _ = make_client(make_answer())
    assert "requests" not in client.session.headers["User-Agent"]


def test_the_latest_version_is_left_to_the_api() -> None:
    client, session = make_client(make_answer())
    assert client.get_file_list("Current", "x64", ["en-us"]).version == VERSION
    assert "version" not in session.requests[0][1]


def test_files_come_over_https_and_signed_files_first() -> None:
    client, session = make_client(make_answer())
    file_list = client.get_file_list("Current", "x64", ["en-us"])
    names = [file.path.rpartition("/")[2] for file in file_list.files]
    assert names == [
        "v64.cab",
        "s640.cab",
        "s641033.cab",
        "stream.x64.en-us.dat.cat",
        "stream.x64.x-none.dat",
        "stream.x64.en-us.dat",
    ]
    assert all(
        url.startswith("https://officecdn.microsoft.com/pr/") for url, _ in session.requests[1:]
    )
    last = file_list.files[-1]
    assert last.path == f"office/data/{VERSION}/stream.x64.en-us.dat"
    assert (last.hash_cab, last.hash_file) == ("s641033.cab", "stream.x64.en-us.hash")
    assert file_list.total_size == 60
    assert file_list.channel_id == "492350f6-3a01-4f97-b9c0-c7c6ddf67d60"


def test_a_file_can_have_another_name_on_the_cdn() -> None:
    client, _ = make_client(make_answer())
    first = client.get_file_list("Current", "x64", ["en-us"]).files[0]
    assert first.path == "office/data/v64.cab"
    assert first.url.endswith(f"/office/data/v64_{VERSION}.cab")


def test_x86_is_called_x32_in_the_answer() -> None:
    files = [
        stream("stream.x86.en-us.dat", "s.cab", languageType="core"),
        stream("stream.x86.x-none.dat", "s.cab"),
        entry("s.cab"),
        entry("v32.cab", "/office/data/", f"v32_{VERSION}.cab"),
    ]
    client, _ = make_client(make_answer(architecture="x32", files=files))
    assert client.get_file_list("Current", "x86", ["en-us"]).architecture == "x86"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"channel": "SemiAnnual"}, "answered for the channel SemiAnnual"),
        ({"architecture": "x32"}, "answered for x32"),
        ({"version": "16.0.20625.20174"}, "answered with version"),
        ({"version": "../../x"}, "answered with version"),
        ({"baseUrl": "https://example.com/pr/x"}, "Unexpected download address"),
    ],
)
def test_an_answer_to_another_question_is_refused(changes: dict[str, str], message: str) -> None:
    client, _ = make_client(make_answer(**changes))
    with pytest.raises(ValueError, match=message):
        client.get_file_list("Current", "x64", ["en-us"], VERSION)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (entry("a.cab", "/office/../../"), "Unexpected file"),
        (entry("..\\a.cab"), "Unexpected file"),
        (entry("a.cab", source="a.cab?x=1"), "Unexpected file"),
        (entry("a.exe"), "No way to verify"),
        (entry("a.dat"), "publishes no SHA-256"),
        (entry("a.dat", hashLocation="s640.cab/a.hash", hashAlgorithm="Sha1"), "no SHA-256"),
        (entry("a.dat", hashLocation="s640.cab/../a", hashAlgorithm="Sha256"), "no SHA-256"),
        (stream("a.dat", "other.cab"), "has no other.cab"),
        (stream("a.dat", "stream.x64.x-none.dat"), "no SHA-256"),
        (entry("v64.cab", "/office/data/", "v64_16.0.20625.20174.cab"), "from v64_16"),
        (entry("a.cab", source="b.cab"), "from b.cab"),
    ],
)
def test_a_file_that_cannot_be_trusted_is_refused(bad: dict[str, str], message: str) -> None:
    answer = make_answer()
    answer["files"].append(bad)
    client, _ = make_client(answer)
    with pytest.raises(ValueError, match=message):
        client.get_file_list("Current", "x64", ["en-us"])


@pytest.mark.parametrize("status", [400, 302])
def test_a_version_that_is_not_on_the_cdn_is_refused(status: int) -> None:
    client, session = make_client(make_answer(), missing="x-none")
    session.status = status
    with pytest.raises(ValueError, match="Not on the CDN"):
        client.get_file_list("Current", "x64", ["en-us"])


def test_the_list_needs_the_cabinet_with_the_version() -> None:
    client, _ = make_client(make_answer(files=make_answer()["files"][1:]))
    with pytest.raises(ValueError, match=r"has no office/data/v64\.cab"):
        client.get_file_list("Current", "x64", ["en-us"])


def test_the_list_needs_the_part_for_all_languages() -> None:
    files = [file for file in make_answer()["files"] if "x-none" not in file["name"]]
    client, _ = make_client(make_answer(files=files))
    with pytest.raises(ValueError, match=r"has no .*stream\.x64\.x-none\.dat"):
        client.get_file_list("Current", "x64", ["en-us"])


def test_a_language_of_the_other_architecture_does_not_count() -> None:
    answer = make_answer()
    answer["files"].append(stream("stream.x86.fr-fr.dat", "s640.cab", languageType="core"))
    client, _ = make_client(answer)
    with pytest.raises(ValueError, match="No language pack for fr-fr"):
        client.get_file_list("Current", "x64", ["en-us", "fr-fr"])


def test_without_a_language_nothing_is_asked() -> None:
    client, session = make_client(make_answer())
    with pytest.raises(ValueError, match="at least one language"):
        client.get_file_list("Current", "x64", [])
    assert session.requests == []


def test_a_redirect_of_the_api_is_refused() -> None:
    client, _ = make_client(make_answer(), missing="filelist")
    with pytest.raises(ValueError, match="answered with HTTP 302"):
        client.get_file_list("Current", "x64", ["en-us"])


def test_an_unknown_language_is_refused() -> None:
    client, _ = make_client(make_answer())
    with pytest.raises(ValueError, match="No language pack for zz-zz"):
        client.get_file_list("Current", "x64", ["en-us", "zz-zz"])


def test_a_partial_language_needs_a_full_one_first() -> None:
    answer = make_answer()
    answer["files"].append(stream("stream.x64.ga-ie.dat", "s640.cab", languageType="partial"))
    client, _ = make_client(answer)
    assert client.get_file_list("Current", "x64", ["en-us", "ga-ie"]).languages[1] == "ga-ie"
    with pytest.raises(ValueError, match="ga-ie is a partial language"):
        client.get_file_list("Current", "x64", ["ga-ie", "en-us"])


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        {},
        make_answer(version=None),
        make_answer(files=None),
        make_answer(files=[None]),
        make_answer(files=[*make_answer()["files"], {"name": "a.cab"}]),
    ],
)
def test_an_answer_of_another_form_is_reported(answer: Any) -> None:
    client, _ = make_client(answer)
    with pytest.raises(ValueError, match="Unexpected answer"):
        client.get_file_list("Current", "x64", ["en-us"])


@pytest.mark.parametrize("answer", [None, {}, [None], [{"name": "Current"}]])
def test_channels_of_another_form_are_reported(answer: Any) -> None:
    client, _ = make_client(answer)
    with pytest.raises(ValueError, match=r"Unexpected answer|does not list"):
        client.get_versions("Current")


@pytest.mark.parametrize("version", [None, 16, "", "16.0.20625.20206\x1b[2J"])
def test_a_listed_version_must_be_one(version: Any) -> None:
    client, _ = make_client([{"name": "Current", "updates": [{"legacyVersion": version}]}])
    with pytest.raises(ValueError, match="Unexpected"):
        client.get_versions("Current")


def test_versions_of_a_channel() -> None:
    updates = [{"legacyVersion": v} for v in (VERSION, "16.0.20625.20174", VERSION)]
    client, session = make_client([{"name": "Current", "updates": updates}])
    assert client.get_versions("Current") == [VERSION, "16.0.20625.20174"]
    assert session.requests[0][0].endswith("/filelist/channels")
    with pytest.raises(ValueError, match="does not list the channel SemiAnnual"):
        client.get_versions("SemiAnnual")


def test_setup_is_saved_with_its_hash(tmp_path: Path) -> None:
    client, session = make_client(b"MZ program")
    path = tmp_path / "setup.exe"
    assert client.download_setup(path) == hashlib.sha256(b"MZ program").hexdigest()
    assert path.read_bytes() == b"MZ program"
    assert session.requests[0][0].startswith("https://officecdn.microsoft.com/")


def test_a_redirect_is_not_saved_as_setup(tmp_path: Path) -> None:
    client, _ = make_client(b"MZ program", missing="setup.exe")
    with pytest.raises(ValueError, match=r"setup\.exe answered with HTTP 302"):
        client.download_setup(tmp_path / "setup.exe")
    assert list(tmp_path.iterdir()) == []


def test_an_error_page_is_not_saved_as_setup(tmp_path: Path) -> None:
    client, _ = make_client(b"<html>")
    with pytest.raises(ValueError, match="Not a Windows program"):
        client.download_setup(tmp_path / "setup.exe")
    assert list(tmp_path.iterdir()) == []
