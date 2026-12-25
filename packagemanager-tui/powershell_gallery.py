"""PowerShell Gallery integration: PowerShell modules, through PowerShell itself.

The scripts below are constants. A name or a version is checked against a strict pattern
and reaches PowerShell as the value of an environment variable, so it is never read as
code. PowerShell answers with one JSON object per line and ends with a "done" one, so an
answer that stops halfway is an error and not a shorter list.
"""

import asyncio
import json
import os
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from package_manager import Package, PackageSource, run_process

NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
VERSION = re.compile(r"\d+(\.\d+){0,3}(-[A-Za-z0-9.-]+)?")
SCOPES = ("CurrentUser", "AllUsers")
KINDS = ("installed", "found", "problem", "error", "done")  # of the objects PowerShell writes
LISTING_TIMEOUT = 120.0  # seconds; PowerShellGet can need 45 for a common word

# Works in Windows PowerShell 5.1 too. No double quotes, which would need escaping on
# the Windows command line. JSON is reduced to ASCII because the encoding of
# PowerShell's output depends on its version and on the console.
PRELUDE = r"""
$ProgressPreference = 'SilentlyContinue'
function Write-Json($value) {
    $json = ConvertTo-Json -Compress -InputObject $value
    $escape = { param($match) '\u{0:x4}' -f [int][char]$match.Value }
    [Console]::Out.WriteLine([regex]::Replace($json, '[^ -~]', $escape))
}
function Write-Module($kind, $module, $scope) {
    $version = [string]$module.Version
    if ($module.Prerelease -and $version -notlike '*-*') { $version += '-' + $module.Prerelease }
    Write-Json ([ordered]@{
        kind = $kind; name = [string]$module.Name; version = $version
        repository = [string]$module.Repository; scope = $scope
    })
}
function Get-InstalledIn($scope) {
    try { Get-InstalledPSResource -Scope $scope -ErrorAction Stop | Where-Object Type -eq Module }
    catch { if ($_.FullyQualifiedErrorId -notlike 'InstalledPackageNotFound*') { throw } }
}
function Find-InGallery([string[]]$names) {
    if ($resourceGet) {
        Find-PSResource -Name $names -Type Module -Repository PSGallery `
            -ErrorAction SilentlyContinue -ErrorVariable problems
        # Installed modules can be missing from the gallery; anything else is a problem.
        $problems = @($problems | Where-Object FullyQualifiedErrorId -notlike 'PackageNotFound*')
    } else {
        # Not ErrorVariable: Find-Module is a script, and that variable would also get the
        # errors that it handles itself, as Windows PowerShell's version always has.
        $answer = @(Find-Module -Name $names -Repository PSGallery `
            -ErrorAction Continue 2>&1 3>&1)
        $errors = @($answer | Where-Object { $_ -is [Management.Automation.ErrorRecord] })
        $warnings = @($answer | Where-Object { $_ -is [Management.Automation.WarningRecord] })
        $modules = @($answer | Where-Object {
            $_ -isnot [Management.Automation.ErrorRecord] -and
            $_ -isnot [Management.Automation.WarningRecord]
        })
        $problems = @($errors | Where-Object FullyQualifiedErrorId -notlike 'NoMatchFound*')
        # Every name gets a module or an error. When one got neither, for example without a
        # connection, only the warnings tell why. Otherwise they do not matter.
        if (-not $modules -or $modules.Count + $errors.Count -lt $names.Count) {
            $problems += $warnings
        }
        $modules
    }
    # One name can fail and the others not, so this does not stop the script.
    if ($problems) { Write-Json @{ kind = 'problem'; message = [string]$problems[0] } }
}
function Get-ScopeOf($module) {
    # PowerShellGet does not tell the scope, but it only installs to these two places.
    $location = [string]$module.InstalledLocation
    foreach ($folder in $env:ProgramFiles, '/usr/') {
        if ($folder -and $location.StartsWith($folder, 'OrdinalIgnoreCase')) { return 'AllUsers' }
    }
    'CurrentUser'
}
function Get-Modules {
    if ($resourceGet) {
        foreach ($scope in 'CurrentUser', 'AllUsers') {
            Get-InstalledIn $scope | ForEach-Object { @{ module = $_; scope = $scope } }
        }
    } else {
        Get-InstalledModule -ErrorAction Stop |
            ForEach-Object { Get-InstalledModule -Name $_.Name -AllVersions -ErrorAction Stop } |
            ForEach-Object { @{ module = $_; scope = (Get-ScopeOf $_) } }
    }
}
try {
    # Without any setting, Windows does not let PowerShell 5.1 load a module written as a
    # script, its own PowerShellGet included. Allow it for this process only, but leave a
    # policy alone that somebody has set.
    if ((Get-ExecutionPolicy) -eq 'Restricted') {
        if (Get-ExecutionPolicy -List | Where-Object ExecutionPolicy -ne 'Undefined') {
            throw 'the execution policy is set to Restricted, so PowerShell cannot load its module commands'
        }
        Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process -Force -ErrorAction Stop
    }
    $resourceGet = [bool](Get-Command Find-PSResource -ErrorAction Ignore)
    if (-not $resourceGet) {
        # The gallery needs TLS 1.2 (3072), which Windows PowerShell may not offer.
        $protocols = [Net.ServicePointManager]::SecurityProtocol
        [Net.ServicePointManager]::SecurityProtocol = $protocols -bor 3072
    }
"""
EPILOGUE = r"""
    Write-Json @{ kind = 'done' }
} catch {
    Write-Json @{ kind = 'error'; message = [string]$_.Exception.Message }
}
"""
SEARCH = r"""
    Find-InGallery ('*' + $env:PMTUI_NAME + '*') | ForEach-Object { Write-Module 'found' $_ '' }
"""
INSTALLED = r"""
    Get-Modules | ForEach-Object { Write-Module 'installed' $_.module $_.scope }
"""
UPDATES = r"""
    $installed = @(Get-Modules | Where-Object { $_.module.Repository -eq 'PSGallery' })
    $installed | ForEach-Object { Write-Module 'installed' $_.module $_.scope }
    $names = @($installed | ForEach-Object { $_.module.Name } | Sort-Object -Unique)
    if ($names) { Find-InGallery $names | ForEach-Object { Write-Module 'found' $_ '' } }
"""
INSTALL = r"""
    $module = @{ Name = $env:PMTUI_NAME; ErrorAction = 'Stop' }
    $version = $env:PMTUI_VERSION
    if ($resourceGet) {
        Install-PSResource @module -Version $version -Repository PSGallery -Scope CurrentUser `
            -TrustRepository
        Get-InstalledPSResource @module -Version $version -Scope CurrentUser | Out-Null
    } else {
        # Prereleases need this parameter, which the oldest PowerShellGet does not have.
        $known = (Get-Command Find-Module -ErrorAction Stop).Parameters
        if ($version -like '*-*' -and $known.ContainsKey('AllowPrerelease')) {
            $module.AllowPrerelease = $true
        }
        # It would accept a license without asking, also that of a dependency.
        $licensed = @(Find-Module @module -RequiredVersion $version -Repository PSGallery `
            -IncludeDependencies |
            Where-Object { [string]$_.AdditionalMetadata.requireLicenseAcceptance -eq 'true' })
        if ($licensed) {
            throw 'the license of ' + $licensed[0].Name + ' must be accepted: install it with PowerShell'
        }
        # Force: without it, a module that has an older version installed is skipped.
        Install-Module @module -RequiredVersion $version -Repository PSGallery `
            -Scope CurrentUser -Force
        # Of two copies, it tells the one of the current user.
        if ((Get-ScopeOf (Get-InstalledModule @module -RequiredVersion $version)) -ne 'CurrentUser') {
            throw 'it was not installed for the current user'
        }
    }
"""
UNINSTALL = r"""
    $module = @{ Name = $env:PMTUI_NAME; ErrorAction = 'Stop' }
    if ($resourceGet) {
        # It only warns when it finds nothing to remove.
        Uninstall-PSResource @module -Version $env:PMTUI_VERSION -Scope $env:PMTUI_SCOPE `
            -WarningVariable warnings
        if ($warnings) { throw [string]$warnings[0] }
    } else {
        $module.RequiredVersion = $env:PMTUI_VERSION
        # The oldest PowerShellGet knows neither prereleases nor this parameter.
        $known = (Get-Command Uninstall-Module -ErrorAction Stop).Parameters
        if ($env:PMTUI_VERSION -like '*-*' -and $known.ContainsKey('AllowPrerelease')) {
            $module.AllowPrerelease = $true
        }
        # It cannot be told a scope, so check which copy it would remove: the one it tells.
        if ((Get-ScopeOf (Get-InstalledModule @module)) -ne $env:PMTUI_SCOPE) {
            throw 'PowerShellGet would remove the copy of another scope'
        }
        Uninstall-Module @module -Force
    }
"""


