"""Tests for reading manifests and choosing an installer."""

from typing import Any

import pytest

from winget_packager.manifest import Installer, Package, parse_package, select_installer

HASH = "AB" * 32


def make_manifest(*installers: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """A merged manifest whose installers have the required fields."""
    required = {
        "Architecture": "x64",
        "InstallerUrl": "https://example.com/setup",
        "InstallerSha256": HASH,
    }
    return {
        "PackageIdentifier": "Vendor.App",
        "PackageVersion": "1.10",
        "PackageName": "App",
        "Publisher": "Vendor",
        "License": "MIT",
        "InstallerType": "wix",
        "Installers": [{**required, **installer} for installer in installers or [{}]],
        **fields,
    }


def parse_one(**fields: Any) -> Installer:
    """Read the only installer of a manifest with these fields for the installer."""
    return parse_package(make_manifest(fields)).installers[0]


def test_the_package_is_read() -> None:
    icon = {"IconUrl": "https://example.com/a.ico", "IconSha256": HASH}
    skipped = {"IconUrl": "http://example.com/b.ico", "IconSha256": HASH}
    package = parse_package(
        make_manifest(
            Icons=[skipped, {"IconUrl": "https://x/"}, icon], PackageUrl="https://example.com"
        )
    )
    assert (package.id, package.version, package.name) == ("Vendor.App", "1.10", "App")
    assert (package.publisher, package.license) == ("Vendor", "MIT")
    assert package.homepage == "https://example.com"
    assert (package.icon_url, package.icon_sha256) == (icon["IconUrl"], HASH.lower())


def test_agreements_are_kept() -> None:
    agreements = [
        {"AgreementLabel": "Terms", "Agreement": "Read\nthis", "AgreementUrl": "https://x"},
        {"AgreementLabel": "Pricing", "Agreement": "Free"},
        {"AgreementUrl": "https://y"},
        {"AgreementLabel": "", "Agreement": None},
    ]
    package = parse_package(make_manifest(Agreements=agreements))
    assert package.agreements == ("Terms: Read this https://x", "Pricing: Free", "https://y")
    assert parse_package(make_manifest()).agreements == ()


def test_installers_inherit_what_they_do_not_say() -> None:
    package = parse_package(
        make_manifest(
            {"Scope": "user", "InstallerSwitches": {"Custom": "/own"}},
            {"InstallerType": "inno"},
            Scope="machine",
            InstallerSwitches={"Custom": "/all", "Silent": "/quiet"},
        )
    )
    first, second = package.installers
    assert (first.type, first.scope, second.type, second.scope) == (
        *("wix", "user"),
        *("inno", "machine"),
    )
    assert first.arguments == '/quiet /log "<LOGPATH>" /own'
    assert second.arguments == '/quiet /LOG="<LOGPATH>" /all'


@pytest.mark.parametrize(
    ("kind", "arguments"),
    [
        *((kind, '/quiet /norestart /log "<LOGPATH>"') for kind in ("wix", "msi", "burn")),
        ("inno", '/SP- /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="<LOGPATH>"'),
        ("nullsoft", "/S"),
        ("msix", ""),
    ],
)
def test_the_default_switches_are_those_of_winget(kind: str, arguments: str) -> None:
    installer = parse_one(InstallerType=kind)
    assert (installer.arguments, installer.problem) == (arguments, "")


def test_silent_with_progress_is_the_second_choice() -> None:
    switches = {"SilentWithProgress": "/passive", "Upgrade": "/up", "Interactive": "/ui"}
    installer = parse_one(InstallerType="exe", InstallerSwitches=switches)
    assert (installer.arguments, installer.upgrade_arguments) == ("/passive", "/up")
    switches["Silent"] = "/q"
    assert parse_one(InstallerType="exe", InstallerSwitches=switches).arguments == "/q"


@pytest.mark.parametrize(
    ("modes", "arguments"),
    [
        ([], "/q"),
        (["interactive", "silent", "silentWithProgress"], "/q"),
        (["interactive", "silentWithProgress"], "/passive"),
    ],
)
def test_the_switch_is_of_a_mode_that_the_installer_has(modes: list[str], arguments: str) -> None:
    switches = {"Silent": "/q", "SilentWithProgress": "/passive"}
    installer = parse_one(InstallerType="exe", InstallModes=modes, InstallerSwitches=switches)
    assert (installer.arguments, installer.problem) == (arguments, "")


def test_a_switch_without_a_value_is_no_switch() -> None:
    assert parse_one(InstallerSwitches={"Silent": None}) == parse_one()
    package = parse_package(
        make_manifest(
            {"InstallerType": "exe", "InstallerSwitches": {"Silent": None}},
            InstallerSwitches={"Silent": "/all"},
        )
    )
    assert package.installers[0].arguments == "/all"


def test_an_installer_can_undo_what_it_would_inherit() -> None:
    whole: dict[str, Any] = {
        "DownloadCommandProhibited": True,
        "InstallLocationRequired": True,
        "InstallerSuccessCodes": [5],
        "ExpectedReturnCodes": [{"InstallerReturnCode": 6, "ReturnResponse": "diskFull"}],
    }
    own: dict[str, Any] = {
        "InstallerType": "nullsoft",
        "DownloadCommandProhibited": False,
        "InstallLocationRequired": False,
        "InstallerSuccessCodes": [],
        "ExpectedReturnCodes": [],
    }
    nothing = {"InstallerType": "nullsoft", **dict.fromkeys(whole)}
    undone, inherited = parse_package(make_manifest(own, nothing, **whole)).installers
    assert (undone.problem, undone.success_codes, undone.codes) == ("", (), {})
    assert inherited.problem == "its publisher does not allow offline downloads"
    assert (inherited.success_codes, inherited.codes) == ((5,), {6: "diskFull"})


def test_what_an_installer_inherits_also_when_it_is_empty() -> None:
    whole: dict[str, Any] = {
        "ProductCode": "{A}",
        "AppsAndFeaturesEntries": [{"DisplayName": "Listed"}],
        "Dependencies": {"PackageDependencies": [{"PackageIdentifier": "Vendor.Lib"}]},
        "NestedInstallerType": "wix",
        "NestedInstallerFiles": [{"RelativeFilePath": "a.msi"}],
    }
    empty = {
        "InstallerType": "zip",
        "ProductCode": "",
        "AppsAndFeaturesEntries": [],
        "Dependencies": {"PackageDependencies": []},
        "NestedInstallerType": "",
        "NestedInstallerFiles": [],
    }
    first, second = parse_package(
        make_manifest(empty, {"InstallerType": "zip"}, **whole)
    ).installers
    assert first == second
    assert (first.display_name, first.product_codes, first.nested_file, first.dependencies) == (
        *("Listed", ("{A}",), "a.msi"),
        (("Vendor.Lib", ""),),
    )


@pytest.mark.parametrize("space", ["  ", "\u00a0", "\u3000"])
def test_every_kind_of_space_counts(space: str) -> None:
    installer = parse_one(
        InstallerType="zip",
        NestedInstallerType="exe",
        NestedInstallerFiles=[{"RelativeFilePath": f" a{space}b/setup.exe"}],
        InstallerSwitches={"Silent": f'/DIR="C:\\a{space}b"'},
    )
    assert installer.nested_file == f" a{space}b\\setup.exe"
    assert installer.arguments == f'/DIR="C:\\a{space}b"'


def test_spaces_count_in_paths_and_switches() -> None:
    installer = parse_one(
        InstallerType="zip",
        NestedInstallerType="exe",
        NestedInstallerFiles=[{"RelativeFilePath": "app  files/setup.exe"}],
        InstallerSwitches={"Silent": '/S\n/DIR="C:\\Acme  Tools" ', "Upgrade": "/a  b"},
    )
    assert installer.nested_file == "app  files\\setup.exe"
    assert installer.arguments == '/S /DIR="C:\\Acme  Tools"'
    assert installer.upgrade_arguments == "/a  b"


def test_a_code_that_means_success_has_no_other_meaning() -> None:
    installer = parse_one(InstallerSuccessCodes=[1618])
    assert installer.success_codes == (1618,)
    assert sorted(installer.codes) == [1641, 3010]


def test_exit_codes_are_signed_numbers() -> None:
    installer = parse_one(
        InstallerSuccessCodes=["-5", "4294967291", "0x8004070B", 5],
        ExpectedReturnCodes=[
            {"InstallerReturnCode": "2147942401", "ReturnResponse": "custom"},
            {"InstallerReturnCode": 3010, "ReturnResponse": "fileInUse"},
        ],
    )
    assert installer.success_codes == (-5, -5, -2147219701, 5)
    assert installer.codes[-2147024895] == "custom"
    assert installer.codes[3010] == "fileInUse"
    assert installer.codes[1641] == "rebootInitiated"


def test_the_entry_of_the_installer_itself_is_used() -> None:
    entries = [
        {"DisplayName": "Part", "InstallerType": "msi", "ProductCode": "{P}", "UpgradeCode": "{U}"},
        {
            "DisplayName": "App  2",
            "DisplayVersion": "2.0",
            "ProductCode": "{B}",
            "Publisher": "Other",
            "UpgradeCode": "{V}",
        },
        {"ProductCode": "{C}", "InstallerType": "Burn"},
    ]
    installer = parse_one(InstallerType="burn", AppsAndFeaturesEntries=entries, ProductCode="{A}")
    assert (installer.display_name, installer.display_version) == ("App 2", "2.0")
    assert installer.display_publisher == "Other"
    assert installer.product_codes == ("{B}", "{C}", "{A}")
    assert installer.upgrade_codes == ("{V}",)
    assert parse_one(ProductCode="{A}").product_codes == ("{A}",)
    assert parse_one().product_codes == ()


def test_dependencies_and_windows_versions() -> None:
    dependencies = {
        "PackageDependencies": [
            {"PackageIdentifier": "Microsoft.VCRedist.2015+.x64", "MinimumVersion": "14.0"},
            {"PackageIdentifier": "Other.App"},
        ],
        "WindowsFeatures": ["NetFx3"],
        "ExternalDependencies": ["Java"],
    }
    installer = parse_one(
        Dependencies=dependencies,
        MinimumOSVersion="10.0.19041.0",
        UnsupportedOSArchitectures=["ARM64"],
    )
    assert installer.dependencies == (("Microsoft.VCRedist.2015+.x64", "14.0"), ("Other.App", ""))
    assert installer.other_dependencies == ("NetFx3", "Java")
    assert (installer.minimum_build, installer.unsupported_architectures) == (19041, ("arm64",))
    assert parse_one(MinimumOSVersion="6.1.0.0").minimum_build == 0


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"InstallerType": "msstore"}, "signed-in computers"),
        ({"InstallerType": "portable"}, "winget itself places these files"),
        ({"InstallerType": "zip", "NestedInstallerType": "portable"}, "winget itself places"),
        ({"InstallerType": "font"}, "type font is not supported"),
        ({"Authentication": {"AuthenticationType": "microsoftEntraId"}}, "needs a sign-in"),
        ({"DownloadCommandProhibited": "true"}, "does not allow offline downloads"),
        ({"DownloadCommandProhibited": True}, "does not allow offline downloads"),
        ({"InstallerUrl": "http://example.com/setup"}, "not https"),
        ({"InstallerSha256": "12"}, "no SHA-256"),
        ({"InstallerType": "exe"}, "no silent mode"),
        ({"InstallModes": ["interactive"]}, "no silent mode"),
        ({"AppsAndFeaturesEntries": [{"InstallerType": "msix"}]}, "it adds MSIX packages"),
        ({"PackageVersion": "Unknown", "InstallerType": "nullsoft"}, "its version is unknown"),
        ({"InstallLocationRequired": "true"}, "needs an installation folder"),
    ],
)
def test_an_installer_that_cannot_be_used_says_why(fields: dict[str, Any], problem: str) -> None:
    package = parse_package(make_manifest(fields))
    assert problem in package.installers[0].problem
    with pytest.raises(ValueError, match=problem):
        select_installer(package, "x64", "machine")


