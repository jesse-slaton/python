"""Clients for the two sources of winget: its own packages and the Microsoft Store.

winget reads its content delivery network (CDN) itself. It is built from the repository
https://github.com/microsoft/winget-pkgs, and needs neither a sign-in nor Windows.
"""

import functools
import hashlib
import io
import json
import re
import sqlite3
import struct
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import replace
from typing import Any
from urllib.parse import quote

import requests
import yaml

from tanium_common.download import fetch

from .manifest import MSIX_TYPES, STORE_ID, Package, parse_package
from .versions import (
    Rival,
    bare_code,
    have_same_name,
    names_of,
    short_name,
    without_language,
)

# Bytes: far more than the source has today, and far less than would fill the memory
_MAX_INDEX = 256 * 1024**2
_MAX_FILE = 8 * 1024**2
_WINDOW = 32768  # bytes of earlier output that a compressed block can refer to
# Zoom has versions such as 7.3.0 (55624), and quote() makes them safe in an address
_MANIFEST_PATH = re.compile(r"manifests(?:/[^/\x00-\x1f\\?#%]+)+")


@contextmanager
def _reads(what: str) -> Iterator[None]:
    """Report a file that is not as expected as such, and not as a programming error."""
    try:
        yield
    except (
        *(AttributeError, LookupError, RuntimeError, TypeError, struct.error, zlib.error),
        *(zipfile.BadZipFile, sqlite3.Error, yaml.YAMLError),
    ) as e:
        raise ValueError(f"{what} is not as expected: {type(e).__name__}: {e}") from e


class _TextLoader(yaml.BaseLoader):
    """Creates only text, lists and dictionaries: 1.10 is a version and not a number.

    winget's manifests have no aliases. With them a small file can describe a huge one.
    """

    def compose_node(self, parent: yaml.Node | None, index: Any) -> Any:
        """Read the next part of the document."""
        if self.check_event(yaml.AliasEvent):
            raise ValueError("The source's YAML has an alias")
        return super().compose_node(parent, index)


def _read_yaml(content: bytes) -> Any:
    """Read YAML with every value as text."""
    return yaml.load(content, Loader=_TextLoader)  # noqa: S506  # nosec B506  # see _TextLoader


def _decompress(data: bytes) -> bytes:
    """Decompress the MSZIP format of the Windows Compression API.

    A header of 24 bytes has the final size at byte 8. Each block has its size, the
    letters CK and deflated data, which can refer to the output before it.
    """
    (size,) = struct.unpack_from("<Q", data, 8)
    if size > _MAX_FILE:
        raise ValueError(f"The list of versions is larger than {_MAX_FILE:,} bytes")
    output, position = b"", 24
    while position < len(data):
        (length,) = struct.unpack_from("<I", data, position)
        block = data[position + 4 : position + 4 + length]
        if not block.startswith(b"CK"):
            raise ValueError("The list of versions is not compressed as expected")
        inflater = zlib.decompressobj(-zlib.MAX_WBITS, zdict=output[-_WINDOW:])
        # One byte more than fits shows that there is more
        output += inflater.decompress(block[2:], max(size - len(output), 0) + 1)
        position += 4 + length
    if len(output) != size:
        raise ValueError("The list of versions does not have the size that it says")
    return output


# A version in winget's list, and the lowest and highest one that Windows shows when it differs
_VERSION_FIELDS = ("v", "aMiV", "aMaV")


def _shown(entries: list[Mapping[str, str]]) -> tuple[str, ...]:
    """Return all versions in a list, also as Windows shows them when that is different."""
    return tuple(
        dict.fromkeys(entry[name] for entry in entries for name in _VERSION_FIELDS if name in entry)
    )


