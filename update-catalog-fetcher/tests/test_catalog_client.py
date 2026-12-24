"""Tests for UpdateCatalogClient with the HTTP session replaced."""

import base64
import hashlib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from update_catalog_fetcher import catalog_client
from update_catalog_fetcher.catalog_client import UpdateCatalogClient
from update_catalog_fetcher.models import CatalogFile, WindowsUpdate


def make_client(body: str) -> UpdateCatalogClient:
    session = mock.Mock()
    session.headers = {}
    session.post.return_value = mock.Mock(text=body)
    return UpdateCatalogClient(session=session)


FILES = "https://catalog.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files"
PREREQUISITE = CatalogFile(f"{FILES}/d8b7/public/windows11.0-kb5043080-x64_9534.msu", "c2hhMg==")
REQUESTED = CatalogFile(
    f"{FILES}/7c0d/public/windows11.0-kb5066835-x64_2f19.msu", "c2hhMg==", "c2hhMQ=="
)


def dialog(*files: CatalogFile) -> str:
    """The download dialog's script, with the fields of each file."""
    return "".join(
        f"downloadInformation[0].files[{i}] = new Object();\n"
        f"downloadInformation[0].files[{i}].url = '{file.url}';\n"
        f"downloadInformation[0].files[{i}].digest = '{file.sha1}';\n"
        f"downloadInformation[0].files[{i}].sha256 = '{file.sha256}';\n"
        f"downloadInformation[0].files[{i}].fileName = 'x';\n"
        for i, file in enumerate(files)
    )


def catalog_files(*names: str) -> list[CatalogFile]:
    return [CatalogFile(f"{FILES}/{i}/{name}", "c2hhMg==") for i, name in enumerate(names)]


@pytest.mark.parametrize(
    ("names", "roles"),
    [
        (["a-kb9.msu"], ("a-kb9.msu", [], [], [])),
        # What an update depends on is listed before it.
        (
            ["b-kb1.msu", "a-kb2.msu", "a-kb9.msu"],
            ("a-kb9.msu", ["b-kb1.msu", "a-kb2.msu"], [], []),
        ),
        (["a-kb9.msu", "a-kb1.msu"], ("a-kb9.msu", [], [], ["a-kb1.msu"])),
        # KB5034275: one file for each .NET Framework version, none named after the KB.
        (["kb1-ndp481.msu", "kb2-ndp48.msu"], ("kb1-ndp481.msu", [], ["kb2-ndp48.msu"], [])),
        (["a-kb91.msu", "a-kb9.msu"], ("a-kb9.msu", ["a-kb91.msu"], [], [])),
        # Unsafe or unclear names never reach a path or a script.
        (
            ["a'kb1.msu", "notes.txt", "a-kb9.msu"],
            ("a-kb9.msu", [], [], ["a'kb1.msu", "notes.txt"]),
        ),
        (["a.cab", "a-kb1.msu"], ("a.cab", [], [], ["a-kb1.msu"])),
    ],
)
def test_files_are_sorted_by_role(names: list[str], roles: tuple[Any, ...]) -> None:
    files = UpdateCatalogClient.sort_files(catalog_files(*names), "9")
    assert files is not None
    groups = (files.required, files.alternatives, files.unknown)
    assert (files.main.name, *([f.name for f in group] for group in groups)) == roles


def test_repeated_and_conflicting_files() -> None:
    [file] = catalog_files("a-kb9.msu")
    files = UpdateCatalogClient.sort_files([file, file], "9")
    assert files is not None
    assert files.alternatives == []
    with pytest.raises(ValueError, match="different files with the same name"):
        UpdateCatalogClient.sort_files(catalog_files("a-kb9.msu", "a-kb9.msu"), "9")


def test_files_are_read_in_order() -> None:
    client = make_client(dialog(PREREQUISITE, REQUESTED))
    assert client.get_files("abc") == [PREREQUISITE, REQUESTED]


def test_only_the_file_name_is_matched() -> None:
    urls = [
        "https://x.test/kb12/first.msu",
        "https://x.test/a-kb12%30.msu",
        "https://x.test/a-KB12.msu",
    ]
    files = UpdateCatalogClient.sort_files([CatalogFile(url) for url in urls], "12")
    assert files is not None
    assert files.main.url == urls[2]


def test_an_update_without_files() -> None:
    client = make_client("no links here")
    assert client.get_files("abc") == []
    assert client.sort_files([], "1") is None


