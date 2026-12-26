"""Tests for comparing versions, and for the series and rivals that limit them.

The IDs and versions are real ones from winget's index of December 2026.
"""

import pytest

from winget_packager.versions import (
    Limits,
    Rival,
    bare_code,
    bare_name,
    find_limits,
    have_same_name,
    is_newer,
    names_of,
    numbers_in_id,
    tie,
    without_language,
)


@pytest.mark.parametrize(
    ("version", "other", "newer"),
    [
        ("1.10", "1.9", True),
        ("1.9", "1.10", False),
        ("1.10", "1.10.0", False),
        ("1.0.1", "1.0", True),
        ("1.0", "1.0-beta", True),
        ("1", "1.0-beta", True),
        ("1.0-beta", "1.0", False),
        ("1.0-RC", "1.0-beta", True),
        ("v2", "1", True),
        ("20261015123456789", "20261015123456788", True),
        ("20261015123456788", "20261015123456789", False),
        ("", "1", False),
        ("1", "", True),
    ],
)
def test_versions_compare_as_in_the_scripts(version: str, other: str, newer: bool) -> None:
    assert is_newer(version, other) is newer


@pytest.mark.parametrize(
    ("version", "allowed"),
    [
        *(("8", True), ("8.0.34", True), ("8.0.0-rc.1", True), ("v8.9", True), ("8.10 beta", True)),
        *(("7.9", False), ("9", False), ("9.0.0-rc.2", False), ("80.1", False), ("", False)),
        # A remark or a pre-release says nothing about the numbers before it
        *(("8.3 (55624)", True), ("8.1 (32-bit)", True), ("8.0 beta 3", True), ("8-RC2", True)),
        *(("8.0b2", True), ("8u514", True), ("8.0.9+10", True), ("8.0 x", True)),
        # But these can be 8.6
        *(("8,6,0,0", False), ("8 Update 6", False), ("8-6", False), ("8_6", False)),
        # One more number after three is a build
        *(("8.1.25-0", True), ("8.1.25.3-10", True), ("8.1-6", False), ("8.1.25-0-6", False)),
        *(("8.1.25-0 (6)", False), ("8.1.25_0", False), ("9.1.25-0", False)),
        *(("8 ,6", False), ("8 (a), 6", False), ("8 prefix 6", False), ("8\u00a06", False)),
    ],
)
def test_limits_count_the_numbers_alone(version: str, allowed: bool) -> None:
    assert Limits("8", "9").allow(version) is allowed


def test_a_limit_can_be_open() -> None:
    assert [Limits("2").allow(version) for version in ("1.9", "2", "99")] == [False, True, True]
    assert [Limits("", "2").allow(version) for version in ("1.9", "2")] == [True, False]


def test_a_version_without_numbers_is_within_no_limit() -> None:
    assert Limits().allow("")
    for version in ("", "latest", "\u0663", ".", "..", ".beta 1"):
        assert not Limits("", "2").allow(version)
        assert not Limits("0").allow(version)


@pytest.mark.parametrize(
    ("package_id", "numbers"),
    [
        ("Microsoft.DotNet.DesktopRuntime.3_1", ["3_1"]),
        ("Python.Python.3.13", ["3.13"]),
        ("EclipseAdoptium.Temurin.21.JDK", ["21"]),
        ("Stardock.Start11.v2", ["2"]),
        ("buxuku.SmartSub.CUDA.11.8.Optimized", ["11.8"]),
        ("Microsoft.WindowsWDK.10.0.22621", ["10.0.22621"]),
        ("Microsoft.DotNet.DesktopRuntime.8.x64", ["8"]),
        *((name, []) for name in ("7zip.7zip", "Microsoft.VCRedist.2015+.x64", "123.123pan")),
        *((name, []) for name in ("Adobe.Acrobat.Reader.64-bit", "Cyanfish.NAPS2", "A.1_b")),
    ],
)
def test_the_numbers_in_an_id(package_id: str, numbers: list[str]) -> None:
    assert numbers_in_id(package_id) == numbers


@pytest.mark.parametrize(
    ("number", "version", "limits"),
    [
        ("3_1", "3.1.32", ("3.1", "3.2")),
        ("21", "21.0.13.102", ("21", "22")),
        ("2026", "26.4.0", ("26", "27")),
        ("2026", "2026.1", ("2026", "2027")),
        ("8", "1.8.0.514", ("1.8", "1.9")),
        ("10.0.22621", "10.1.22621.2428", ("10.1.22621", "10.1.22622")),
        ("10.0.22621", "10.1.26100.1", None),
        ("10.0.22621", "11.1.22621.1", None),
        ("7", "2.9.1400.700", None),
        ("2", "21.0", None),
        ("2026", "1.0.0.76", None),
        ("1", "unknown", None),
        ("1", "", None),
    ],
)
def test_a_number_is_tied_to_the_version(
    number: str, version: str, limits: tuple[str, str] | None
) -> None:
    assert tie(number, version) == (Limits(*limits) if limits else None)


