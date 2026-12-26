"""Builds the package: the files, the metadata and the README."""

import hashlib
import math
import re
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from tanium_common.metadata import TaniumDeployMetadata, save_metadata
from tanium_common.powershell import save_script, script_command

from .installer_files import MsixPackage, file_extension, inspect
from .manifest import MSI_TYPES, VERSION, Installer, Package
from .matching import has_unusual_remark, is_known, names_series
from .msi import MsiProduct
from .script_generator import (
    Software,
    describe_limits,
    generate_install_script,
    generate_remove_script,
)
from .versions import Rival, is_newer

_WINDOWS = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
_ALL_USERS_APPS = (
    r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Appx\AppxAllUserStore\Applications"
)
# Seconds. Manifests say nothing about time or memory, so these are starting points.
_TIMEOUT = 60 * 60
_MEMORY_MB = 512
# A switch such as EULA_ACCEPT=YES, ACCEPT_LICENSE=1 or /IAcceptTheTerms
_ACCEPTS = re.compile(r"\S*(?:accept|eula|licen[cs]e|agree|terms)\S*", re.IGNORECASE)
_METADATA_FILE = "tanium-deploy-metadata.json"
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
    """A winget package whose installer is downloaded and checked.

    The script installs ``first`` before it, in this order. Windows adds the MSIX packages in
    ``frameworks`` together with it. ``separate`` are the names of the packages that the
    operator must deploy before it.
    """

    package: Package
    software: Software
    msix: MsixPackage | None = None
    warnings: tuple[str, ...] = ()
    first: tuple["Item", ...] = ()
    separate: tuple[str, ...] = ()
    frameworks: tuple["Item", ...] = ()

    def with_frameworks(self, parts: tuple["Item", ...]) -> "Item":
        """Add the frameworks of an MSIX package, also to what the script installs."""
        software = replace(self.software, frameworks=tuple(part.software for part in parts))
        return replace(self, software=software, frameworks=parts)

    def as_dependency(self, needed: str | None = None) -> "Item":
        """Prepare a package that another one needs.

        A script installs it when no version from ``needed`` on is there, or with an empty
        text, when none is there at all.
        """
        warnings, version = self.warnings, self.package.version
        shown = self.software.version
        if needed and (is_newer(shown, version) or is_newer(version, shown)):
            # Windows shows other versions than winget, so only the one in the package is sure
            needed = None
        if self.software.installer.upgrade_behavior == "uninstallPrevious":
            warnings += (
                f"To replace an older version of {self.package.name}, it is removed first, because"
                " the new installer needs that. Other programs on the computer may need it",
            )
        return replace(self, software=replace(self.software, needed=needed), warnings=warnings)


_EXACT = """\
When something else has the name, the scripts stop and list what they found. The install
script stops too, because its installer could replace that. You can then:

- Remove that software with its own uninstaller, and install this package afterwards.
- Or, when you know that none of your computers has these other packages, change the line
  `Rivals = ...` to `Rivals = @()` in every script of this package. Then the name, the
  publisher and the version are enough. **Undo this before one of the other packages is
  installed anywhere**, also in the copy that Tanium has: a new build here does not change
  that one. The scripts would take the other software for this one, and could remove it."""


def _is_package(folder: Path) -> bool:
    """Tell whether a folder has what every package has, and not only a copy of one file."""
    names = [path.name for path in folder.iterdir() if path.is_file()]
    scripts = [name for name in names if name.startswith("Remove-") and name.endswith(".ps1")]
    return bool(scripts) and {_METADATA_FILE, "README.md"} <= set(names)


def _list_files(folder: Path) -> dict[Path, tuple[int, int]]:
    """Return everything in a folder with its size and time, to see whether it has changed."""
    return {
        path.relative_to(folder): (path.lstat().st_size, path.lstat().st_mtime_ns)
        for path in folder.rglob("*")
    }


