"""Builds the package: its installer, and what Tanium Deploy must know about it."""

import hashlib
import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from tanium_common.metadata import TaniumDeployMetadata
from tanium_common.powershell import script_command

from .installer_files import MsixPackage, file_extension, inspect
from .manifest import MSI_TYPES, VERSION, Installer, Package
from .matching import has_unusual_remark, is_known, names_series
from .msi import MsiProduct
from .script_generator import Software, describe_limits
from .versions import Rival

_WINDOWS = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
_ALL_USERS_APPS = (
    r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Appx\AppxAllUserStore\Applications"
)
# Seconds. Manifests say nothing about time or memory, so these are starting points.
_TIMEOUT = 60 * 60
_MEMORY_MB = 512
# Which computers can always run an installer, in Tanium's names
_COMPUTERS = {
    "x86": ("x86", "x64", "ARM64"),
    "neutral": ("x86", "x64", "ARM64"),
    "x64": ("x64",),
    "arm64": ("ARM64",),
}


@dataclass(frozen=True)
class Target:
    """The computers that a package is for."""

    architecture: str = "x64"
    user: bool = False  # install for the active user instead of the computer
    os_edition_id: str | None = None
    os_product_name: str | None = None
    os_build: str | None = None


@dataclass(frozen=True)
class Rules:
    """Suggested applicability rules, in the words of Tanium's documentation."""

    name_pattern: str
    requirements: str
    update_detection: str
    verification: str


@dataclass(frozen=True)
class Item:
    """A winget package whose installer is downloaded and checked."""

    package: Package
    software: Software
    msix: MsixPackage | None = None
    warnings: tuple[str, ...] = ()


# Windows takes these for devices, also with an extension
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.IGNORECASE)


def safe_name(*parts: str) -> str:
    """Return texts joined with hyphens as a name that is good for a file on every system.

    Different texts never get the same name: one package would replace the other. So a name
    that is not just the texts ends with a hash, after a character that no other name has.
    """
    text = "-".join(parts)
    name = re.sub(r"[^A-Za-z0-9._+-]", "_", text)
    if _DEVICE.match(name):
        name = f"_{name}"
    # V.App-1 and 2 look like V.App and 1-2
    if name == text and not any("-" in part for part in parts[:-1]):
        return name
    return f"{name}~{hashlib.sha256(chr(0).join(parts).encode()).hexdigest()[:8]}"


def fetch_item(
    package: Package,
    installer: Installer,
    target: Target,
    folder: Path,
    download: Callable[[str, str, Path], None],
) -> Item:
    """Download an installer, and describe what it installs.

    Args:
        package: The winget package
        installer: The installer to use
        target: The computers that the package is for
        folder: Where to save the file: a folder of this build alone, because another
            installer of the same version would get the same name
        download: Saves an address with a SHA-256 to a path, or raises ValueError

    Raises:
        ValueError: If the file is not the one that the manifest describes, or cannot be
            installed on its own, the target is too old for it, or nothing tells the
            software from another series
    """
    if target.os_build and int(target.os_build) < installer.minimum_build:
        raise ValueError(
            f"{package.id} needs Windows build {installer.minimum_build}, not {target.os_build}"
        )
    name = safe_name(package.id, package.version) + file_extension(installer)
    download(installer.url, installer.sha256, folder / name)
    details = inspect(folder / name, installer, target.architecture)
    msix = details if isinstance(details, MsixPackage) else None
    if isinstance(details, MsiProduct):
        # What Windows will show, whatever the manifest says
        installer = replace(
            installer,
            display_name=details.name,
            display_version=details.version,
            display_publisher=details.publisher,
            product_codes=tuple(dict.fromkeys((details.product_code, *installer.product_codes))),
            upgrade_codes=tuple(filter(None, (details.upgrade_code,))) or installer.upgrade_codes,
        )
        if not is_known(package, details.name, details.publisher):
            # Its rivals are unknown, and so are their codes. Only the file proves its own code
            what = f"other software named {details.name!r} (winget has another name for this one)"
            package = replace(package, rivals=(*package.rivals, Rival(what, (), lists_codes=False)))
            installer = replace(installer, product_codes=(details.product_code,))
    if msix and msix.is_framework:
        raise ValueError(f"{package.id} is a part of other apps, and not installed on its own")

    if installer.type in MSI_TYPES and not target.user and "ALLUSERS" not in installer.arguments:
        # Some would otherwise install into the profile of SYSTEM
        installer = replace(installer, arguments=f"{installer.arguments} ALLUSERS=1")
    version = installer.display_version or package.version
    if msix:
        version = msix.app_version if target.user else msix.version
    if VERSION.fullmatch(version) is None:
        raise ValueError(f"{package.id} has an unexpected version in Windows' list: {version!r}")
    identity = ""
    if msix:
        # It ends up in a rule, and has parts that nothing has checked, such as a resource ID
        if re.fullmatch(r"[A-Za-z0-9.~_-]+", msix.full_name) is None:
            raise ValueError(f"The MSIX package has an unexpected name: {msix.full_name!r}")
        identity = f"{msix.name}_{msix.full_name.rpartition('_')[2]}"
    software = Software(package, version, name, installer, identity)
    return Item(package, software, msix, tuple(_find_warnings(software, target)))


