"""Tests for the client of winget's source, with the network replaced by a fake session."""

import hashlib
import io
import json
import re
import sqlite3
import struct
import zipfile
import zlib
from contextlib import closing
from typing import Any
from unittest import mock
from urllib.parse import unquote

import pytest
import requests

from winget_packager import source_client
from winget_packager.manifest import Package
from winget_packager.matching import limit_versions
from winget_packager.source_client import StoreSource, WingetSource, _decompress

MANIFEST = f"""
PackageIdentifier: Vendor.App
PackageVersion: %s
PackageName: App
Publisher: Vendor
InstallerType: msi
Installers:
- Architecture: x64
  InstallerUrl: https://example.com/a.msi
  InstallerSha256: {"ab" * 32}
"""


def compress(data: bytes, block_size: int = 32768) -> bytes:
    """Compress as Windows does: each block can refer to the output before it."""
    result = b"\x0a\x51\xe5\xc0\x18\x00\x36\x02" + struct.pack("<QQ", len(data), block_size)
    for start in range(0, len(data), block_size):
        deflater = zlib.compressobj(
            9, zlib.DEFLATED, -15, zdict=data[max(0, start - 32768) : start]
        )
        block = b"CK" + deflater.compress(data[start : start + block_size]) + deflater.flush()
        result += struct.pack("<I", len(block)) + block
    return result


def make_zip(files: dict[str, bytes]) -> bytes:
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return content.getvalue()


TABLES = {
    "norm_names2": "norm_name",
    "norm_publishers2": "norm_publisher",
    "productcodes2": "productcode",
    "upgradecodes2": "upgradecode",
}
ME = ("app", "vendor", "{App_is1}", "{u}")
RIVALS = {
    "Vendor.Beta": ("app(X64)", "vendor"),
    "Vendor.Beta.de": ("app", "vendor", "app_is1"),
    "Vendor.App.fr": ("app", "vendor"),
    "Other.SameCode": ("app", "other", "app_is1"),
    "Other.SameUpgrade": ("app", "other", "x", "{u}"),
    "Other.SameName": ("app", "other", "x", "{x}"),
    # One publisher, spelled in another way
    "vendor.Business": ("app", "vendorspolsro"),
    # Not the first part of an ID
    "Vendors.App": ("app", "vendors"),
    # An MSIX app is not in the list of programs, but these two are more than that: one has a
    # portable program, and the other has had an installer with a product code
    "Vendor.App.MSIX": ("app", "vendor"),
    "Vendor.App.AppX": ("app", "vendor"),
    "Vendor.Kate.AppX": ("app", "vendor"),
    "Vendor.Old.MSIX": ("app", "vendor", "old_code"),
    # Only braces and case are different
    "Third.Braces": ("app", "third", "APP_IS1"),
    "Vendor.Gamma.de": ("app", "vendor"),
    "Vendor.Gamma": ("app", "vendor", "gamma"),
    # A wrong manifest can have the code of other software; the names tell them apart
    "Vendor.OtherName": ("appother", "vendor", "app_is1", "{u}"),
}


