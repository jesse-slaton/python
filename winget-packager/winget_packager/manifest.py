"""The parts of a winget manifest that a package needs, checked.

Anyone can propose a manifest, so its text is not trusted. The schema and the defaults
below are winget's own:
https://github.com/microsoft/winget-cli/tree/master/schemas/JSON/manifests
https://github.com/microsoft/winget-cli/blob/master/src/AppInstallerCommonCore/Manifest/ManifestCommon.cpp
"""

import re
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Any
from unicodedata import category

from .versions import Rival

if TYPE_CHECKING:
    from collections.abc import Callable

PACKAGE_ID = re.compile(r"[^\W_][\w&!,+@-]*(?:\.[\w&!,+@-]+)+|[0-9A-Za-z]{12,14}")
STORE_ID = re.compile(r"[0-9A-Z]{12,14}")
VERSION = re.compile(r"[A-Za-z0-9(][A-Za-z0-9 ._+~@#,()-]*")
_SHA256 = re.compile(r"[0-9A-Fa-f]{64}")

# The installers to run on each architecture of Windows, best first
ARCHITECTURES = {
    "x64": ("x64", "neutral", "x86"),
    "x86": ("x86", "neutral"),
    "arm64": ("arm64", "neutral", "x64", "x86"),
}
MSI_TYPES = ("wix", "msi")
MSIX_TYPES = ("msix", "appx")
# Best first: Windows Installer has the most reliable detection and removal, and MSIX
# has its own rules for all users of a computer.
INSTALLER_TYPES = (*MSI_TYPES, "burn", "inno", "nullsoft", "exe", *MSIX_TYPES)

# The switches that winget uses when a manifest has none
_MSI_SWITCHES = {"Silent": "/quiet /norestart", "Log": '/log "<LOGPATH>"'}
_DEFAULT_SWITCHES = {
    "burn": _MSI_SWITCHES,
    "wix": _MSI_SWITCHES,
    "msi": _MSI_SWITCHES,
    "nullsoft": {"Silent": "/S"},
    "inno": {
        "Silent": "/SP- /VERYSILENT /SUPPRESSMSGBOXES /NORESTART",
        "Log": '/LOG="<LOGPATH>"',
    },
}
# Only the exit codes that the scripts treat in another way than any other failure
_MSI_CODES = {3010: "rebootRequiredToFinish", 1641: "rebootInitiated", 1618: "installInProgress"}
_DEFAULT_CODES = {
    **dict.fromkeys(("burn", "wix", "msi"), _MSI_CODES),
    "inno": {8: "rebootRequiredForInstall"},
}
# An installer inherits these also when it has them without content
_NEVER_EMPTY = {
    "AppsAndFeaturesEntries",
    "Dependencies",
    "NestedInstallerFiles",
    "NestedInstallerType",
    "ProductCode",
}


@dataclass(frozen=True)
class Installer:
    """One installer of a package version.

    ``problem`` says why no Tanium Deploy package can use it; empty when one can. An
    empty ``scope`` or ``locale`` is one that the manifest does not declare.
    """

    type: str
    architecture: str
    scope: str
    locale: str
    url: str
    sha256: str
    nested_file: str = ""  # path of the installer in a ZIP file
    arguments: str = ""
    upgrade_arguments: str = ""
    success_codes: tuple[int, ...] = ()
    codes: dict[int, str] = field(default_factory=dict)  # exit code -> winget's meaning
    # How Windows lists the software; the name, version and publisher only when they differ
    # from those of the package
    product_codes: tuple[str, ...] = ()
    upgrade_codes: tuple[str, ...] = ()
    display_name: str = ""
    display_version: str = ""
    display_publisher: str = ""
    upgrade_behavior: str = "install"
    elevation: str = ""
    minimum_build: int = 0
    unsupported_architectures: tuple[str, ...] = ()
    dependencies: tuple[tuple[str, str], ...] = ()  # package ID and minimum version
    other_dependencies: tuple[str, ...] = ()
    problem: str = ""

    @property
    def is_zip(self) -> bool:
        """Whether the download is a ZIP file with the installer in it."""
        return bool(self.nested_file)


