"""Tests for the rules, the metadata and the files of a package."""

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from winget_packager import package_builder
from winget_packager.installer_files import MsixPackage
from winget_packager.manifest import Installer, Package
from winget_packager.msi import MsiProduct
from winget_packager.package_builder import (
    Item,
    Target,
    fetch_item,
    generate_metadata,
    replacing,
    safe_name,
    write_package,
)
from winget_packager.source_client import StoreSource
from winget_packager.versions import Rival

MACHINE, USER = Target(), Target(user=True)
MSIX = MsixPackage("V.App", "3001.1.0.0", "1.1.0.0", "V.App_3001.1.0.0_neutral_~_id", False)
NAME = r"^App(?:"
CODE = "{AAAAAAAA-0000-0000-0000-000000000001}"
# Other packages whose software has the same name
OLDER, NEWER = Rival("V.App.0", ("0.9",)), Rival("V.App.3", ("3.0", "3.4"))
BETA = Rival("V.App.Beta", ("1.11",))
BUILD = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion"


def make_package(name: str = "App", version: str = "1.10") -> Package:
    return Package("V.App", version, name, "Vendor", "MIT", "https://example.com", ())


@pytest.fixture(autouse=True)
def details(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """What the downloaded files say about themselves; set return_value to change it."""
    inspect = mock.Mock(return_value=None)
    monkeypatch.setattr(package_builder, "inspect", inspect)
    return inspect


def make_item(
    folder: Path,
    target: Target = MACHINE,
    kind: str = "wix",
    package: Package | None = None,
    **values: Any,
) -> Item:
    """Fetch an installer of a type, whose download is 1 MB."""
    values = {"arguments": "/quiet", "architecture": "x64", "scope": "machine", **values}
    installer = Installer(
        type=kind, locale="", url="https://example.com/a", sha256="ab" * 32, **values
    )

    def download(url: str, sha256: str, path: Path) -> None:
        assert (url, sha256) == (installer.url, installer.sha256)
        path.write_bytes(bytes(1024**2))

    return fetch_item(package or make_package(), installer, target, folder, download)


def read(folder: Path) -> dict[str, str]:
    """Return every text file of a package."""
    return {
        path.name: path.read_text(encoding="utf-8-sig")
        for path in folder.iterdir()
        if path.suffix in (".ps1", ".json", ".md")
    }


def test_the_file_is_named_after_the_package(tmp_path: Path) -> None:
    item = make_item(tmp_path, package=make_package(version="1.0 (R2), x"), kind="inno")
    assert item.software.file_name.startswith("V.App-1.0__R2___x~")
    assert (tmp_path / item.software.file_name).exists()
    assert make_item(tmp_path, kind="inno").software.file_name == "V.App-1.10.exe"


@pytest.mark.parametrize(
    ("target", "kind", "arguments", "expected"),
    [
        (MACHINE, "wix", "/quiet", "/quiet ALLUSERS=1"),
        (MACHINE, "msi", "/quiet ALLUSERS=2", "/quiet ALLUSERS=2"),
        (MACHINE, "burn", "/quiet", "/quiet"),
        (USER, "wix", "/quiet", "/quiet"),
    ],
)
def test_an_msi_is_for_all_users(
    tmp_path: Path, target: Target, kind: str, arguments: str, expected: str
) -> None:
    item = make_item(tmp_path, target, kind, arguments=arguments)
    assert item.software.installer.arguments == expected


def test_the_version_is_the_one_that_windows_shows(tmp_path: Path, details: mock.Mock) -> None:
    assert make_item(tmp_path).software.version == "1.10"
    assert make_item(tmp_path, display_version="1.10.7").software.version == "1.10.7"
    details.return_value = MSIX
    for target, version in ((MACHINE, "3001.1.0.0"), (USER, "1.1.0.0")):
        software = make_item(tmp_path, target, "msix").software
        assert (software.version, software.identity) == (version, "V.App_id")


def test_the_full_name_of_an_msix_package_is_checked(tmp_path: Path, details: mock.Mock) -> None:
    """It is in a rule for Tanium, and the file can have any text as its resource ID."""
    details.return_value = replace(MSIX, full_name='V.App_1.0.0.0_x64_" exists OR "_id')
    with pytest.raises(ValueError, match="The MSIX package has an unexpected name"):
        make_item(tmp_path, kind="msix")


def test_a_framework_is_refused(tmp_path: Path, details: mock.Mock) -> None:
    framework = MsixPackage("V.F", "1.0.0.0", "1.0.0.0", "V.F_1", True)
    details.return_value = framework
    item = make_item(tmp_path, kind="msix")
    details.return_value = None
    for refused in (item, replace(make_item(tmp_path), first=(item,))):
        with pytest.raises(ValueError, match=r"V\.App is a part of other apps"):
            write_package(tmp_path, refused, MACHINE)


def test_metadata(tmp_path: Path) -> None:
    metadata = generate_metadata(make_item(tmp_path), MACHINE, 10 * 1024**2, "icon.ico").to_dict()
    assert (metadata["vendor"], metadata["productName"]) == ("Vendor", "App")
    assert metadata["productVersion"] == "1.10"
    assert (metadata["diskSpaceMB"], metadata["memoryMB"]) == (30, 512)
    assert metadata["selfService"] == {"name": "App", "icon": "icon.ico"}
    assert metadata["timeoutUnit"] == "seconds"
    for name in ("install", "update", "remove"):
        operation = metadata[f"{name}Operation"]
        assert operation["command"].endswith(f'-File ".\\{name.title()}-V.App.ps1"')
        assert (operation["timeout"], operation["successCodes"]) == (3600, [0])


def test_an_msi_file_knows_better_than_its_manifest(tmp_path: Path, details: mock.Mock) -> None:
    details.return_value = MsiProduct("Node.js", "26.15.1", "Node.js Foundation", "{A}", "{U}")
    package = replace(
        make_package("Node.js (LTS)", "26.15"),
        known_names=("nodejs",),
        known_publishers=("nodejsfoundation",),
    )
    item = make_item(tmp_path, package=package, product_codes=("{a}", "{B}"), display_name="Node")
    software, installer = item.software, item.software.installer
    assert (software.version, software.name_pattern) == ("26.15.1", r"^Node\.js *$")
    assert installer.product_codes == ("{A}", "{a}", "{B}")
    assert (installer.display_publisher, installer.upgrade_codes) == (
        "Node.js Foundation",
        ("{U}",),
    )
    assert item.warnings == ()
    details.return_value = replace(details.return_value, upgrade_code="")
    item = make_item(tmp_path, package=package, upgrade_codes=("{V}",))
    assert item.software.installer.upgrade_codes == ("{V}",)


@pytest.mark.parametrize(
    ("shown", "rivals", "expected"),
    [
        (("App", "Vendor Inc."), (), ()),
        # The package is App Enterprise, and winget has another one that is App
        (("App Pro", "Vendor"), (), ("other software named 'App Pro' (winget has another name",)),
        (("App", "Reseller"), (), ("other software named 'App' (winget has another name",)),
        (("App Pro", "Vendor"), (Rival("Any", ()),), ("Any", "other software named 'App Pro' (")),
        (("App Pro", "Vendor"), (Rival("Any", (), lists_codes=False),), ("Any",)),
    ],
)
def test_the_rivals_are_those_of_the_name_in_the_msi_file(
    tmp_path: Path,
    details: mock.Mock,
    shown: tuple[str, str],
    rivals: tuple[Rival, ...],
    expected: tuple[str, ...],
) -> None:
    details.return_value = MsiProduct(shown[0], "1.10", shown[1], CODE, "")
    package = replace(
        make_package("App Enterprise"),
        known_names=("app(X64)",),
        known_publishers=("vendor",),
        rivals=rivals,
    )
    limits = make_item(tmp_path, package=package).software.limits
    assert limits.exact is bool(expected)
    found = [rival.startswith(text) for rival, text in zip(limits.rivals, expected, strict=True)]
    assert all(found)


@pytest.mark.parametrize(
    ("values", "warning"),
    [
        ({"name": "App (LTS)"}, "scripts and rules do not find the software"),
        ({"rivals": (NEWER,)}, "Only software before version 3 belongs to this package, and an"),
        ({"rivals": (NEWER,), "id": "V.App.1", "display_name": "App 1.10"}, ""),
        ({"rivals": (NEWER,), "id": "V.App.1"}, "from version 1 to before 2 belongs to this"),
        ({"rivals": (OLDER,)}, "Only software from version 1 belongs to this package"),
        (
            {"rivals": (BETA,)},
            "mistaken for V.App.Beta. Neither the name nor the version tells them apart",
        ),
        (
            {"rivals": (BETA,), "product_codes": ("A_is1",)},
            "scripts update and remove only the copy that the install script has",
        ),
        (
            {"rivals": (BETA,), "product_codes": (CODE,)},
            "only versions with a product code that is known to be of this package alone and the copy that",
        ),
        ({"rivals": (replace(BETA, versions=("1.10",)),)}, "The scripts update and remove nothing"),
        ({"name": "App (LTS)", "display_name": "App"}, ""),
        ({"name": "App (x64)"}, ""),
        ({"name": "App (en-US)"}, ""),
        ({"scope": ""}, "works for the whole computer"),
        (
            {"arguments": "/q EULA_ACCEPT=YES"},
            "seem to accept terms for you: EULA_ACCEPT=YES. Read",
        ),
        ({"arguments": "/IAcceptTheLicence"}, "accept terms for you: /IAcceptTheLicence."),
        ({"upgrade_arguments": "/agree"}, "accept terms for you: /agree."),
        ({"arguments": "/q -accept"}, "accept terms for you: -accept."),
        ({"arguments": "/q /norestart"}, ""),
        ({"elevation": "elevatesSelf"}, ""),
        ({"elevation": "elevatesSelf", "target": USER}, "can ask for administrator rights"),
        ({"scope": "", "target": USER}, "does not say that this installer works for one user"),
        ({"scope": "user", "target": USER}, ""),
    ],
)
def test_warnings(tmp_path: Path, values: dict[str, Any], warning: str) -> None:
    values = dict(values)
    package, target = make_package(values.pop("name", "App")), values.pop("target", MACHINE)
    package = replace(package, id=values.pop("id", "V.App"), rivals=values.pop("rivals", ()))
    item = make_item(tmp_path, target, "inno", package, **values)
    assert len(item.warnings) == bool(warning)
    assert warning in "".join(item.warnings)
    write_package(tmp_path, item, target)
    assert ("**Check this:**" in read(tmp_path)["README.md"]) is bool(warning)


def test_a_target_that_is_too_old_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"V\.App needs Windows build 19041, not 17763"):
        make_item(tmp_path, Target(os_build="17763"), minimum_build=19041)
    assert list(tmp_path.iterdir()) == []
    make_item(tmp_path, Target(os_build="19041"), minimum_build=19041)


