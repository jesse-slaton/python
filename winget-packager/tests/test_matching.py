"""Tests for the names and versions that belong to a package."""

import re
from dataclasses import replace

import pytest

from winget_packager.manifest import Package
from winget_packager.matching import is_guid, is_known, limit_versions, name_pattern
from winget_packager.versions import Limits, Rival


def make_package(name: str, package_id: str = "V.App", version: str = "1.0") -> Package:
    return Package(package_id, version, name, "Vendor", "", "", ())


def matches(pattern: str, names: list[str]) -> list[str]:
    return [name for name in names if re.search(pattern, name, re.IGNORECASE)]


@pytest.mark.parametrize(
    ("name", "matching", "other"),
    [
        (
            "7-Zip",
            [
                *("7-Zip", "7-zip 26.06 (x64 edition)", "7-Zip v9.1", "7-Zip x64"),
                "7-Zip (64-bit x64) ",
            ],
            ["7-Zip ZS", "My 7-Zip", "7-Zip2", "7-Zip 9", "7-Zip (Beta)", "7-Zip (x64 Beta)"],
        ),
        ("Git", ["Git", "Git version 2.1"], ["Git LFS", "GitHub", "Git 2.1 LFS"]),
        ("Tabular Editor", ["Tabular Editor 2.1"], ["Tabular Editor 3"]),
        ("PhpStorm", ["PhpStorm 2026.3.2"], ["PhpStorm (EAP)", "PhpStorm 2026.3 EAP"]),
        (
            "App",
            ["App 2.0beta", "App 2.0-rc1", "App 1.9-2", "App 2.0b3", "App 1.0-beta.3", "App 5.1p4"],
            [
                *("App (pre-beta)", "App (add-on)", "App (all-in-one)", "App (non-free)"),
                *("App 3.EAP", "App 2.0+Plugins", "App 1.0.Portable", "App (x64 pre-beta)"),
                *("App (de-en)", "App (de)", "App (de-DE)", "App (x64 de)", "App 1.0x"),
            ],
        ),
        (
            "Mozilla Firefox (en-US)",
            [
                *("Mozilla Firefox (x64 en-US)", "Mozilla Firefox 120.0 (x64 de-DE)"),
                *("Mozilla Firefox (x64 de)", "Mozilla Firefox (x86 ca-valencia)"),
            ],
            ["Mozilla Firefox ESR (x64 en-US)", "Mozilla Firefox (de-en)", "Mozilla Firefox (xx)"],
        ),
        ("Mozilla Firefox (de)", ["Mozilla Firefox (x64 pt-BR)", "Mozilla Firefox"], []),
        (
            "C++ v14 (x64)",
            ["C++ v14 (x64) - 14.52.37029"],
            ["C++ v14 (x86) - 14.52.37029", "C++ v14"],
        ),
        ("Browser (SSE4)", ["Browser (SSE4)"], ["Browser (AVX2)", "Browser"]),
        ('A "B" [c]', ['A "B" [c] 2.0'], ["A B c"]),
    ],
)
def test_the_name_of_a_package(name: str, matching: list[str], other: list[str]) -> None:
    pattern = name_pattern(make_package(name), "1.0")
    assert '"' not in pattern
    assert matches(pattern, [*matching, *other]) == matching


