"""Client for the Microsoft 365 Apps file list API.

Microsoft documents the API and the published hashes here:
https://learn.microsoft.com/en-us/office/client-developer/shared/manageability-applications-with-the-office-365-click-to-run-installer
"""

import hashlib
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

# The Microsoft 365 Apps channels that the API knows. It does not know BetaChannel, and
# the Perpetual channels are for other products.
CHANNELS = (
    "Current",
    "CurrentPreview",
    "MonthlyEnterprise",
    "SemiAnnual",
    "SemiAnnualPreview",
)
ARCHITECTURES = ("x64", "x86")
# Each part of an answer that ends up in a path, a URL or a script must match one of these.
VERSION = re.compile(r"16\.0\.[0-9]{4,5}\.[0-9]{4,5}")
LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8}){1,2}")
_FILE_NAME = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+")
_BASE_URL = re.compile(r"https?://(officecdn\.microsoft\.com/pr/[0-9a-f]{8}(?:-[0-9a-f]{4,12}){4})")
_TIMEOUT = 60


@dataclass(frozen=True)
class OfficeFile:
    """One file of a Microsoft 365 Apps version.

    ``hash_cab`` is the signed cabinet, in the same folder, that holds ``hash_file`` with
    the SHA-256 of this file. Both are empty for files that Microsoft signs instead.
    """

    path: str
    url: str
    size: int
    hash_cab: str = ""
    hash_file: str = ""


@dataclass(frozen=True)
class FileList:
    """The files of one version for one architecture and some languages."""

    channel: str
    version: str
    architecture: str
    languages: tuple[str, ...]
    files: tuple[OfficeFile, ...]

    @property
    def channel_id(self) -> str:
        """The channel's ID, which Office keeps in the registry as part of an address."""
        return self.files[0].url.split("/pr/")[1].split("/")[0]

    @property
    def total_size(self) -> int:
        """The size of all files in bytes."""
        return sum(file.size for file in self.files)


@contextmanager
def _reads_an_answer() -> Iterator[None]:
    """Report an answer without the expected fields as such, and not as a programming error."""
    try:
        yield
    except (AttributeError, KeyError, TypeError) as e:
        raise ValueError(f"Unexpected answer from Microsoft: {type(e).__name__}: {e}") from e