class WingetSource:
    """Reads package manifests.

    The index has the hash of each package's list of versions, and that list has the hash
    of each manifest, which has the hash of each installer. The index itself is signed.
    Only Windows can check that signature, so here HTTPS alone protects it.
    """

    URL = "https://cdn.winget.microsoft.com/cache"

    def __init__(self, session: requests.Session | None = None) -> None:
        """Initialize the client, with an optional session for connection pooling."""
        self.session = session or requests.Session()
        self._find = functools.cache(self._look_up)
        self._is_msix = functools.cache(self._has_only_msix)

    def _get(self, path: str, sha256: str | None = None, limit: int = _MAX_FILE) -> bytes:
        """Return a file of the source, and compare it with its hash."""

        def allowed(url: str) -> bool:
            # HTTPS to this host is all that protects the index
            return url.startswith(f"{self.URL}/")

        content = fetch(self.session, f"{self.URL}/{quote(path)}", allowed, limit)
        if sha256 is not None and hashlib.sha256(content).hexdigest() != sha256.lower():
            raise ValueError(f"The source's file does not match its hash: {path}")
        return content

    @functools.cached_property
    def _index(self) -> bytes:
        """The database of all packages, which is downloaded once."""
        content = io.BytesIO(self._get("source2.msix", limit=_MAX_INDEX))
        with zipfile.ZipFile(content) as archive, archive.open("Public/index.db") as file:
            index = file.read(_MAX_INDEX + 1)
        if len(index) > _MAX_INDEX:
            raise ValueError(f"The source's index is larger than {_MAX_INDEX:,} bytes")
        return index

    @_reads("The source's index")
    def _look_up(self, package_id: str) -> tuple[str, str, list[Mapping[str, str]]]:
        """Return the ID as winget writes it, the latest version and all versions."""
        with closing(sqlite3.connect(":memory:")) as index:
            index.deserialize(self._index)
            row = index.execute(
                "SELECT id, latest_version, lower(hex(hash)) FROM packages"
                " WHERE id = ? COLLATE NOCASE",
                (package_id,),
            ).fetchone()
            if row is None:
                similar = index.execute(
                    "SELECT id FROM packages WHERE instr(lower(id), ?1) OR instr(lower(name), ?1)"
                    " ORDER BY length(id) LIMIT 5",
                    (package_id.lower(),),
                ).fetchall()
                hint = (
                    f". Similar IDs: {', '.join(found for (found,) in similar)}" if similar else ""
                )
                raise ValueError(f"winget has no package with the ID {package_id}{hint}")
        found, latest, sha256 = row
        path = f"packages/{found}/{sha256[:8]}/versionData.mszyml"
        entries = _read_yaml(_decompress(self._get(path, sha256)))["vD"]
        # A missing or strange field is noticed here, and control characters never reach a screen
        for entry in entries:
            fields = [entry[name] for name in ("v", "rP", "s256H")]
            fields += [entry[name] for name in _VERSION_FIELDS if name in entry]
            if not all(isinstance(text, str) and text.isprintable() for text in fields):
                raise ValueError(f"The list of versions of {found} is not as expected")
        return found, latest, entries

    def get_versions(self, package_id: str) -> list[str]:
        """Return every version of a package, newest first."""
        return [entry["v"] for entry in self._find(package_id)[2]]

    def get_package(self, package_id: str, version: str | None = None) -> Package:
        """Return a version of a package.

        Args:
            package_id: The package's ID, in any case
            version: The version as winget writes it; None for the latest

        Raises:
            ValueError: If there is no such package or version, or a file is not as expected
        """
        package = self._read_package(package_id, version)
        found = package.id
        return replace(
            package,
            versions=_shown(self._find(package_id)[2]),
            rivals=self._find_rivals(found),
            known_names=self._find_values(found, "norm_names2", "norm_name"),
            known_publishers=self._find_values(found, "norm_publishers2", "norm_publisher"),
            known_codes=self._find_values(found, "productcodes2", "productcode"),
        )

    def _read_package(self, package_id: str, version: str | None = None) -> Package:
        """Read the manifest of a version, without what the index has about the others."""
        found, latest, versions = self._find(package_id)
        wanted = version or latest
        entry = next((e for e in versions if e["v"].lower() == wanted.lower()), None)
        if entry is None:
            raise ValueError(f"{found} has no version {wanted}; the latest is {latest}")
        path = entry["rP"]
        if _MANIFEST_PATH.fullmatch(path) is None or "/../" in path:
            raise ValueError(f"The source has an unexpected path: {path!r}")
        with _reads(f"The manifest of {found}"):
            package = parse_package(_read_yaml(self._get(path, entry["s256H"])))
        if (package.id, package.version) != (found, entry["v"]):
            raise ValueError(f"The source has another manifest at {path}")
        return package

    @_reads("The source's index")
    def _find_values(self, package_id: str, table: str, column: str) -> tuple[str, ...]:
        """Return what the index has about all versions of a package."""
        # The names of the table and its column are constants of this module
        query = f"""SELECT {column} FROM {table} WHERE package IN
            (SELECT rowid FROM packages WHERE id = ?) ORDER BY 1"""  # noqa: S608  # nosec B608
        with closing(sqlite3.connect(":memory:")) as index:
            index.deserialize(self._index)
            return tuple(value for (value,) in index.execute(query, (package_id,)))

    @_reads("The source's index")
    def _find_rivals(self, package_id: str) -> tuple[Rival, ...]:
        """Find the packages whose software can be mistaken for that of a package.

        They have the same name in Windows' list, as winget normalizes it, and the same
        origin: the publisher, the first part of the ID, a product code or an upgrade code.
        Manifests spell one publisher in several ways. Another language is no rival, and one
        ID stands for all languages of another product.
        """
        with closing(sqlite3.connect(":memory:")) as index:
            index.deserialize(self._index)
            # Names can have a part of the version. This finds too many; names_of() decides.
            index.create_function("short", 1, short_name)
            rows = index.execute(
                """
                WITH me AS (SELECT rowid FROM packages WHERE id = ?),
                same_name AS (
                    SELECT DISTINCT package FROM norm_names2 WHERE short(norm_name) IN
                        (SELECT short(norm_name) FROM norm_names2 WHERE package IN me)
                ),
                same_origin AS (
                    SELECT package FROM norm_publishers2 WHERE norm_publisher IN
                        (SELECT norm_publisher FROM norm_publishers2 WHERE package IN me)
                    UNION SELECT package FROM productcodes2 WHERE lower(trim(productcode, '{}')) IN
                        (SELECT lower(trim(productcode, '{}')) FROM productcodes2 WHERE package IN me)
                    UNION SELECT package FROM upgradecodes2 WHERE lower(trim(upgradecode, '{}')) IN
                        (SELECT lower(trim(upgradecode, '{}')) FROM upgradecodes2 WHERE package IN me)
                    UNION SELECT rowid FROM packages WHERE lower(substr(id, 1, instr(id, '.'))) IN
                        (SELECT lower(substr(id, 1, instr(id, '.'))) FROM packages WHERE rowid IN me)
                )
                SELECT id FROM packages
                WHERE rowid IN same_name AND rowid IN same_origin ORDER BY length(id) DESC, id
                """,
                (package_id,),
            ).fetchall()
        my_names = names_of(
            self._find_values(package_id, "norm_names2", "norm_name"),
            _shown(self._find(package_id)[2]),
        )
        mine = set(map(bare_code, self._find_values(package_id, "productcodes2", "productcode")))
        rivals: dict[str, Rival] = {}
        for (name,) in rows:
            product = without_language(name)
            if product == without_language(package_id):
                continue
            versions = _shown(self._find(name)[2])
            names = self._find_values(name, "norm_names2", "norm_name")
            if not have_same_name(package_id, my_names, name, names_of(names, versions)):
                continue
            theirs = set(map(bare_code, self._find_values(name, "productcodes2", "productcode")))
            if not theirs and self._is_msix(name):
                continue
            known = rivals.pop(product, Rival(name, ()))
            rivals[product] = Rival(
                name,
                tuple(dict.fromkeys((*known.versions, *versions))),
                (*known.shared_codes, *sorted(mine & theirs)),
                lists_codes=known.lists_codes and bool(theirs),
            )
        return tuple(rivals.values())

    def _has_only_msix(self, package_id: str) -> bool:
        """Tell whether a package has only MSIX files, which Windows does not list as programs.

        The index does not say it. The ID can, but some such packages have a portable program
        too, which winget itself puts in the list. An old version can be the one that has it.
        """
        if not package_id.lower().endswith((".msix", ".appx")):
            return False
        try:
            return all(
                installer.type in MSIX_TYPES
                for version in self.get_versions(package_id)
                for installer in self._read_package(package_id, version).installers
            )
        except ValueError:
            # A manifest that is not as expected. Another package must not fail for it, and
            # without an answer this one can have programs in the list
            return False