@pytest.mark.parametrize(
    ("site", "accepted"),
    [
        ("https://catalog.s.download.windowsupdate.com", True),
        ("http://www.download.windowsupdate.com", True),
        ("https://evilwindowsupdate.com", False),
        ("https://windowsupdate.com.evil.test", False),
    ],
)
def test_only_microsoft_hosts_are_used(site: str, accepted: bool) -> None:
    files = make_client(dialog(CatalogFile(f"{site}/a.msu"))).get_files("abc")
    assert bool(files) is accepted


ROW = (
    "<tr><td> </td><td><a>{title}</a></td><td>{products}</td>"
    "<td>Security Updates</td><td>{date}</td><td> n/a </td>"
    '<td><span id="{id}_size">10 MB</span> <span class="noDisplay">10485760</span></td>'
    '<td><input id="{id}" type="button" value="Download"/></td></tr>'
)


def search_client(*rows: dict[str, str]) -> UpdateCatalogClient:
    defaults = {"id": "id-1", "title": "Update x64", "products": "Windows 10", "date": "1/9/2024"}
    body = "".join(ROW.format(**{**defaults, **row}) for row in rows)
    client = make_client("")
    client.session.get.return_value = mock.Mock(  # type: ignore[attr-defined]
        text=f'<table id="ctl00_catalogBody_updateMatches">{body}</table>'
    )
    return client


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"kb": "5034441"}, "KB5034441"),
        ({"kb": "kb5034441", "os_filter": "Windows 10"}, "KB5034441 Windows 10"),
        ({"query": "Windows 10 x64", "os_filter": "windows 10", "arch_filter": "X64"}, None),
        ({"query": "servicing", "arch_filter": "ARM64"}, "servicing ARM64"),
        ({}, ""),
    ],
)
def test_search_query(arguments: dict[str, str], expected: str | None) -> None:
    client = search_client()
    assert list(client.search(**arguments)) == []
    sent = client.session.get.call_args.kwargs["params"]["q"]  # type: ignore[attr-defined]
    # None: filters the query already names are not repeated.
    assert sent == (arguments["query"] if expected is None else expected)


def test_search_parses_a_row() -> None:
    [update] = search_client({"title": "Update for x64 (kb5034441)"}).search(kb="5034441")
    assert update == WindowsUpdate(
        title="Update for x64 (kb5034441)",
        kb="kb5034441",
        products="Windows 10",
        classification="Security Updates",
        last_updated=datetime(2024, 1, 9),
        version=None,
        size="10 MB",
        update_id="id-1",
        architecture="x64",
    )


@pytest.mark.parametrize(
    ("title", "architecture"),
    [
        ("Update for AMD64", "x64"),
        ("Update for ARM64-based Systems", "ARM64"),
        ("Update for x86-based Systems", "x86"),
        ("Update for 32-bit Systems", "x86"),
        ("Update", None),
    ],
)
def test_architecture_comes_from_the_title(title: str, architecture: str | None) -> None:
    [update] = search_client({"title": title}).search(query="q")
    assert update.architecture == architecture


def test_filters_and_unreadable_rows() -> None:
    client = search_client(
        {"id": "match"},
        {"id": "other-os", "products": "Windows 11"},
        {"id": "other-arch", "title": "Update x86"},
        {"id": "no-arch", "title": "Update"},
        {"id": "bad-date", "date": "2024-01-09"},
    )
    found = client.search(query="q", os_filter="windows 10", arch_filter="X64")
    assert [update.update_id for update in found] == ["match", "no-arch"]


def base64_digest(algorithm: str, data: bytes) -> str:
    return base64.b64encode(hashlib.new(algorithm, data).digest()).decode()


def download_client() -> UpdateCatalogClient:
    client = make_client("")
    response = mock.Mock(headers={}, is_redirect=False)
    response.iter_content.return_value = [b"ab", b"c"]
    client.session.get.return_value = response  # type: ignore[attr-defined]
    return client


@pytest.mark.parametrize(
    "file",
    [
        CatalogFile("u", sha256=base64_digest("sha256", b"abc"), sha1="ignored"),
        CatalogFile("u", sha1=base64_digest("sha1", b"abc")),
    ],
)
def test_a_matching_download_is_kept(tmp_path: Path, file: CatalogFile) -> None:
    target = str(tmp_path / "update.msu")
    assert download_client().download_update(file, target) == target
    assert (tmp_path / "update.msu").read_bytes() == b"abc"