@dataclass(frozen=True)
class Package:
    """One version of a package."""

    id: str
    version: str
    name: str
    publisher: str
    license: str
    homepage: str
    installers: tuple[Installer, ...]
    # All versions, as the source and as Windows shows them, and what this can be mistaken for
    versions: tuple[str, ...] = ()
    rivals: tuple[Rival, ...] = ()
    # What the index has about all versions: names and publishers as winget compares them, and
    # product codes
    known_names: tuple[str, ...] = ()
    known_publishers: tuple[str, ...] = ()
    known_codes: tuple[str, ...] = ()
    agreements: tuple[str, ...] = ()
    icon_url: str = ""
    icon_sha256: str = ""


def _printable(value: Any) -> str:
    """Return a manifest value as it is, when it is text without control characters."""
    if isinstance(value, dict | list):
        raise ValueError(f"The manifest has {type(value).__name__} instead of text")
    text = str(value or "")
    # Python does not count the other kinds of space as printable
    if any(not char.isprintable() and category(char) != "Zs" for char in text):
        raise ValueError(f"The manifest has control characters in {text!r}")
    return text


def _text(value: Any) -> str:
    """Return a manifest value to show, as one line in which any white space is one space."""
    return _printable(" ".join(value.split()) if isinstance(value, str) else value)


def _switch(value: Any) -> str:
    """Return a switch as one line. Spaces count in it, as in a path."""
    if isinstance(value, str):
        value = re.sub(r"[\t\r\n]+", " ", value).strip(" ")
    return _printable(value)


def _pattern(value: Any, pattern: re.Pattern[str], what: str) -> str:
    """Return a manifest value that must match a pattern."""
    if pattern.fullmatch(str(value)) is None:
        raise ValueError(f"The manifest has an unexpected {what}: {value!r}")
    return str(value)


def _list(value: Any) -> list[Any]:
    """Return a list in the manifest, which can be missing."""
    if not isinstance(value or [], list):
        raise ValueError(f"The manifest has {type(value).__name__} instead of a list")
    return value or []


def _agreement(fields: dict[str, Any]) -> str:
    """Return one agreement of the publisher as text: its label, what it says and its address."""
    label, *rest = (
        _text(fields.get(name)) for name in ("AgreementLabel", "Agreement", "AgreementUrl")
    )
    return ": ".join(filter(None, (label, " ".join(filter(None, rest)))))


def _exit_code(value: Any) -> int:
    """Read an exit code, also a hexadecimal one, as PowerShell shows it: signed, 32 bits."""
    text = _text(value).lower()
    number = int(text, 16 if text.startswith("0x") else 10)
    return (number + 2**31) % 2**32 - 2**31


def _is_true(value: Any) -> bool:
    return str(value).lower() == "true"


