"""Tests for UpdateCatalogClient with the HTTP session replaced."""

import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pytest

from update_catalog_fetcher.catalog_client import UpdateCatalogClient
from update_catalog_fetcher.models import WindowsUpdate

DIALOG_HTML = (
    "var downloadInformation = new Array();\n"
    "downloadInformation[0].files[0].url = "
    "'https://catalog.s.download.windowsupdate.com/d/msdownload/update/software/"
    "secu/2024/01/windows10.0-kb5034441-x64_abc123.msu';\n"
)


def make_client(body: str) -> UpdateCatalogClient:
    session = mock.Mock()
    session.headers = {}
    session.post.return_value = mock.Mock(text=body)
    return UpdateCatalogClient(session=session)


class TestGetDownloadUrl(unittest.TestCase):
    def test_returns_full_url(self):
        url = make_client(DIALOG_HTML).get_download_url("abc")
        self.assertEqual(
            url,
            "https://catalog.s.download.windowsupdate.com/d/msdownload/update/software/"
            "secu/2024/01/windows10.0-kb5034441-x64_abc123.msu",
        )

    def test_returns_full_url_without_download_subdomain(self):
        body = "url = 'https://www.windowsupdate.com/msdownload/a.cab';"
        url = make_client(body).get_download_url("abc")
        self.assertEqual(url, "https://www.windowsupdate.com/msdownload/a.cab")

    def test_returns_none_when_absent(self):
        self.assertIsNone(make_client("no links here").get_download_url("abc"))


FILES = "https://catalog.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files"
PREREQUISITE = f"{FILES}/d8b7/public/windows11.0-kb5043080-x64_9534.msu"
REQUESTED = f"{FILES}/7c0d/public/windows11.0-kb5066835-x64_2f19.msu"
TWO_FILES = "".join(
    f"downloadInformation[0].files[{i}].url = '{url}';\n"
    for i, url in enumerate((PREREQUISITE, REQUESTED))
)


@pytest.mark.parametrize(
    ("kb_number", "url"), [("5066835", REQUESTED), ("506683", PREREQUISITE), (None, PREREQUISITE)]
)
def test_the_file_named_after_the_kb_wins(kb_number: str | None, url: str) -> None:
    client = make_client(TWO_FILES)
    assert client.get_download_urls("abc") == [PREREQUISITE, REQUESTED]
    assert client.get_download_url("abc", kb_number) == url


def test_only_the_file_name_is_matched() -> None:
    urls = [
        "https://x.test/kb12/first.msu",
        "https://x.test/a-kb12%30.msu",
        "https://x.test/a-KB12.msu",
    ]
    assert UpdateCatalogClient.choose_download_url(urls, "12") == urls[2]


@pytest.mark.parametrize(
    "site",
    [
        "https://evilwindowsupdate.com",
        "https://windowsupdate.com.evil.test",
        "http://www.windowsupdate.com",
    ],
)
def test_other_hosts_and_plain_http_are_ignored(site: str) -> None:
    assert make_client(f"url = '{site}/a.msu'").get_download_url("abc") is None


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


def test_download_looks_up_a_missing_url(tmp_path: Path) -> None:
    [update] = search_client({}).search(query="q")
    client = make_client(DIALOG_HTML)
    response = mock.Mock(headers={})
    response.iter_content.return_value = [b"ab", b"c"]
    client.session.get.return_value = response  # type: ignore[attr-defined]

    target = str(tmp_path / "update.msu")
    assert client.download_update(update, target) == target
    assert (tmp_path / "update.msu").read_bytes() == b"abc"
    assert update.download_url is not None
    assert update.download_url.endswith("_abc123.msu")


def test_a_redirected_download_is_refused(tmp_path: Path) -> None:
    [update] = search_client({}).search(query="q")
    client = make_client(DIALOG_HTML)
    response = mock.Mock(status_code=302, headers={"location": "http://www.windowsupdate.com/a"})
    client.session.get.return_value = response  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="The download was redirected: https://"):
        client.download_update(update, str(tmp_path / "update.msu"))
    assert client.session.get.call_args.kwargs["allow_redirects"] is False  # type: ignore[attr-defined]
    assert list(tmp_path.iterdir()) == []


def test_download_without_a_url_writes_nothing(tmp_path: Path) -> None:
    [update] = search_client({}).search(query="q")
    with pytest.raises(ValueError, match="No download URL found for update id-1"):
        make_client("no links").download_update(update, str(tmp_path / "update.msu"))
    assert list(tmp_path.iterdir()) == []