class StoreSource:
    """Reads products of the Microsoft Store from the source that winget uses for it.

    Only products with their own installer (IDs that start with XP) can be packaged. For
    the others Microsoft gives the files and the license only to a signed-in computer or
    administrator, so their installers have the type msstore and no address.
    """

    URL = "https://storeedgefd.dsx.mp.microsoft.com/v9.0/packageManifests"
    # The catalog differs between countries, and the source wants one
    MARKET = "US"
    # A product can have the name of any other, and without versions this one fits them all
    UNKNOWN = Rival(
        "other software (the Microsoft Store does not say which)", (), lists_codes=False
    )

    def __init__(self, session: requests.Session | None = None) -> None:
        """Initialize the client, with an optional session for connection pooling."""
        self.session = session or requests.Session()
        self._get = functools.cache(self._ask)

    def _ask(self, product_id: str) -> dict[str, Any]:
        """Return the manifest of a product, whose only version is the current one."""
        product_id = product_id.upper()
        if STORE_ID.fullmatch(product_id) is None:
            raise ValueError(f"Not an ID of the Microsoft Store: {product_id}")
        url = f"{self.URL}/{product_id}?market={self.MARKET}"
        try:
            # It has never redirected, and nothing but HTTPS to this host protects the answer
            content = fetch(self.session, url, lambda url: False, _MAX_FILE)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == requests.codes.not_found:
                raise ValueError(
                    f"The Microsoft Store has no {product_id} for the market {self.MARKET}"
                ) from e
            raise
        with _reads(f"The Store's answer for {product_id}"):
            try:
                data = json.loads(content)["Data"]
            except ValueError as e:
                # Such as the page of a proxy that asks for a sign-in
                raise ValueError(f"The Store's answer for {product_id} is no JSON: {e}") from e
            if data["PackageIdentifier"] != product_id:
                raise ValueError(f"The Store answered for {data['PackageIdentifier']!r}")
            version = data["Versions"][0]
            # The names and the publisher are in DefaultLocale here
            locale = version["DefaultLocale"]
            for text in (version["PackageVersion"], locale["PackageName"], locale["Publisher"]):
                if not text or not isinstance(text, str):
                    raise ValueError("The Store's answer has no version, name or publisher")
            return {
                **locale,
                "PackageIdentifier": product_id,
                "PackageVersion": version["PackageVersion"],
                "Installers": version["Installers"],
            }

    def get_versions(self, package_id: str) -> list[str]:
        """Return the only version that the Store offers."""
        return [str(self._get(package_id)["PackageVersion"])]

    def get_package(self, package_id: str, version: str | None = None) -> Package:
        """Return a product.

        Args:
            package_id: The product ID, such as XPDP273C0XHQH2
            version: The version that it must have; None for any

        Raises:
            ValueError: If there is no such product, or it has another version
        """
        package = parse_package(self._get(package_id))
        if version not in (None, package.version):
            raise ValueError(f"The Microsoft Store has only version {package.version}")
        return replace(package, versions=(package.version,), rivals=(self.UNKNOWN,))