@pytest.mark.parametrize(
    ("installer", "excluded", "computers"),
    [
        ("x64", (), "x64"),
        ("arm64", (), "ARM64"),
        ("x86", (), "x86, x64, ARM64"),
        ("neutral", ("arm64",), "x86, x64"),
    ],
)
def test_the_architecture_is_that_of_the_computer(
    tmp_path: Path, installer: str, excluded: tuple[str, ...], computers: str
) -> None:
    item = make_item(tmp_path, architecture=installer, unsupported_architectures=excluded)
    target = Target("arm64" if installer == "arm64" else "x64")
    assert generate_metadata(item, target, 1).architecture == computers


def test_the_target_is_always_one_of_the_computers(tmp_path: Path) -> None:
    for installer, computers in (("x64", "x64, ARM64"), ("x86", "x86, x64, ARM64")):
        item = make_item(tmp_path, Target("arm64"), architecture=installer)
        assert generate_metadata(item, Target("arm64"), 1).architecture == computers


def test_a_bundle_is_only_for_the_architecture_that_was_looked_at(
    tmp_path: Path, details: mock.Mock
) -> None:
    """For another one it can have no app, or one with another version."""
    for target, computers in (("x64", "x64"), ("arm64", "ARM64"), ("x86", "x86")):
        details.return_value = MSIX
        item = make_item(tmp_path, Target(target), "msix", architecture="neutral")
        assert generate_metadata(item, Target(target), 1).architecture == computers
        details.return_value = replace(MSIX, full_name="V.App_3001.1.0.0_neutral__id")
        item = make_item(tmp_path, Target(target), "msix", architecture="neutral")
        assert generate_metadata(item, Target(target), 1).architecture == "x86, x64, ARM64"