def _find_warnings(software: Software, target: Target) -> Iterator[str]:
    """Tell what the operator must check, because the manifest leaves it open."""
    package, installer = software.package, software.installer
    if has_unusual_remark(package.name) and not (installer.display_name or software.identity):
        yield (
            f"Windows may not show the remark in the name {package.name!r}. Then the scripts and"
            " rules do not find the software"
        )
    limits = software.limits
    if limits.exact:
        yield (
            f"winget also has {', '.join(limits.rivals)}, and neither the name nor the version"
            " tells them apart. "
            + (
                "The scripts update and remove only versions whose product code winget lists for"
                " this package alone"
                if software.exact_codes
                else "The scripts refuse to update or remove anything"
            )
            + ". Tanium's rules cannot tell them apart and count them too"
        )
    elif (limits.lowest or limits.below) and not names_series(package, installer.display_name):
        yield (
            f"Only software{describe_limits(limits)} belongs to this package, and another product can"
            " have the same name. When a computer has both, Tanium's rules can take the version of"
            " one for that of the other: they can say that this version is installed, or that an"
            " update is needed, when it is not so"
        )
    if target.user and installer.elevation == "elevatesSelf":
        yield (
            "The installer can ask for administrator rights, which the user does not have."
            " Make sure that it installs without them"
        )
    if not target.user and not installer.scope and not software.identity:
        yield (
            "The manifest does not say that this installer works for the whole computer."
            " Make sure that it does not install into the profile of SYSTEM, which nobody uses"
        )
    if target.user and not installer.scope and not software.identity:
        yield (
            "The manifest does not say that this installer works for one user. Make sure that it"
            " needs no administrator rights and installs into the profile of the user"
        )


def generate_rules(item: Item, target: Target) -> Rules:
    """Generate rules that find the software by its name in Windows' list."""
    software, msix = item.software, item.msix
    pattern, version = software.name_pattern, software.version
    if msix:
        # Tanium does not say which of its names an MSIX package has
        names = (re.escape(name).replace(r"\ ", " ") for name in (msix.name, software.package.name))
        pattern, version = f"^(?:{'|'.join(names)})$".replace('"', "."), msix.app_version
    types = " or ".join(f'"{name}"' for name in software.types(target.user))
    which = f'where Name matches regex "{pattern}" and Type is {types}'

    def compare(operator: str, text: str) -> str:
        return f'Installed Application Version is {operator} "{text}" {which}'

    limits = software.limits
    missing = [f'Installed Application Name does not match regex "{pattern}" where Type is {types}']
    update = [compare("less than", version)]
    verified = [compare("greater than or equal to", version)]
    # Another product with this name does not stop an installation. When the name has the
    # series there is none, and the hidden parts of .NET have versions such as 64.136.
    is_shared = not names_series(software.package, software.installer.display_name)
    if limits.lowest:
        missing += [compare("less than", limits.lowest)] * is_shared
        update.append(compare("greater than or equal to", limits.lowest))
    if limits.below:
        missing += [compare("greater than or equal to", limits.below)] * is_shared
        verified.append(compare("less than", limits.below))
    requirements = f"({' OR '.join(missing)})" if len(missing) > 1 else missing[0]
    build = target.os_build or software.installer.minimum_build
    conditions = (
        ("CurrentBuild", "is greater than or equal to", build),
        ("EditionID", "is equal to", target.os_edition_id),
        ("ProductName", "is equal to", target.os_product_name),
    )
    conditions_met = [
        rf'Registry Data "{_WINDOWS}\{name}" {operator} "{value}"'
        for name, operator, value in conditions
        if value
    ]
    verification = " AND ".join(verified)
    if msix and not target.user:
        # An app that is there for all users, but that nobody has used yet
        verification += rf' OR Registry Path "{_ALL_USERS_APPS}\{msix.full_name}" exists'
    return Rules(
        name_pattern=pattern,
        requirements=" AND ".join([requirements, *conditions_met]),
        # Tanium applies the installation requirements only to installations
        update_detection=" AND ".join([*update, *conditions_met]),
        verification=verification,
    )


def generate_metadata(
    item: Item, target: Target, size: int, icon: str | None = None
) -> TaniumDeployMetadata:
    """Generate suggested settings for Tanium Deploy.

    Args:
        item: The package and its installer
        target: The computers that the package is for
        size: Size of all files in the package, in bytes
        icon: Name of the icon file
    """
    package, installer, rules = item.package, item.software.installer, generate_rules(item, target)
    script = safe_name(package.id)
    can_update = installer.upgrade_behavior != "deny"
    excluded = [name.lower() for name in installer.unsupported_architectures]
    computers = [
        name
        for name in ("x86", "x64", "ARM64")
        # Windows for ARM runs x64 programs too, but only the operator knows if this one works
        if name.lower() == target.architecture
        or (name in _COMPUTERS[installer.architecture] and name.lower() not in excluded)
    ]
    if item.msix and item.msix.is_bundle:
        # It can lack an app for another architecture, or have it in another version
        computers = [name for name in computers if name.lower() == target.architecture]
    return TaniumDeployMetadata(
        vendor=package.publisher,
        product_name=package.name,
        product_version=package.version,
        architecture=", ".join(computers),
        # What Tanium advises
        disk_space_mb=math.ceil(size * 3 / 1024**2),
        memory_mb=_MEMORY_MB,
        install_command=script_command(f"Install-{script}.ps1"),
        install_timeout=_TIMEOUT,
        install_success_codes=[0],
        update_command=script_command(f"Update-{script}.ps1") if can_update else None,
        update_timeout=_TIMEOUT,
        update_success_codes=[0],
        remove_command=script_command(f"Remove-{script}.ps1"),
        remove_timeout=_TIMEOUT,
        remove_success_codes=[0],
        timeout_unit="seconds",
        os_edition_id=target.os_edition_id,
        os_product_name=target.os_product_name,
        os_build=target.os_build or str(installer.minimum_build or "") or None,
        self_service_name=package.name,
        self_service_icon=icon,
        install_requirements=rules.requirements,
        update_detection=rules.update_detection if can_update else None,
        install_verification=rules.verification,
    )