def test_an_unknown_version_can_be_given_by_the_installer() -> None:
    entries = [{"DisplayVersion": "2.0"}]
    installer = parse_one(PackageVersion="Unknown", AppsAndFeaturesEntries=entries)
    assert (installer.problem, installer.display_version) == ("", "2.0")
    # The file says it, and the tool reads that later
    for kind in ("msi", "wix", "msix", "appx"):
        assert not parse_one(PackageVersion="Unknown", InstallerType=kind).problem


def test_an_installer_in_a_zip() -> None:
    nested = [{"RelativeFilePath": "app/setup.msi"}]
    installer = parse_one(
        InstallerType="zip", NestedInstallerType="msi", NestedInstallerFiles=nested
    )
    assert (installer.type, installer.nested_file) == ("msi", r"app\setup.msi")
    assert installer.is_zip


@pytest.mark.parametrize(
    "paths",
    [
        *([r"..\x.msi"], [r"a\..\..\x"], [r"a\.. \x"], [r"C:\x"], ["C:x"], ["/x"], [r"\x"]),
        *([""], [" "], ["a", "b"]),
    ],
)
def test_a_zip_path_stays_in_the_zip(paths: list[str]) -> None:
    files = [{"RelativeFilePath": path} for path in paths]
    with pytest.raises(ValueError, match="unexpected file in a ZIP"):
        parse_one(InstallerType="zip", NestedInstallerType="msi", NestedInstallerFiles=files)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"PackageIdentifier": "../../etc"}, "unexpected package ID"),
        ({"PackageIdentifier": "Vendor.App'; x"}, "unexpected package ID"),
        ({"PackageIdentifier": "Vendor.."}, "unexpected package ID"),
        ({"PackageVersion": r"1.0\..\x"}, "unexpected version"),
        ({"PackageVersion": "1.0\n"}, "unexpected version"),
        ({"PackageVersion": "../1"}, "unexpected version"),
        ({"PackageVersion": "1'; x"}, "unexpected version"),
        ({"PackageName": "App\x1b[2J"}, "control characters"),
        ({"PackageName": "App\u202eppA"}, "control characters"),
        ({"InstallerSwitches": {"Custom": "a\0b"}}, "control characters"),
        ({"InstallerSwitches": ["x"]}, "not as expected"),
        (
            {
                "InstallerType": "zip",
                "NestedInstallerType": "msi",
                "NestedInstallerFiles": [{"RelativeFilePath": "a\nb.msi"}],
            },
            "control characters",
        ),
        ({"PackageName": ["App"]}, "list instead of text"),
        ({"License": {"a": "b"}}, "dict instead of text"),
        ({"UnsupportedOSArchitectures": "x64"}, "str instead of a list"),
        ({"Installers": {"Architecture": "x64"}}, "dict instead of a list"),
        ({"InstallModes": "silent"}, "str instead of a list"),
        ({"InstallerSuccessCodes": ["ten"]}, "invalid literal"),
        ({"Installers": [{"InstallerType": "msi"}]}, "not as expected: KeyError"),
        (
            {"Dependencies": {"PackageDependencies": [{"PackageIdentifier": "../x"}]}},
            "unexpected dependency",
        ),
    ],
)
def test_hostile_values_are_refused(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_package(make_manifest(**fields))


def test_text_becomes_one_line() -> None:
    assert parse_package(make_manifest(PackageName=" App\n\tTwo ")).name == "App Two"


def choose(*installers: dict[str, Any], **options: Any) -> Installer:
    """Choose for 64-bit Windows and the whole computer, unless the options differ."""
    arguments = {"architecture": "x64", "scope": "machine", **options}
    return select_installer(parse_package(make_manifest(*installers)), **arguments)


@pytest.mark.parametrize(
    ("windows", "installer"), [("x64", "neutral"), ("x86", "x86"), ("arm64", "arm64")]
)
def test_the_architecture_that_fits_best(windows: str, installer: str) -> None:
    installers = [{"Architecture": name} for name in ("x86", "neutral", "arm64", "arm")]
    assert choose(*installers, architecture=windows).architecture == installer


def test_an_architecture_can_be_excluded() -> None:
    excluded = {"Architecture": "x86", "UnsupportedOSArchitectures": ["x64"]}
    with pytest.raises(ValueError, match=r"Vendor.App 1.10 has no installer for x64 Windows"):
        choose(excluded)


def test_the_scope() -> None:
    declared = {"Scope": "machine", "InstallerType": "nullsoft"}
    unknown, user = {"InstallerType": "msi"}, {"Scope": "user"}
    assert choose(unknown, user, declared).scope == "machine"
    assert choose(unknown, user, declared, scope="user").scope == "user"
    assert choose(user, unknown).type == "msi"
    with pytest.raises(ValueError, match="no installer for the scope machine"):
        choose(user)
    # winget ignores what the manifest says about these
    assert choose({"Scope": "user", "InstallerType": "msix"}).type == "msix"


@pytest.mark.parametrize(
    ("elevation", "fits", "other"),
    [("elevationProhibited", "user", "machine"), ("elevationRequired", "machine", "user")],
)
def test_the_elevation_must_fit_the_scope(elevation: str, fits: str, other: str) -> None:
    installer = {"ElevationRequirement": elevation}
    assert choose(installer, scope=fits).elevation == elevation
    with pytest.raises(ValueError, match=f"for the scope {other}"):
        choose(installer, scope=other)


def test_the_locale() -> None:
    german, english = {"InstallerLocale": "de-DE"}, {"InstallerLocale": "en-US"}
    assert choose(german, english).locale == "en-US"
    assert choose(german, english, {}).locale == "en-US"
    british = {"InstallerLocale": "en-GB"}
    assert choose(german, british).locale == "en-GB"
    assert choose(british, english).locale == "en-US"
    assert choose(english, german, locale="de-de").locale == "de-DE"
    assert choose(german).locale == "de-DE"
    with pytest.raises(ValueError, match="for the locale fr-FR"):
        choose(german, english, locale="fr-FR")


def test_the_locale_counts_first_then_the_scope_then_the_architecture() -> None:
    german = {"InstallerLocale": "de-DE", "Scope": "machine", "Architecture": "x64"}
    unknown = {"InstallerLocale": "en-US", "Architecture": "x64"}
    declared = {"InstallerLocale": "en-US", "Scope": "machine", "Architecture": "x86"}
    assert choose(german, unknown).scope == ""
    assert choose(german, unknown, declared).architecture == "x86"


def test_the_type() -> None:
    kinds = [{"InstallerType": kind} for kind in ("msix", "nullsoft", "inno", "portable", "msi")]
    assert choose(*kinds).type == "msi"
    assert choose(*kinds, installer_type="msix").type == "msix"
    with pytest.raises(ValueError, match="of the type burn"):
        choose(*kinds, installer_type="burn")


def test_a_usable_installer_wins_over_a_better_match() -> None:
    portable = {"InstallerType": "portable"}
    assert choose(portable, {"Architecture": "x86"}).architecture == "x86"
    package = parse_package(make_manifest(portable))
    assert isinstance(package, Package)
    with pytest.raises(ValueError, match=r"No installer of Vendor.App can be packaged \(portable"):
        select_installer(package, "x64", "machine")
