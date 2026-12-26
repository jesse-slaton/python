"""Downloads installers and reads what only their files say."""

import functools
import hashlib
import re
import shutil
import socket
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Network, ip_address
from pathlib import Path, PureWindowsPath
from typing import IO, Any
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import requests
from requests.utils import get_environ_proxies

from tanium_common.download import MAX_BYTES, download

from .manifest import ARCHITECTURES, MSI_TYPES, MSIX_TYPES, Installer
from .msi import MsiProduct, read_msi

_MSIX_NAME = re.compile(r"[A-Za-z0-9.-]+")
_MSIX_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){3}")
_MAX_MANIFEST = 8 * 1024**2  # bytes of the manifest in an MSIX file
# A name on the internet: no single word, no number in the form of a name such as 127.1, and
# no dot at the end
_HOST = re.compile(r"(?:[a-z0-9_-]+\.)+[a-z][a-z0-9-]*")
_LOCAL_HOST = re.compile(r".*\.(?:localhost|local|internal|home\.arpa)")
# What Windows PowerShell can unpack: stored, Deflate and Deflate64
_COMPRESSIONS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, 9)
_NAT64 = IPv6Network("64:ff9b::/96")
_BASE32 = "0123456789abcdefghjkmnpqrstvwxyz"


def _is_public(address: str) -> bool:
    """Whether an IP address is on the internet, and not on a local network or this computer."""
    ip = ip_address(address)
    if ip in _NAT64:
        # Networks translate these to the IPv4 address at the end
        ip = IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def is_allowed(url: str, trust_env: bool = True) -> bool:
    """Whether to download from an address in a manifest, or one it redirects to.

    A manifest can name any host, and its hash protects only the file. This keeps the tool
    from sending requests into the network it runs in. A name can have another address when
    the connection is made. Then that server sees a connection, but no request: it has no
    certificate for the name. With a proxy, the proxy decides which servers it reaches.

    Args:
        url: The address
        trust_env: Whether the session uses the proxy in the environment, as its trust_env

    Raises:
        ValueError: If there is no such server
    """
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme != "https" or not host or parts.username is not None:
        return False
    try:
        return _is_public(host)
    except ValueError:  # a name
        if not _HOST.fullmatch(host) or _LOCAL_HOST.fullmatch(host):
            return False
    if trust_env and get_environ_proxies(url).get("https"):
        # The proxy looks up names, which this computer may not be able to do
        return True
    try:
        found = socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError as error:
        raise ValueError(f"The server {host} is not found: {error}") from error
    return all(_is_public(str(address[0])) for *_, address in found)