class GalleryError(Exception):
    """PowerShell failed, at least in part; the message is what it said."""

    def __init__(self, message: str, packages: Sequence[Package] = ()) -> None:
        """Initialize the error.

        Args:
            message: What PowerShell said
            packages: What it listed all the same
        """
        # PSResourceGet adds the whole request to what went wrong.
        super().__init__(" ".join(message.split(" Request sent:", maxsplit=1)[0].split()))
        self.packages = list(packages)


def find_powershell() -> str | None:
    """Return the full path of PowerShell 7, else of Windows PowerShell.

    Each has its own modules. Only the folders in PATH count: Windows would also look in
    the current folder, where anyone can have put a program with that name.
    """
    folders = [Path(folder) for folder in os.environ.get("PATH", "").split(os.pathsep)]
    for name in ("pwsh", "powershell"):
        for folder in folders:
            if folder.is_absolute() and (program := shutil.which(str(folder / name))):
                return program
    return None


def _checked(records: list[dict[str, Any]], packages: list[Package]) -> list[Package]:
    """Return the packages, or raise what kept PowerShell from listing all of them."""
    for record in records:
        if record["kind"] == "problem":
            raise GalleryError(record["message"], packages)
    return packages


def _order(version: str) -> tuple[list[int], bool, list[tuple[bool, int, str]]]:
    """Return a key to compare versions as PowerShell does, which follows semver.org.

    1.0 equals 1.0.0 and follows 1.0-beta. Labels are compared part by part, without case:
    numbers by value and before words, so alpha, beta.9, beta.10, rc.
    """
    numbers, _, label = version.partition("-")
    parts = [int(part) for part in numbers.split(".")]
    words = [
        (False, int(word), "") if word.isdecimal() else (True, 0, word.lower())
        for word in label.split(".")
    ]
    return parts + [0] * (4 - len(parts)), not label, words