@pytest.mark.parametrize(
    ("target", "kind", "types"),
    [
        (MACHINE, "wix", '"64-bit HKLM"'),
        (MACHINE, "inno", '"64-bit HKLM" or "32-bit HKLM"'),
        (USER, "inno", '"Active User"'),
    ],
)
def test_rules(tmp_path: Path, target: Target, kind: str, types: str) -> None:
    metadata = generate_metadata(make_item(tmp_path, target, kind), target, 1).to_dict()
    requirements, update, verification = (
        metadata[name] for name in ("requirements", "updateDetection", "installVerification")
    )
    assert requirements.startswith(f'Installed Application Name does not match regex "{NAME}')
    assert requirements.endswith(f'" where Type is {types}')
    assert update.startswith(
        f'Installed Application Version is less than "1.10" where Name matches regex "{NAME}'
    )
    assert verification.startswith(
        'Installed Application Version is greater than or equal to "1.10" where Name matches'
    )
    assert update.endswith(f'" and Type is {types}')
    assert verification.endswith(f'" and Type is {types}')


def test_the_rules_have_the_limits_of_the_versions(tmp_path: Path) -> None:
    package = replace(make_package(), versions=("1.10",), rivals=(OLDER, NEWER))
    item = make_item(tmp_path, kind="wix", package=package)
    metadata = generate_metadata(item, Target(os_build="22631"), 1)
    which = f'where Name matches regex "{item.software.name_pattern}" and Type is "64-bit HKLM"'
    version = "Installed Application Version is"
    os_build = rf'Registry Data "{BUILD}\CurrentBuild" is greater than or equal to "22631"'
    assert metadata.install_requirements == (
        f'(Installed Application Name does not match regex "{item.software.name_pattern}" where'
        f' Type is "64-bit HKLM" OR {version} less than "1" {which}'
        f' OR {version} greater than or equal to "3" {which}) AND {os_build}'
    )
    assert metadata.update_detection == (
        f'{version} less than "1.10" {which} AND {version} greater than or equal to "1" {which}'
        f" AND {os_build}"
    )
    assert metadata.install_verification == (
        f'{version} greater than or equal to "1.10" {which} AND {version} less than "3" {which}'
    )


def test_the_readme_says_what_belongs_to_the_package(tmp_path: Path) -> None:
    package = replace(make_package(), versions=("1.10",), rivals=(OLDER, NEWER))
    write_package(tmp_path, make_item(tmp_path, package=package), MACHINE)
    readme = read(tmp_path)["README.md"]
    assert "Only software from version 1 to before 3 belongs to this package." in readme
    assert "can refuse" not in readme
    package = replace(package, rivals=(BETA,))
    write_package(tmp_path, make_item(tmp_path, package=package), MACHINE)
    files = read(tmp_path)
    assert "belongs to this package. Other versions" not in files["README.md"]
    assert "This can be mistaken for `V.App.Beta`.\nNeither the name" in files["README.md"]
    assert "`Rivals = @()` in every script of this package" in files["README.md"]
    assert "**Undo this before one of the other packages is\n  installed" in files["README.md"]
    assert "remove only the copy that the install script has recorded.\n" in files["README.md"]
    assert r"below `SOFTWARE\WingetPackager\Installed` in the registry" in files["README.md"]
    same = replace(package, rivals=(replace(BETA, versions=("1.10",)),))
    write_package(tmp_path, make_item(tmp_path, package=same), MACHINE)
    assert "scripts update and remove nothing.\n" in read(tmp_path)["README.md"]
    assert "The record is" not in read(tmp_path)["README.md"]
    write_package(tmp_path, make_item(tmp_path, package=package, product_codes=(CODE,)), MACHINE)
    assert "update and remove only versions with a product code" in read(tmp_path)["README.md"]
    assert "    Rivals = @('V.App.Beta')\n" in files["Remove-V.App.ps1"]