class FakeSession:
    """Serves the files of a source."""

    def __init__(
        self,
        path: str = "manifests/v/Vendor/App/{}/16cd",
        manifest: str = MANIFEST,
        entries: str = "",
    ) -> None:
        self.requests: list[str] = []
        self.files: dict[str, bytes] = {}
        self.redirects: dict[str, str] = {}
        listing = "sV: 1.0\nvD:\n"
        for version in ("1.10", "1.9"):
            content = manifest.replace("%s", version).encode()
            self.files[path.format(version)] = content
            digest = hashlib.sha256(content).hexdigest().upper()
            listing += f"- v: {version}\n  rP: {path.format(version)}\n  s256H: {digest}\n"
            listing += "  aMiV: 1.10\n  aMaV: 1.10.1\n" if version == "1.10" else ""
        hashes = {}
        for name in ("Vendor.App", "Vendor.Application", *RIVALS):
            text = entries or listing
            if name.lower().endswith("x") and "Old" not in name:
                text = self.add_msix(name, portable="Kate" in name)
            versions = compress(text.encode())
            hashes[name] = hashlib.sha256(versions).digest()
            path = f"packages/{name}/{hashes[name].hex()[:8]}/versionData.mszyml"
            self.files[path] = versions

        database = sqlite3.connect(":memory:")
        database.execute("CREATE TABLE packages (id, name, latest_version, hash)")
        rows = [("Vendor.App", "App", "1.10", hashes["Vendor.App"])]
        rows += [("Vendor.Application", "App 2", "1", hashes["Vendor.Application"])]
        rows += [(name, "Rival", "5", hashes[name]) for name in RIVALS]
        database.executemany("INSERT INTO packages VALUES (?, ?, ?, ?)", rows)
        for table, column in TABLES.items():
            database.execute(f"CREATE TABLE {table} ({column}, package)")
        for rowid, texts in enumerate((ME, ("app2", "vendor"), *RIVALS.values()), start=1):
            for (table, column), text in zip(TABLES.items(), texts, strict=False):
                insert = f"INSERT INTO {table} ({column}, package) VALUES (?, ?)"  # noqa: S608
                database.execute(insert, (text, rowid))
        database.commit()
        self.files["source2.msix"] = make_zip({"Public/index.db": database.serialize()})
        database.close()

    def add_msix(self, name: str, portable: bool) -> str:
        """Add the manifest of a package with an MSIX file, and return its list of versions."""
        manifest = MANIFEST.replace("Vendor.App", name).replace("%s", "5")
        manifest = manifest.replace("InstallerType: msi\n", "")
        installer = manifest[manifest.index("- Architecture") :]
        manifest = manifest.replace(installer, "")
        for kind in ("msix", "portable") if portable else ("msix",):
            manifest += f"{installer}  InstallerType: {kind}\n"
        self.files[f"manifests/{name}/5"] = manifest.encode()
        digest = hashlib.sha256(manifest.encode()).hexdigest()
        return f"sV: 1.0\nvD:\n- v: 5\n  rP: manifests/{name}/5\n  s256H: {digest}\n"

    def get(self, url: str, **options: Any) -> requests.Response:
        # What else the shared download asks for is a matter of its own tests
        expected = {"stream": True, "allow_redirects": False, "timeout": 60}
        assert expected.items() <= options.items()
        path = url.removeprefix("https://cdn.winget.microsoft.com/cache/")
        self.requests.append(path)
        path = unquote(path)
        response = requests.Response()
        response.status_code = 200 if path in self.files else 404
        response.raw = io.BytesIO(self.files.get(path, b""))
        if path in self.redirects:
            response.status_code = 302
            response.headers["location"] = self.redirects[path]
        return response


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


def make_source(session: FakeSession) -> WingetSource:
    return WingetSource(session)  # type: ignore[arg-type]


def test_the_latest_version_is_the_default(session: FakeSession) -> None:
    package = make_source(session).get_package("vendor.APP")
    assert (package.id, package.version) == ("Vendor.App", "1.10")


def test_another_version_and_the_index_is_read_once(session: FakeSession) -> None:
    source = make_source(session)
    assert source.get_package("Vendor.App", "1.9").version == "1.9"
    assert source.get_versions("Vendor.App") == ["1.10", "1.9"]
    assert source.get_package("Vendor.App").version == "1.10"
    # The index, two manifests, the lists of versions of this package and of its rivals, and the
    # manifests of the three that can have only MSIX files. Nothing is asked for twice.
    lists = [path for path in session.requests if path.endswith(".mszyml")]
    assert len(session.requests) == 1 + 2 + len(lists) + 3
    assert len(set(session.requests)) == len(session.requests)
    with pytest.raises(ValueError, match="no package"):
        source.get_versions("Another.App")
    assert session.requests.count("source2.msix") == 1