@contextmanager
def replacing(folder: Path) -> Iterator[Path]:
    """Give a new folder to build in, which takes the place of another one at the end.

    So no file of an earlier build stays, nor one that somebody has added to it, and a build
    that fails changes nothing.

    Raises:
        ValueError: If there is something else in the folder's place, if it changes during
            the build, or if the older package cannot be put back
    """
    if folder.is_symlink() or folder.is_junction() or (folder.exists() and not folder.is_dir()):
        raise ValueError(f"This is a link or a file, so it is not replaced: {folder}")
    before = _list_files(folder) if folder.exists() else {}
    if before and not _is_package(folder):
        raise ValueError(f"This is not a package, so it is not replaced: {folder}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    new, old = (folder.with_name(f".{folder.name}.{uuid4().hex}") for _ in range(2))
    new.mkdir()
    try:
        yield new
        if folder.exists():
            folder.rename(old)
            # Only now can nobody put something into it by its name
            if _list_files(old) != before:
                raise ValueError(
                    f"This has changed during the build, so it is not replaced: {folder}"
                )
        new.rename(folder)
    except BaseException as error:
        if old.exists():
            try:
                if folder.exists():
                    raise FileExistsError(f"{folder} is there again")
                old.rename(folder)
            except OSError as problem:
                raise ValueError(
                    f"{error}. What was in {folder} is now in {old}: {problem}"
                ) from error
        raise
    finally:
        shutil.rmtree(new, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)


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
        ValueError: If the file is not the one that the manifest describes, the target is
            too old for it, or nothing tells the software from another series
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
            # One that nothing is known about stands for all of them already
            if all(rival.versions or rival.lists_codes for rival in package.rivals):
                rival = Rival(what, (), lists_codes=False)
                package = replace(package, rivals=(*package.rivals, rival))
            installer = replace(installer, product_codes=(details.product_code,))

    if installer.type in MSI_TYPES and not target.user and "ALLUSERS" not in installer.arguments:
        # Some would otherwise install into the profile of SYSTEM
        installer = replace(installer, arguments=f"{installer.arguments} ALLUSERS=1")
    version = installer.display_version or package.version
    if msix:
        version = msix.app_version if target.user else msix.version
    if VERSION.fullmatch(version) is None:
        raise ValueError(f"{package.id} has an unexpected version in Windows' list: {version!r}")
    if version.lower() == "unknown":
        raise ValueError(f"The version of {package.id} is unknown, so no rule can detect it")
    identity = ""
    if msix:
        # It ends up in a rule, and has parts that nothing has checked, such as a resource ID
        if re.fullmatch(r"[A-Za-z0-9.~_-]+", msix.full_name) is None:
            raise ValueError(f"The MSIX package has an unexpected name: {msix.full_name!r}")
        identity = f"{msix.name}_{msix.full_name.rpartition('_')[2]}"
    software = Software(package, version, name, installer, identity)
    return Item(package, software, msix, tuple(_find_warnings(software, target)))


def _certain_copies(software: Software) -> str:
    """Say what the scripts can update and remove when nothing tells a package from another."""
    copies = ["versions with a product code that is known to be of this package alone"] * bool(
        software.exact_codes
    ) + ["the copy that the install script has recorded"] * software.has_records
    return f"only {' and '.join(copies)}" if copies else "nothing"


def _find_warnings(software: Software, target: Target) -> Iterator[str]:
    """Tell what the operator must check, because the manifest leaves it open."""
    package, installer = software.package, software.installer
    switches = _ACCEPTS.findall(f"{installer.arguments} {installer.upgrade_arguments}")
    if switches:
        yield (
            "These switches of the installer seem to accept terms for you:"
            f" {' '.join(dict.fromkeys(switches))}. Read the terms before you deploy the package"
        )
    if has_unusual_remark(package.name) and not (installer.display_name or software.identity):
        yield (
            f"Windows may not show the remark in the name {package.name!r}. Then the scripts and"
            " rules do not find the software"
        )
    limits = software.limits
    if limits.exact:
        yield (
            f"This can be mistaken for {', '.join(limits.rivals)}. Neither the name nor the version"
            " tells them apart. "
            f"The scripts update and remove {_certain_copies(software)}. Tanium's rules cannot tell them apart and count them too"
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


def _parts(item: Item) -> list[Item]:
    """Return everything that the install script installs."""
    return [part for main in (*item.first, item) for part in (*main.frameworks, main)]


def _minimum_build(item: Item) -> int:
    """Return the lowest Windows build that runs everything in the package."""
    return max(part.software.installer.minimum_build for part in _parts(item))


def _computers(item: Item, target: Target) -> list[str]:
    """Return the architectures, in Tanium's names, that run everything in the package."""

    def runs(name: str, part: Item) -> bool:
        # Windows for ARM runs x64 programs too, but only the operator knows if this one works
        if name.lower() == target.architecture:
            return True
        if part.msix and part.msix.is_bundle:
            # It can lack an app for another architecture, or have it in another version
            return False
        installer = part.software.installer
        excluded = (architecture.lower() for architecture in installer.unsupported_architectures)
        return name in _COMPUTERS[installer.architecture] and name.lower() not in excluded

    return [
        name for name in ("x86", "x64", "ARM64") if all(runs(name, part) for part in _parts(item))
    ]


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
    build = target.os_build or _minimum_build(item)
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


def _has_update(software: Software) -> bool:
    """Tell whether there is an update script: some installers cannot replace a version."""
    return software.installer.upgrade_behavior != "deny"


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
    package, rules = item.package, generate_rules(item, target)
    script = safe_name(package.id)
    install_timeout = _TIMEOUT * (1 + len(item.first))
    # A rule for an update that always refuses would start it again and again
    can_update = _has_update(item.software) and item.software.is_older_recognized
    return TaniumDeployMetadata(
        vendor=package.publisher,
        product_name=package.name,
        product_version=package.version,
        architecture=", ".join(_computers(item, target)),
        # What Tanium advises
        disk_space_mb=math.ceil(size * 3 / 1024**2),
        memory_mb=_MEMORY_MB,
        install_command=script_command(f"Install-{script}.ps1"),
        install_timeout=install_timeout,
        install_success_codes=[0],
        update_command=script_command(f"Update-{script}.ps1") if can_update else None,
        update_timeout=install_timeout,
        update_success_codes=[0],
        remove_command=script_command(f"Remove-{script}.ps1"),
        remove_timeout=_TIMEOUT,
        remove_success_codes=[0],
        timeout_unit="seconds",
        os_edition_id=target.os_edition_id,
        os_product_name=target.os_product_name,
        os_build=target.os_build or str(_minimum_build(item) or "") or None,
        self_service_name=package.name,
        self_service_icon=icon,
        install_requirements=rules.requirements,
        update_detection=rules.update_detection if can_update else None,
        install_verification=rules.verification,
    )


def _markdown(text: str) -> str:
    """Escape text from a manifest that would format the README or add a link to it.

    An address is shown as code, because a viewer can make a link of it without any markup.
    A bare domain stays text, because names such as Node.js look the same.
    """
    parts = re.split(r"(\S*(?:://|www\.|@)\S*)", text, flags=re.IGNORECASE)
    return "".join(
        _code(part) if index % 2 else re.sub(r"[\\`*_\[\]<>&|~#!]", r"\\\g<0>", part)
        for index, part in enumerate(parts)
    )


def _code(text: str) -> str:
    """Show text from a manifest as code, also when it has backticks itself."""
    longest = max(map(len, re.findall("`+", text)), default=0)
    fence, space = "`" * (longest + 1), " " * bool(longest)
    return f"{fence}{space}{text}{space}{fence}"


def _describe_part(software: Software) -> str:
    """Describe something else in the package in one line of the README."""
    package = software.package
    return (
        f"- {_markdown(package.name)} {_markdown(package.version)} by"
        f" {_markdown(package.publisher)}, license {_markdown(package.license) or 'not given'}, SHA-256"
        f" `{software.installer.sha256}`\n"
        + "".join(f"  - Agreement: {_markdown(text)}\n" for text in package.agreements)
    )


def _explain_rivals(software: Software) -> str:
    """Explain what a dependency does when nothing tells it from another package."""
    if not software.limits.exact:
        return ""
    again = ""
    if not software.can_record:
        again = """
The update script does so too, and so does the install script when it runs again after a failure
that came later, because nothing shows that the copy there is the one that this package has
installed. Then remove it with its own uninstaller first."""
    return f"""
**{_markdown(software.package.name)} can stop the installation.** It can be mistaken for
{", ".join(map(_code, software.limits.rivals))}, because nothing in Windows' list
tells their software from this one. When such software is there, the install script stops
instead of installing over it.{again} When you know that none of your computers has these other
packages, change `Rivals = ...` to `Rivals = @()` in the install and update scripts, in the
block with `Id = '{software.package.id}'`. **Undo this before one of them is installed anywhere**,
also in the copy that Tanium has. The scripts would take the other software for this one, and
could remove it to replace it.
"""


def _describe_update(software: Software, metadata: TaniumDeployMetadata) -> str:
    """Say how to update, or why Tanium should not."""
    if metadata.update_command:
        return f"- **Update**: `{metadata.update_command}`\n"
    if not _has_update(software):
        return "- **Update**: none, because this installer cannot replace an older version\n"
    remove = "and so does the remove script"
    if software.exact_codes:
        remove = "and the remove script removes only the version in this package"
    return f"""\
- **Update**: none. The update script refuses to work as long as you do not change the scripts as
  described below, {remove}
"""


def _removed_versions(software: Software, user: bool) -> str:
    """Say what the remove script removes: a file of Windows Installer is for one architecture."""
    if software.installer.type not in MSI_TYPES or len(software.types(user)) > 1 or user:
        return "every version"
    return """every version of this architecture. When only one for another
architecture is there, it fails and names that"""


def _explain_record(software: Software) -> str:
    """Explain what the record of the install script is good for."""
    if not software.has_records:
        return ""
    text = """
The record is below `SOFTWARE\\WingetPackager\\Installed` in the registry. It counts only as long
as nothing changes the entry in Windows' list or the programs that it names, as an update that
the software installs itself does. Another way to install the software makes no record. On a
computer without a record that counts, the update fails each time that Tanium starts it, unless a
product code shows that this is the software."""
    if software.can_record:
        return text
    return f"""{text}
**This version itself gets no record**, because another package can have the same one. After its
installation the scripts refuse to update or remove it, unless a product code shows what it is."""


def generate_readme(item: Item, metadata: TaniumDeployMetadata, target: Target) -> str:
    """Generate the README of the package."""
    package, software, installer = item.package, item.software, item.software.installer
    pattern = generate_rules(item, target).name_pattern

    def rule(text: str | None) -> str:
        # The pattern is long, so the README has it only once
        return _code((text or "").replace(pattern, "NAME"))

    scope = "the active user" if target.user else "all users of the computer"
    kind = installer.type + (" in a ZIP file" if installer.is_zip else "")
    account = "They run as SYSTEM."
    notes = ""
    if target.user:
        account = "They must\nrun as the **active user**: choose that for each of them."
        notes += """
This package installs into the profile of one user. The scripts refuse to run as SYSTEM.
Tanium can install, update, remove and detect it only for a user who is signed in, and
every user of a shared computer needs it separately. The rules look at the software of every
user who is signed in, and the scripts only at that of the active one.
"""
    elif software.identity:
        notes += """
Windows adds this app for all users. Each user gets it at the next sign-in, and those who
are signed in now do not have it yet. When only some users have the app, the rules count it
as installed, but the scripts do not. So Tanium can leave out the installation on such a
computer, and it offers the update only when a user has an older version. To have the app for
all users there, run the install script as an administrator. The removal takes it from everybody.
"""
    notes += "".join(
        f"\n**Check this{'' if i is item else f' for {_markdown(i.package.name)}'}:**"
        f" {_markdown(text)}.\n"
        for i in (item, *item.first)
        for text in i.warnings
    )
    if installer.upgrade_behavior == "uninstallPrevious":
        notes += """
An update first removes the older version, because the new installer needs that. **When it fails
after that, the software is missing.** Then run the install operation: the update operation
needs an installed version.
"""
    publishers = " or ".join(
        dict.fromkeys(filter(None, (installer.display_publisher, package.publisher)))
    )
    certain = f"""Tanium's rules can compare only the name and the version. The scripts want more, because the
wrong software must never be removed: also the publisher {_markdown(publishers)}, or a
product code (a GUID) or the upgrade code of the installer. They leave other software with
this name alone, say so in the log, and the remove script fails when there is nothing else.
The install script stops when that has this publisher and it is still not certain what it is.
Then the rules say that the software is installed, and it is not."""
    if belongs := describe_limits(software.limits):
        certain += f"""

Only software{belongs} belongs to this package. Other versions with this name are another
product, and the scripts and rules leave them alone."""
    if software.limits.exact:
        rivals = ", ".join(map(_code, software.limits.rivals))
        certain += f"""

**The scripts can refuse to work.** This can be mistaken for {rivals}.
Neither the name nor the version in Windows' list tells their software from this one. So the
scripts update and remove {_certain_copies(software)}.{_explain_record(software)}
{_EXACT}"""
    if installer.type == "burn":
        certain += """

Windows also lists hidden parts of this installer, some with the same name and a higher
version. The scripts ignore them. If Tanium does not, its rules can say that this version is
installed although an older one is."""
    if software.identity:
        certain = "The scripts look for the MSIX package " + _code(software.identity) + "."
    if item.separate:
        notes += "\nIt needs these packages, which are in the folder `dependencies`. Deploy them "
        notes += "first, in this\norder, for example in a Tanium bundle:\n\n"
        notes += "".join(f"- `{name}`\n" for name in item.separate)
        notes += """
Each has its own README with what to check. Its update operation replaces every older version,
also one that would be good enough for this software.
"""
    if item.first:
        notes += "\nThe install script first installs what is missing of these. The remove "
        notes += "script leaves them:\n\n"
        notes += "".join(_describe_part(part.software) for part in item.first)
        notes += """
When one of these goes missing later, the install script installs it again. But Tanium does not
start the script then: its rules look only at the software itself, and say that it is installed.
"""
        notes += "".join(_explain_rivals(part.software) for part in item.first)
    if frameworks := [part for i in (*item.first, item) for part in i.software.frameworks]:
        notes += "\nWindows adds these parts together with the apps that need them:\n\n"
        notes += "".join(dict.fromkeys(_describe_part(part) for part in frameworks))
    agreements = "".join(f"- **Agreement**: {_markdown(a)}\n" for a in package.agreements)
    detection = ""
    if metadata.update_command:
        detection = f"- **Update detection**: {rule(metadata.update_detection)}\n"
    return f"""# {_markdown(package.name)} {_markdown(package.version)}

- **winget package**: `{package.id}` by {_markdown(package.publisher)}
- **Homepage**: {_markdown(package.homepage) or "not given"}
- **License**: {_markdown(package.license) or "not given"}. Nobody was asked to accept it, so read it before
  you deploy the package
{agreements}- **Installer**: {kind}, {installer.architecture}, for {scope}
- **SHA-256**: `{installer.sha256}`

## Set Up in Tanium

Add every file in this folder to the software package, then set these operations. {account}
Each may take up to {metadata.install_timeout // 60} minutes, and only exit code 0 is a success: a needed
restart is a warning in the log.

- **Install**: `{metadata.install_command}`
{_describe_update(software, metadata)}- **Remove**: `{metadata.remove_command}`
{notes}
`tanium-deploy-metadata.json` has the architecture, disk space, memory and rules. winget
does not say how much memory the software needs, so {_MEMORY_MB} MB is only a start. In the
rules below, NAME stands for {_code(pattern)}.

- **Installation requirements**: {rule(metadata.install_requirements)}
{detection}- **Install verification**: {rule(metadata.install_verification)}

**Test on one computer first.** The rules and scripts look for that name in Windows' list
of installed software. Manifests can be wrong about the name and the version. Compare them
with the line `Installed:` in the log, and change the rules when they differ.

{certain}

## What Happens on the Computer

1. The install script stops when this version or a newer one is installed{", and what it needs" * bool(item.first)}.
2. It compares the installer with the SHA-256 above, and runs it without questions.
3. It succeeds only when Windows lists the new version within five minutes.

The remove script removes {_removed_versions(software, target.user)}. The logs are in
{"the user's" if target.user else "the folder that `SUPPORT_LOGS_PATH` names, else in the machine's"} `TEMP` folder.
"""


def write_package(
    folder: Path, item: Item, target: Target, icon: str | None = None
) -> TaniumDeployMetadata:
    """Write the scripts, the metadata and the README next to the downloaded files.

    Raises:
        ValueError: If something in the package cannot be installed on its own
    """
    for part in (*item.first, item):
        if part.msix and part.msix.is_framework:
            raise ValueError(f"{part.package.id} is a part of other apps, not one to install alone")
    software, name = item.software, safe_name(item.package.id)
    size = sum(path.stat().st_size for path in folder.iterdir() if path.is_file())
    metadata = generate_metadata(item, target, size, icon)
    first = [part.software for part in item.first]
    scripts = {"Install": generate_install_script(f"Install-{name}", software, target.user, first)}
    if _has_update(software):
        scripts["Update"] = generate_install_script(
            f"Update-{name}", software, target.user, first, update=True
        )
    scripts["Remove"] = generate_remove_script(f"Remove-{name}", software, target.user)
    for action, script in scripts.items():
        save_script(script, folder / f"{action}-{name}.ps1")
    save_metadata(metadata, folder / _METADATA_FILE)
    readme = generate_readme(item, metadata, target)
    (folder / "README.md").write_text(readme, encoding="utf-8")
    return metadata
