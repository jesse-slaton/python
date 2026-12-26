"""Tests for the downloads and for reading MSIX and ZIP files."""

import hashlib
import io
import socket
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from winget_packager import installer_files
from winget_packager.installer_files import (
    MsixPackage,
    download_checked,
    file_extension,
    inspect,
    is_allowed,
)
from winget_packager.manifest import Installer

PUBLISHER = "CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US"


def make_installer(kind: str = "msix", nested_file: str = "", url: str = "x") -> Installer:
    return Installer(kind, "x64", "", "", url, "ab" * 32, nested_file=nested_file)


@pytest.fixture
def resolve(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Look names up without a network; set return_value to the addresses."""
    names = mock.Mock(return_value=["93.184.216.34"])

    def getaddrinfo(host: str, port: int, type: int) -> list[Any]:
        return [(0, type, 6, "", (address, port)) for address in names(host, port)]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(installer_files, "get_environ_proxies", lambda url: {})
    return names


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://example.com/a", True),
        ("https://example.com:8443/a", True),
        ("http://example.com/a", False),
        ("ftp://example.com/a", False),
        ("https://user@example.com/a", False),
        ("https:///a", False),
        ("https://example.com./a", False),
        ("https://localhost/a", False),
        ("https://localhost./a", False),
        ("https://server/a", False),
        ("https://printer.local/a", False),
        ("https://a.home.arpa/a", False),
        ("https://127.1/a", False),
        ("https://0x7f.1/a", False),
        ("https://2130706433/a", False),
        ("https://93.184.216.34/a", True),
        ("https://192.168.1.5/a", False),
        ("https://[::1]/a", False),
        ("https://[64:ff9b::c0a8:105]/a", False),
    ],
)
def test_only_https_addresses_on_the_internet(
    resolve: mock.Mock, monkeypatch: pytest.MonkeyPatch, url: str, allowed: bool
) -> None:
    assert is_allowed(url) is allowed
    # A proxy looks up the names, and the rest stays the same
    monkeypatch.setattr(
        installer_files, "get_environ_proxies", lambda url: {"https": "http://proxy:3128"}
    )
    assert is_allowed(url) is allowed


@pytest.mark.parametrize(
    "address",
    [
        *("127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.5", "169.254.169.254"),
        *("100.64.0.1", "::1", "fd00::1", "fe80::1%eth0", "::ffff:192.168.1.1"),
        *("224.0.1.1", "ff0e::1", "64:ff9b::192.168.1.1", "2002:c0a8:101::1"),
    ],
)
def test_only_public_hosts(resolve: mock.Mock, address: str) -> None:
    resolve.return_value = [address]
    assert not is_allowed("https://example.com/a")
    resolve.return_value = ["93.184.216.34", address]
    assert not is_allowed("https://example.com/a")
    assert is_allowed("https://example.com/a") is False
    resolve.return_value = ["2606:2800:21f:cb07::1", "93.184.216.34", "64:ff9b::93.184.216.34"]
    assert is_allowed("https://example.com/a")


def test_a_proxy_looks_up_the_names(resolve: mock.Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        installer_files, "get_environ_proxies", lambda url: {"https": "http://proxy:3128"}
    )
    assert is_allowed("https://example.com/a")
    resolve.assert_not_called()


def test_a_session_without_the_proxy_looks_names_up_itself(
    resolve: mock.Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        installer_files, "get_environ_proxies", lambda url: {"https": "http://proxy:3128"}
    )
    resolve.return_value = ["10.0.0.5"]
    session = mock.Mock(trust_env=False)
    with pytest.raises(ValueError, match="Not a public https address"):
        download_checked(session, "https://a.example/a", "00" * 32, tmp_path / "a.exe")
    session.get.assert_not_called()


def test_a_server_that_does_not_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installer_files, "get_environ_proxies", lambda url: {})
    monkeypatch.setattr(socket, "getaddrinfo", mock.Mock(side_effect=socket.gaierror("no name")))
    with pytest.raises(ValueError, match=r"server a\.example is not found: no name"):
        is_allowed("https://a.example/a")


def test_a_download_is_checked_and_redirected(resolve: mock.Mock, tmp_path: Path) -> None:
    def make_session(location: str) -> mock.Mock:
        file = mock.Mock(headers={}, is_redirect=False)
        file.iter_content.return_value = [b"abc"]
        hop = mock.Mock(headers={"location": location}, is_redirect=True)
        return mock.Mock(headers={}, **{"get.side_effect": [hop, file]})

    path, sha256 = tmp_path / "a.exe", hashlib.sha256(b"abc").hexdigest()
    session = make_session("https://cdn.example/a")
    download_checked(session, "https://a.example", sha256, path)
    assert path.read_bytes() == b"abc"
    assert session.headers == {"User-Agent": "winget-packager"}
    with pytest.raises(ValueError, match=r"redirected to http://cdn\.example"):
        download_checked(make_session("http://cdn.example/a"), "https://a.example", sha256, path)
    for private in ("https://192.168.1.5/a", "https://inside.example/a"):
        resolve.side_effect = lambda host, port: [
            "10.0.0.5" if host == "inside.example" else "93.184.216.34"
        ]
        with pytest.raises(ValueError, match=f"redirected to {private}"):
            download_checked(make_session(private), "https://a.example", sha256, path)
    with pytest.raises(ValueError, match="does not match"):
        download_checked(make_session("https://b.example/a"), "https://a.example", "00" * 32, path)
    unused = mock.Mock()
    with pytest.raises(ValueError, match="Not a public https address: http"):
        download_checked(unused, "http://a.example", sha256, path)
    unused.get.assert_not_called()


@pytest.mark.parametrize(
    ("installer", "extension"),
    [
        (make_installer("wix"), ".msi"),
        (make_installer("wix", "a.msi"), ".zip"),
        (make_installer("nullsoft", url="https://x/a.msi"), ".exe"),
        (make_installer("msix", url="https://x/a.MsixBundle?download=1"), ".msixbundle"),
        (make_installer("appx", url="https://x/a.appx"), ".appx"),
        (make_installer("msix", url="https://x/latest"), ".msix"),
    ],
)
def test_extensions(installer: Installer, extension: str) -> None:
    assert file_extension(installer) == extension


def make_zip(files: dict[str, bytes | str]) -> bytes:
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return content.getvalue()


def make_msix(version: str = "1.2.3.0", identity: str = "", properties: str = "") -> bytes:
    return make_zip(
        {
            "AppxManifest.xml": '<Package xmlns="http://schemas.microsoft.com/appx/manifest">'
            f'<Identity Name="V.App" Publisher="{PUBLISHER}" Version="{version}" {identity}/>'
            f"<Properties>{properties}</Properties></Package>"
        }
    )


def make_bundle(**versions: str) -> bytes:
    packages = "".join(
        f'<Package Type="application" Version="{version}" Architecture="{name}"/>'
        for name, version in versions.items()
    )
    return make_zip(
        {
            "AppxMetadata/AppxBundleManifest.xml": '<Bundle xmlns="http://x/bundle">'
            f'<Identity Name="V.App" Publisher="{PUBLISHER}" Version="3001.2.3.0"/>'
            f'<Packages><Package Type="resource" Version="9.9.9.9"/>{packages}</Packages></Bundle>'
        }
    )


def test_an_msix_package(tmp_path: Path) -> None:
    path = tmp_path / "a.msix"
    path.write_bytes(make_msix(identity='ProcessorArchitecture="x64"'))
    package = inspect(path, make_installer(), "x64")
    assert isinstance(package, MsixPackage)
    assert (package.name, package.version, package.app_version) == ("V.App", "1.2.3.0", "1.2.3.0")
    # The well-known ID of this publisher
    assert package.full_name == "V.App_1.2.3.0_x64__8wekyb3d8bbwe"
    assert not package.is_framework
    assert not package.is_bundle


@pytest.mark.parametrize(
    ("windows", "version"), [("x64", "1.2.3.0"), ("arm64", "1.2.3.0"), ("x86", "1.2.4.0")]
)
def test_a_bundle_has_two_versions(tmp_path: Path, windows: str, version: str) -> None:
    path = tmp_path / "a.msixbundle"
    path.write_bytes(make_bundle(x86="1.2.4.0", x64="1.2.3.0"))
    package = inspect(path, make_installer(), windows)
    assert isinstance(package, MsixPackage)
    assert (package.version, package.app_version) == ("3001.2.3.0", version)
    assert package.full_name == "V.App_3001.2.3.0_neutral_~_8wekyb3d8bbwe"
    assert package.is_bundle
    if windows == "arm64":
        # Windows 11 on ARM runs x64 apps too, but its own come first
        path.write_bytes(make_bundle(x64="1.2.3.0", neutral="1.2.5.0", arm64="1.2.6.0"))
        package = inspect(path, make_installer(), windows)
        assert isinstance(package, MsixPackage)
        assert package.app_version == "1.2.6.0"
    path.write_bytes(make_bundle(arm64="1.0.0.0"))
    with pytest.raises(ValueError, match="no app for x64"):
        inspect(path, make_installer(), "x64")


def test_a_framework_in_a_zip(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    msix = make_msix(properties="<Framework>true</Framework>")
    path.write_bytes(make_zip({"tools/x64/a.appx": msix}))
    package = inspect(path, make_installer("appx", r"tools\x64\A.appx"), "x64")
    assert isinstance(package, MsixPackage)
    assert package.is_framework


@pytest.mark.parametrize("version", ["1.2", "1.2.3.4'; x"])
def test_an_unexpected_identity_is_refused(tmp_path: Path, version: str) -> None:
    path = tmp_path / "a.msix"
    path.write_bytes(make_msix(version))
    with pytest.raises(ValueError, match="unexpected identity"):
        inspect(path, make_installer(), "x64")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"no ZIP file", "This is not an MSIX file: BadZipFile"),
        (make_zip({"other.xml": "<a/>"}), "This is not an MSIX file: KeyError"),
        (make_zip({"AppxManifest.xml": "<a"}), "This is not an MSIX file: ParseError"),
        (make_zip({"AppxManifest.xml": "<a/>"}), "This is not an MSIX file: AttributeError"),
        (make_zip({"AppxManifest.xml": "<a><Identity/></a>"}), "This is not an MSIX file: KeyE"),
    ],
)
def test_a_file_that_is_no_msix_file(tmp_path: Path, content: bytes, message: str) -> None:
    path = tmp_path / "a.msix"
    path.write_bytes(content)
    with pytest.raises(ValueError, match=message):
        inspect(path, make_installer(), "x64")


@pytest.mark.parametrize(
    ("offset", "value", "message"),
    # The compression, whether the content is encrypted, and the first byte of the content
    [(8, 9, "NotImplementedError"), (6, 1, "RuntimeError"), (None, 0xFF, "error|BadZipFile")],
)
def test_a_damaged_zip_file_is_reported(
    tmp_path: Path, offset: int | None, value: int, message: str
) -> None:
    content = bytearray(make_msix())
    if offset is None:
        content[content.index(b"AppxManifest.xml") + len("AppxManifest.xml")] = value
    else:
        # The value is in two places, and Python can compare them
        content[content.index(b"PK\3\4") + offset] = value
        content[content.index(b"PK\1\2") + offset + 2] = value
    path = tmp_path / "a.msix"
    path.write_bytes(content)
    with pytest.raises(ValueError, match=f"This is not an MSIX file: (?:{message})"):
        inspect(path, make_installer(), "x64")


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_windows_must_be_able_to_unpack_the_file(tmp_path: Path, compression: int) -> None:
    path = tmp_path / "a.zip"
    for name, kind in (("AppxManifest.xml", "msix"), ("setup.exe", "inno")):
        with zipfile.ZipFile(path, "w", compression) as archive:
            archive.writestr(name, "x")
        installer = make_installer(kind, "" if kind == "msix" else name)
        with pytest.raises(ValueError, match=f"cannot unpack: {compression}"):
            inspect(path, installer, "x64")


def test_the_manifest_has_a_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.msix"
    path.write_bytes(make_msix())
    monkeypatch.setattr(installer_files, "_MAX_MANIFEST", 99)
    with pytest.raises(ValueError, match="larger than 99 bytes"):
        inspect(path, make_installer(), "x64")


def test_other_installers_are_not_opened(tmp_path: Path) -> None:
    assert inspect(tmp_path / "missing.exe", make_installer("inno"), "x64") is None


@pytest.mark.parametrize(
    ("files", "count"),
    [
        ({"setup.exe": "MZ"}, 1),
        ({"Setup.EXE": "MZ", "a/setup.exe": "MZ"}, 1),
        ({"other.exe": "MZ"}, 0),
        ({"setup.exe/": "", "setup.exe/a": "MZ"}, 0),
        ({"setup.exe": "MZ", "Setup.exe": "MZ"}, 2),
        ({"setup.exe/": "", "Setup.exe": "MZ"}, 1),
        # Windows makes the same name of these
        ({"setup.exe": "MZ", "setup.exe.": "MZ", "setup.exe ": "MZ"}, 3),
    ],
)
def test_a_zip_file_has_the_installer_once(
    tmp_path: Path, files: dict[str, bytes | str], count: int
) -> None:
    path = tmp_path / "a.zip"
    path.write_bytes(make_zip(files))
    installer = make_installer("inno", "setup.exe")
    if count == 1:
        assert inspect(path, installer, "x64") is None
    else:
        with pytest.raises(ValueError, match=rf"has {count} files with the name setup\.exe"):
            inspect(path, installer, "x64")


def test_a_zip_file_can_be_broken_or_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.zip"
    path.write_bytes(b"no ZIP file")
    with pytest.raises(ValueError, match="This is not a ZIP file: BadZipFile"):
        inspect(path, make_installer("inno", "setup.exe"), "x64")
    monkeypatch.setattr(installer_files, "MAX_BYTES", 3)
    path.write_bytes(make_zip({"setup.exe": "MZ", "data": "MZ"}))
    with pytest.raises(ValueError, match="more than 3 bytes"):
        inspect(path, make_installer("inno", "setup.exe"), "x64")


def test_an_msi_file_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    read = mock.Mock(side_effect=lambda file: file.read())
    monkeypatch.setattr(installer_files, "read_msi", read)
    path = tmp_path / "a.msi"
    path.write_bytes(b"product")
    assert inspect(path, make_installer("wix"), "x64") == b"product"  # type: ignore[comparison-overlap]
    path.write_bytes(make_zip({"a.msi": b"other product"}))
    assert inspect(path, make_installer("msi", "a.msi"), "x64") == b"other product"  # type: ignore[comparison-overlap]
    assert [file.name for file in tmp_path.iterdir()] == ["a.msi"]