def test_ids_without_their_language() -> None:
    for name in ("Mozilla.Firefox.de", "Mozilla.Firefox.pt-BR", "Mozilla.Firefox.ca-valencia"):
        assert without_language(name) == "Mozilla.Firefox"
    for name in ("Docker.sbx", "A.B.cli", "OpenJS.NodeJS.LTS", "A.Dev", "A.EN"):
        assert without_language(name) == name


NET8 = ("8.0.0.33031", "8.0.1.33130", "8.0.34.36622")
PREVIEW = Rival("Microsoft.DotNet.Runtime.Preview", ("8.0.0.32929", "9.0.0-rc.2", "11.0.0.36622"))


def limit(
    package_id: str, versions: str, *rivals: tuple[str, str], own: Limits | None = None
) -> Limits:
    """Find limits; the first version is the one to install."""
    others = [Rival(name, tuple(theirs.split())) for name, theirs in rivals]
    mine = versions.split()
    return find_limits(package_id, mine[0], mine, others, own or Limits())


@pytest.mark.parametrize(
    ("package_id", "versions", "rival", "theirs", "limits"),
    [
        # Only the number of the other series is another, and it shows where that ends
        ("GIMP.GIMP", "3.2.6 3.2.4", "GIMP.GIMP.2", "2.10.38 2.10.24", ("3", "")),
        ("JRSoftware.InnoSetup", "6.7.3", "JRSoftware.InnoSetup.7.x86", "7.1.1", ("", "7")),
        # Even when this ID had versions of that series before
        ("OpenJS.NodeJS", "26.1 24.10", "OpenJS.NodeJS.24", "24.12 24.11", ("25", "")),
        ("TechSmith.Snagit", "25.1", "TechSmith.Snagit.2026", "26.4", ("", "26")),
        # The same product: another language, architecture or packaging, or its own series
        ("Postman.Postman", "11.2 11.1", "Postman.Postman.arm64", "11.2", ("", "")),
        ("GIMP.GIMP", "3.2.6 3.2.4", "GIMP.GIMP.3", "3.2.8 3.0.8", ("", "")),
        ("M.Runtime.8", "8.0.26 8.0.24", "M.Runtime.8.arm64", "8.0.25", ("", "")),
        ("ZWSOFT.ZWCAD.2026", "26.10", "ZWSOFT.ZWCAD.2026.fr", "26.10", ("", "")),
    ],
)
def test_a_boundary_between_two_products(
    package_id: str, versions: str, rival: str, theirs: str, limits: tuple[str, str]
) -> None:
    assert limit(package_id, versions, (rival, theirs)) == Limits(*limits)


@pytest.mark.parametrize(
    ("package_id", "versions", "rival", "theirs"),
    [
        # Winget lists only some versions, and both products will have more. So a gap between
        # these is no boundary: stable Bubble 4.40 and CCleaner 6.42 were there too.
        ("RedCactus.BubbleBeta", "4.62.1 4.58.0", "RedCactus.Bubble", "5.3.0 3.57.1"),
        ("Yealink.YealinkUSBConnect", "4.42 4.37", "Yealink.YealinkUSBConnect.CN", "1.41 1.37"),
        ("Piriform.CCleaner.Slim", "6.41.0", "Piriform.CCleaner", "5.70 7.11"),
        ("DominikReichl.KeePass", "2.62 2.10", "DominikReichl.KeePass.Classic", "1.43"),
        ("A.App", "5.1 5.0", "A.App.msi", "1.0"),
        ("A.App", "5.1 5.0", "A.App.msi", "9.0"),
        # The number means nothing, or not all versions have it
        ("A.App", "5.1", "A.App.2", "1.7"),
        ("A.App", "5.1", "A.App.2026", "26.1 2026.1"),
        ("A.App", "5.1", "A.App.2.Pro", "2.1"),
        ("A.App", "5.1", "A.App.2", "2.1 3.0"),
        ("A.App", "2.5 1.0", "A.App.2", "2.9 2.7"),
        # Channels, also when their versions do not overlap today
        ("VideoLAN.VLC", "3.0.24", "VideoLAN.VLC.Nightly", "4.0.0"),
        ("VideoLAN.VLC.Nightly", "4.0.0", "VideoLAN.VLC", "3.0.24"),
        ("WinSCP.WinSCP", "6.7.2 6.5", "WinSCP.WinSCP.Beta", "6.6.1"),
        # They take turns
        ("Microsoft.Teams", "26334.1 26120.2", "Microsoft.Teams.Free", "26149.7"),
        # Another edition with the same versions, and packaging with other numbers
        ("AceBIT.PasswordDepot.18", "18.1.1", "AceBIT.PasswordDepot.18.Corporate", "18.1.1"),
        ("A.App", "2.5.1", "A.App.Lite", "2.5.0"),
        ("A.App.2", "2.5.1", "A.App.3", "2.5.1"),
        # Nothing is known about it
        ("A.App", "2.5.1", "A.Tool", ""),
        ("A.App", "2.5.1", "A.Tool", "1.0 latest"),
        ("A.App", "latest", "A.Tool", "1.0"),
    ],
)
def test_products_without_a_boundary(
    package_id: str, versions: str, rival: str, theirs: str
) -> None:
    expected = Limits(exact=True, rivals=(rival,))
    assert limit(package_id, versions, (rival, theirs)) == expected