@pytest.mark.parametrize(
    "case",
    [
        (
            *("Python.Python.3.13", "3.13.17", "3.13.17150.0", "Python 3.13.17 (64-bit)"),
            ["Python 3.13.2 (64-bit)", "Python 3.13 (64-bit)"],
            ["Python 3.12.1 (64-bit)", "Python 3.135.1 (64-bit)", "Python 3.12.13 (64-bit)"],
        ),
        (
            *("V.Runtime.8", "8.0.34", "8.0.34.36622", "Runtime - 8.0.34 (x64)"),
            ["Runtime - 8.0.1 (x64)", "Runtime - 8.1 (x64)"],
            ["Runtime - 9.0.1 (x64)", "Runtime - 8.0.34 (x86)", "Runtime - 88.0 (x64)"],
        ),
        (
            *("V.JDK.21.JDK", "21.0.13.102", "21.0.13.102", "JDK with Hotspot 21.0.13.1+2 (x64)"),
            ["JDK with Hotspot 21.0.9+10 (x64)", "JDK with Hotspot 21+35 (x64)"],
            ["JDK with Hotspot 17.0.9+21 (x64)", "JDK with Hotspot 25.0.1+8 (x64)"],
        ),
        (
            *("V.App.2.0", "2.0beta", "2.0beta", "App 2.0beta"),
            ["App 2.0rc1", "App 2.0-rc1", "App 2.0.1", "App 2.0"],
            ["App 2.1beta", "App 2.0x", "App 2.0betamax", "App 2.01"],
        ),
        (
            *("V.JDK.8.JDK", "8.0.514.1", "8.0.514.1", "JDK 8u514-b01 (x64)"),
            ["JDK 8u472-b08 (x64)"],
            ["JDK 11u8-b01 (x64)", "JDK 81.2 (x64)"],
        ),
        (
            *("PuTTY.PuTTY", "0.85", "0.85.0.0", "PuTTY release 0.85"),
            ["PuTTY release 0.86", "PuTTY  release 1.0"],
            ["PuTTY release 0.85 (64-bit)", "PuTTY", "PuTTY release 9"],
        ),
        ("GoLang.Go", "1.27.5", "1.27.5", "Go amd64 go1.27.5", ["Go amd64 go1.30.1"], ["Go"]),
        # A number of a product, and not of a version
        (
            *("V.Editor.3", "3.26.1", "3.26.1", "Editor 3"),
            ["Editor 3", "Editor 3.1"],
            ["Editor 2", "Editor 4", "Editor 31"],
        ),
        ("V.Snag.2026", "26.4.0", "26.4.0", "Snag 2026", ["Snag 2026"], ["Snag 2027", "Snag 26.1"]),
        (
            "V.Server",
            "8.4.3",
            "8.4.3",
            "Server 8.4",
            ["Server 8.4", "Server 8.4.1"],
            ["Server 9.5"],
        ),
        ("V.Tools", "2.0.1", "2.0.1", "Tools 11.8", ["Tools 11.8"], ["Tools 11.9", "Tools 2.0.1"]),
        ("V.Tools.11.8", "11.0", "11.0", "Tools 11.8", ["Tools 11.8"], ["Tools 11.0"]),
        ("V.App", "3", "3.0.0", "App 3", ["App 3.1"], ["App 4"]),
        ("V.App", "19.3", "19.3", "Tools 2019", [], ["Tools 19.3", "Tools 2022"]),
        ("V.App.2", "2.5", "2.5", "App 2 for X 20.1", [], ["App 2 for X 2.5"]),
        # Windows shows a build here, and the name has the version
        ("V.Storm", "2026.3.2", "263.1", "Storm 2026.3.2", ["Storm 2026.4.1"], []),
        # The name of another version, a year, and another first number that means the same
        ("V.App", "3.4", "3.4", "App 3.2.1", ["App 3.4", "App 4.0"], ["App"]),
        ("V.App", "2026.1", "26.1.5", "App 2026.0.1", ["App 2027.1"], []),
        ("V.Java", "8.0.5140.1", "1.8.0.514", "Java 8.1", ["Java 9.0"], []),
    ],
)
def test_the_name_in_windows_list(
    case: tuple[str, str, str, str, list[str], list[str]],
) -> None:
    package_id, version, shown, name, matching, other = case
    pattern = name_pattern(make_package("x", package_id, version), shown, name)
    assert matches(pattern, [name, *matching, *other]) == [name, *matching]


def test_a_number_in_the_middle_of_a_name_stays() -> None:
    pattern = name_pattern(make_package("7-Zip", version="7.1"), "7.1")
    assert matches(pattern, ["7-Zip 7.2", "7.1-Zip"]) == ["7-Zip 7.2"]


def test_a_package_that_is_named_after_its_series() -> None:
    pattern = name_pattern(make_package("Python 3.13", "Python.Python.3.13", "3.13.17"), "3.13.17")
    matching = ["Python 3.13", "Python 3.13.2 (64-bit)", "Python 3.13 (64-bit)"]
    others = ["Python 3.1", "Python 3.12", "Python 3.135", "Python 13.3.13", "Python 3"]
    assert matches(pattern, [*matching, *others]) == matching


def test_a_long_name_does_not_take_long() -> None:
    names = [
        "App " + part * 5000 + "!"
        for part in (
            *("1.", "1.1 ", "_1.1", "(1.1)", "x64 ", "- ", "+1", "1.1-1", "en-us-", "1a", "1.1b"),
            *("1.1-b1", "1.1beta", "1.1-b", "de ", "(de)"),
        )
    ]
    names += [f"App 1{name}" for name in names]
    app, language = make_package("App"), make_package("App (de)")
    series = make_package("App 1", "V.App.1")
    for package in (app, language, series):
        assert matches(name_pattern(package, "1.0"), names) == []


