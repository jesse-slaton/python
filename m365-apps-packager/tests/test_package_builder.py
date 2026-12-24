"""Tests for the configuration, the metadata and the files of a package."""

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from m365_apps_packager.filelist_client import FileList, OfficeFile
from m365_apps_packager.package_builder import (
    PackageOptions,
    generate_configuration,
    generate_metadata,
    generate_remove_configuration,
    write_package,
)

VERSION = "16.0.20625.20206"
KEY = r"HKLM\SOFTWARE\Microsoft\Office\ClickToRun"
CHANNEL = "492350f6-3a01-4f97-b9c0-c7c6ddf67d60"


def make_file_list(architecture: str = "x64") -> FileList:
    files = (
        OfficeFile(
            "office/data/v64.cab",
            f"https://officecdn.microsoft.com/pr/{CHANNEL}/v64.cab",
            3 * 1024**3,
        ),
    )
    return FileList("Current", VERSION, architecture, ("en-us", "fr-fr"), files)


def test_the_default_configuration() -> None:
    root = ET.fromstring(generate_configuration(make_file_list(), PackageOptions()))  # noqa: S314  our own text
    add, updates, display, shutdown = root
    assert (add.tag, add.attrib) == (
        "Add",
        {"OfficeClientEdition": "64", "Channel": "Current", "Version": VERSION},
    )
    assert [(e.tag, e.get("ID")) for e in add.iter()][1:] == [
        ("Product", "O365ProPlusRetail"),
        ("Language", "en-us"),
        ("Language", "fr-fr"),
    ]
    assert updates.attrib == {"Enabled": "TRUE", "Channel": "Current"}
    assert display.attrib == {"Level": "None", "AcceptEULA": "TRUE"}
    assert shutdown.attrib == {"Name": "FORCEAPPSHUTDOWN", "Value": "FALSE"}


def test_every_option_reaches_the_configuration() -> None:
    options = PackageOptions("O365BusinessRetail", ("Access", "Teams"), True, True, True)
    root = ET.fromstring(generate_configuration(make_file_list("x86"), options))  # noqa: S314  our own text
    add = root[0]
    assert (add.get("OfficeClientEdition"), add.get("AllowCdnFallback")) == ("32", "TRUE")
    assert add[0].get("ID") == "O365BusinessRetail"
    assert [e.get("ID") for e in add[0].findall("ExcludeApp")] == ["Access", "Teams"]
    assert root[1].get("Enabled") == "FALSE"
    assert root[3].get("Value") == "TRUE"


def test_remove_leaves_other_products() -> None:
    root = ET.fromstring(generate_remove_configuration(PackageOptions()))  # noqa: S314  our own text
    assert root[0].tag == "Remove"
    assert root[0].attrib == {}
    assert [product.get("ID") for product in root[0]] == ["O365ProPlusRetail"]


@pytest.mark.parametrize(
    ("office", "computer", "memory"), [("x64", "x64", 4096), ("x86", "x86, x64", 2048)]
)
def test_metadata(office: str, computer: str, memory: int) -> None:
    metadata = generate_metadata(make_file_list(office), PackageOptions()).to_dict()
    assert metadata["productName"] == "Microsoft 365 Apps for enterprise"
    assert metadata["architecture"] == computer
    assert (metadata["diskSpaceMB"], metadata["memoryMB"]) == (6144, memory)
    assert metadata["timeoutUnit"] == "seconds"
    for name in ("install", "update", "remove"):
        operation = metadata[f"{name}Operation"]
        assert f'-File ".\\{name.title()}-M365Apps.ps1"' in operation["command"]
        assert operation["successCodes"] == [0]


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("office", ["x64", "x86"])
def test_rules_need_the_same_architecture_and_channel(office: str, switch: bool) -> None:
    options = PackageOptions(switch_channel=switch)
    metadata = generate_metadata(make_file_list(office), options).to_dict()
    products = rf"{KEY}\Inventory\Office\16.0\OfficeProductReleaseIds"
    fits = (
        f'Registry Data "{products}" contains "O365ProPlusRetail"'
        rf' AND Registry Data "{KEY}\Configuration\Platform" is equal to "{office}"'
        rf' AND Registry Data "{KEY}\Inventory\Office\16.0\OfficePackageVersion"'
    )
    channel = rf' AND Registry Data "{KEY}\Configuration\UpdateChannel" contains "{CHANNEL}"'
    assert metadata["updateDetection"] == (
        f'{fits} is less than "{VERSION}"' + ("" if switch else channel)
    )
    assert metadata["installVerification"] == f'{fits} is greater than or equal to "{VERSION}"'
    assert metadata["requirements"] == (
        f'Registry Path "{products}" does not exist'
        f' OR Registry Data "{products}" does not contain "O365ProPlusRetail"'
    )


def test_the_package_is_complete(tmp_path: Path) -> None:
    write_package(tmp_path, make_file_list(), PackageOptions(), "abc123")
    text = {path.name: path.read_text(encoding="utf-8-sig") for path in tmp_path.iterdir()}
    assert set(text) == {
        "Install-M365Apps.ps1",
        "Update-M365Apps.ps1",
        "Remove-M365Apps.ps1",
        "configuration.xml",
        "configuration-remove.xml",
        "filelist.json",
        "tanium-deploy-metadata.json",
        "README.md",
    }
    refusal = 'throw "$Product is not installed"'
    assert refusal not in text["Install-M365Apps.ps1"]
    assert refusal in text["Update-M365Apps.ps1"]
    for name in ("Install", "Update", "Remove"):
        assert "$SetupHash = 'abc123'" in text[f"{name}-M365Apps.ps1"]
    assert json.loads(text["filelist.json"])["version"] == VERSION
    readme = text["README.md"]
    assert "this SHA-256: `abc123`." in readme
    assert "**Install**, up to 240 minutes" in readme
    assert r"%ProgramFiles%\M365AppsStage" in readme
    assert "- **Left out**: nothing\n" in readme
    assert "3.0 GB" in readme


@pytest.mark.parametrize(("switch", "text"), [(False, "is left alone"), (True, "is moved to")])
def test_the_readme_and_scripts_agree_on_channels(tmp_path: Path, switch: bool, text: str) -> None:
    write_package(tmp_path, make_file_list(), PackageOptions(switch_channel=switch), "abc123")
    assert text in (tmp_path / "README.md").read_text(encoding="utf-8")
    for name in ("Install", "Update"):
        script = (tmp_path / f"{name}-M365Apps.ps1").read_text(encoding="utf-8-sig")
        assert f"$SwitchChannel = ${str(switch).lower()}" in script