def test_a_name_with_the_series_needs_no_version_to_be_missing(tmp_path: Path) -> None:
    """Hidden parts of .NET have the name of the runtime and versions such as 64.136."""
    package = replace(make_package(version="8.0.34"), id="V.App.8")
    item = make_item(tmp_path, kind="burn", package=package, display_name="App - 8.0.34 (x64)")
    metadata = generate_metadata(item, MACHINE, 1)
    assert "Version" not in str(metadata.install_requirements)
    assert 'Version is less than "9"' in str(metadata.install_verification)
    assert 'Version is greater than or equal to "8"' in str(metadata.update_detection)
    write_package(tmp_path, item, MACHINE)
    assert "Windows also lists hidden parts of this installer" in read(tmp_path)["README.md"]


@pytest.mark.parametrize("version", ['1.0" OR "', "\u0661"])
def test_a_version_cannot_change_a_rule(tmp_path: Path, version: str) -> None:
    with pytest.raises(ValueError, match="unexpected version in Windows' list"):
        make_item(tmp_path, display_version=version)


def test_an_unknown_version_is_refused_after_a_look_into_the_file(
    tmp_path: Path, details: mock.Mock
) -> None:
    package = make_package(version="Unknown")
    details.return_value = MsiProduct("App", "1.2.3", "Vendor", CODE, "")
    assert make_item(tmp_path, package=package).software.version == "1.2.3"
    details.return_value = MsiProduct("App", "unknown", "Vendor", CODE, "")
    with pytest.raises(ValueError, match=r"version of V\.App is unknown, so no rule can"):
        make_item(tmp_path, package=package)
    details.return_value = None
    with pytest.raises(ValueError, match=r"version of V\.App is unknown"):
        make_item(tmp_path, kind="inno", display_version="Unknown")


def test_a_series_that_nothing_shows_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"V\.App\.7 is for the series 7, but Windows lists it"):
        make_item(tmp_path, package=replace(make_package(), id="V.App.7"))


def test_windows_requirements(tmp_path: Path) -> None:
    item = make_item(tmp_path, minimum_build=19041)
    metadata = generate_metadata(item, MACHINE, 1).to_dict()
    lowest = rf'Registry Data "{BUILD}\CurrentBuild" is greater than or equal to'
    assert metadata["requirements"].endswith(f' AND {lowest} "19041"')
    assert metadata["osRequirements"]["build"] == "19041"

    target = Target(os_edition_id="Enterprise", os_product_name="Windows 10 Pro", os_build="22631")
    metadata = generate_metadata(item, target, 1).to_dict()
    # Tanium applies the installation requirements only to installations
    conditions = metadata["requirements"].split(" AND ")[1:]
    assert len(conditions) == 3
    assert metadata["updateDetection"].endswith(" AND ".join(["", *conditions]))
    assert "Registry" not in metadata["installVerification"]
    assert metadata["osRequirements"] == {
        "editionId": "Enterprise",
        "productName": "Windows 10 Pro",
        "build": "22631",
    }
    assert metadata["requirements"].endswith(
        rf' AND {lowest} "22631" AND Registry Data "{BUILD}\EditionID" is equal to "Enterprise"'
        rf' AND Registry Data "{BUILD}\ProductName" is equal to "Windows 10 Pro"'
    )
    assert generate_metadata(make_item(tmp_path), MACHINE, 1).os_build is None


def test_rules_for_an_msix_package(tmp_path: Path, details: mock.Mock) -> None:
    details.return_value = MSIX
    package = make_package('App "X"')
    metadata = generate_metadata(make_item(tmp_path, kind="msix", package=package), MACHINE, 1)
    which = r'where Name matches regex "^(?:V\.App|App .X.)$" and Type is "MSIX/APPX"'
    installed = "Installed Application Version is"
    assert metadata.update_detection == f'{installed} less than "1.1.0.0" {which}'
    path = r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Appx\AppxAllUserStore\Applications"
    assert metadata.install_verification == (
        f'{installed} greater than or equal to "1.1.0.0" {which}'
        rf' OR Registry Path "{path}\V.App_3001.1.0.0_neutral_~_id" exists'
    )
    metadata = generate_metadata(make_item(tmp_path, USER, "msix"), USER, 1)
    assert "Registry Path" not in str(metadata.install_verification)


def test_the_package_is_complete(tmp_path: Path) -> None:
    write_package(tmp_path, make_item(tmp_path), MACHINE)
    files = read(tmp_path)
    assert set(files) == {
        "Install-V.App.ps1",
        "Update-V.App.ps1",
        "Remove-V.App.ps1",
        "tanium-deploy-metadata.json",
        "README.md",
    }
    only_update = 'throw "$($Main.Name)$($Main.Range) is not installed. '
    assert only_update not in files["Install-V.App.ps1"]
    assert only_update in files["Update-V.App.ps1"]
    for name in ("Install", "Update", "Remove"):
        assert f'"{name}-V.App.log"' in files[f"{name}-V.App.ps1"]
        assert "$UserScope = $false" in files[f"{name}-V.App.ps1"]
    assert json.loads(files["tanium-deploy-metadata.json"])["diskSpaceMB"] == 3
    readme = files["README.md"]
    assert "They run as SYSTEM." in readme
    assert f"- **SHA-256**: `{'ab' * 32}`" in readme
    assert readme.count(NAME) == 1
    assert 'regex "NAME" where Type' in readme
    assert "removes every version of this architecture. When only one for another" in readme
    write_package(tmp_path, make_item(tmp_path, kind="inno"), MACHINE)
    assert "removes every version. The logs" in read(tmp_path)["README.md"]