def test_what_a_package_can_be_mistaken_for(session: FakeSession) -> None:
    package = make_source(session).get_package("Vendor.App")
    assert package.versions == ("1.10", "1.10.1", "1.9")
    # One ID for all languages of another product, and no other language of this one
    names = ["Other.SameUpgrade", "Vendor.Beta", "Other.SameCode"]
    names += [
        "vendor.Business",
        "Vendor.Kate.AppX",
        "Vendor.Old.MSIX",
        "Third.Braces",
        "Vendor.Gamma",
    ]
    assert sorted(rival.id for rival in package.rivals) == sorted(names)
    assert {rival.versions for rival in package.rivals} == {package.versions, ("5",)}
    codes = {rival.id: rival.shared_codes for rival in package.rivals}
    assert codes == {
        "Other.SameUpgrade": (),
        "Vendor.Beta": ("app_is1",),
        "Other.SameCode": ("app_is1",),
        "vendor.Business": (),
        "Vendor.Kate.AppX": (),
        "Vendor.Old.MSIX": (),
        "Third.Braces": ("app_is1",),
        "Vendor.Gamma": (),
    }
    unknown = {rival.id for rival in package.rivals if not rival.lists_codes}
    # Of two languages of the beta, and of gamma, one has none
    assert unknown == {"vendor.Business", "Vendor.Kate.AppX", "Vendor.Beta", "Vendor.Gamma"}


@pytest.mark.parametrize("package_id", ["Vendor.App.1", "Vendor.Thing"])
@pytest.mark.parametrize(
    ("mine", "theirs", "found"),
    [
        # The version is 1.10, and winget can leave a part of it in a name
        ("app110", "app", True),
        ("app", "app11", True),
        ("app110", "app1", True),
        ("app110", "app110", True),
        # These numbers are of the names
        ("app9", "app", False),
        ("app", "app9", False),
        ("app110", "app9", False),
    ],
)
def test_names_with_a_part_of_a_version(
    mine: str, theirs: str, found: bool, package_id: str
) -> None:
    session = FakeSession()
    name = "UPDATE norm_names2 SET norm_name = ? WHERE package = (SELECT rowid FROM packages WHERE id = ?)"
    source = change_index(
        session,
        ("DELETE FROM packages WHERE id NOT IN ('Vendor.App', 'Vendor.Gamma')", ()),
        (name, (mine, "Vendor.App")),
        (name, (theirs, "Vendor.Gamma")),
        ("UPDATE packages SET id = ? WHERE id = 'Vendor.App'", (package_id,)),
    )
    for path in list(session.files):
        session.files[path.replace("/Vendor.App/", f"/{package_id}/")] = session.files[path]
    assert [rival.id for rival in source._find_rivals(package_id)] == ["Vendor.Gamma"] * found


def change_index(session: FakeSession, *statements: tuple[str, tuple[str, ...]]) -> WingetSource:
    """Return a source whose index was changed by SQL statements with their values."""
    source = make_source(session)
    index = zipfile.ZipFile(io.BytesIO(session.files["source2.msix"])).read("Public/index.db")
    with closing(sqlite3.connect(":memory:")) as database:
        database.deserialize(index)
        for statement, values in statements:
            database.execute(statement, values)
        database.commit()
        source.__dict__["_index"] = database.serialize()
    return source


@pytest.mark.parametrize(
    ("other", "found"),
    [("acme!tools.Gamma", True), ("AcmeTools.Gamma", False), ("Acme!Toolset.Gamma", False)],
)
def test_the_publisher_in_an_id_is_compared_as_it_is(other: str, found: bool) -> None:
    session = FakeSession()
    renamed = {"Vendor.App": "Acme!Tools.App", "Vendor.Gamma": other}
    rename = "UPDATE packages SET id = ? WHERE id = ?"
    source = change_index(
        session,
        ("DELETE FROM packages WHERE id NOT IN ('Vendor.App', 'Vendor.Gamma')", ()),
        ("UPDATE norm_publishers2 SET norm_publisher = 'p' || package", ()),
        *((rename, (new, old)) for old, new in renamed.items()),
    )
    for old, new in renamed.items():
        for path in list(session.files):
            session.files[path.replace(f"/{old}/", f"/{new}/")] = session.files[path]
    assert [rival.id for rival in source._find_rivals("Acme!Tools.App")] == [other] * found