def test_several_series_leave_the_versions_around_this_one() -> None:
    rivals = [("A.App.2", "2.1"), ("A.App.3", "3.4"), ("A.App.7", "7.0"), ("A.App.9", "9.1")]
    assert limit("A.App", "5.1 4.0", *rivals) == Limits("4", "7")
    rivals.append(("A.App.Pro", "11.0"))
    expected = Limits(exact=True, rivals=tuple(name for name, _ in rivals))
    assert limit("A.App", "5.1 4.0", *rivals) == expected


def test_series_are_compared_as_versions() -> None:
    older = [("A.App.9", "9.1"), ("A.App.8", "8.1")]
    newer = [("A.App.12", "12.1"), ("A.App.110", "110.1")]
    assert limit("A.App", "11.1", *older, *newer) == Limits("10", "12")
    assert limit("A.App", "11.1", *reversed(newer), *reversed(older)) == Limits("10", "12")


def test_a_series_keeps_other_series_out() -> None:
    series = Limits("3.1", "3.2")
    rivals = [
        ("Microsoft.DotNet.Runtime.8", "8.0.34"),
        ("Microsoft.DotNet.Runtime.2_2", "2.2.8"),
        ("Microsoft.DotNet.Runtime.Preview", "11.0"),
    ]
    assert limit("Microsoft.DotNet.Runtime.3_1", "3.1.32", *rivals, own=series) == series
    rivals.append(("Microsoft.DotNet.Runtime.Extra", "3.1.5"))
    # With an edition in the series, the previews are not told apart either
    expected = Limits(
        "3.1",
        "3.2",
        exact=True,
        rivals=("Microsoft.DotNet.Runtime.Extra", "Microsoft.DotNet.Runtime.Preview"),
    )
    assert limit("Microsoft.DotNet.Runtime.3_1", "3.1.32 3.1.0", *rivals, own=series) == expected


@pytest.mark.parametrize(
    ("rival", "theirs", "outside"),
    [
        # Its ID says that it is for another series, whatever else is in it
        ("V.App.2", "2.1", True),
        ("V.App.4.Pro", "4.1 4.9", True),
        ("V.App.2026.Pro", "26.1", True),
        # The same product without a number
        ("V.App", "5.0 4.0", True),
        # An edition: winget does not list its 3.x, and that does not mean that there is none
        ("V.App.Pro", "2.1 4.0", False),
        ("V.App.Pro", "4.0", False),
        ("V.App.Pro", "2.9", False),
        ("V.App.4.Pro", "4.1 2.0", False),
        ("V.App.7.Pro", "4.1", False),
        ("V.App.2026.Pro", "26.1 2026.1", False),
        ("V.App.3.1.Pro", "3.1.2", False),
        # Older versions of the same series
        ("V.App", "2.0 2.9", True),
        ("V.App", "3.0 3.4", False),
    ],
)
def test_only_an_id_shows_that_a_rival_is_of_another_series(
    rival: str, theirs: str, outside: bool
) -> None:
    limits = limit("V.App.3", "3.5", (rival, theirs), own=Limits("3", "4"))
    assert limits == Limits("3", "4", exact=not outside, rivals=() if outside else (rival,))
    # The same from the other side
    assert limit("V.App.3.1", "3.1.5", ("V.App.3.Pro", "3.0"), own=Limits("3.1", "3.2")).exact


