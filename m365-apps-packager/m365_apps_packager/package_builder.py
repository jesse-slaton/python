"""Everything in a package but the scripts: configuration, metadata and README."""

import math
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from tanium_common.metadata import TaniumDeployMetadata, save_metadata
from tanium_common.powershell import save_script

from .filelist_client import FileList
from .script_generator import (
    CONFIGURATION_FILE,
    FILE_LIST_FILE,
    REMOVE_CONFIGURATION_FILE,
    generate_file_list,
    generate_install_script,
    generate_remove_script,
)

PRODUCTS = {
    "O365ProPlusRetail": "Microsoft 365 Apps for enterprise",
    "O365BusinessRetail": "Microsoft 365 Apps for business",
}
# The names that the Office Deployment Tool accepts
EXCLUDABLE_APPS = (
    *("Access", "Excel", "Groove", "Lync", "OneDrive", "OneNote", "Outlook"),
    *("OutlookForWindows", "PowerPoint", "Publisher", "Teams", "Word"),
)
INSTALL_SCRIPT = "Install-M365Apps.ps1"
UPDATE_SCRIPT = "Update-M365Apps.ps1"
REMOVE_SCRIPT = "Remove-M365Apps.ps1"
_CLICK_TO_RUN = r"HKLM\SOFTWARE\Microsoft\Office\ClickToRun"
_PRODUCTS = rf"{_CLICK_TO_RUN}\Inventory\Office\16.0\OfficeProductReleaseIds"
_VERSION = rf"{_CLICK_TO_RUN}\Inventory\Office\16.0\OfficePackageVersion"
_PLATFORM = rf"{_CLICK_TO_RUN}\Configuration\Platform"
_CHANNEL = rf"{_CLICK_TO_RUN}\Configuration\UpdateChannel"
_CDN = rf"{_CLICK_TO_RUN}\Configuration\CDNBaseUrl"
_INSTALL_TIMEOUT = 4 * 60 * 60  # seconds; most of it is the download of about 4 GB
_REMOVE_TIMEOUT = 60 * 60


@dataclass(frozen=True)
class PackageOptions:
    """What the package does, apart from the version it installs."""

    product: str = "O365ProPlusRetail"
    excluded_apps: tuple[str, ...] = ()
    force_app_shutdown: bool = False
    disable_updates: bool = False
    allow_cdn_fallback: bool = False
    switch_channel: bool = False


def _to_xml(root: ET.Element, options: PackageOptions) -> str:
    """Add what every configuration needs, and return the text."""
    ET.SubElement(root, "Display", Level="None", AcceptEULA="TRUE")
    shutdown = str(options.force_app_shutdown).upper()
    ET.SubElement(root, "Property", Name="FORCEAPPSHUTDOWN", Value=shutdown)
    ET.indent(root)
    return ET.tostring(root, encoding="unicode") + "\n"


def generate_configuration(file_list: FileList, options: PackageOptions) -> str:
    """Generate the configuration that installs or updates.

    The install script adds SourcePath, the folder on the computer with the checked files.
    """
    root = ET.Element("Configuration")
    add = ET.SubElement(
        root,
        "Add",
        OfficeClientEdition="64" if file_list.architecture == "x64" else "32",
        Channel=file_list.channel,
        Version=file_list.version,
    )
    if options.allow_cdn_fallback:
        add.set("AllowCdnFallback", "TRUE")
    product = ET.SubElement(add, "Product", ID=options.product)
    for language in file_list.languages:
        ET.SubElement(product, "Language", ID=language)
    for app in options.excluded_apps:
        ET.SubElement(product, "ExcludeApp", ID=app)
    enabled = str(not options.disable_updates).upper()
    ET.SubElement(root, "Updates", Enabled=enabled, Channel=file_list.channel)
    return _to_xml(root, options)


def generate_remove_configuration(options: PackageOptions) -> str:
    """Generate the configuration that removes this product and no other."""
    root = ET.Element("Configuration")
    ET.SubElement(ET.SubElement(root, "Remove"), "Product", ID=options.product)
    return _to_xml(root, options)


def _any_of(*groups: list[str]) -> str:
    """Join conditions: each group needs all of its own, and one group is enough."""
    return " OR ".join(" AND ".join(group) for group in groups)


def _generate_rules(file_list: FileList, options: PackageOptions) -> dict[str, str]:
    """Generate the rules, which offer only what the scripts do and do not refuse.

    A rule on data that does not exist is false.
    """

    def data(path: str, test: str, value: str) -> str:
        return f'Registry Data "{path}" {test} "{value}"'

    def version(test: str) -> str:
        return data(_VERSION, test, file_list.version)

    def channel(test: str) -> list[list[str]]:
        # Like the scripts: without an UpdateChannel, or with an empty one, the address of
        # the installation counts. A channel is an address too, so it has a slash.
        missing = f'Registry Path "{_CHANNEL}" does not exist'
        empty = data(_CHANNEL, "does not contain", "/")
        address = data(_CDN, test, file_list.channel_id)
        given = [data(_CHANNEL, "contains", "/"), data(_CHANNEL, test, file_list.channel_id)]
        return [given, [missing, address], [empty, address]]

    # setup.exe cannot change the architecture
    platform = data(_PLATFORM, "is equal to", file_list.architecture)
    installed = [data(_PRODUCTS, "contains", options.product), platform]
    older = [*installed, version("is less than")]
    same = [*installed, version("is equal to")]
    good = [*installed, version("is greater than or equal to")]
    # Another Office product shares its version and channel with this one
    other = [
        data(_PRODUCTS, "does not contain", options.product),
        platform,
        version("is less than or equal to"),
    ]
    no_office = [f'Registry Path "{_PRODUCTS}" does not exist']
    here = channel("contains")
    if options.switch_channel:
        return {
            "install_requirements": _any_of(no_office, other),
            "update_detection": _any_of(older, *(same + c for c in channel("does not contain"))),
            "install_verification": _any_of(*(good + c for c in here)),
        }
    return {
        "install_requirements": _any_of(no_office, *(other + c for c in here)),
        "update_detection": _any_of(*(older + c for c in here)),
        "install_verification": _any_of(good),
    }