def test_a_package_for_one_user(tmp_path: Path) -> None:
    write_package(tmp_path, make_item(tmp_path, USER, "inno", scope="user"), USER)
    files = read(tmp_path)
    assert "$UserScope = $true" in files["Remove-V.App.ps1"]
    assert "run as the **active user**" in files["README.md"]
    assert "refuse to run as SYSTEM" in files["README.md"]
    assert "The logs are in\nthe user's `TEMP` folder" in files["README.md"]


def test_an_installer_that_cannot_update(tmp_path: Path) -> None:
    write_package(tmp_path, make_item(tmp_path, upgrade_behavior="deny"), MACHINE)
    files = read(tmp_path)
    assert "Update-V.App.ps1" not in files
    metadata = json.loads(files["tanium-deploy-metadata.json"])
    assert "updateOperation" not in metadata
    assert metadata["updateDetection"] is None
    assert "**Update**: none" in files["README.md"]
    assert "Update detection" not in files["README.md"]


def test_the_readme_says_when_an_update_removes_the_older_version(tmp_path: Path) -> None:
    for behavior, is_said in (("install", False), ("uninstallPrevious", True)):
        write_package(tmp_path, make_item(tmp_path, upgrade_behavior=behavior), MACHINE)
        assert ("Then run the install operation" in read(tmp_path)["README.md"]) is is_said


def test_the_readme_says_what_the_rules_cannot_do(tmp_path: Path, details: mock.Mock) -> None:
    package = replace(make_package(), agreements=("Terms: https://x",))
    write_package(
        tmp_path, make_item(tmp_path, display_publisher="Other", package=package), MACHINE
    )
    readme = read(tmp_path)["README.md"]
    assert "also the publisher Other or Vendor, or a\nproduct code (a GUID)" in readme
    assert "- **Agreement**: Terms: `https://x`\n- **Installer**" in readme

    details.return_value = MSIX
    write_package(tmp_path, make_item(tmp_path, kind="msix", scope=""), MACHINE)
    readme = read(tmp_path)["README.md"]
    assert "The scripts look for the MSIX package `V.App_id`." in readme
    assert "Each user gets it at the next sign-in" in readme


def test_the_name_in_an_msi_file_cannot_format_the_readme(
    tmp_path: Path, details: mock.Mock
) -> None:
    details.return_value = MsiProduct("App` **x**", "1.10", "Vendor", CODE, "")
    write_package(tmp_path, make_item(tmp_path), MACHINE)
    name = "other software named 'App` **x**' (winget has another name for this one)"
    assert f"This can be mistaken for `` {name} ``." in read(tmp_path)["README.md"]


def test_text_cannot_format_the_readme(tmp_path: Path) -> None:
    package = make_package("<img> [a](b) `c` ``d", "1.0_1 #2~")
    write_package(tmp_path, make_item(tmp_path, package=package, kind="inno"), MACHINE)
    readme = read(tmp_path)["README.md"]
    assert r"# \<img\> \[a\](b) \`c\` \`\`d 1.0\_1 \#2\~" in readme
    # As code, between more backticks than there are in the text
    assert "stands for ``` ^<img> +\\[a\\]" in readme


@pytest.mark.parametrize(
    "address", ["https://example.com/a_b", "HTTP://x", "www.example.com", "me@example.com"]
)
def test_an_address_is_no_link_in_the_readme(tmp_path: Path, address: str) -> None:
    package = replace(make_package(f"App {address} *x*"), homepage=address)
    write_package(tmp_path, make_item(tmp_path, package=package, kind="inno"), MACHINE)
    readme = read(tmp_path)["README.md"]
    assert rf"# App `{address}` \*x\* 1.10" in readme
    assert f"- **Homepage**: `{address}`\n" in readme


def make_old(folder: Path) -> None:
    """Fill a folder with what every package has."""
    for name in ("tanium-deploy-metadata.json", "README.md", "Remove-V.App.ps1"):
        (folder / name).write_text("good")


def test_a_new_package_takes_the_place_of_the_old_one(tmp_path: Path) -> None:
    folder = tmp_path / "packages" / "app"
    for version in ("1", "2"):
        with replacing(folder) as new:
            assert new.parent == folder.parent
            write_package(new, make_item(new), MACHINE)
            (new / version).touch()
    assert not (folder / "1").exists()
    assert (folder / "2").exists()
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.parametrize("error", [ValueError("no file"), KeyboardInterrupt()])
def test_a_failed_build_changes_nothing(tmp_path: Path, error: BaseException) -> None:
    folder = tmp_path / "app"
    with pytest.raises(type(error)), replacing(folder):
        raise error
    assert list(tmp_path.iterdir()) == []
    with replacing(folder) as new:
        make_old(new)
    with pytest.raises(type(error)), replacing(folder) as new:
        (new / "tanium-deploy-metadata.json").touch()
        raise error
    assert list(tmp_path.iterdir()) == [folder]
    assert (folder / "tanium-deploy-metadata.json").read_text() == "good"