def _own(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the fields that an installer has itself: false and an empty list count too."""
    own = {name: value for name, value in entry.items() if value not in (None, "")}
    for name in _NEVER_EMPTY & own.keys():
        value = own[name]
        if not (any(value.values()) if isinstance(value, dict) else value):
            del own[name]
    return own


def _inherit(manifest: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """Add the fields of the whole manifest that an installer does not have itself.

    winget does this for each switch, and for every other field as a whole.
    """
    fields = {**manifest, **_own(entry)}
    fields["InstallerSwitches"] = {
        name: value
        for part in (manifest, entry)
        for name, value in (part.get("InstallerSwitches") or {}).items()
        if value is not None
    }
    return fields


def _nested_file(fields: dict[str, Any]) -> str:
    """Return the path of the one installer in a ZIP file."""
    files = _list(fields.get("NestedInstallerFiles"))
    path = _printable(files[0]["RelativeFilePath"]) if len(files) == 1 else ""
    parts = PureWindowsPath(path).parts
    if (
        not all(part.strip(" .") for part in parts or [""])
        or ":" in path
        or path.startswith(("\\", "/"))
    ):
        raise ValueError(f"The manifest has an unexpected file in a ZIP file: {path!r}")
    return str(PureWindowsPath(path))


def _find_problem(fields: dict[str, Any], kind: str, silent: str) -> str:
    """Tell why an installer cannot be used in a package, or return an empty string."""
    modes = _list(fields.get("InstallModes")) or ["silent"]
    installed = {str(e.get("InstallerType")) for e in _list(fields.get("AppsAndFeaturesEntries"))}
    authentication = (fields.get("Authentication") or {}).get("AuthenticationType", "none")
    problems = {
        "Microsoft gives this Store app only to signed-in computers": kind == "msstore",
        "winget itself places these files, there is no installer": kind == "portable",
        f"the installer type {kind} is not supported": kind not in INSTALLER_TYPES,
        "it needs a sign-in": authentication != "none",
        "its publisher does not allow offline downloads": _is_true(
            fields.get("DownloadCommandProhibited")
        ),
        "its address is not https": not str(fields.get("InstallerUrl")).startswith("https://"),
        "it has no SHA-256": not _SHA256.fullmatch(str(fields.get("InstallerSha256"))),
        "it has no silent mode": kind not in MSIX_TYPES
        and (not silent or not any(str(mode).startswith("silent") for mode in modes)),
        "it adds MSIX packages, which are not in the list of installed software": (
            kind not in MSIX_TYPES and bool(installed) and installed <= set(MSIX_TYPES)
        ),
        "its version is unknown, so no rule can detect it": (
            # The files of these say their version themselves
            kind not in (*MSI_TYPES, *MSIX_TYPES)
            and str(fields["PackageVersion"]).lower() == "unknown"
            and not any(e.get("DisplayVersion") for e in fields.get("AppsAndFeaturesEntries") or [])
        ),
        "it needs an installation folder": _is_true(fields.get("InstallLocationRequired")),
    }
    return next((text for text, applies in problems.items() if applies), "")


def _parse_installer(fields: dict[str, Any]) -> Installer:
    """Read one installer, whose fields include those of the whole manifest."""
    kind = _text(fields["InstallerType"]).lower()
    in_zip = kind == "zip"
    if in_zip:
        kind = _text(fields.get("NestedInstallerType")).lower()

    switches = _DEFAULT_SWITCHES.get(kind, {}) | {
        name: _switch(value) for name, value in fields["InstallerSwitches"].items()
    }
    modes = _list(fields.get("InstallModes"))
    order = ["Silent", "SilentWithProgress"]
    if "silentWithProgress" in modes and "silent" not in modes:
        order.reverse()
    silent = next(filter(None, map(switches.get, order)), "")
    arguments = [silent, switches.get("Log", ""), switches.get("Custom", "")]
    problem = _find_problem(fields, kind, silent)

    # A bundle can list the entries of its parts too
    own = [
        entry
        for entry in _list(fields.get("AppsAndFeaturesEntries"))
        if _text(entry.get("InstallerType") or kind).lower() == kind
    ]
    codes = [_text(e.get("ProductCode")) for e in own] + [_text(fields.get("ProductCode"))]
    entry = own[0] if own else {}
    success_codes = tuple(map(_exit_code, _list(fields.get("InstallerSuccessCodes"))))
    default_codes = _DEFAULT_CODES.get(kind, {})
    dependencies = fields.get("Dependencies") or {}
    build = re.fullmatch(r"10\.0\.([0-9]+)(?:\.[0-9]+)?", str(fields.get("MinimumOSVersion")))
    return Installer(
        type=kind,
        architecture=_text(fields["Architecture"]).lower(),
        # winget ignores the scope of these too: they install in either
        scope="" if kind in MSIX_TYPES else _text(fields.get("Scope")).lower(),
        locale=_text(fields.get("InstallerLocale")),
        url=_text(fields.get("InstallerUrl")),
        sha256=str(fields.get("InstallerSha256") or "").lower(),
        nested_file=_nested_file(fields) if in_zip and not problem else "",
        arguments=" ".join(filter(None, arguments)),
        upgrade_arguments=switches.get("Upgrade", ""),
        success_codes=success_codes,
        codes={code: default_codes[code] for code in default_codes if code not in success_codes}
        | {
            _exit_code(code["InstallerReturnCode"]): _text(code["ReturnResponse"])
            for code in _list(fields.get("ExpectedReturnCodes"))
        },
        product_codes=tuple(dict.fromkeys(filter(None, codes))),
        upgrade_codes=tuple(filter(None, (_text(e.get("UpgradeCode")) for e in own))),
        display_name=_text(entry.get("DisplayName")),
        display_version=_text(entry.get("DisplayVersion")),
        display_publisher=_text(entry.get("Publisher")),
        upgrade_behavior=_text(fields.get("UpgradeBehavior")) or "install",
        elevation=_text(fields.get("ElevationRequirement")),
        minimum_build=int(build[1]) if build else 0,
        unsupported_architectures=tuple(
            _text(name).lower() for name in _list(fields.get("UnsupportedOSArchitectures"))
        ),
        dependencies=tuple(
            (
                _pattern(item["PackageIdentifier"], PACKAGE_ID, "dependency"),
                _text(item.get("MinimumVersion")),
            )
            for item in _list(dependencies.get("PackageDependencies"))
        ),
        other_dependencies=tuple(
            _text(item)
            for kind in ("WindowsFeatures", "WindowsLibraries", "ExternalDependencies")
            for item in _list(dependencies.get(kind))
        ),
        problem=problem,
    )


def parse_package(manifest: dict[str, Any]) -> Package:
    """Read a merged manifest: one document with every installer and the default locale.

    Raises:
        ValueError: If a part that ends up in a path, a script or a rule is not as expected
    """
    try:
        icons = [
            icon
            for icon in _list(manifest.get("Icons"))
            if str(icon["IconUrl"]).startswith("https://")
            and _SHA256.fullmatch(str(icon.get("IconSha256")))
        ]
        return Package(
            id=_pattern(manifest["PackageIdentifier"], PACKAGE_ID, "package ID"),
            version=_pattern(manifest["PackageVersion"], VERSION, "version"),
            name=_text(manifest["PackageName"]),
            publisher=_text(manifest["Publisher"]),
            license=_text(manifest.get("License")),
            homepage=_text(manifest.get("PackageUrl") or manifest.get("PublisherUrl")),
            installers=tuple(
                _parse_installer(_inherit(manifest, entry))
                for entry in _list(manifest["Installers"])
            ),
            agreements=tuple(filter(None, map(_agreement, _list(manifest.get("Agreements"))))),
            icon_url=_text(icons[0]["IconUrl"]) if icons else "",
            icon_sha256=str(icons[0]["IconSha256"]).lower() if icons else "",
        )
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"The manifest is not as expected: {error!r}") from error


def select_installer(
    package: Package,
    architecture: str,
    scope: str,
    locale: str | None = None,
    installer_type: str | None = None,
) -> Installer:
    """Choose the installer for a kind of computer.

    Args:
        package: The package
        architecture: One of ARCHITECTURES: that of Windows
        scope: machine or user
        locale: Only an installer for this locale; None prefers English or any
        installer_type: Only this type; None takes the first of INSTALLER_TYPES

    Raises:
        ValueError: If no installer fits
    """
    architectures = ARCHITECTURES[architecture]
    # As SYSTEM an installer has administrator rights, and as the active user it has none
    wrong_elevation = "elevationProhibited" if scope == "machine" else "elevationRequired"
    checks: dict[str, Callable[[Installer], bool]] = {
        f"for {architecture} Windows": lambda i: (
            i.architecture in architectures and architecture not in i.unsupported_architectures
        ),
        f"for the scope {scope}": lambda i: (
            i.scope in ("", scope) and i.elevation != wrong_elevation
        ),
        f"for the locale {locale}": lambda i: locale is None or i.locale.lower() == locale.lower(),
        f"of the type {installer_type}": lambda i: installer_type in (None, i.type),
    }
    found = list(package.installers)
    for what, fits in checks.items():
        found = [installer for installer in found if fits(installer)]
        if not found:
            raise ValueError(f"{package.id} {package.version} has no installer {what}")
    usable = [installer for installer in found if not installer.problem]
    if not usable:
        problems = "; ".join(dict.fromkeys(f"{i.type}: {i.problem}" for i in found))
        raise ValueError(f"No installer of {package.id} can be packaged ({problems})")

    def order(installer: Installer) -> tuple[int, bool, int, int]:
        """What to prefer, in the order in which winget compares two installers."""
        language = installer.locale.lower()
        return (
            0 if language in ("", "en-us") else 1 if language.partition("-")[0] == "en" else 2,
            not installer.scope,
            architectures.index(installer.architecture),
            INSTALLER_TYPES.index(installer.type),
        )

    return min(usable, key=order)