class FileListClient:
    """Reads the file list API and the content delivery network (CDN)."""

    API_URL = "https://clients.config.office.net/releases/v1.0/filelist"
    # The newest Office Deployment Tool, without the self-extracting file around it
    SETUP_URL = "https://officecdn.microsoft.com/pr/wsus/setup.exe"

    def __init__(self, session: requests.Session | None = None) -> None:
        """Initialize the client, with an optional session for connection pooling."""
        self.session = session or requests.Session()
        # The API refuses the default name of the requests library with HTTP 403.
        self.session.headers["User-Agent"] = "office-filelist-client/1.0"

    @_reads_an_answer()
    def get_versions(self, channel: str) -> list[str]:
        """Return the versions the API lists for a channel, in its order.

        The API lists some versions twice. It also has files for versions not listed here.
        """
        for entry in self._get_json(f"{self.API_URL}/channels", {}):
            if entry["name"] == channel:
                versions = list(dict.fromkeys(u["legacyVersion"] for u in entry["updates"]))
                for version in versions:
                    if VERSION.fullmatch(version) is None:
                        raise ValueError(f"Unexpected version in the list: {version!r}")
                return versions
        raise ValueError(f"The API does not list the channel {channel}")

    @_reads_an_answer()
    def get_file_list(
        self,
        channel: str,
        architecture: str,
        languages: Sequence[str],
        version: str | None = None,
    ) -> FileList:
        """Return the files of a version, each confirmed to be on the CDN.

        Args:
            channel: One of CHANNELS
            architecture: One of ARCHITECTURES
            languages: Language tags such as en-us; the first sets the shell language
            version: A full version such as 16.0.20625.20206; None for the channel's latest

        Raises:
            ValueError: If the answer is not for this request, a file has no published
                hash, or a file is not on the CDN
        """
        if not languages:
            raise ValueError("Name at least one language")
        params: dict[str, Any] = {"channel": channel, "arch": architecture, "lid": list(languages)}
        if version:
            params["version"] = version
        answer = self._get_json(self.API_URL, params)
        _check_answer(answer, channel, architecture, version)
        _check_languages(answer["files"], architecture, languages)

        base = _BASE_URL.fullmatch(answer["baseUrl"])
        if base is None:
            raise ValueError(f"Unexpected download address: {answer['baseUrl']!r}")
        files = [
            self._read_file(raw, answer["version"], f"https://{base[1]}") for raw in answer["files"]
        ]
        paths = {file.path for file in files}
        for needed in (
            # The scripts read the version from this one before they download the rest
            f"office/data/{'v64' if architecture == 'x64' else 'v32'}.cab",
            # The part of Office that does not depend on a language
            f"office/data/{answer['version']}/stream.{architecture}.x-none.dat",
        ):
            if needed not in paths:
                raise ValueError(f"The list has no {needed}")
        for file in files:
            if file.hash_cab and f"{file.path.rpartition('/')[0]}/{file.hash_cab}" not in paths:
                raise ValueError(f"The list has no {file.hash_cab}, which holds a hash")
        # Signed files first: the hashes for the others are in them.
        files.sort(key=lambda file: bool(file.hash_cab))
        return FileList(channel, answer["version"], architecture, tuple(languages), tuple(files))

    def download_setup(self, path: Path) -> str:
        """Download setup.exe of the Office Deployment Tool.

        Microsoft publishes no hash for it, and its signature can only be checked on
        Windows. The generated scripts check both the signature and the hash below.

        Returns:
            The SHA-256 of the file
        """
        response = self._get(self.SETUP_URL)
        if not response.content.startswith(b"MZ"):
            raise ValueError(f"Not a Windows program: {self.SETUP_URL}")
        path.write_bytes(response.content)
        return hashlib.sha256(response.content).hexdigest()

    def _get(self, url: str, params: dict[str, Any] | None = None) -> requests.Response:
        """Request a file or an answer from Microsoft, and follow no redirect to elsewhere."""
        response = self.session.get(url, params=params, timeout=_TIMEOUT, allow_redirects=False)
        response.raise_for_status()
        # That accepts a redirect
        if response.status_code != requests.codes.ok:
            raise ValueError(f"{url} answered with HTTP {response.status_code}")
        return response

    def _get_json(self, url: str, params: dict[str, Any]) -> Any:
        return self._get(url, params).json()

    def _read_file(self, raw: dict[str, str], version: str, base: str) -> OfficeFile:
        """Check one entry of the list and look the file up on the CDN."""
        name, folder = raw["name"], raw["relativePath"]
        # Only these two have another name on the CDN, where the cabinets of all versions
        # are in one folder.
        expected = f"{name[:3]}_{version}.cab" if name in ("v64.cab", "v32.cab") else name
        source = raw["url"].rpartition("/")[2]
        if (
            folder not in ("/office/data/", f"/office/data/{version}/")
            or _FILE_NAME.fullmatch(name) is None
            or source != expected
        ):
            raise ValueError(f"Unexpected file in the list: {folder}{name} from {source}")

        cab = hash_file = ""
        if name.endswith(".dat"):
            cab, _, hash_file = raw["hashLocation"].partition("/")
            if raw["hashAlgorithm"].lower() != "sha256" or not (
                cab.endswith(".cab")
                and _FILE_NAME.fullmatch(cab)
                and _FILE_NAME.fullmatch(hash_file)
            ):
                raise ValueError(f"Microsoft publishes no SHA-256 for {name}")
        elif not name.endswith((".cab", ".cat")):
            raise ValueError(f"No way to verify {name}")

        # The API gives http addresses. The same files are on the CDN over https.
        url = f"{base}{folder}{source}"
        response = self.session.head(url, timeout=_TIMEOUT)
        # Not response.ok: that accepts a redirect, whose length is not the file's
        if response.status_code != requests.codes.ok:
            raise ValueError(f"Not on the CDN (HTTP {response.status_code}): {url}")
        size = int(response.headers["Content-Length"])
        return OfficeFile(folder.lstrip("/") + name, url, size, cab, hash_file)


def _check_answer(
    answer: dict[str, Any], channel: str, architecture: str, version: str | None
) -> None:
    """Compare the answer with the request.

    The API reports no errors: it answers an unknown channel with SemiAnnual, and an
    unknown architecture with x64.
    """
    if answer["channel"] != channel:
        raise ValueError(f"The API answered for the channel {answer['channel']}, not {channel}")
    # The API calls x86 "x32" in its answer
    if answer["architecture"].replace("x32", "x86") != architecture:
        raise ValueError(f"The API answered for {answer['architecture']}, not {architecture}")
    if VERSION.fullmatch(answer["version"]) is None or version not in (None, answer["version"]):
        raise ValueError(f"The API answered with version {answer['version']!r}, not {version}")


def _check_languages(
    files: list[dict[str, str]], architecture: str, languages: Sequence[str]
) -> None:
    """Require a language pack for each language, and a "core" one for the first.

    The API leaves out languages it does not know. A "partial" language covers only some
    apps and needs a core language next to it.
    """
    found = {}
    for raw in files:
        match = re.fullmatch(rf"stream\.{architecture}\.({LANGUAGE.pattern})\.dat", raw["name"])
        if match:
            found[match[1]] = raw.get("languageType")
    for language in languages:
        if found.get(language) not in ("core", "partial"):
            raise ValueError(f"No language pack for {language}")
    if found[languages[0]] != "core":
        raise ValueError(f"{languages[0]} is a partial language: name a full language first")
