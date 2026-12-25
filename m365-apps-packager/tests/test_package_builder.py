"""Tests for the configuration, the metadata and the files of a package."""

import json
import re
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


OLD, NEW = "16.0.20527.20278", "16.0.20729.20116"
SUITE, OTHER_CHANNEL = "O365ProPlusRetail", "55336b82-a18d-4dd6-b5f6-9e5095c314a6"
VALUES = {
    "product": r"Inventory\Office\16.0\OfficeProductReleaseIds",
    "version": r"Inventory\Office\16.0\OfficePackageVersion",
    "platform": r"Configuration\Platform",
    "channel": r"Configuration\UpdateChannel",
    "cdn": r"Configuration\CDNBaseUrl",
}


def holds(rule: str, **office: str) -> bool:
    """Evaluate a rule as Tanium documents it: data that does not exist is false."""
    registry = {rf"{KEY}\{VALUES[name]}": value for name, value in office.items()}

    def part_holds(part: str) -> bool:
        path, test, wanted = re.fullmatch(  # type: ignore[union-attr]
            r'Registry (?:Data|Path) "([^"]+)" ([a-z ]+?)(?: "([^"]+)")?', part
        ).groups()
        data = registry.get(path)
        if test == "does not exist":
            return data is None
        if data is None:
            return False
        if "contain" in test:
            return (wanted in data) == (test == "contains")
        # All versions here have parts of the same length, so text compares them too
        return {
            "is equal to": data == wanted,
            "is less than": data < wanted,
            "is less than or equal to": data <= wanted,
            "is greater than or equal to": data >= wanted,
        }[test]

    return any(all(map(part_holds, group.split(" AND "))) for group in rule.split(" OR "))


@pytest.mark.parametrize("channel_value", ["channel", "cdn", "empty"])
@pytest.mark.parametrize(
    ("changes", "plain", "switching"),
    [
        # what is different from the package        install, update, verified; then with a switch
        ({}, (False, False, True), (False, False, True)),
        ({"version": OLD}, (False, True, False), (False, True, False)),
        ({"version": NEW}, (False, False, True), (False, False, True)),
        ({"id": OTHER_CHANNEL}, (False, False, True), (False, True, False)),
        ({"id": OTHER_CHANNEL, "version": OLD}, (False, False, False), (False, True, False)),
        ({"id": OTHER_CHANNEL, "version": NEW}, (False, False, True), (False, False, False)),
        ({"platform": "x86", "version": OLD}, (False, False, False), (False, False, False)),
        ({"product": "Visio"}, (True, False, False), (True, False, False)),
        ({"product": "Visio", "version": OLD}, (True, False, False), (True, False, False)),
        ({"product": "Visio", "version": NEW}, (False, False, False), (False, False, False)),
        ({"product": "Visio", "platform": "x86"}, (False, False, False), (False, False, False)),
        ({"product": "Visio", "id": OTHER_CHANNEL}, (False, False, False), (True, False, False)),
    ],
)
def test_the_rules_offer_what_the_scripts_can_do(
    channel_value: str,
    changes: dict[str, str],
    plain: tuple[bool, ...],
    switching: tuple[bool, ...],
) -> None:
    office = {"product": f"{SUITE},Project", "version": VERSION, "platform": "x64", **changes}
    if channel_value == "empty":
        office["channel"], channel_value = "", "cdn"
    office[channel_value] = f"http://officecdn.microsoft.com/pr/{office.pop('id', CHANNEL)}"
    for switch, expected in ((False, plain), (True, switching)):
        options = PackageOptions(switch_channel=switch)
        metadata = generate_metadata(make_file_list(), options).to_dict()
        rules = ("requirements", "updateDetection", "installVerification")
        assert tuple(holds(metadata[rule], **office) for rule in rules) == expected


@pytest.mark.parametrize("switch", [False, True])
def test_a_computer_without_office_gets_only_the_installation(switch: bool) -> None:
    metadata = generate_metadata(make_file_list(), PackageOptions(switch_channel=switch)).to_dict()
    assert holds(metadata["requirements"])
    assert not holds(metadata["updateDetection"])
    assert not holds(metadata["installVerification"])


def test_an_update_channel_wins_over_an_old_address() -> None:
    rule = generate_metadata(make_file_list(), PackageOptions()).to_dict()["updateDetection"]
    office = {"product": SUITE, "version": OLD, "platform": "x64", "cdn": f"x/{CHANNEL}"}
    assert holds(rule, **office)
    assert not holds(rule, **office, channel=f"x/{OTHER_CHANNEL}")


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