def download_checked(
    session: requests.Session,
    url: str,
    sha256: str,
    path: Path,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Download a file of a manifest and keep it only when it has the manifest's hash.

    Raises:
        ValueError: If the file does not match, or an address is not allowed
    """
    allowed = functools.partial(is_allowed, trust_env=session.trust_env)
    if not allowed(url):
        raise ValueError(f"Not a public https address: {url}")
    # Some servers refuse the default name of the requests library
    session.headers["User-Agent"] = "winget-packager"
    download(
        session,
        url,
        path,
        algorithm="sha256",
        expected=bytes.fromhex(sha256),
        allowed=allowed,
        progress=progress,
    )


def file_extension(installer: Installer) -> str:
    """Return the extension that Windows expects for the downloaded file."""
    if installer.is_zip:
        return ".zip"
    if installer.type in MSI_TYPES:
        return ".msi"
    if installer.type in MSIX_TYPES:
        suffix = PureWindowsPath(urlsplit(installer.url).path).suffix.lower()
        return suffix if suffix in (".msixbundle", ".appx", ".appxbundle") else ".msix"
    return ".exe"


@dataclass(frozen=True)
class MsixPackage:
    """What an MSIX file says about itself.

    A bundle has a version of its own, which Windows shows for all users of a computer.
    One user gets a package in it, with ``app_version``.
    """

    name: str
    version: str
    app_version: str
    full_name: str
    is_framework: bool

    @property
    def is_bundle(self) -> bool:
        """Whether the file has an app for each of several architectures."""
        return self.full_name.startswith(f"{self.name}_{self.version}_neutral_~_")


def _check_compression(member: zipfile.ZipInfo) -> None:
    if member.compress_type not in _COMPRESSIONS:
        raise ValueError(
            f"{member.filename} has a compression that Windows cannot unpack: {member.compress_type}"
        )


def _publisher_id(publisher: str) -> str:
    """Return the hash of a publisher that Windows puts in the names of its packages."""
    digest = hashlib.sha256(publisher.encode("utf-16-le")).digest()[:8]
    bits = int.from_bytes(digest, "big") << 1  # 13 groups of 5 bits
    return "".join(_BASE32[bits >> shift & 31] for shift in range(60, -1, -5))


@contextmanager
def _reads(what: str) -> Iterator[None]:
    """Report a file that is not as expected as such, and not as a programming error."""
    try:
        yield
    except (
        *(AttributeError, EOFError, LookupError, RuntimeError, TypeError),
        *(ET.ParseError, zipfile.BadZipFile, zlib.error),
    ) as error:
        raise ValueError(f"This is not {what}: {error!r}") from error


@_reads("an MSIX file")
def _read_msix(file: IO[bytes], architecture: str) -> MsixPackage:
    """Read the manifest in an MSIX package or bundle."""
    with zipfile.ZipFile(file) as archive:
        is_bundle = "AppxMetadata/AppxBundleManifest.xml" in archive.namelist()
        name = "AppxMetadata/AppxBundleManifest.xml" if is_bundle else "AppxManifest.xml"
        _check_compression(archive.getinfo(name))
        with archive.open(name) as member:
            content = member.read(_MAX_MANIFEST + 1)
    if len(content) > _MAX_MANIFEST:
        raise ValueError(f"The manifest in the MSIX file is larger than {_MAX_MANIFEST:,} bytes")
    # The file has the hash that Microsoft's checks saw
    root = ET.fromstring(content)  # noqa: S314  # nosec B314
    identity: Any = root.find("{*}Identity")
    version = app_version = identity.attrib["Version"]
    if is_bundle:
        apps = {
            package.get("Architecture", "neutral"): package.get("Version")
            for package in root.iterfind("{*}Packages/{*}Package")
            if package.get("Type") == "application"
        }
        fitting = [apps[name] for name in ARCHITECTURES[architecture] if name in apps]
        if not fitting:
            raise ValueError(f"The bundle has no app for {architecture}")
        app_version = fitting[0]
        middle = "neutral_~"
    else:
        middle = f"{identity.get('ProcessorArchitecture', 'neutral')}_"
        middle += identity.get("ResourceId", "")
    package = MsixPackage(
        name=identity.attrib["Name"],
        version=version,
        app_version=str(app_version),
        full_name="_".join(
            (identity.attrib["Name"], version, middle, _publisher_id(identity.attrib["Publisher"]))
        ),
        is_framework=root.findtext("{*}Properties/{*}Framework") == "true",
    )
    if not _MSIX_NAME.fullmatch(package.name) or not all(
        map(_MSIX_VERSION.fullmatch, (package.version, package.app_version))
    ):
        raise ValueError(f"The package has an unexpected identity: {package.full_name!r}")
    return package


def _on_windows(name: str) -> PureWindowsPath:
    """Return the path that Windows makes of a name: without dots and spaces after its parts."""
    return PureWindowsPath(*(part.rstrip(" .") for part in PureWindowsPath(name).parts))


def _find_member(archive: zipfile.ZipFile, wanted: str) -> zipfile.ZipInfo:
    """Return the file in a ZIP file that has a name, in any case, as on Windows."""
    if sum(member.file_size for member in archive.infolist()) > MAX_BYTES:
        raise ValueError(f"The files in the ZIP file have more than {MAX_BYTES:,} bytes")
    found = [
        member
        for member in archive.infolist()
        if not member.is_dir() and _on_windows(member.filename) == _on_windows(wanted)
    ]
    if len(found) != 1:
        # Windows would unpack two of them to the same place
        raise ValueError(f"The ZIP file has {len(found)} files with the name {wanted}")
    _check_compression(found[0])
    return found[0]


def inspect(path: Path, installer: Installer, architecture: str) -> MsixPackage | MsiProduct | None:
    """Look into a downloaded file; return what it says about itself, when it does.

    Raises:
        ValueError: If a ZIP file does not have the installer that the manifest names, or
            the installer is not of the type that it names
    """

    def read(file: IO[bytes]) -> MsixPackage | MsiProduct:
        return read_msi(file) if installer.type in MSI_TYPES else _read_msix(file, architecture)

    has_details = installer.type in (*MSI_TYPES, *MSIX_TYPES)
    if not installer.is_zip:
        if not has_details:
            return None
        with path.open("rb") as file:
            return read(file)
    with _reads("a ZIP file"), zipfile.ZipFile(path) as archive:
        member = _find_member(archive, installer.nested_file)
        if not has_details:
            return None
        # A compressed file cannot be read at any place, so unpack it first
        with archive.open(member) as packed, tempfile.TemporaryFile(dir=path.parent) as unpacked:
            shutil.copyfileobj(packed, unpacked)
            unpacked.seek(0)
            return read(unpacked)