def test_an_interrupted_swap_gives_the_old_package_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "app"
    with replacing(folder) as new:
        make_old(new)
    rename = Path.rename

    def fail_once(path: Path, target: Path) -> Path:
        if target == folder:
            monkeypatch.setattr(Path, "rename", rename)
            raise OSError("in use")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_once)
    with pytest.raises(OSError, match="in use"), replacing(folder):
        pass
    assert list(tmp_path.iterdir()) == [folder]
    assert (folder / "tanium-deploy-metadata.json").read_text() == "good"


def test_only_a_package_is_replaced(tmp_path: Path) -> None:
    folder = tmp_path / "app"
    folder.mkdir()
    (folder / "notes.txt").touch()
    with pytest.raises(ValueError, match="not a package, so it is not replaced"), replacing(folder):
        pass
    # A copy of one file does not make it one
    (folder / "tanium-deploy-metadata.json").touch()
    with pytest.raises(ValueError, match="not a package, so it is not replaced"), replacing(folder):
        pass
    assert len(list(folder.iterdir())) == 2
    for path in folder.iterdir():
        path.unlink()
    with replacing(folder) as new:
        (new / "a").touch()
    assert (folder / "a").exists()


@pytest.mark.parametrize("before", ["nothing", "an empty folder", "a package"])
def test_a_folder_that_changes_during_the_build_is_kept(tmp_path: Path, before: str) -> None:
    folder = tmp_path / "app"
    if before != "nothing":
        folder.mkdir()
    if before == "a package":
        make_old(folder)
    with pytest.raises(ValueError, match="has changed during the build"), replacing(folder) as new:
        (new / "a").touch()
        folder.mkdir(exist_ok=True)
        (folder / "notes.txt").write_text("mine")
    assert list(tmp_path.iterdir()) == [folder]
    assert (folder / "notes.txt").read_text() == "mine"
    assert not (folder / "a").exists()


def test_the_old_package_is_never_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Somebody else puts another folder in its place between the two steps."""
    folder = tmp_path / "app"
    folder.mkdir()
    make_old(folder)
    rename = Path.rename

    def interfere(path: Path, target: Path) -> Path:
        if target == folder:
            folder.mkdir()
            (folder / "theirs").touch()
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", interfere)
    is_moved = pytest.raises(ValueError, match=r"What was in .*app is now in ")
    with is_moved as caught, replacing(folder):
        pass
    (old,) = (path for path in tmp_path.iterdir() if path != folder)
    assert str(old) in str(caught.value)
    assert (old / "README.md").read_text() == "good"
    assert [path.name for path in folder.iterdir()] == ["theirs"]


def test_a_link_or_a_file_is_not_replaced(tmp_path: Path) -> None:
    package, link, broken, file = (tmp_path / name for name in ("app", "link", "broken", "file"))
    with replacing(package) as new:
        make_old(new)
    link.symlink_to(package)
    broken.symlink_to(tmp_path / "nowhere")
    file.touch()
    for path in (link, broken, file):
        with pytest.raises(ValueError, match=f"link or a file.*{path.name}$"), replacing(path):
            pass
    assert sorted(tmp_path.iterdir()) == sorted([package, link, broken, file])
    assert link.is_symlink()
    assert (package / "tanium-deploy-metadata.json").read_text() == "good"


def test_a_junction_is_not_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows has another kind of link to a folder, which only Python on Windows can see."""
    folder = tmp_path / "app"
    with replacing(folder) as new:
        make_old(new)
    monkeypatch.setattr(Path, "is_junction", lambda path: path == folder)
    with pytest.raises(ValueError, match="link or a file"), replacing(folder):
        pass


def test_what_the_package_needs(tmp_path: Path) -> None:
    runtime = replace(
        make_package("Run[time]"), license="Terms", id="V.Run", agreements=("Read [this]",)
    )
    needed = make_item(
        tmp_path, package=runtime, kind="burn", architecture="x64", minimum_build=22000
    )
    framework = replace(needed.software, file_name="framework.appx", package=make_package("Frame"))
    item = make_item(tmp_path, architecture="x86", minimum_build=17763)
    computers = "x86, x64, ARM64"
    assert generate_metadata(item, MACHINE, 1).architecture == computers
    alone = make_item(tmp_path, architecture="x86", unsupported_architectures=("arm64",))
    framework = replace(framework, installer=alone.software.installer)
    item = replace(item, separate=("1-V.One", "2-V.Two"))
    item = item.with_frameworks((replace(alone, software=framework),))
    assert generate_metadata(item, MACHINE, 1).architecture == "x86, x64"
    item = replace(item, first=(needed, needed))
    (tmp_path / "dependencies").mkdir()
    write_package(tmp_path, item, MACHINE)
    files = read(tmp_path)
    metadata = json.loads(files["tanium-deploy-metadata.json"])
    # What the whole package needs
    assert metadata["architecture"] == "x64"
    assert metadata["osRequirements"]["build"] == "22000"
    assert '"22000"' in metadata["requirements"]
    timeouts = [metadata[f"{name}Operation"]["timeout"] for name in ("install", "update", "remove")]
    assert timeouts == [3 * 3600, 3 * 3600, 3600]
    for name in ("Install", "Update"):
        assert files[f"{name}-V.App.ps1"].count("NamePattern = ") == 3
    readme = files["README.md"]
    assert "or a newer one is installed, and what it needs.\n" in readme
    assert "But Tanium does not\nstart the script then" in readme
    assert "- `1-V.One`\n- `2-V.Two`\n" in readme
    sha256 = "ab" * 32
    line = rf"- Run\[time\] 1.10 by Vendor, license Terms, SHA-256 `{sha256}`" + "\n"
    line += "  - Agreement: Read \\[this\\]\n"
    assert line * 2 in readme
    assert f"- Frame 1.10 by Vendor, license MIT, SHA-256 `{sha256}`\n" in readme