def generate_metadata(file_list: FileList, options: PackageOptions) -> TaniumDeployMetadata:
    """Generate suggested settings for Tanium Deploy."""

    def command(script: str) -> str:
        return f'powershell.exe -ExecutionPolicy Bypass -File ".\\{script}"'

    name = PRODUCTS[options.product]
    return TaniumDeployMetadata(
        vendor="Microsoft",
        product_name=name,
        product_version=file_list.version,
        # Of the computer, not of Office: 32-bit Office also installs on 64-bit Windows
        architecture="x64" if file_list.architecture == "x64" else "x86, x64",
        # The downloaded files, and about as much again once installed
        disk_space_mb=math.ceil(file_list.total_size * 2 / 1024**2),
        # Microsoft's minimum
        memory_mb=4096 if file_list.architecture == "x64" else 2048,
        install_command=command(INSTALL_SCRIPT),
        install_timeout=_INSTALL_TIMEOUT,
        install_success_codes=[0],
        update_command=command(UPDATE_SCRIPT),
        update_timeout=_INSTALL_TIMEOUT,
        update_success_codes=[0],
        remove_command=command(REMOVE_SCRIPT),
        remove_timeout=_REMOVE_TIMEOUT,
        remove_success_codes=[0],
        timeout_unit="seconds",
        self_service_name=name,
        **_generate_rules(file_list, options),
    )


def generate_readme(
    file_list: FileList, options: PackageOptions, metadata: TaniumDeployMetadata, setup_sha256: str
) -> str:
    """Generate the README of the package."""
    refused = " or channel."
    if options.switch_channel:
        refused = """. With `--switch-channel`, this
   version on another channel is moved, and a newer one there makes the script fail."""
    other_channel = (
        "is moved to this one, unless it is newer" if options.switch_channel else "is left alone"
    )
    return f"""# {metadata.product_name} {file_list.version}

- **Channel**: {file_list.channel}. An Office on another channel {other_channel}
- **Office architecture**: {file_list.architecture}
- **Languages**: {", ".join(file_list.languages)}
- **Left out**: {", ".join(options.excluded_apps) or "nothing"}
- **Download on each computer**: {file_list.total_size / 1024**3:.1f} GB

## Set Up in Tanium

Add every file in this folder to the software package, then set these operations. They run
as SYSTEM, and only exit code 0 is a success.

- **Install**, up to {metadata.install_timeout // 60} minutes: `{metadata.install_command}`
- **Update**, up to {_INSTALL_TIMEOUT // 60} minutes: `{metadata.update_command}`
- **Remove**, up to {metadata.remove_timeout // 60} minutes: `{metadata.remove_command}`

**Architecture** is that of the computer: {metadata.architecture}.
`tanium-deploy-metadata.json` has the disk space, the memory and the rules:

- **Installation requirements**: `{metadata.install_requirements}`
- **Update detection**: `{metadata.update_detection}`
- **Install verification**: `{metadata.install_verification}`

Test the rules on one computer first. In a rule, `AND` binds more tightly than `OR`:
each part between two `OR` is a group of its own. Tanium's documentation describes versions with three
parts, and this one has four. It does not say whether rules read the 64-bit registry, where
these values are.

## What Happens on the Computer

1. The script stops when this version or a newer one is installed, and fails when the
   installed Office has another architecture{refused}
2. It downloads the files in `{FILE_LIST_FILE}` from `officecdn.microsoft.com` to
   `%ProgramFiles%\\M365AppsStage`. A second run continues with the files that are there.
3. It checks each file, and runs `setup.exe` only when all are good.
4. It checks the installed version, then deletes the downloaded files.

The log is `Install-M365Apps.log`, `Update-M365Apps.log` or `Remove-M365Apps.log` in the
folder that `SUPPORT_LOGS_PATH` names, else in the machine's `TEMP` folder.

## setup.exe

This is Microsoft's Office Deployment Tool. Microsoft publishes no hash for it, and its
signature was not checked when this package was built. The scripts check it before each run,
and run only the file with this SHA-256: `{setup_sha256}`.
"""


def write_package(
    package_dir: Path, file_list: FileList, options: PackageOptions, setup_sha256: str
) -> None:
    """Write every file of the package but setup.exe."""
    product, switch = options.product, options.switch_channel
    install = generate_install_script(file_list, product, setup_sha256, switch_channel=switch)
    save_script(install, package_dir / INSTALL_SCRIPT)
    update = generate_install_script(file_list, product, setup_sha256, True, switch)
    save_script(update, package_dir / UPDATE_SCRIPT)
    save_script(generate_remove_script(product, setup_sha256), package_dir / REMOVE_SCRIPT)
    metadata = generate_metadata(file_list, options)
    save_metadata(metadata, package_dir / "tanium-deploy-metadata.json")
    texts = {
        CONFIGURATION_FILE: generate_configuration(file_list, options),
        REMOVE_CONFIGURATION_FILE: generate_remove_configuration(options),
        FILE_LIST_FILE: generate_file_list(file_list),
        "README.md": generate_readme(file_list, options, metadata, setup_sha256),
    }
    for name, text in texts.items():
        (package_dir / name).write_text(text, encoding="utf-8")