@pytest.mark.parametrize(
    ("file", "message"),
    [
        (CatalogFile("u", sha256=base64_digest("sha256", b"other")), "does not match .* sha256"),
        (CatalogFile("u", sha1=base64_digest("sha1", b"other")), "does not match .* sha1"),
        (CatalogFile("u"), "gives no digest for u"),
    ],
)
def test_an_unverified_download_is_not_kept(
    tmp_path: Path, file: CatalogFile, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        download_client().download_update(file, str(tmp_path / "update.msu"))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("error", [OSError("connection lost"), KeyboardInterrupt()])
@pytest.mark.parametrize("earlier", [b"an earlier good file", None])
def test_an_interrupted_download_changes_nothing(
    tmp_path: Path, error: BaseException, earlier: bytes | None
) -> None:
    def cut_off(chunk_size: int) -> Iterator[bytes]:
        yield b"ab"
        raise error

    client = download_client()
    client.session.get.return_value.iter_content = cut_off  # type: ignore[attr-defined]
    target = tmp_path / "update.msu"
    if earlier:
        target.write_bytes(earlier)
    file = CatalogFile("u", sha256=base64_digest("sha256", b"abc"))
    with pytest.raises(type(error)):
        client.download_update(file, str(target))
    assert [path.read_bytes() for path in tmp_path.iterdir()] == ([earlier] if earlier else [])


def test_overlapping_downloads_do_not_share_a_file(tmp_path: Path) -> None:
    """A second run into the same folder must not change what the first one checked."""
    target = str(tmp_path / "update.msu")
    file = CatalogFile("u", sha256=base64_digest("sha256", b"abc"))
    second = download_client()
    second.session.get.return_value.iter_content.return_value = [b"changed"]  # type: ignore[attr-defined]

    def overlapped(chunk_size: int) -> Iterator[bytes]:
        yield b"abc"
        with pytest.raises(ValueError, match="does not match"):
            second.download_update(file, target)

    first = download_client()
    first.session.get.return_value.iter_content = overlapped  # type: ignore[attr-defined]
    first.download_update(file, target)
    assert [(p.name, p.read_bytes()) for p in tmp_path.iterdir()] == [("update.msu", b"abc")]


def redirecting_client(*locations: str) -> UpdateCatalogClient:
    """A client whose download is redirected to each location in turn."""
    client = download_client()
    hops = [mock.Mock(headers={"location": to}, is_redirect=True) for to in locations]
    client.session.get.side_effect = [*hops, client.session.get.return_value]  # type: ignore[attr-defined]
    return client


def test_redirects_between_the_download_hosts_are_followed(tmp_path: Path) -> None:
    other = "http://b.windowsupdate.com/d/update.msu"
    client = redirecting_client("/c/update.msu", other)
    file = CatalogFile(
        "http://a.windowsupdate.com/update.msu", sha256=base64_digest("sha256", b"abc")
    )
    client.download_update(file, str(tmp_path / "update.msu"))
    calls = client.session.get.call_args_list  # type: ignore[attr-defined]
    assert [call.args[0] for call in calls] == [
        file.url,
        "http://a.windowsupdate.com/c/update.msu",
        other,
    ]
    assert all(call.kwargs["allow_redirects"] is False for call in calls)


@pytest.mark.parametrize(
    ("locations", "message", "requests"),
    [
        (["http://127.0.0.1:8765/x"], "redirected to http://127.0.0.1:8765/x", 1),
        (["//windowsupdate.com.example.org/x"], "redirected to http://windowsupdate.com.ex", 1),
        (["/again"] * 6, "too many times", 6),
    ],
)
def test_other_redirects_are_refused(
    tmp_path: Path, locations: list[str], message: str, requests: int
) -> None:
    client = redirecting_client(*locations)
    file = CatalogFile(
        "http://a.windowsupdate.com/update.msu", sha256=base64_digest("sha256", b"abc")
    )
    with pytest.raises(ValueError, match=message):
        client.download_update(file, str(tmp_path / "update.msu"))
    assert client.session.get.call_count == requests  # type: ignore[attr-defined]
    assert list(tmp_path.iterdir()) == []


def test_a_name_taken_by_another_download_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog_client, "uuid4", lambda: mock.Mock(hex="same"))
    other = tmp_path / "update.msu.same.partial"
    other.write_bytes(b"another download")
    file = CatalogFile("u", sha256=base64_digest("sha256", b"abc"))
    with pytest.raises(FileExistsError):
        download_client().download_update(file, str(tmp_path / "update.msu"))
    assert [(p.name, p.read_bytes()) for p in tmp_path.iterdir()] == [
        (other.name, b"another download")
    ]