def test_a_bundle_anywhere_limits_the_computers(tmp_path: Path, details: mock.Mock) -> None:
    """Windows adds a framework with the app, and it can be a bundle when the app is none."""
    for target, computer in (("x64", "x64"), ("arm64", "ARM64")):
        machine = Target(target)
        details.return_value = MSIX
        bundle = make_item(tmp_path, machine, "msix", architecture="neutral")
        details.return_value = replace(MSIX, full_name="V.App_3001.1.0.0_neutral__id")
        app = make_item(tmp_path, machine, "msix", architecture="neutral")
        assert generate_metadata(app, machine, 1).architecture == "x86, x64, ARM64"
        dependency = app.with_frameworks((bundle,))
        for item in (dependency, replace(app, first=(bundle,)), replace(app, first=(dependency,))):
            assert generate_metadata(item, machine, 1).architecture == computer


@pytest.mark.parametrize(
    ("shown", "minimum", "needed"),
    [
        *(("1.10", "1.5", "1.5"), ("1.10.0", "1.5", "1.5"), ("1.10", "", "")),
        # Windows counts in another way, so 1.5 says nothing about what it shows
        *(("0.3", "1.5", None), ("2025.1", "1.5", None), ("0.3", "", "")),
    ],
)
def test_a_minimum_counts_only_when_windows_shows_the_same_versions(
    tmp_path: Path, shown: str, minimum: str, needed: str | None
) -> None:
    item = make_item(tmp_path, display_version=shown)
    assert item.as_dependency(minimum).software.needed == needed


def test_a_store_product_has_one_unknown_rival(tmp_path: Path, details: mock.Mock) -> None:
    """The Store lists no other names, so the name in the MSI file adds nothing."""
    details.return_value = MsiProduct("App Pro", "1.10", "Vendor", CODE, "")
    package = replace(make_package(), rivals=(StoreSource.UNKNOWN,), license="", homepage="")
    item = make_item(tmp_path, package=package, product_codes=(CODE.replace("1}", "2}"),))
    assert item.package.rivals == (StoreSource.UNKNOWN,)
    assert item.software.exact_codes == (CODE,)
    write_package(tmp_path, item, MACHINE)
    readme = read(tmp_path)["README.md"]
    assert f"This can be mistaken for `{StoreSource.UNKNOWN.id}`.\n" in readme
    assert "winget also has" not in readme + "".join(item.warnings)
    assert "- **Homepage**: not given\n- **License**: not given. Nobody was asked" in readme
    # The code in the file is that of this version, so no older one can be recognized
    assert "updateOperation" not in read(tmp_path)["tanium-deploy-metadata.json"]
    assert "the remove script removes only the version in this package" in readme


def test_no_update_is_suggested_that_would_always_refuse(tmp_path: Path) -> None:
    """The Store says nothing that tells an installer of another type from other software."""
    package = replace(make_package(), rivals=(StoreSource.UNKNOWN,))
    item = make_item(tmp_path, kind="inno", package=package, product_codes=(CODE,))
    assert item.software.exact_codes == ()
    write_package(tmp_path, item, MACHINE)
    files = read(tmp_path)
    metadata = json.loads(files["tanium-deploy-metadata.json"])
    assert "updateOperation" not in metadata
    assert metadata["updateDetection"] is None
    assert "**Update**: none. The update script refuses to work" in files["README.md"]
    # After the change that the README describes, it works
    assert "Update-V.App.ps1" in files
    assert "The record is" not in files["README.md"]


@pytest.mark.parametrize("version", ["1.11", "1.10"])
def test_a_record_is_enough_for_an_update(tmp_path: Path, version: str) -> None:
    """There is none when the other package has the same version."""
    package = replace(make_package(), rivals=(replace(BETA, versions=(version,)),))
    item = make_item(tmp_path, kind="inno", package=package)
    write_package(tmp_path, item, MACHINE)
    files, can_record = read(tmp_path), version == "1.11"
    assert item.software.is_older_recognized is item.software.can_record is can_record
    assert ("updateOperation" in json.loads(files["tanium-deploy-metadata.json"])) is can_record
    assert ("**Update**: none. The update script refuses" in files["README.md"]) is not can_record
    assert ("the update fails each time that Tanium starts it" in files["README.md"]) is can_record


@pytest.mark.parametrize(
    ("codes", "is_updated"), [((), False), ((CODE,), False), ((CODE.replace("1}", "2}"),), True)]
)
def test_the_code_of_an_older_version_is_enough_for_an_update(
    tmp_path: Path, codes: tuple[str, ...], is_updated: bool
) -> None:
    same = replace(BETA, versions=("1.10",), lists_codes=True)
    package = replace(make_package(), rivals=(same,), known_codes=codes)
    item = make_item(tmp_path, package=package, product_codes=(CODE,))
    assert not item.software.can_record
    assert item.software.exact_codes
    assert item.software.is_older_recognized is is_updated


