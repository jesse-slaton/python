"""Tests for UpdateCatalogClient download URL extraction."""

import unittest
from unittest import mock

from update_catalog_fetcher.catalog_client import UpdateCatalogClient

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
        body = "url = 'http://www.windowsupdate.com/msdownload/a.cab';"
        url = make_client(body).get_download_url("abc")
        self.assertEqual(url, "http://www.windowsupdate.com/msdownload/a.cab")

    def test_returns_none_when_absent(self):
        self.assertIsNone(make_client("no links here").get_download_url("abc"))
