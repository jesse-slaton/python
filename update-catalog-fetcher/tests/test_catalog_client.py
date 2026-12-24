"""Tests for UpdateCatalogClient with the HTTP session replaced."""

import base64
import hashlib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from unittest import mock

import pytest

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


@pytest.mark.parametrize(
    ("kb_number", "file"), [("5066835", REQUESTED), ("506683", PREREQUISITE), (None, PREREQUISITE)]
)
def test_the_file_named_after_the_kb_wins(kb_number: str | None, file: CatalogFile) -> None:
    client = make_client(dialog(PREREQUISITE, REQUESTED))
    files = client.get_files("abc")
    assert files == [PREREQUISITE, REQUESTED]
    assert client.choose_file(files, kb_number) == file


def test_only_the_file_name_is_matched() -> None:
    urls = [
        "https://x.test/kb12/first.msu",
        "https://x.test/a-kb12%30.msu",
        "https://x.test/a-KB12.msu",
    ]
    files = [CatalogFile(url) for url in urls]
    assert UpdateCatalogClient.choose_file(files, "12") == files[2]


def test_an_update_without_files() -> None:
    client = make_client("no links here")
    assert client.get_files("abc") == []
    assert client.choose_file([], "1") is None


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
    response = mock.Mock(headers={})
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