def _to_package(record: dict[str, Any], available_version: str | None = None) -> Package:
    """Build a package from a module that PowerShell listed."""
    return Package(
        id=record["name"],
        name=record["name"],
        version=record["version"],
        available_version=available_version,
        source=record["repository"],
        manager=PackageSource.PSGALLERY,
        scope=record["scope"],
    )


class PowerShellGallery:
    """PowerShell modules, with PSResourceGet when it is there, else PowerShellGet."""

    @staticmethod
    async def run_script(script: str, **values: str) -> list[dict[str, Any]]:
        """Run one of the scripts of this module.

        Args:
            script: The script, one of the constants above
            **values: What the script reads as $env:PMTUI_<NAME>

        Returns:
            The objects the script wrote, without the final one

        Raises:
            GalleryError: If PowerShell is missing, reports an error, stops early or takes
                too long for a list; an installation can take as long as it needs
        """
        program = find_powershell()
        if program is None:
            raise GalleryError("PowerShell was not found")
        limit = LISTING_TIMEOUT if script in (SEARCH, INSTALLED, UPDATES) else None
        try:
            async with asyncio.timeout(limit):
                stdout, stderr, returncode = await run_process(
                    program,
                    ["-NoProfile", "-NonInteractive", "-Command", PRELUDE + script + EPILOGUE],
                    {f"PMTUI_{name.upper()}": value for name, value in values.items()},
                )
        except TimeoutError as e:
            raise GalleryError(f"no answer within {limit:.0f} seconds") from e
        except OSError as e:
            raise GalleryError(f"PowerShell could not be started: {e.strerror or e}") from e
        records: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue  # a module can print something of its own
            if not isinstance(record, dict) or record.get("kind") not in KINDS:
                continue
            if record["kind"] == "error":
                raise GalleryError(record["message"])
            if record["kind"] == "done":
                return records
            records.append(record)
        raise GalleryError(stderr.strip() or f"PowerShell stopped early, exit code {returncode}")

    @staticmethod
    async def search(query: str) -> list[Package]:
        """Search for modules whose name contains the query.

        Args:
            query: Search query string; with a character that no module name can have,
                such as a space, nothing is found

        Returns:
            List of matching modules: the exact name first, then names that start with it

        Raises:
            GalleryError: If the gallery could not be asked, or not completely
        """
        query = query.strip()
        if not NAME.fullmatch(query):
            return []
        records = await PowerShellGallery.run_script(SEARCH, name=query)
        packages = [_to_package(record) for record in records if record["kind"] == "found"]
        wanted = query.lower()

        def rank(package: Package) -> tuple[bool, bool, str]:
            name = package.name.lower()
            return name != wanted, not name.startswith(wanted), name

        return _checked(records, sorted(packages, key=rank))

    @staticmethod
    async def get_installed() -> list[Package]:
        """Get list of installed modules, every version of each.

        Returns:
            Modules that PowerShell's package commands installed; they cannot manage others
        """
        records = await PowerShellGallery.run_script(INSTALLED)
        return sorted(map(_to_package, records), key=lambda package: package.name.lower())

    @staticmethod
    async def get_updates() -> list[Package]:
        """Get list of modules whose newest installed version is older than the gallery's.

        Returns:
            List of modules that can be updated

        Raises:
            GalleryError: If the gallery could not be asked, or not about every module
        """
        newest: dict[str, dict[str, Any]] = {}
        updates = []
        records = await PowerShellGallery.run_script(UPDATES)
        for record in records:
            name = record.get("name", "").lower()
            if record["kind"] == "installed":
                known = newest.setdefault(name, record)
                if _order(record["version"]) > _order(known["version"]):
                    newest[name] = record
            elif name in newest and _order(record["version"]) > _order(newest[name]["version"]):
                updates.append(_to_package(newest[name], record["version"]))
        return _checked(records, updates)

    @staticmethod
    def _check(name: str, version: str) -> None:
        """Refuse anything but one exact module.

        Raises:
            GalleryError: If the name or the version is not a plain one
        """
        if not NAME.fullmatch(name) or not VERSION.fullmatch(version):
            raise GalleryError(f"not a module name and version: {name} {version}")

    @staticmethod
    async def install(name: str, version: str) -> bool:
        """Install a version of a module for the current user, next to other versions.

        Args:
            name: The module's exact name
            version: The exact version

        Returns:
            True; a failure raises

        Raises:
            GalleryError: If the module could not be installed
        """
        PowerShellGallery._check(name, version)
        await PowerShellGallery.run_script(INSTALL, name=name, version=version)
        return True

    @staticmethod
    async def uninstall(name: str, version: str, scope: str) -> bool:
        """Uninstall one version of a module.

        Args:
            name: The module's exact name
            version: The exact version
            scope: CurrentUser or AllUsers, as the module was listed

        Returns:
            True; a failure raises

        Raises:
            GalleryError: If the module could not be uninstalled
        """
        PowerShellGallery._check(name, version)
        if scope not in SCOPES:
            raise GalleryError(f"not a scope: {scope}")
        await PowerShellGallery.run_script(UNINSTALL, name=name, version=version, scope=scope)
        return True