@pytest.mark.parametrize(
    ("package_id", "version", "shown", "limits"),
    [
        ("V.Runtime.21.JDK", "21.0.9", "", Limits("21", "22")),
        ("V.Python.3.13", "3.13", "", Limits("3.13", "3.14")),
        ("V.Runtime.3_1", "3.1.32", "", Limits("3.1", "3.2")),
        ("V.Start11.v2", "2.5", "", Limits("2", "3")),
        ("V.Snag.2026", "26.4", "Snag 2026", Limits("26", "27")),
        ("V.Kit.10.0.22621", "10.1.22621.2", "", Limits("10.1.22621", "10.1.22622")),
        # The narrower one counts
        ("V.App.2.2.5", "2.5.1", "App 2.2.5", Limits()),
        ("V.App.2.Tool.2.5", "2.5.1", "", Limits("2.5", "2.6")),
        # Only the name has it, and then the pattern requires it
        ("V.Studio.2022.Community", "17.2", "Studio 2022", Limits()),
        ("7zip.7zip", "7.1", "", Limits()),
        ("V.Redist.2015+.x64", "14.5", "", Limits()),
    ],
)
def test_the_series_of_a_package(package_id: str, version: str, shown: str, limits: Limits) -> None:
    assert limit_versions(make_package("App", package_id), version, shown) == limits


@pytest.mark.parametrize("shown", ["Node.js", "Node 122", "Node 1.22", "Node 220"])
def test_a_series_that_nothing_shows_is_refused(shown: str) -> None:
    package = make_package("Node 22", "V.Node.22", "22.1.0")
    message = (
        f"V.Node.22 is for the series 22, but Windows lists it as {shown!r} with the version 7"
    )
    with pytest.raises(ValueError, match=re.escape(message)):
        limit_versions(package, "7.1", shown)


def test_the_limits_keep_rivals_out() -> None:
    package = Package(
        *("GIMP.GIMP.3", "3.2.8", "GIMP", "The GIMP Team", "", "", ()),
        versions=("3.0", "3.2.8"),
        rivals=(Rival("GIMP.GIMP.2", ("2.10.38",)), Rival("GIMP.GIMP.Nightly", ("3.3.1",))),
    )
    expected = Limits("3", "4", exact=True, rivals=("GIMP.GIMP.Nightly",))
    assert limit_versions(package, "3.2.8") == expected


def test_a_guid() -> None:
    assert is_guid("{4b647ea4-79d5-48b4-b7f2-1ab9014a898e}")
    for text in (
        "4b647ea4-79d5-48b4-b7f2-1ab9014a898e",
        "App_is1",
        "{4B647EA4-79D5-48B4-B7F2-1AB9014A898E}_is1",
        "{}",
        "",
    ):
        assert not is_guid(text)


@pytest.mark.parametrize(
    ("package_id", "name", "publisher", "known"),
    [
        ("V.App", "App", "Vendor", True),
        ("V.App", "App 2.1 (x64)", "VENDOR (tm), Inc.", True),
        ("V.App", "App release 0.85 (64-bit)", "Vendor", True),
        ("V.App.21", "App with Tools 21.0.1+2 (x64)", "V.e.n.d.o.r Ltd", True),
        # winget has left 21 in this name, and nothing says that it is a version
        ("V.App", "App with Tools 21.0.1+2 (x64)", "Vendor", False),
        ("V.App.21", "App with Tools", "Vendor", True),
        # Here 21 is no part of a version, so nobody has looked for "App with Tools"
        ("V.App.7", "App with Tools 7.0.1", "Vendor", False),
        ("V.App", "App 2", "Vendor", False),
        ("V.App", "App Pro", "Vendor", False),
        # A legal form is one only after another word
        ("V.App", "App", "SP Vendor SPA", True),
        ("V.App", "App", "Vendor Tools", False),
        ("V.App", "App", "", False),
    ],
)
def test_the_names_that_winget_knows(
    package_id: str, name: str, publisher: str, known: bool
) -> None:
    package = replace(
        make_package("App", package_id),
        known_names=("app", "app(X64)", "appwithtools21"),
        known_publishers=("vendor", "spvendor"),
        versions=("7.0.1",) if package_id == "V.App.7" else ("21.0.1.2",),
    )
    assert is_known(package, name, publisher) is known