def test_a_channel_that_has_left_the_series() -> None:
    """The previews of .NET 8 are over, so .NET 8 starts with its first release."""
    own = Limits("8", "9")
    package_id = "Microsoft.DotNet.Runtime.8"
    limits = find_limits(package_id, NET8[-1], NET8, [PREVIEW], own)
    assert limits == Limits("8.0.0.33031", "9")
    assert not any(map(limits.allow, PREVIEW.versions))
    # A release with the numbers of a preview is not told apart by them
    preview = Rival(PREVIEW.id, ("8.0.0-rc.1", "10.0.0"))
    assert find_limits(package_id, "8.0.0", ["8.0.0"], [preview], own).exact
    limits = find_limits(package_id, "8.0.1", ["8.0.0", "8.0.1"], [preview], own)
    assert (limits.lowest, limits.exact) == ("8.0.1", False)
    # In .NET 11 they are not
    own, name = Limits("11", "12"), "Microsoft.DotNet.Runtime.11"
    limits = find_limits(name, "11.0.1", ["11.0.1"], [PREVIEW], own)
    assert (limits.exact, limits.rivals) == (True, (PREVIEW.id,))
    # And a version that is as old as the previews is not told apart from them
    assert find_limits(package_id, "8.0.0.1", NET8, [PREVIEW], own=Limits("8", "9")).exact


@pytest.mark.parametrize(
    "rival",
    [
        # Still in the series; and an edition, whose versions winget may not all list
        Rival("Microsoft.DotNet.Runtime.Beta", ("8.0.0.1", "8.0.2")),
        Rival("Microsoft.DotNet.Runtime.Pro", ("8.0.0.1", "11.0")),
        Rival("Microsoft.DotNet.Runtime.Pro.Preview", ("8.0.0.1", "11.0")),
    ],
)
def test_other_packages_in_the_series_leave_no_limit(rival: Rival) -> None:
    limits = find_limits(
        "Microsoft.DotNet.Runtime.8", NET8[-1], NET8, [PREVIEW, rival], Limits("8", "9")
    )
    assert (limits.exact, limits.rivals) == (True, tuple(sorted((PREVIEW.id, rival.id))))


def test_only_dotnet_makes_no_preview_after_a_release() -> None:
    """Other products have betas of a series that is out already, and winget lists only some."""
    for name in ("V.App.Preview", "V.App.Beta"):
        rival = Rival(name, ("8.0.0.1", "11.0"))
        assert find_limits("V.App.8", NET8[-1], NET8, [rival], Limits("8", "9")).exact


def test_codes_and_names_compare_without_what_differs() -> None:
    code = "{4B647EA4-79D5-48B4-B7F2-1AB9014A898E}"
    assert bare_code(code) == bare_code(code[1:-1].lower()) == code[1:-1].lower()
    assert bare_name("app2(X64)") == "app2"


@pytest.mark.parametrize(
    ("name", "versions", "names"),
    [
        ("runtime21(X64)", ["21.0.9"], {"runtime21", "runtime"}),
        ("runtime2135", ["17.0.1", "21.3.5"], {"runtime2135", "runtime"}),
        ("runtime8u", ["8.0.514"], {"runtime8u", "runtime"}),
        ("runtime", ["21.0.9"], {"runtime"}),
        # A part of the name
        ("start11", ["2.5", "1.47"], {"start11"}),
        ("app3", [], {"app3"}),
        ("21", ["21.0"], {"21"}),
    ],
)
def test_a_part_of_a_version_in_a_name(name: str, versions: list[str], names: set[str]) -> None:
    found = names_of([name], versions)
    assert found.keys() == names
    assert [text for text, is_listed in found.items() if is_listed] == [name.removesuffix("(X64)")]


@pytest.mark.parametrize(
    ("package_id", "name", "other_id", "other", "same"),
    [
        ("V.Sql.15", "sql15", "V.Sql.12", "sql12", False),
        # The other one has no number, or the same, or its name has none
        ("V.Sql.15", "sql15", "V.Sql.LTS", "sql15", True),
        ("V.Sql.15", "sql15", "V.Sql", "sql12", True),
        ("V.Sql.15", "sql15", "V.SqlFX.15", "sql152", True),
        ("V.Sql.15", "sql15", "V.Sql.12", "sql", True),
        ("V.Sql.15", "sql", "V.Sql.12", "sql12", True),
        ("V.Sql.15", "sql15", "V.Tool.15", "tool15", False),
    ],
)
def test_two_packages_with_the_same_name(
    package_id: str, name: str, other_id: str, other: str, same: bool
) -> None:
    versions = ["15.20", "12.2"]
    names, others = names_of([name], versions), names_of([other], versions)
    assert have_same_name(package_id, names, other_id, others) is same