def test_the_record_of_an_older_version_is_enough_for_an_update(tmp_path: Path) -> None:
    """This version has none, because the other package has the same one."""
    package = replace(make_package(), rivals=(replace(BETA, versions=("1.10",)),))
    for versions, is_enough in ((("1.10",), False), (("1.10", "1.11"), False), (("1.9",), True)):
        item = make_item(tmp_path, kind="inno", package=replace(package, versions=versions))
        assert not item.software.can_record
        assert item.software.has_records is item.software.is_older_recognized is is_enough
    write_package(tmp_path, item, MACHINE)
    readme = read(tmp_path)["README.md"]
    assert "The record is below" in readme
    assert "**This version itself gets no record**" in readme
    # An older version that is of another series does not count
    series = replace(
        make_package(version="3.5"),
        **{"id": "V.App.3", "versions": ("2.9", "3.1", "3.5")},
        rivals=(replace(BETA, versions=("3.1", "3.5")),),
    )
    software = make_item(tmp_path, kind="inno", package=series).software
    assert software.limits.exact
    assert not software.limits.allow("2.9")
    assert not software.is_older_recognized
    # The other way round: only this version has one, so nothing knows the older one
    other = replace(package, versions=("1.9", "1.10"), rivals=(replace(BETA, versions=("1.9",)),))
    item = make_item(tmp_path, kind="inno", package=other)
    assert item.software.can_record
    assert not item.software.is_older_recognized
    write_package(tmp_path, item, MACHINE)
    assert "gets no record" not in read(tmp_path)["README.md"]
    # The Store says nothing about the others
    package = replace(package, versions=("1.9",), rivals=(StoreSource.UNKNOWN,))
    assert not make_item(tmp_path, kind="inno", package=package).software.is_older_recognized


def test_the_readme_explains_a_dependency_with_rivals(tmp_path: Path) -> None:
    runtime = replace(make_package("Runtime"), id="V.Run", rivals=(BETA,))
    item = replace(make_item(tmp_path), first=(make_item(tmp_path, package=runtime),))
    write_package(tmp_path, item, MACHINE)
    files = read(tmp_path)
    assert (
        "**Runtime can stop the installation.** It can be mistaken for\n`V.App.Beta`"
        in (files["README.md"])
    )
    assert "in the\nblock with `Id = 'V.Run'`" in files["README.md"]
    assert "for this one, and\ncould remove it to replace it" in files["README.md"]
    # With a record it knows its own copy, and there is none for a version that both have
    assert "The update script does so too" not in files["README.md"]
    assert "a failure\nthat came later" not in files["README.md"]
    same = replace(runtime, rivals=(Rival("V.App.Beta", ("1.10",)),))
    write_package(tmp_path, replace(item, first=(make_item(tmp_path, package=same),)), MACHINE)
    assert "The update script does so too" in read(tmp_path)["README.md"]
    write_package(tmp_path, item, MACHINE)
    assert "scripts can refuse to work" not in files["README.md"]
    # As the README says, the block of each program begins with its ID and has its rivals
    block = files["Install-V.App.ps1"].split("    Id = 'V.Run'\n")[1].split("}")[0]
    assert "    Rivals = @('V.App.Beta')\n" in block
    write_package(tmp_path, replace(item, first=(make_item(tmp_path),)), MACHINE)
    assert "can stop the installation" not in read(tmp_path)["README.md"]


def test_a_name_cannot_format_the_readme(tmp_path: Path) -> None:
    package = make_package("<img> [a](b) `c`")
    write_package(tmp_path, make_item(tmp_path, package=package), MACHINE)
    assert r"# \<img\> \[a\](b) \`c\` 1.10" in read(tmp_path)["README.md"]


def test_an_unknown_name_leaves_only_the_code_of_the_file(
    tmp_path: Path, details: mock.Mock
) -> None:
    """Another product with this name can have every other code, also one of the manifest."""
    old, manifest = CODE.replace("1}", "2}"), CODE.replace("1}", "3}")
    package = replace(
        make_package("App Enterprise"),
        known_names=("appenterprise",),
        known_publishers=("vendor",),
        known_codes=(old,),
    )
    for name, codes in (("App Enterprise", ()), ("App", (CODE,))):
        details.return_value = MsiProduct(name, "1.10", "Vendor", CODE, "")
        software = make_item(tmp_path, package=package, product_codes=(manifest,)).software
        assert software.limits.exact == bool(codes)
        if codes:
            assert software.exact_codes == codes


def test_safe_names() -> None:
    assert safe_name("V.App", "1.0+x_1") == "V.App-1.0+x_1"
    assert re.fullmatch(r"a_b_c_d__\.1\+x~[0-9a-f]{8}", safe_name(r"a/b\c:d é.1+x"))
    for name in ("CON.App", "nul", "com1.x", "LPT9"):
        assert re.fullmatch(rf"_{re.escape(name)}~[0-9a-f]{{8}}", safe_name(name))
    assert safe_name("Console.App", "1") == "Console.App-1"


def test_no_two_packages_have_one_name() -> None:
    """One would replace the other."""
    first = safe_name("V.App", "1.0 (R2)")
    texts = [
        *(("\u7532.App",), ("\u4e59.App",), ("_.App",), ("&.App",)),
        *(("V.App", "1.0 (R2)"), ("V.App", "1.0_(R2)"), ("V.App", first.removeprefix("V.App-"))),
        *(("V.App-1", "2"), ("V.App", "1-2"), ("V.App-1-2",), ("CON.App",), ("_CON.App",)),
    ]
    # Only this pair is one text, and a package and its version are always two
    assert safe_name("V.App", "1-2") == safe_name("V.App-1-2")
    assert len({safe_name(*parts) for parts in texts}) == len(texts) - 1