def test_a_rival_has_the_versions_of_all_its_languages(session: FakeSession) -> None:
    source = make_source(session)
    found, latest, entries = source._find("Vendor.Beta.de")
    old = [{**entries[0], "v": "0.5"}]
    find = source._find
    source._find = lambda name: (found, latest, old) if name == found else find(name)  # type: ignore[assignment]
    beta = next(r for r in source._find_rivals("Vendor.App") if r.id == "Vendor.Beta")
    assert set(beta.versions) == {"0.5", "1.10", "1.10.1", "1.9"}


def test_a_manifest_that_is_not_as_expected_makes_a_rival(
    session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is of another package, so it must not stop this one, but it says nothing either."""
    source = make_source(session)
    assert "Vendor.App.AppX" not in {rival.id for rival in source.get_package("Vendor.App").rivals}
    parse = source_client.parse_package

    def parse_package(manifest: dict[str, Any]) -> Package:
        if manifest["PackageIdentifier"] == "Vendor.App.AppX":
            manifest = {**manifest, "Agreements": [{"Agreement": "a\x07b"}]}
        return parse(manifest)

    monkeypatch.setattr(source_client, "parse_package", parse_package)
    source = make_source(session)
    assert "Vendor.App.AppX" in {rival.id for rival in source.get_package("Vendor.App").rivals}


def test_an_old_portable_version_makes_an_msix_package_a_rival(session: FakeSession) -> None:
    source = make_source(session)
    # Its latest version has only an MSIX file, as Vendor.App.AppX, and the one before not
    path = next(p for p in session.files if p.startswith("packages/Vendor.App.AppX/"))
    kate = next(p for p in session.files if p.startswith("packages/Vendor.Kate.AppX/"))
    listing = _decompress(session.files[path]) + _decompress(session.files[kate]).split(b"vD:\n")[1]
    older = session.files["manifests/Vendor.Kate.AppX/5"].replace(b"Kate", b"App")
    listing = listing.replace(
        b"v: 5\n  rP: manifests/Vendor.Kate.AppX/5", b"v: 4\n  rP: manifests/a/4"
    )
    older = older.replace(b"PackageVersion: 5", b"PackageVersion: 4")
    digest = hashlib.sha256(session.files["manifests/Vendor.Kate.AppX/5"]).hexdigest().encode()
    listing = listing.replace(digest, hashlib.sha256(older).hexdigest().encode())
    session.files["manifests/a/4"] = older
    entries = source_client._read_yaml(listing)["vD"]
    assert [entry["v"] for entry in entries] == ["5", "4"]
    find = source._find
    source._find = lambda name: (  # type: ignore[assignment]
        (name, "5", entries) if name == "Vendor.App.AppX" else find(name)
    )
    ids = {rival.id for rival in source._find_rivals("Vendor.App")}
    assert "Vendor.App.AppX" in ids
    assert "Vendor.App.MSIX" not in ids


def test_what_the_index_has_about_all_versions(session: FakeSession) -> None:
    package = make_source(session).get_package("Vendor.App")
    known = (package.known_names, package.known_publishers, package.known_codes)
    assert known == (("app",), ("vendor",), ("{App_is1}",))


def test_a_version_can_have_a_space() -> None:
    session = FakeSession("manifests/v/Vendor/App/{} (55624)/16cd")
    assert make_source(session).get_package("Vendor.App").version == "1.10"
    assert "manifests/v/Vendor/App/1.10%20%2855624%29/16cd" in session.requests


@pytest.mark.parametrize(
    ("package_id", "version", "message"),
    [
        ("Vendor.App", "2.0", "Vendor.App has no version 2.0; the latest is 1.10"),
        (
            "vendor.ap",
            None,
            "ID vendor.ap. Similar IDs: Vendor.App, Vendor.App.fr, Vendor.App.MSIX,"
            " Vendor.App.AppX, Vendor.Application",
        ),
        ("x' OR 1=1 --", None, "ID x' OR 1=1 --"),
    ],
)
def test_what_does_not_exist(
    session: FakeSession, package_id: str, version: str | None, message: str
) -> None:
    with pytest.raises(ValueError, match=f"{re.escape(message)}$"):
        make_source(session).get_package(package_id, version)


@pytest.mark.parametrize("kind", ["packages/", "manifests/"])
def test_a_changed_file_is_refused(session: FakeSession, kind: str) -> None:
    for path in session.files:
        if path.startswith(kind):
            session.files[path] += b" "
    with pytest.raises(ValueError, match=f"does not match its hash: {kind}"):
        make_source(session).get_package("Vendor.App")


@pytest.mark.parametrize(("old", "new"), [("Vendor.App", "Vendor.B"), ("1.10", "1.9")])
def test_a_manifest_must_be_for_the_package_and_version(
    session: FakeSession, old: str, new: str
) -> None:
    source = make_source(session)
    other = (MANIFEST % "1.10").replace(old, new).encode()
    get = source._get

    def get_other(path: str, sha256: str | None = None, **options: Any) -> bytes:
        return other if path.startswith("manifests/") else get(path, sha256, **options)

    source._get = get_other  # type: ignore[method-assign, assignment]
    with pytest.raises(ValueError, match=r"another manifest at manifests/v/Vendor/App/1\.10/16cd"):
        source.get_package("Vendor.App")


@pytest.mark.parametrize(
    "location", ["http://cdn.winget.microsoft.com/cache/x", "https://b.example/x"]
)
def test_the_index_is_not_taken_from_elsewhere(session: FakeSession, location: str) -> None:
    session.redirects["source2.msix"] = location
    with pytest.raises(ValueError, match=f"redirected to {location}"):
        make_source(session).get_versions("Vendor.App")
    assert session.requests == ["source2.msix"]
    session.redirects["source2.msix"] = "/cache/moved.msix"
    session.files["moved.msix"] = session.files["source2.msix"]
    assert make_source(session).get_versions("Vendor.App") == ["1.10", "1.9"]


def test_files_have_a_size_limit(session: FakeSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_client, "_MAX_INDEX", 5000)
    with pytest.raises(ValueError, match="index is larger than 5,000 bytes"):
        make_source(session).get_versions("Vendor.App")
    monkeypatch.setattr(source_client, "_MAX_INDEX", 50)
    with pytest.raises(ValueError, match="download is larger than 50 bytes"):
        make_source(session).get_versions("Vendor.App")


def test_an_unreadable_file_in_the_index_is_reported(session: FakeSession) -> None:
    content = bytearray(session.files["source2.msix"])
    # An unknown compression, in both places that have it
    content[content.index(b"PK\x01\x02") + 10] = content[content.index(b"PK\x03\x04") + 8] = 99
    session.files["source2.msix"] = bytes(content)
    with pytest.raises(ValueError, match="index is not as expected: NotImplementedError"):
        make_source(session).get_versions("Vendor.App")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"no ZIP file", "index is not as expected: BadZipFile"),
        (make_zip({"other": b""}), "index is not as expected: KeyError"),
        (make_zip({"Public/index.db": b"no database" * 99}), "index is not as expected: DatabaseE"),
    ],
)
def test_a_broken_index_is_reported(session: FakeSession, content: bytes, message: str) -> None:
    session.files["source2.msix"] = content
    with pytest.raises(ValueError, match=message):
        make_source(session).get_versions("Vendor.App")


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ("a: [", "manifest of Vendor.App is not as expected: ParserError"),
        ("[" * 5000, "manifest of Vendor.App is not as expected: RecursionError"),
        ("- text", "manifest is not as expected: AttributeError"),
        ("a: &a [x, x]\nb: [*a, *a]", "YAML has an alias"),
        ("a: &a {b: *a}", "YAML has an alias"),
    ],
)
def test_a_broken_manifest_is_reported(manifest: str, message: str) -> None:
    session = FakeSession(manifest=manifest)
    with pytest.raises(ValueError, match=message):
        make_source(session).get_package("Vendor.App")


@pytest.mark.parametrize(
    "entries",
    [
        *("vD: text", "vD: [{v: a}]", "other: x", "vD: [{v: [], rP: a, s256H: a}]"),
        "vD: [{v: a, rP: a, s256H: a, aMiV: []}]",
        'vD: [{v: "1\\e[2J", rP: a, s256H: a}]',
        'vD: [{v: a, rP: a, s256H: a, aMaV: "1\\u202e"}]',
    ],
)
def test_a_broken_list_of_versions_is_reported(entries: str) -> None:
    with pytest.raises(ValueError, match="not as expected"):
        make_source(FakeSession(entries=entries)).get_versions("Vendor.App")


@pytest.mark.parametrize("path", ["manifests/../x", "https://example.com/x", "manifests/a?b"])
def test_an_unexpected_path_is_refused(path: str) -> None:
    with pytest.raises(ValueError, match="unexpected path"):
        make_source(FakeSession(path)).get_package("Vendor.App")


def test_an_http_error_is_reported(session: FakeSession) -> None:
    del session.files["source2.msix"]
    with pytest.raises(requests.HTTPError):
        make_source(session).get_versions("Vendor.App")


def test_blocks_refer_to_earlier_ones() -> None:
    data = bytes(range(256)) * 300
    assert _decompress(compress(data)) == data
    assert len(compress(data)) < 2000  # so later blocks do refer to earlier output


def test_damaged_data_is_refused() -> None:
    data = compress(b"text")
    with pytest.raises(ValueError, match="not compressed as expected"):
        _decompress(data.replace(b"CK", b"XX"))
    for wrong in (data[:24], data + data[24:], data.replace(struct.pack("<Q", 4), bytes(8), 1)):
        with pytest.raises(ValueError, match="does not have the size that it says"):
            _decompress(wrong)
    with pytest.raises(ValueError, match="larger than"):
        _decompress(data.replace(struct.pack("<Q", 4), struct.pack("<Q", 2**40), 1))


def test_a_block_cannot_grow_without_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    data = compress(bytes(10**6), block_size=10**6).replace(
        struct.pack("<Q", 10**6), struct.pack("<Q", 9), 1
    )
    sizes = []
    inflate = zlib.decompressobj

    def watched(*args: Any, **options: Any) -> Any:
        inflater = inflate(*args, **options)

        class Watched:
            def decompress(self, block: bytes, limit: int = 0) -> bytes:
                sizes.append(len(result := inflater.decompress(block, limit)))
                return result

        return Watched()

    monkeypatch.setattr(source_client.zlib, "decompressobj", watched)
    with pytest.raises(ValueError, match="does not have the size"):
        _decompress(data)
    assert sizes == [10]


def make_store(
    status: int = 200, product_id: str = "XP0000000000AB", answer: Any = None, **version: Any
) -> tuple[StoreSource, mock.Mock]:
    """The Store with one product, as its source describes it."""
    installer = {
        "$type": "SparkInstaller",
        "Architecture": "x64",
        "InstallerType": "exe",
        "InstallerUrl": "https://example.com/a.exe",
        "InstallerSha256": "ab" * 32,
        "InstallerSwitches": {"$type": "InstallerSwitch", "Silent": "/q"},
        "ExpectedReturnCodes": [
            {"InstallerReturnCode": 3010, "ReturnResponse": "rebootRequiredToFinish"}
        ],
        "Scope": None,
        "DownloadCommandProhibited": False,
        **version,
    }
    names = {"PackageName": "App", "Publisher": "Vendor", "License": "Terms"}
    product = {"PackageVersion": "1.10", "DefaultLocale": names, "Installers": [installer]}
    data = {"PackageIdentifier": product_id, "Versions": [product]}
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO(json.dumps({"Data": data} if answer is None else answer).encode())
    session = mock.Mock(get=mock.Mock(return_value=response))
    return StoreSource(session), session


def test_a_product_with_its_own_installer() -> None:
    source, session = make_store()
    package = source.get_package("xp0000000000ab")
    assert (package.id, package.version) == ("XP0000000000AB", "1.10")
    assert (package.name, package.publisher, package.license) == ("App", "Vendor", "Terms")
    [installer] = package.installers
    assert (installer.arguments, installer.problem) == ("/q", "")
    assert installer.codes == {3010: "rebootRequiredToFinish"}
    url = "https://storeedgefd.dsx.mp.microsoft.com/v9.0/packageManifests/XP0000000000AB"
    assert source.get_versions("xp0000000000ab") == ["1.10"]
    session.get.assert_called_once()
    assert session.get.call_args.args == (f"{url}?market=US",)


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"InstallerType": "msstore"}, "only to signed-in computers"),
        ({"DownloadCommandProhibited": True}, "does not allow offline downloads"),
    ],
)
def test_products_that_microsoft_does_not_give_out(values: dict[str, Any], problem: str) -> None:
    package = make_store(**values)[0].get_package("XP0000000000AB")
    assert problem in package.installers[0].problem


def test_nothing_tells_what_a_product_can_be_mistaken_for() -> None:
    package = make_store()[0].get_package("XP0000000000AB")
    limits = limit_versions(package, "1.10")
    assert (limits.exact, limits.rivals) == (True, (StoreSource.UNKNOWN.id,))


@pytest.mark.parametrize("host", ["https://storeedgefd.dsx.mp.microsoft.com", "https://b.example"])
def test_the_store_is_not_redirected(host: str) -> None:
    """Nothing but HTTPS to this host protects the answer, so not even it may name another place."""
    source, session = make_store(status=302)
    session.get.return_value.headers["location"] = f"{host}/v9.0/packageManifests/XP0000000000AB"
    with pytest.raises(ValueError, match=f"redirected to {host}/"):
        source.get_package("XP0000000000AB")
    session.get.assert_called_once()


def test_the_store_has_only_the_current_version() -> None:
    source, _ = make_store()
    assert source.get_package("XP0000000000AB", "1.10").version == "1.10"
    with pytest.raises(ValueError, match=r"has only version 1\.10"):
        source.get_package("XP0000000000AB", "1.9")


@pytest.mark.parametrize("product_id", ["7zip.7zip", "../XP000000000", "XP0000000000AB?x"])
def test_only_product_ids_are_asked_for(product_id: str) -> None:
    source, session = make_store()
    with pytest.raises(ValueError, match="Not an ID of the Microsoft Store"):
        source.get_package(product_id)
    session.get.assert_not_called()


def test_a_product_that_the_store_does_not_have() -> None:
    with pytest.raises(ValueError, match="has no XP0000000000AB for the market US"):
        make_store(status=404)[0].get_package("XP0000000000AB")
    with pytest.raises(requests.HTTPError):
        make_store(status=500)[0].get_package("XP0000000000AB")


@pytest.mark.parametrize("content", [b"<html>Sign in</html>", b"\xff\xfe\x00", b""])
def test_a_page_instead_of_an_answer(content: bytes) -> None:
    source, session = make_store()
    session.get.return_value.raw = io.BytesIO(content)
    with pytest.raises(ValueError, match="answer for XP0000000000AB is no JSON"):
        source.get_package("XP0000000000AB")


def test_the_store_must_answer_the_question() -> None:
    source, _ = make_store(product_id="XP0000000000AC")
    with pytest.raises(ValueError, match="answered for 'XP0000000000AC'"):
        source.get_package("XP0000000000AB")


@pytest.mark.parametrize("name", ["PackageVersion", "PackageName", "Publisher"])
@pytest.mark.parametrize("value", [None, "", 1.5])
def test_a_product_needs_a_version_a_name_and_a_publisher(name: str, value: Any) -> None:
    """Without them the scripts would look for a program with no name, or the version None."""
    _, session = make_store()
    response = session.get.return_value
    answer = json.loads(response.raw.read())
    product = answer["Data"]["Versions"][0]
    (product if name in product else product["DefaultLocale"])[name] = value
    response.raw = io.BytesIO(json.dumps(answer).encode())
    with pytest.raises(ValueError, match="answer has no version, name or publisher"):
        StoreSource(session).get_package("XP0000000000AB")


@pytest.mark.parametrize("answer", [[], {"Data": None}, {"Data": {"PackageIdentifier": 1}}, {}])
def test_a_strange_answer_of_the_store_is_reported(answer: Any) -> None:
    with pytest.raises(ValueError, match="Store"):
        make_store(answer=answer)[0].get_package("XP0000000000AB")
