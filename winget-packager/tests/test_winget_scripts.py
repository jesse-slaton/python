"""The generated scripts run in PowerShell, with the Windows commands replaced by stubs."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tanium_common.powershell import save_script
from winget_packager.manifest import Installer, Package
from winget_packager.script_generator import (
    Software,
    describe_limits,
    generate_install_script,
    generate_remove_script,
)
from winget_packager.versions import Limits, Rival

PWSH = shutil.which("pwsh")
# CI must run these, so there a missing PowerShell is a failure, not a skip.
needs_powershell = pytest.mark.skipif(
    PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed"
)
SETUP = b"the installer"
HASH = hashlib.sha256(SETUP).hexdigest()
CODE = "{AAAAAAAA-0000-0000-0000-000000000001}"
UP = "{BBBBBBBB-0000-0000-0000-000000000001}"
MACHINE = r"HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall"
MACHINE32 = r"HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
USER = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall"

# The computer: $env:STATE holds installed.json (the list of software) and calls.txt. A
# program sets the list to the next of $env:RESULTS, and returns the next of $env:CODES.
STUBS = r"""
$Calls = Join-Path $env:STATE 'calls.txt'
[Threading.Thread]::CurrentThread.CurrentCulture = 'tr-TR'
$State = Join-Path $env:STATE 'installed.json'
$global:Runs = 0
function Add-Call { param($Text) Add-Content -LiteralPath $Calls $Text }
function Get-State { @(Get-Content -LiteralPath $State -Raw | ConvertFrom-Json) }
function Set-NextState {
    $Result = @($env:RESULTS | ConvertFrom-Json -NoEnumerate)[0][$global:Runs]
    if ($null -ne $Result) { ConvertTo-Json @($Result) | Set-Content -LiteralPath $State }
    $global:Runs++
}
function Get-ChildItem { [CmdletBinding()] param($LiteralPath)
    foreach ($Entry in Get-State | Where-Object { $_.Root -eq $LiteralPath }) {
        if ($Entry.Broken -eq 'denied') { Write-Error 'no access' -Category PermissionDenied; continue }
        if ($Entry.Broken -eq 'failed') { Write-Error 'disk error' -Category ReadError; continue }
        if ($Entry.Broken -eq 'deleted') { Write-Error 'no such key' -Category ObjectNotFound; continue }
        $Entry | Add-Member PSChildName $Entry.Key
        $Entry | Add-Member PSPath "$LiteralPath\$($Entry.Key)"
        $Entry | Add-Member ScriptMethod GetValueNames {
            $this.PSObject.Properties.Name |
                Where-Object { $_ -notin 'Key', 'Root', 'PSChildName', 'PSPath', 'UpgradeCode' } }
        $Entry | Add-Member ScriptMethod GetValue { param($Name)
            # As .NET does when somebody deletes the key meanwhile
            if ($this.Broken) { throw [IO.IOException]'Illegal operation on a registry key' }
            $this.$Name } -PassThru
    }
}
function Test-Path {
    $Path = $args | Where-Object { $_ -like 'HK*' }
    if (-not $Path) { return Microsoft.PowerShell.Management\Test-Path @args }
    if ($Path -like '*\WingetPackager\*') { return Microsoft.PowerShell.Management\Test-Path (Get-RecordFile $Path) }
    if ($Path -eq $env:MISSING) { return [bool](Get-State | Where-Object { $_.Root -eq $Path }) }
    if ($Path -like '*\Uninstall') { return $true }
    [bool](Get-State | Where-Object { "$($_.Root)\$($_.Key)" -eq $Path -and $_.Broken -notin 'deleted', 'gone' }) }
# The registry keys of the records are files, with the name in a line of its own
function Get-RecordFile { param($Path) Join-Path $env:STATE "record-$($Path -replace '[:\\]', '_').json" }
function New-Item { param($Path, $ItemType, [switch]$Force)
    if ($Path -notlike 'HK*') { return Microsoft.PowerShell.Management\New-Item @PSBoundParameters }
    if ($env:NO_RECORD) { throw 'no access' }
    Set-Content -LiteralPath (Get-RecordFile $Path) '{}' }
function Set-ItemProperty { param($LiteralPath, $Name, $Value, $Type)
    if ($Type -ne 'MultiString') { throw "type $Type" }
    if ($env:NO_WRITE) { throw 'the computer goes down' }
    $File = Get-RecordFile $LiteralPath
    $Record = @{}
    try { $Record = Get-Content -LiteralPath $File -Raw | ConvertFrom-Json -AsHashtable } catch { $null = $_ }
    $Record[$Name] = $Value
    $Record | ConvertTo-Json | Set-Content -LiteralPath $File }
function Get-ItemProperty { param($LiteralPath, $ErrorAction)
    $File = Get-RecordFile $LiteralPath
    if (Test-Path -LiteralPath $File) { Get-Content -LiteralPath $File -Raw | ConvertFrom-Json } }
function Remove-Item { param($LiteralPath, [switch]$Recurse, [switch]$Force, $ErrorAction)
    if ($LiteralPath -like 'HK*' -and $env:NO_DELETE) { throw 'no access' }
    if ($LiteralPath -like 'HK*') { $PSBoundParameters.LiteralPath = Get-RecordFile $LiteralPath }
    Microsoft.PowerShell.Management\Remove-Item @PSBoundParameters }
function Get-Item { param($LiteralPath, [switch]$Force, $ErrorAction)
    if ($LiteralPath -eq $env:MISSING -and -not (Test-Path $LiteralPath)) { throw 'Cannot find path' }
    if ($LiteralPath -eq $env:UNREADABLE) { throw 'Requested registry access is not allowed.' }
    if ($LiteralPath -like '*FORBIDDEN*') { throw 'Illegal characters in path.' }
    if ($LiteralPath -notlike 'HK*') { return Microsoft.PowerShell.Management\Get-Item @PSBoundParameters }
    $Key = [pscustomobject]@{ Path = $LiteralPath }
    $Key | Add-Member ScriptMethod GetSubKeyNames {
        if ($this.Path -eq $env:UNLISTED) { throw 'The list of keys is not allowed.' } } -PassThru }
function Start-Sleep { param($Seconds) Add-Call "sleep $Seconds"
    if ($env:WRITE_LATER) { Set-Content -LiteralPath $env:WRITE_LATER 'the rest'; $env:WRITE_LATER = $null }
    if ($env:AFTER_SLEEP) { Set-NextState } }
function Start-Process { param($FilePath, $ArgumentList, [switch]$PassThru)
    Add-Call "$FilePath | $ArgumentList"
    if (Test-Path -LiteralPath $FilePath) { Copy-Item -LiteralPath $FilePath (Join-Path $env:STATE 'ran') }
    $Code = ([int[]]($env:CODES -split ','))[$global:Runs]
    if ($env:CHANGE) { Set-Content -LiteralPath $env:CHANGE 'changed' }
    # As in Windows PowerShell: no exit code before the program ends, or without a handle
    $Process = [pscustomobject]@{ Code = [int]$Code; HasHandle = $false; Ended = $false }
    $Process | Add-Member ScriptProperty Handle { $this.HasHandle = $true; 1 }
    $Process | Add-Member ScriptMethod WaitForExit { $this.Ended = $true; Set-NextState }
    $Process | Add-Member ScriptProperty ExitCode {
        if ($this.HasHandle -and $this.Ended) { $this.Code } else { -99 } } -PassThru
}
function New-Object { param($TypeName, $ArgumentList, $Property, $ComObject)
    if (-not $ComObject) { return Microsoft.PowerShell.Utility\New-Object @PSBoundParameters }
    if ($ComObject -ne 'WindowsInstaller.Installer' -or $env:NO_COM) { throw "no $ComObject" }
    [pscustomobject]@{} | Add-Member ScriptMethod RelatedProducts { param($Code)
        Get-State | Where-Object { $_.UpgradeCode -eq $Code } | ForEach-Object { $_.Key } } -PassThru |
        Add-Member ScriptMethod ProductInfo { param($Code, $Name)
            # $env:PRODUCT is the only one that Windows Installer knows, as {code}=name=publisher=version
            $Known, $Product, $Publisher, $Version = $env:PRODUCT -split '='
            if ($Code -ne $Known) { throw 'unknown product' }
            @{ InstalledProductName = $Product; Publisher = $Publisher; VersionString = $Version }[$Name] } -PassThru
}
function Get-AppxPackage { param($Name, [switch]$AllUsers)
    if ([bool]$AllUsers -eq $UserScope) { throw "AllUsers=$AllUsers" }
    Get-State | Where-Object { $_.Root -eq 'user' -and $_.Name -eq $Name } }
function Get-AppxProvisionedPackage { param([switch]$Online)
    Get-State | Where-Object { $_.Root -eq 'all' } }
function Add-AppxPackage { param($Path, $DependencyPath)
    Add-Call "add $(Split-Path -Leaf $Path) $DependencyPath"; Set-NextState }
function Remove-AppxPackage { param($Package, [switch]$AllUsers)
    Add-Call "remove $Package AllUsers=$AllUsers"; Set-NextState }
function Add-AppxProvisionedPackage {
    param([switch]$Online, $PackagePath, [switch]$SkipLicense, $DependencyPackagePath)
    $Name = Split-Path -Leaf $PackagePath
    Add-Call "provision $Name SkipLicense=$SkipLicense $DependencyPackagePath"; Set-NextState }
function Remove-AppxProvisionedPackage {
    param([switch]$Online, [switch]$AllUsers, $PackageName)
    Add-Call "deprovision $PackageName AllUsers=$AllUsers"; Set-NextState }
"""


def entry(version: str = "1.10", root: str = MACHINE, **values: Any) -> dict[str, Any]:
    """One program in the list of installed software."""
    return {
        "Root": root,
        "Key": "App_is1",
        "DisplayName": "App",
        "DisplayVersion": version,
        "Publisher": "Vendor, Inc.",
        **values,
    }


def make_package(
    name: str = "App", package_id: str = "Vendor.App", version: str = "1.10"
) -> Package:
    return Package(package_id, version, name, "Vendor", "", "", ())


def make_software(
    kind: str = "msi",
    identity: str = "",
    package: Package | None = None,
    version: str = "1.10",
    **values: Any,
) -> Software:
    """App 1.10 by Vendor, with an installer of a type."""
    installer = Installer(
        type=kind,
        architecture=values.pop("architecture", "x64"),
        scope="machine",
        locale="",
        url="https://example.com/setup",
        sha256=values.pop("sha256", HASH),
        **{"arguments": "/quiet", **values},
    )
    file_name = "app.zip" if installer.is_zip else "app.exe"
    return Software(package or make_package(), version, file_name, installer, identity)


class Computer:
    """A fake endpoint with a package on it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.package = root / "the package"
        self.package.mkdir()
        self.setup = self.package / "app.exe"
        self.setup.write_bytes(SETUP)
        self.uninstaller = self.add("Program Files/App/unins000.exe")
        self.set()

    def add(self, name: str) -> str:
        """Create a file and return its path."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return str(path)

    def set(self, *installed: dict[str, Any]) -> None:
        (self.root / "installed.json").write_text(json.dumps(installed), encoding="utf-8")

    @property
    def calls(self) -> list[str]:
        log = self.root / "calls.txt"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    @property
    def work(self) -> list[str]:
        """The calls that change something."""
        return [call for call in self.calls if not call.startswith("sleep")]

    def run(
        self,
        script: str,
        *results: list[dict[str, Any]] | None,
        codes: str = "0,0,0",
        system: bool = False,
        **env: str,
    ) -> subprocess.CompletedProcess[str]:
        """Run a script; each result is what is installed after a program or MSIX command."""
        identity = "[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem"
        assert identity in script
        script = script.replace(identity, f"${str(system).lower()}")
        script = re.sub(
            r"\$Me = New-Object .*",
            "$Me = [pscustomobject]@{} | Add-Member ScriptMethod IsInRole"
            " { $env:ELEVATED -eq '1' } -PassThru",
            script,
        )
        path = save_script(script, self.package / "script.ps1")
        assert PWSH is not None
        return subprocess.run(  # noqa: S603  fixed command; every Windows command is a stub
            [
                PWSH,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"{STUBS}; & '{path}'; exit $LASTEXITCODE",
            ],
            env={
                **os.environ,
                "STATE": str(self.root),
                "TEMP": str(self.root),
                "SystemRoot": str(self.root / "Windows"),
                "CODES": codes,
                "RESULTS": json.dumps(results),
                "NO_COLOR": "1",
                # So that it runs without ICU, and its own modules still find their language
                "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
                "DOTNET_SYSTEM_GLOBALIZATION_PREDEFINED_CULTURES_ONLY": "0",
                **env,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def succeeds(self, message: str, script: str, *results: Any, **options: Any) -> None:
        result = self.run(script, *results, **options)
        assert result.returncode == 0, result.stdout + result.stderr
        assert message in result.stdout

    def fails(self, message: str, script: str, *results: Any, **options: Any) -> None:
        result = self.run(script, *results, **options)
        assert result.returncode == 1, result.stdout
        assert message in result.stderr.replace("\n", " ")


@pytest.fixture
def computer(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


def install(software: Software, **options: Any) -> str:
    return generate_install_script("Install-App", software, **options)


def remove(software: Software, **options: Any) -> str:
    return generate_remove_script("Remove-App", software, **options)


@needs_powershell
def test_an_msi_is_installed_silently(computer: Computer) -> None:
    software = make_software(arguments='/quiet /norestart /log "<LOGPATH>" ALLUSERS=1')
    computer.succeeds("Installed: App 1.10", install(software), [entry()])
    log = computer.root / "Install-App.app.exe.log"
    assert computer.calls == [
        f'msiexec.exe | /i "{computer.setup}" /quiet /norestart /log "{log}" ALLUSERS=1'
    ]


@needs_powershell
@pytest.mark.parametrize("arguments", ["/S", ""])
def test_a_program_is_run_with_its_switches(computer: Computer, arguments: str) -> None:
    software = make_software("nullsoft", arguments=arguments)
    computer.succeeds("Installed: App 1.10", install(software), [entry(root=MACHINE32)])
    assert computer.calls == [f"{computer.setup} | {arguments}"]


@needs_powershell
def test_an_installer_in_a_zip_is_unpacked(computer: Computer) -> None:
    archive = computer.package / "app.zip"
    with zipfile.ZipFile(archive, "w") as content:
        content.writestr("inner/setup.exe", SETUP)
    sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    software = make_software("inno", nested_file="inner/setup.exe", sha256=sha256)
    name = Path("app.zip") / "inner" / "setup.exe"
    for user, folder in ((False, computer.package), (True, computer.root)):
        prefix = "Install-App-unpacked-" if user else "unpacked-"
        for code in ("0", "9"):
            computer.set()
            app = entry(root=USER if user else MACHINE)
            result = computer.run(install(software, user=user), [app], codes=code)
            assert result.returncode == (1 if int(code) else 0), result.stderr
            assert re.fullmatch(
                rf"{re.escape(str(folder / prefix))}[0-9]+/{re.escape(str(name))} \| /quiet",
                computer.calls[-1],
            )
            assert (computer.root / "ran").read_bytes() == SETUP
            # Also after a failure
            assert not list(folder.glob("*unpacked*"))


@needs_powershell
def test_only_the_installer_of_this_zip_is_run(computer: Computer) -> None:
    with zipfile.ZipFile(computer.package / "app.zip", "w") as content:
        content.writestr("other.txt", "x")
    sha256 = hashlib.sha256((computer.package / "app.zip").read_bytes()).hexdigest()
    script = install(make_software("inno", nested_file="setup.exe", sha256=sha256))
    # Left by an earlier run that had the same process ID
    computer.add("the package/unpacked-7/app.zip/setup.exe")
    computer.fails("has no setup.exe", script.replace("unpacked-$PID", "unpacked-7"))
    assert computer.calls == []


@needs_powershell
def test_a_changed_file_is_not_run(computer: Computer) -> None:
    computer.setup.write_bytes(b"something else")
    computer.set(entry("1.0"))
    software = make_software(upgrade_behavior="uninstallPrevious")
    computer.fails("Not the file that this package was built with", install(software))
    assert computer.calls == []


@needs_powershell
def test_the_file_is_checked_again_after_a_removal(computer: Computer) -> None:
    computer.set(entry("1.9", Key=CODE, WindowsInstaller=1))
    script = install(make_software(upgrade_behavior="uninstallPrevious"))
    computer.fails("Not the file", script, [], [entry()], CHANGE=str(computer.setup))
    assert len(computer.calls) == 1


@needs_powershell
@pytest.mark.parametrize("update", [False, True])
@pytest.mark.parametrize("version", ["1.10", "1.10.0", "2.0"])
def test_the_same_or_a_newer_version_is_left_alone(
    computer: Computer, update: bool, version: str
) -> None:
    computer.set(entry("1.0", Key="old"), entry(version))
    computer.succeeds("nothing to do", install(make_software(), update=update))
    assert computer.calls == []


@needs_powershell
def test_update_needs_an_installed_version(computer: Computer) -> None:
    script = install(make_software(upgrade_arguments="/up"), update=True)
    computer.fails("App is not installed", script)
    assert computer.calls == []
    computer.set(entry("1.9"))
    computer.succeeds("Installed: App 1.10", script, [entry()])
    assert computer.calls[0].endswith("/quiet /up")


@needs_powershell
def test_the_upgrade_behavior(computer: Computer) -> None:
    old = entry("1.9", Key=CODE, WindowsInstaller=1)
    computer.set(old)
    computer.fails("cannot update it", install(make_software(upgrade_behavior="deny")))
    assert computer.calls == []
    software = make_software(upgrade_behavior="uninstallPrevious", upgrade_arguments="/up")
    computer.succeeds("Installed: App 1.10", install(software), [], [entry()])
    assert [call.split()[:3] for call in computer.calls] == [
        ["msiexec.exe", "|", "/x"],
        ["msiexec.exe", "|", "/i"],
    ]
    # Nothing was there to upgrade any more
    assert computer.calls[1].endswith(" /quiet")


@needs_powershell
def test_an_update_that_fails_after_the_removal_says_what_to_do(computer: Computer) -> None:
    old = entry("1.9", Key=CODE, WindowsInstaller=1)
    software = make_software(upgrade_behavior="uninstallPrevious")
    update, missing = install(software, update=True), "Run the INSTALL operation of this package"
    computer.set(old)
    computer.fails("exit code 5. The older version of App has", update, [], codes="0,5")
    computer.set(old)
    computer.fails(missing, update, [], [])
    computer.set(old)
    computer.fails(missing, update, [], CHANGE=str(computer.setup))
    computer.setup.write_bytes(SETUP)
    computer.fails("App is not installed", update)
    computer.succeeds("Installed: App 1.10", install(software), [entry()])
    # Nothing is missing when the removal fails
    computer.set(old)
    result = computer.run(update, codes="5")
    assert result.returncode == 1
    assert "INSTALL operation" not in result.stderr
    # Nor when the installer has done its work and still reports a failure
    computer.set(old)
    result = computer.run(update, [], [entry()], codes="0,5")
    assert "failed with exit code 5" in result.stderr
    assert "INSTALL operation" not in result.stderr
    # Whatever fails after the removal, also the last look at the list
    computer.set(old)
    last = "    # The removal of one entry can bring back another"
    assert update.count(last) == 1
    broken = update.replace(last, f"    throw 'broken'\n{last}")
    computer.fails("broken. The older version of App has", broken, [])
    # And when the list cannot be read any more
    computer.set(old)
    root = "HKLM:\\no\\Uninstall"
    blind = update.replace("$Problem = $_", f"$Problem = $_; $Roots['64-bit HKLM'] = '{root}'")
    message = "code 5. It is not known whether App is still installed"
    computer.fails(message, blind, [], codes="0,5", UNREADABLE=root)
    computer.set(old)
    computer.fails(message, update, [], [entry(Broken="denied")], codes="0,5")


@needs_powershell
@pytest.mark.parametrize("key", ["App_is1", "another"])
def test_only_the_version_that_was_checked_is_removed(computer: Computer, key: str) -> None:
    """Somebody else installs a newer one right before the removal, in its place or another."""
    script = install(make_software("inno", upgrade_behavior="uninstallPrevious"), update=True)
    call = "        Remove-Installed $Software $Older $Kept"
    assert script.count(call) == 1
    script = script.replace(call, f"        Set-NextState\n{call}")
    computer.set(entry("1.9", UninstallString=computer.uninstaller))
    newer = entry("2.0", Key=key, UninstallString=computer.uninstaller)
    if key == "another":
        computer.succeeds("Installed meanwhile: App 2.0", script, [newer])
    else:
        computer.fails("has changed while the script ran", script, [newer])
    assert computer.work == []


@needs_powershell
@pytest.mark.parametrize("behavior", ["install", "uninstallPrevious", "deny"])
@pytest.mark.parametrize("update", [False, True])
def test_the_software_can_change_while_the_installer_is_unpacked(
    computer: Computer, behavior: str, update: bool
) -> None:
    script = install(make_software(upgrade_behavior=behavior), update=update)
    before = "    # That can take a while, so look again"
    script = script.replace(before, f"    Set-NextState\n{before}", 1)
    computer.set(entry("1.9"))
    computer.fails("App has been removed while the script ran", script, [])
    computer.set(entry("1.9"))
    computer.succeeds("Installed meanwhile: App 1.11", script, [entry("1.11")])
    assert computer.work == []


@needs_powershell
def test_an_unreadable_entry_can_be_an_older_version(computer: Computer) -> None:
    secret = entry(DisplayName="?", Key="secret", Broken="denied")
    for behavior in ("uninstallPrevious", "deny"):
        computer.set(secret)
        script = install(make_software(upgrade_behavior=behavior))
        computer.fails("not certain that no older version of App is installed", script)
    assert computer.work == []
    computer.succeeds("Installed: App 1.10", install(make_software()), [secret, entry()])


@needs_powershell
@pytest.mark.parametrize(
    ("code", "restart"), [("0", False), ("3010", True), ("1641", True), ("77", False), ("5", True)]
)
def test_exit_codes_that_mean_success(computer: Computer, code: str, restart: bool) -> None:
    software = make_software(
        success_codes=(77,),
        codes={3010: "rebootRequiredToFinish", 1641: "rebootInitiated", 5: "rebootInitiated"},
    )
    result = computer.run(install(software), [entry()], codes=code)
    assert result.returncode == 0, result.stderr
    assert ("A restart is required" in result.stdout) is restart


@needs_powershell
def test_a_restart_is_reported_when_its_code_is_a_success(computer: Computer) -> None:
    script = install(make_software(success_codes=(3010,), codes={}))
    computer.succeeds("A restart is required", script, [entry()], codes="3010")


@needs_powershell
@pytest.mark.parametrize(
    ("code", "message"),
    [
        *(("1618", "code 1618 (installInProgress)"), ("-5", "code -5 (own)"), ("9", "code 9")),
        # Only Windows Installer always means a restart with this one
        ("3010", "code 3010"),
    ],
)
def test_other_exit_codes_fail(computer: Computer, code: str, message: str) -> None:
    software = make_software(codes={1618: "installInProgress", -5: "own"})
    computer.fails(
        f"The installer failed with exit {message}", install(software), [entry()], codes=code
    )


@needs_powershell
def test_success_needs_the_new_version(computer: Computer) -> None:
    computer.fails(
        "1.10 is not installed. Found: App 1.9", install(make_software()), [entry("1.9")]
    )
    assert computer.calls.count("sleep 5") == 60
    message = "Found: App (without a DisplayVersion) by 'Vendor, Inc.', key App_is1"
    computer.fails(message, install(make_software()), [entry(DisplayVersion=None)])


@needs_powershell
def test_a_version_after_a_restart_is_not_confirmed(computer: Computer) -> None:
    script = install(make_software(codes={3010: "rebootRequiredToFinish"}))
    message = "asks for a restart: restart the computer, and then run this again"
    computer.fails(message, script, [entry("1.9")], codes="3010")


@needs_powershell
@pytest.mark.parametrize("version", [None, " "])
def test_an_entry_without_a_version_is_not_this_one(
    computer: Computer, version: str | None
) -> None:
    script = install(make_software(version="0.0"))
    computer.set(entry(DisplayVersion=version))
    computer.succeeds("Installed: App 0.0 by", script, [entry("0.0")])
    computer.set(entry(DisplayVersion=version))
    computer.fails("is not installed", script, [entry(DisplayVersion=version)])


@needs_powershell
def test_the_language_of_the_computer_changes_nothing(computer: Computer) -> None:
    """In Turkish, GIT does not match git. The tests run without languages, so by the name."""
    show = "Write-Host \"culture '$([Globalization.CultureInfo]::CurrentCulture.Name)'\"\n"
    script = install(make_software()).replace("$UserScope = ", f"{show}$UserScope = ", 1)
    computer.succeeds("culture ''", script, [entry()])
    line = next(line for line in script.splitlines() if line.startswith("[Threading.Thread]"))
    computer.set()
    computer.succeeds("culture 'tr-TR'", script.replace(line, ""), [entry()])


@needs_powershell
def test_the_last_wait_is_not_in_vain(computer: Computer) -> None:
    """What appears during the last wait counts."""
    script = install(make_software()).replace("$Tries = 60", "$Tries = 1")
    computer.succeeds("Installed: App 1.10", script, [], [entry()], AFTER_SLEEP="1")


@needs_powershell
@pytest.mark.parametrize(
    ("software", "found"),
    [
        (entry(DisplayName="App 1.10 (x64)"), True),
        (entry(Publisher="VENDOR (tm) Corp."), True),
        (entry(Publisher=None, Key=CODE.lower()), True),
        (entry(Publisher=None, UpgradeCode=UP), True),
        # A code never replaces the name, and any program can have a key that is no GUID
        (entry(DisplayName="Another name", Key=CODE), False),
        (entry(DisplayName="Another name", UpgradeCode=UP), False),
        (entry(Publisher="Other", Key="app"), False),
        (entry(Publisher="_Vendor-, S.R.O."), True),
        (entry(Publisher="Vendor Tools"), False),
        (entry(Publisher="Other, Vendor"), False),
        (entry(Publisher="(Vendor)"), False),
        (entry(Publisher=None), False),
        (entry(DisplayName="App Tools"), False),
        (entry(DisplayName="App 3"), False),
        (entry(DisplayName="App (Beta)"), False),
        (entry(SystemComponent=1), False),
        (entry(DisplayName=None), False),
        (entry(root=MACHINE32), False),
        (entry(root=USER), False),
    ],
)
def test_what_is_the_software(computer: Computer, software: dict[str, Any], found: bool) -> None:
    computer.set(software)
    script = install(make_software(product_codes=("app", CODE), upgrade_codes=(UP.lower(),)))
    computer.succeeds("nothing to do" if found else "Installed", script, [entry()])


@needs_powershell
def test_no_publisher_is_not_the_same_as_none(computer: Computer) -> None:
    computer.set(entry(Publisher=None))
    software = make_software("exe", package=replace(make_package(), publisher="(?)"))
    computer.fails("not certain that this is App", remove(software))


@needs_powershell
def test_an_upgrade_code_counts_only_for_windows_installer(computer: Computer) -> None:
    computer.set(entry(Publisher=None, UpgradeCode=UP))
    computer.fails("not certain", remove(make_software("exe", upgrade_codes=(UP,))))
    computer.set(entry(Publisher=None, UpgradeCode="{UP}"))
    computer.fails("not certain", remove(make_software(upgrade_codes=("{UP}",))))
    # Without Windows Installer's answer, the name and the publisher still count
    computer.set(entry(Key=CODE, WindowsInstaller=1))
    script = remove(make_software(upgrade_codes=(UP,)))
    computer.succeeds("App is removed", script, [], NO_COM="1")


SIMILAR = entry("1.0", Key="fake", Publisher="Someone else", QuietUninstallString='"fake.exe" /q')


@needs_powershell
def test_another_publishers_software_is_never_touched(computer: Computer) -> None:
    software = make_software("inno")
    known = "App 1.0 by 'Someone else', key fake"
    computer.set(SIMILAR)
    computer.fails(f"certain that this is App by Vendor: {known}", remove(software))
    computer.fails(
        f"App is not installed. Not certain: {known}",
        install(software, update=True),
    )
    previous = make_software("inno", upgrade_behavior="uninstallPrevious")
    computer.fails(f"not certain that this is one: {known}", install(previous))
    assert computer.calls == []

    computer.succeeds(f"left alone: {known}", install(software), [SIMILAR, entry()])
    old = entry("1.9", UninstallString=computer.uninstaller)
    computer.set(SIMILAR, old)
    computer.succeeds("Installed: App 1.10", install(previous), [SIMILAR], [SIMILAR, entry()])
    computer.set(SIMILAR, old)
    computer.succeeds(f"left alone: {known}", remove(software), [SIMILAR])
    assert not [call for call in computer.calls if "fake" in call]
    computer.set()
    computer.fails(
        f"Found: nothing. Not certain: {known}",
        install(software),
        [SIMILAR],
    )


JAVA = make_package("Runtime 21", "Vendor.Runtime.21.JDK", "21.0.9.10")


@needs_powershell
def test_another_series_is_another_product(computer: Computer) -> None:
    software = make_software(
        "msi",
        package=JAVA,
        version="21.0.9.10",
        display_name="Runtime 21.0.9+10 (x64)",
        upgrade_codes=(UP,),
    )
    others = [
        entry(version, DisplayName=f"Runtime {name} (x64)", Key=name, UpgradeCode=UP)
        for version, name in (("17.0.1", "17.0.1+12"), ("25.0.1", "25.0.1+8"))
    ]
    computer.set(*others)
    missing = "Runtime 21 from version 21 to before 22 is not installed"
    computer.succeeds(missing, remove(software))
    computer.fails(f"{missing}. Not certain: nothing", install(software, update=True))
    old = entry("21.0.8.9", DisplayName="Runtime 21.0.8+9 (x64)", Key=CODE, WindowsInstaller=1)
    new = entry("21.0.9.10", DisplayName="Runtime 21.0.9+10 (x64)", Key=CODE, WindowsInstaller=1)
    computer.succeeds("Installed: Runtime 21.0.9+10 (x64)", install(software), [*others, new])
    computer.set(*others, old)
    computer.succeeds("Runtime 21 is removed", remove(software), others)
    assert computer.work[1:] == [f"msiexec.exe | /x {CODE} /quiet /norestart"]


GIMP = replace(
    make_package("App", version="3.2.6"),
    versions=("3.0", "3.2.6"),
    rivals=(Rival("Vendor.App.2", ("2.10.24", "2.10.38")),),
)


@needs_powershell
@pytest.mark.parametrize("behavior", ["install", "uninstallPrevious"])
def test_a_version_of_another_package_is_left_alone(computer: Computer, behavior: str) -> None:
    """GIMP 2 and GIMP 3 have the same name, publisher and kind of key."""
    values = {"QuietUninstallString": f'"{computer.uninstaller}"'}
    two = entry("2.10.38", Key="two", **values)
    three = entry("3.0", Key="three", **values)
    new = entry("3.2.6", Key="three", **values)
    software = make_software("inno", package=GIMP, version="3.2.6", upgrade_behavior=behavior)
    computer.set(two)
    computer.succeeds("App from version 3 is not installed: nothing to do", remove(software))
    computer.fails("App from version 3 is not installed", install(software, update=True))
    computer.succeeds("Installed: App 3.2.6", install(software), [two, new])
    assert len(computer.calls) == 1
    computer.set(two, three)
    steps = [[two]] * (behavior == "uninstallPrevious")
    computer.succeeds("Installed: App 3.2.6", install(software, update=True), *steps, [two, new])
    computer.succeeds("App is removed", remove(software), [two])
    assert computer.uninstaller in computer.calls[-1]


@needs_powershell
def test_the_older_package_leaves_the_newer_alone(computer: Computer) -> None:
    package = replace(
        make_package("App", version="2.10.38"),
        versions=("2.10.38",),
        rivals=(Rival("Vendor.App.3", ("3.0", "3.2.6")),),
    )
    software = make_software("inno", package=package, version="2.10.38")
    computer.set(entry("3.2.6"))
    # Newer, but not a newer version of this one
    computer.succeeds("Installed: App 2.10", install(software), [entry("2.10.38", Key="two")])
    computer.set(entry("3.2.6"), entry("3"))
    computer.succeeds("App before version 3 is not installed", remove(software))
    # Nothing shows which one this is
    for version in (None, "latest", ".", "2,6,0,0", "2 Update 6", "2-6", "2_6", "2 (3), 6"):
        computer.set(entry(DisplayVersion=version))
        computer.fails("Nothing is removed, because it is not certain", remove(software))
    for version in ("2.9 (456)", "2.0-rc.4", "2.0 beta 5"):
        computer.set(entry(version, UninstallString=computer.uninstaller))
        computer.succeeds("App is removed", remove(software), [])


@needs_powershell
def test_nothing_is_installed_over_an_unclear_version(computer: Computer) -> None:
    """It can be GIMP 2 or GIMP 3, and the installer would replace either of them."""
    software = make_software("inno", package=GIMP, version="3.2.6")
    for version in (None, "2 Update 6"):
        computer.set(entry(DisplayVersion=version))
        result = computer.run(install(software), [entry("3.2.6")])
        assert result.returncode == 1
        text = result.stderr.replace("\n", " ")
        assert "Nothing is installed, because it is not certain what this is: App" in text
        # winget has no other package here that has the same versions
        assert "do not tell" not in text
    assert computer.calls == []
    other = entry(DisplayVersion=None, Publisher="Other", Key="other")
    computer.set(other)
    computer.succeeds("left alone: App", install(software), [other, entry("3.2.6")])


CHANNEL = replace(
    make_package(), versions=("1.9", "1.10"), rivals=(Rival("Vendor.App.Beta", ("1.8", "1.11")),)
)
TELL = "Their names and versions do not tell Vendor.App from Vendor.App.Beta"


@needs_powershell
def test_packages_that_nothing_tells_apart_are_refused(computer: Computer) -> None:
    known = entry("1.9", UninstallString=computer.uninstaller)
    computer.set(known)
    software = make_software("inno", package=CHANNEL, product_codes=("App_is1",))
    what = "App 1.9 by 'Vendor, Inc.', key App_is1. " + TELL
    computer.fails("Nothing is removed, because it is not certain that this", remove(software))
    computer.fails(what, remove(software))
    computer.fails(f"App is not installed. Not certain: {what}", install(software, update=True))
    computer.fails(
        f"Nothing is installed, because it is not certain what this is: {what}", install(software)
    )
    previous = make_software("inno", package=CHANNEL, upgrade_behavior="uninstallPrevious")
    computer.fails("Nothing is installed", install(previous))
    # Neither is a newer one certain to be this package
    computer.set(entry("1.11"))
    computer.fails("Nothing is installed", install(software))
    assert computer.calls == []
    # What appears during the installation is this package
    computer.set(SIMILAR)
    computer.succeeds("Installed: App 1.10", install(software), [SIMILAR, entry()])
    computer.set()
    message = "App 1.10 is not installed. Found: App 1.9"
    computer.fails(message, install(software), [entry("1.9")])


@needs_powershell
def test_a_new_version_without_its_number_is_not_missing(computer: Computer) -> None:
    """The installer has listed it, but not finished."""
    software = make_software(
        "inno", package=GIMP, version="3.2.6", upgrade_behavior="uninstallPrevious"
    )
    computer.set(entry("3.0", UninstallString=computer.uninstaller))
    new = [entry(DisplayVersion=None)]
    result = computer.run(install(software), [], new, codes="0,5")
    assert "failed with exit code 5" in result.stderr
    assert "already been removed" not in result.stderr
    # This is no success either
    computer.set()
    computer.fails("App 3.2.6 is not installed. Found: nothing", install(software), new)


@needs_powershell
@pytest.mark.parametrize("change", [{"DisplayVersion": "2.0"}, {"DisplayName": "Rest"}])
def test_a_product_that_moves_is_known_by_its_code(
    computer: Computer, change: dict[str, Any]
) -> None:
    old = entry("3.0", Key=CODE, WindowsInstaller=1)
    moved = {**old, "Root": MACHINE32, **change}
    script = remove(make_software("msi", package=GIMP, version="3.2.6"))
    computer.set(old)
    computer.fails("It is in Windows' list again: ", script, [moved])
    # It is no problem when it was there before, or when Windows does not list it
    computer.set(old, moved)
    computer.succeeds("App is removed", script, [moved])
    computer.set(old)
    computer.succeeds("App is removed", script, [{**moved, "DisplayName": None}])


@needs_powershell
@pytest.mark.parametrize("behavior", ["install", "uninstallPrevious"])
def test_the_last_look_is_right_before_the_installer(computer: Computer, behavior: str) -> None:
    package = replace(CHANNEL, known_codes=(CODE.lower(),))
    software = make_software("inno", package=package, upgrade_behavior=behavior)
    script = install(software)
    # The last thing that takes time is to read the list for the comparison afterwards
    line = "    $Before = @("
    assert script.count(line) == 1
    script = script.replace(line, f"    Set-NextState\n{line}")
    old, new = (entry(version, Key=CODE, WindowsInstaller=1) for version in ("1.9", "1.11"))
    removed: list[Any] = [[]] * (behavior == "uninstallPrevious")
    computer.set(old)
    computer.succeeds("Installed meanwhile: App 1.11", script, *removed, [new])
    computer.set(old)
    computer.fails("it is not certain what this is: App 1.8", script, *removed, [entry("1.8")])
    assert set(computer.work) <= {GUID_CALL}


@needs_powershell
def test_the_product_of_a_command_must_belong_to_this_package(computer: Computer) -> None:
    app = entry("3.0", Key="x", UninstallString=f"msiexec.exe /x {CODE}")
    script = remove(make_software("exe", package=GIMP, version="3.2.6"))
    message = "not certain that the command of App, key x, removes it and not 'App' by 'Vendor'"
    computer.set(app)
    for version in ("2.10.38", "", "."):
        computer.fails(message, script, PRODUCT=f"{CODE}=App=Vendor={version}")
    computer.succeeds("App is removed", script, [], PRODUCT=f"{CODE}=App=Vendor=3.0.0")
    # With a rival only the product code as the key is certain, so another one is never run
    other = CODE.replace("1}", "2}")
    package = replace(CHANNEL, known_codes=(CODE.lower(),))
    computer.set(entry("1.9", Key=CODE, UninstallString=f"msiexec.exe /x {other}"))
    script = remove(make_software("exe", package=package))
    computer.fails("not clear which product", script, PRODUCT=f"{other}=App=Vendor=1.9")
    assert len(computer.calls) == 1


@needs_powershell
def test_a_rival_that_comes_meanwhile_stops_the_installation(computer: Computer) -> None:
    """While the file is unpacked, or right before the removal of an older version."""
    package = replace(CHANNEL, known_codes=(CODE.lower(),))
    software = make_software("inno", package=package, upgrade_behavior="uninstallPrevious")
    old = entry("1.9", Key=CODE, WindowsInstaller=1)
    rival = entry("1.9", UninstallString=computer.uninstaller)
    script = install(software, update=True)
    message = "Nothing is installed, because it is not certain what this is: App 1.9"
    for line in ("    $Installed = @(Get-Installed $Software)\n", "        Remove-Installed $Soft"):
        assert script.count(line) == 1
        changed = script.replace(line, f"        Set-NextState\n{line}")
        for left in ([rival], [old, rival]):
            computer.set(old)
            result = computer.run(changed, left, [rival])
            assert result.returncode == 1
            assert message in result.stderr.replace("\n", " ")
            assert "INSTALL operation" not in result.stderr
    assert set(computer.work) <= {GUID_CALL}


@needs_powershell
def test_an_unreadable_entry_can_be_a_rival(computer: Computer) -> None:
    secret = entry(DisplayName="?", Key="secret", Broken="denied")
    software = make_software("inno", package=CHANNEL, product_codes=(CODE,))
    for installed in ([secret], [secret, entry("1.9", Key=CODE)]):
        computer.set(*installed)
        message = "one of these entries can be Vendor.App.Beta, and they cannot be read: HKLM"
        computer.fails(message, install(software))
    assert computer.calls == []


@needs_powershell
def test_a_new_version_that_is_not_certain_is_not_missing(computer: Computer) -> None:
    """The installer has done its work, and still reports a failure."""
    package = replace(CHANNEL, known_codes=(CODE.lower(),))
    software = make_software("inno", package=package, upgrade_behavior="uninstallPrevious")
    computer.set(entry("1.9", Key=CODE, WindowsInstaller=1))
    result = computer.run(install(software), [], [entry()], codes="0,5")
    assert "failed with exit code 5" in result.stderr
    assert "already been removed" not in result.stderr


@needs_powershell
@pytest.mark.parametrize("change", [{"Publisher": None}, {"DisplayName": "Rest of App"}])
def test_an_entry_that_a_failed_removal_changes_is_not_missing(
    computer: Computer, change: dict[str, Any]
) -> None:
    old = entry("1.9", UninstallString=computer.uninstaller)
    script = install(make_software("inno", upgrade_behavior="uninstallPrevious"), update=True)
    computer.set(old)
    result = computer.run(script, [{**old, **change}], codes="7")
    assert "failed with exit code 7" in result.stderr
    assert "already been removed" not in result.stderr


@needs_powershell
def test_an_operator_can_say_that_there_are_no_rivals(computer: Computer) -> None:
    """The README of such a package tells how, for computers that have none of them."""
    computer.set(entry("1.9", UninstallString=computer.uninstaller))
    script = remove(make_software("inno", package=CHANNEL))
    assert script.count("    Rivals = @('Vendor.App.Beta')\n") == 1
    changed = script.replace("Rivals = @('Vendor.App.Beta')", "Rivals = @()")
    computer.succeeds("App is removed", changed, [])
    # Such a script needs no record, and leaves none
    app = recorded(computer, make_uncertain())
    computer.set(app)
    computer.succeeds("App is removed", changed, [])
    assert record(computer) == []
    install_it = install(make_uncertain()).replace("Rivals = @('Vendor.App.Beta')", "Rivals = @()")
    computer.succeeds("Installed", install_it, [app])
    assert record(computer) == []
    # The publisher still counts
    computer.set(SIMILAR)
    computer.fails("not certain", changed)


# What an uninstaller can do to its entry before it fails, and after which the scripts would
# no longer say that the entry is of this software
CHANGES: list[dict[str, Any]] = [
    {"DisplayVersion": "2.0"},
    {"DisplayVersion": None},
    {"Publisher": None},
    {"DisplayName": "App (removal failed)"},
    {"SystemComponent": 1},
    {"EstimatedSize": 1, "Resume": 3},
]


def record(computer: Computer) -> list[dict[str, list[str]]]:
    """The records on the computer."""
    files = sorted(computer.root.glob("record-*.json"))
    return [json.loads(file.read_text(encoding="utf-8")) for file in files]


def make_uncertain(**values: Any) -> Software:
    """App 1.10, which nothing tells from its beta."""
    return make_software("inno", package=CHANNEL, **values)


def recorded(computer: Computer, software: Software, version: str = "1.10") -> dict[str, Any]:
    """Install App with its script, and return its entry."""
    app = entry(version, UninstallString=computer.uninstaller, EstimatedSize=1234)
    computer.set(SIMILAR)
    computer.succeeds("Recorded in HKLM:", install(software), [app, SIMILAR])
    return app


@needs_powershell
def test_the_scripts_know_what_they_installed(computer: Computer) -> None:
    app = recorded(computer, make_uncertain())
    assert [list(item) for item in record(computer)] == [["Entries"]]
    [name] = [file.name for file in computer.root.glob("record-*")]
    assert name == "record-HKLM__SOFTWARE_WingetPackager_Installed_Vendor.App.json"
    computer.succeeds("nothing to do", install(make_uncertain()))
    # The next version updates it, and records itself
    newer = make_uncertain(version="1.10.5")
    changed = {**app, "DisplayVersion": "1.10.5"}
    computer.succeeds("Installed: App 1.10.5", install(newer, update=True), [changed, SIMILAR])
    computer.succeeds("App is removed", remove(newer), [SIMILAR])
    assert record(computer) == []
    assert len(computer.work) == 3


@needs_powershell
def test_the_repair_of_a_dependency_keeps_the_record(computer: Computer) -> None:
    """Both need a record, and each has its own."""
    dependency = make_uncertain()
    dependency = replace(dependency, package=replace(CHANNEL, id="Vendor.One", name="One"))
    script = install(make_uncertain(), dependencies=[dependency])
    app = entry(UninstallString=computer.uninstaller)
    one = {**app, "DisplayName": "One", "Key": "One"}
    computer.succeeds("Recorded in HKLM:", script, [one], [one, app])
    before = record(computer)
    assert len(before) == 2
    computer.succeeds("nothing to do", script)
    for update in (False, True):
        script = install(make_uncertain(), dependencies=[dependency], update=update)
        computer.set(app)
        computer.fails("failed with exit code 5", script, codes="5")
        assert record(computer) == before
        computer.succeeds("Installed: One 1.10", script, [one, app])
        assert record(computer) == before
        computer.succeeds("nothing to do", script)
    assert len(computer.work) == 6
    computer.succeeds("App is removed", remove(make_uncertain()), [one])


@needs_powershell
@pytest.mark.parametrize(
    "change",
    [
        # It has updated itself; another edition with the same version and key; or another key,
        # list, name or publisher
        {"DisplayVersion": "1.10.1"},
        {"EstimatedSize": 1235},
        {"InstallDate": "20261225"},
        {"Key": "App2_is1"},
        {"Root": MACHINE32},
        {"DisplayName": "App Tools"},
        {"Publisher": "Other"},
    ],
)
def test_a_changed_entry_is_not_the_recorded_one(
    computer: Computer, change: dict[str, Any]
) -> None:
    app = recorded(computer, make_uncertain())
    computer.set({**app, **change})
    result = computer.run(remove(make_uncertain()), [])
    assert "is removed" not in result.stdout
    assert len(computer.work) == 1
    assert len(record(computer)) == 1


@needs_powershell
def test_what_somebody_else_installs_is_not_recorded(computer: Computer) -> None:
    """The script can stop before it runs an installer, and its record says who did."""
    package = replace(CHANNEL, known_codes=(CODE.lower(),))
    software = make_software("inno", package=package, upgrade_behavior="uninstallPrevious")
    old, newer = (entry(version, Key=CODE, WindowsInstaller=1) for version in ("1.9", "1.11"))
    script = install(software)
    look = "    $Installed = @(Get-Installed $Software)\n"
    last = "    $Before = @("
    for line, work in ((look, []), (last, [GUID_CALL])):
        assert script.count(line) == 1
        changed = script.replace(line, f"        Set-NextState\n{line}")
        computer.set(old)
        computer.succeeds("Installed meanwhile: App 1.11", changed, *[[]] * len(work), [newer])
        assert computer.work == work
        assert not list(computer.root.glob("record-*"))


@needs_powershell
def test_nothing_is_recorded_when_an_entry_cannot_be_read(computer: Computer) -> None:
    """It could have been there before, and be the one that seems new."""
    app = entry(UninstallString=computer.uninstaller)
    results = [app, entry(DisplayName="?", Key="secret", Broken="denied")]
    computer.succeeds("nothing is recorded", install(make_uncertain()), results)
    assert not list(computer.root.glob("record-*"))
    # Also when that shows only while the script looks for the new entry
    late = install(make_uncertain())
    look = "        $Mine = @("
    assert late.count(look) == 1
    late = late.replace(look, f"        Set-NextState\n{look}")
    computer.set()
    computer.succeeds("nothing is recorded", late, [app], results)
    assert not list(computer.root.glob("record-*"))


@needs_powershell
@pytest.mark.parametrize(
    "after",
    [
        # Two are new, one is new and another has changed, or it has another publisher
        [entry(), entry("7", DisplayName="Suite", Key="suite")],
        [entry(), {**SIMILAR, "DisplayVersion": "1.1"}],
    ],
)
def test_nothing_is_recorded_when_more_has_changed(
    computer: Computer, after: list[dict[str, Any]]
) -> None:
    computer.set(SIMILAR)
    computer.succeeds("not certain which entry is new", install(make_uncertain()), after)
    assert record(computer) == []


@needs_powershell
def test_another_entry_is_never_recorded(computer: Computer) -> None:
    """The software goes again, and something else comes, while the script waits."""
    suite = [entry("7", DisplayName="Suite", Key="suite")]
    script = install(make_uncertain())
    computer.succeeds("not certain which entry", script, [entry()], suite, suite, AFTER_SLEEP="1")
    # Or something with the same name by somebody else
    computer.set()
    other = [entry(Publisher="Other", UninstallString=computer.uninstaller)]
    computer.succeeds("not certain which entry", script, [entry()], other, other, AFTER_SLEEP="1")
    assert record(computer) == []


@needs_powershell
def test_another_edition_can_write_the_same_entry(computer: Computer) -> None:
    """Its programs show it: the uninstaller is always new, and the program is another."""
    program = computer.add("Program Files/App/app.exe")
    app = entry(UninstallString=f'"{computer.uninstaller}" /x', DisplayIcon=f"{program},0")
    script = remove(make_uncertain())
    for file in (computer.uninstaller, program):
        for change in ("size", "time"):
            computer.set()
            computer.succeeds("Recorded in", install(make_uncertain()), [app])
            size, time = Path(file).stat().st_size, Path(file).stat().st_mtime_ns
            Path(file).write_text("x" * (size + (change == "size")))
            os.utime(file, ns=(time, time + 10**9 * (change == "time")))
            computer.fails(TELL, script)
    computer.set()
    computer.succeeds("Recorded in", install(make_uncertain()), [app])
    computer.succeeds("App is removed", script, [])


@needs_powershell
@pytest.mark.parametrize(
    ("value", "text", "file", "counts"),
    [
        ("UninstallString", '"{0}/un.exe" /x', "un.exe", True),
        ("QuietUninstallString", "{0}/un.exe /x", "un.exe", True),
        ("QuietUninstallString", '"%PLACE%/un.exe"', "un.exe", True),
        ("DisplayIcon", "{0}/app.EXE", "app.EXE", True),
        ("DisplayIcon", "{0}/app.exe,-3", "app.exe", True),
        ("DisplayIcon", '"{0}/app.dll",0', "app.dll", True),
        ("DisplayIcon", "{0}/app.ico", "app.ico", True),
        # The path ends at the first name of a program
        ("DisplayIcon", "{0}/app.exe.old/b.ico", "app.exe.old/b.ico", True),
        ("UninstallString", "{0}/app.txt", "app.txt", False),
        # Of Windows, in any case
        ("UninstallString", "{1}/System32/tool.exe", "../Windows/System32/tool.exe", False),
        ("UninstallString", "{1}/tool.exe /x", "../Windows/tool.exe", False),
        # Users can write there
        ("UninstallString", "{1}/Temp/tool.exe", "../Windows/Temp/tool.exe", True),
        ("UninstallString", "{1}Tools/tool.exe", "../WindowsTools/tool.exe", True),
        # Only the quotes, or the files that are there, show where it ends
        ("UninstallString", '"{0}/a.exe b/un.exe" /x', "a.exe b/un.exe", True),
        ("UninstallString", "{0}/a.exe b/un.exe /x", "a.exe b/un.exe", True),
        # Not on this computer, or not known where
        ("UninstallString", "/{0}/un.exe", "un.exe", False),
        ("UninstallString", '"//server/share/un.exe" /x', "un.exe", False),
        ("UninstallString", "place/un.exe", "un.exe", False),
    ],
)
def test_the_programs_that_count(
    computer: Computer, value: str, text: str, file: str, counts: bool
) -> None:
    place = computer.root / "place"
    path = Path(computer.add(f"place/{file}"))
    windows = str(computer.root / "Windows")
    text = text.replace("{0}", str(place)).replace("{1}", windows)
    app = {**entry(UninstallString=None), value: text}
    # The variable is in the environment of Windows, and has another case in some entries
    env = {"PLACE": str(place), "SystemRoot": windows}
    computer.set()
    message = "Recorded in" if counts else "names no program of its own"
    computer.succeeds(message, install(make_uncertain()), [app], **env)
    if counts:
        path.write_text("another edition")
        computer.fails(TELL, remove(make_uncertain()), **env)


@needs_powershell
def test_the_windows_folder_in_another_case(computer: Computer) -> None:
    tool = computer.add("Windows/tool.exe")
    script = install(make_uncertain())
    app = entry(UninstallString=tool)
    message = "names no program of its own"
    computer.succeeds(message, script, [app], SystemRoot=str(computer.root / "WINDOWS"))


@needs_powershell
def test_a_record_holds_in_another_time_zone(computer: Computer) -> None:
    """A laptop travels, and summer ends."""
    app = entry(UninstallString=computer.uninstaller)
    computer.set()
    computer.succeeds("Recorded in", install(make_uncertain()), [app], TZ="America/Los_Angeles")
    computer.succeeds("App is removed", remove(make_uncertain()), [], TZ="Asia/Tokyo")


@needs_powershell
def test_a_program_that_is_written_late_is_waited_for(computer: Computer) -> None:
    app = entry(UninstallString=computer.uninstaller)
    script = install(make_uncertain())
    computer.succeeds("Recorded in", script, [app], WRITE_LATER=computer.uninstaller)
    assert computer.calls.count("sleep 5") == 2
    computer.succeeds("App is removed", remove(make_uncertain()), [])


@needs_powershell
def test_other_programs_are_not_looked_at(computer: Computer) -> None:
    """They can be on a network, and an odd path can be an error."""
    odd = entry("3", DisplayName="Other", Key="o", UninstallString="//server/share/FORBIDDEN.exe")
    computer.set(odd)
    app = entry(UninstallString=computer.uninstaller)
    computer.succeeds("Recorded in", install(make_uncertain()), [odd, app])
    computer.set()
    computer.succeeds("not certain which entry", install(make_uncertain()), [odd, app])
    # As long as it is not clear which one is of the software, at none
    computer.set()
    for file in computer.root.glob("record-*"):
        file.unlink()
    first = "    # In a command only what Split-Command takes"
    script = install(make_uncertain())
    assert script.count(first) == 1
    script = script.replace(first, f"    throw 'looked at'\n{first}")
    computer.succeeds("not certain which entry", script, [odd, app])
    # Not even at those of the software itself when they are not in the record
    computer.set()
    computer.succeeds("Recorded in", install(make_uncertain()), [app])
    script = remove(make_uncertain())
    assert script.count(first) == 1
    computer.set({**app, "Key": "another"})
    computer.fails(TELL, script.replace(first, f"    throw 'looked at'\n{first}"))
    computer.set(odd, app)
    computer.succeeds("App is removed", script, [odd])


@needs_powershell
def test_each_architecture_has_its_own_record(computer: Computer) -> None:
    """Windows lists MSI files for each apart, and one package leaves that of the other alone."""
    there = []
    for architecture, root, key in (("x64", MACHINE, CODE), ("x86", MACHINE32, CODE[:-2] + "9}")):
        software = make_software(package=CHANNEL, architecture=architecture)
        there.append(entry(root=root, Key=key, WindowsInstaller=1))
        computer.succeeds("Recorded in", install(software), there)
    names = sorted(file.name.partition("Installed_")[2] for file in computer.root.glob("record-*"))
    assert names == ["Vendor.App (32-bit).json", "Vendor.App.json"]
    # Each names the copy of the other, and touches neither that nor its record
    for architecture, (mine, other) in (("x64", there), ("x86", there[::-1])):
        software = make_software(package=CHANNEL, architecture=architecture)
        script, copy = remove(software), f"App 1.10 by 'Vendor, Inc.', key {other['Key']}"
        computer.set(*there)
        computer.succeeds(f"is also installed as {copy}", script, [other])
        assert len(record(computer)) == 1
        computer.fails(f"App is installed as {copy}", script)
        computer.succeeds("Recorded in", install(software), [mine, other])
        assert len(record(computer)) == 2


@needs_powershell
def test_the_command_of_a_recorded_entry_is_run(computer: Computer) -> None:
    """The record says who wrote the entry, and so its command, although nothing else does."""
    app = entry(Key="x", UninstallString=f"msiexec.exe /x {CODE}", DisplayIcon=computer.uninstaller)
    software = make_uncertain()
    computer.succeeds("Recorded in HKLM:", install(software), [app])
    computer.succeeds("App is removed", remove(software), [], PRODUCT=f"{CODE}=App=Vendor=1.10")
    assert computer.calls[-1] == GUID_CALL


@needs_powershell
@pytest.mark.parametrize(
    "content", ["{}", '{"Entries": []}', '{"Entries": ["x"]}', '{"A": "b"}', '{"Entries": 7}', "{"]
)
def test_a_damaged_record_says_nothing(computer: Computer, content: str) -> None:
    app = recorded(computer, make_uncertain())
    [file] = computer.root.glob("record-*")
    file.write_text(content, encoding="utf-8")
    computer.set(app)
    computer.fails(TELL, remove(make_uncertain()))
    # And it does not get in the way of a removal that is certain without it
    computer.succeeds("App is removed", remove(make_software("inno")), [])
    computer.succeeds("Recorded in", install(make_uncertain()), [app])
    computer.succeeds("App is removed", remove(make_uncertain()), [])


@needs_powershell
def test_a_record_that_is_not_written_stays_as_it_was(computer: Computer) -> None:
    """An older version is beside the new one, and the script ends before it has written both."""
    old = recorded(computer, make_uncertain())
    before = record(computer)
    newer = make_uncertain(version="1.10.5")
    new = {**old, "Key": "App_is2", "DisplayVersion": "1.10.5"}
    script = install(newer, update=True)
    computer.succeeds("not recorded: the computer goes down", script, [old, new], NO_WRITE="1")
    assert record(computer) == before


@needs_powershell
def test_a_record_that_cannot_be_deleted_is_reported(computer: Computer) -> None:
    recorded(computer, make_uncertain())
    script = remove(make_uncertain())
    result = computer.run(script, [SIMILAR], NO_DELETE="1")
    assert result.returncode == 0, result.stderr
    assert "The record is not deleted: no access" in result.stdout
    assert "App is removed" in result.stdout


@needs_powershell
def test_an_entry_without_a_program_is_not_recorded(computer: Computer) -> None:
    """Nothing would show that another edition has written it."""
    windows = computer.add("Windows/System32/tool.exe")
    gone = str(computer.root / "gone.exe")
    for command in (None, "tool.exe /x", windows, gone):
        computer.set()
        script = install(make_uncertain())
        computer.succeeds("names no program of its own", script, [entry(UninstallString=command)])
    assert record(computer) == []
    for key in ("App_is1", f"{{{'A' * 36}}}", f"{CODE}x"):
        computer.set()
        odd = entry(Key=key, WindowsInstaller=1, UninstallString=None)
        computer.succeeds("names no program of its own", install(make_uncertain()), [odd])
    assert record(computer) == []
    # The key of an MSI file's entry is of this very file
    product = entry(Key=CODE, WindowsInstaller=1, UninstallString=f"MsiExec.exe /X{CODE}")
    computer.set()
    computer.succeeds("Recorded in", install(make_uncertain()), [product])


@needs_powershell
def test_the_order_of_the_values_does_not_matter(computer: Computer) -> None:
    app = recorded(computer, make_uncertain())
    computer.set(dict(reversed(app.items())))
    computer.succeeds("App is removed", remove(make_uncertain()), [])


@needs_powershell
def test_an_older_version_beside_the_new_one_is_known_too(computer: Computer) -> None:
    old = recorded(computer, make_uncertain())
    new = {**old, "Key": "App2_is1", "DisplayVersion": "1.10.5"}
    newer = make_uncertain(version="1.10.5")
    computer.succeeds("Recorded in", install(newer, update=True), [old, new, SIMILAR])
    [content] = record(computer)
    assert len(content["Entries"]) == 2
    # One goes, and the other stays in the record until it goes too
    script = remove(newer)
    computer.fails("failed with exit code 7", script, [new, SIMILAR], [new, SIMILAR], codes="0,7")
    assert record(computer) == [{"Entries": [content["Entries"][1]]}]
    computer.succeeds("App is removed", script, [SIMILAR])
    assert record(computer) == []


def record_two(computer: Computer, change: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """Install a new version beside the old one, each with a program of its own."""
    old = recorded(computer, make_uncertain())
    new = {
        **{**old, "Key": "App2_is1", "DisplayVersion": "1.10.5"},
        "UninstallString": computer.add("Program Files/App/new.exe"),
        "DisplayIcon": computer.add("Program Files/App/app.ico"),
    }
    script = install(make_uncertain(version="1.10.5"), update=True)
    computer.succeeds("Recorded in", script, [old, new], CHANGE=change)
    return old, new


@needs_powershell
def test_an_older_version_whose_program_is_replaced_is_not_known(computer: Computer) -> None:
    """The new installer has done that here, but somebody else could have."""
    old, _ = record_two(computer, change=computer.uninstaller)
    [content] = record(computer)
    assert len(content["Entries"]) == 1
    result = computer.run(remove(make_uncertain(version="1.10.5")), [old])
    assert result.returncode == 0, result.stderr
    assert "not certain to be the same, so it is left alone: App 1.10 " in result.stdout
    assert record(computer) == []


@needs_powershell
def test_one_uninstaller_can_take_two_entries_out_of_the_record(computer: Computer) -> None:
    record_two(computer)
    before = len(computer.work)
    computer.succeeds("App is removed", remove(make_uncertain(version="1.10.5")), [])
    assert (len(computer.work), record(computer)) == (before + 1, [])


@needs_powershell
def test_a_program_that_changes_before_its_turn_is_not_run(computer: Computer) -> None:
    """The entry is as it was, but the record no longer says what it is."""
    _, new = record_two(computer)
    before = len(computer.work)
    script = remove(make_uncertain(version="1.10.5"))
    computer.fails("so it is not removed: App 1.10.5", script, [new], CHANGE=new["UninstallString"])
    assert len(computer.work) == before + 1


@needs_powershell
def test_a_program_that_changes_right_after_the_look_is_not_run(computer: Computer) -> None:
    recorded(computer, make_uncertain())
    script, look = remove(make_uncertain()), "    $Marks = @{}\n"
    assert script.count(look) == 1
    change = f"    Set-Content -LiteralPath '{computer.uninstaller}' 'changed'\n"
    before = len(computer.work)
    computer.fails("so it is not removed: App 1.10", script.replace(look, change + look))
    assert len(computer.work) == before


@needs_powershell
def test_a_record_is_not_enough_for_an_uninstaller_on_a_network(computer: Computer) -> None:
    """The icon is on this computer, so there is a record, but it says nothing about the other."""
    away = f"/{computer.uninstaller}"
    assert away.startswith("//")
    app = entry(UninstallString=away, DisplayIcon=computer.add("Program Files/App/app.ico"))
    computer.succeeds("Recorded in", install(make_uncertain()), [app])
    before = len(computer.work)
    computer.fails("not certain that this is the uninstaller of App", remove(make_uncertain()))
    assert len(computer.work) == before
    # When it only seems to be of Windows, its marks are in the record
    un, windows = computer.add("place/a.dll b/un.exe"), computer.root / "Windows"
    windows.mkdir()
    odd = {**app, "UninstallString": f'"{windows}/../place/a.dll b/un.exe"'}
    script, env = remove(make_uncertain()), {"SystemRoot": str(windows)}
    computer.set()
    computer.succeeds("Recorded in", install(make_uncertain()), [odd], **env)
    content = Path(un).read_bytes()
    Path(un).write_text("changed", encoding="utf-8")
    computer.fails(TELL, script, **env)
    Path(un).write_bytes(content)
    computer.set(app)
    # Without other packages nothing depends on the record
    computer.succeeds("App is removed", remove(make_software("inno")), [])


@needs_powershell
def test_the_program_that_is_checked_is_the_one_that_runs(computer: Computer) -> None:
    """Its path begins like that of another file, and the icon is the same program."""
    old, new = record_two(computer)
    computer.add("place/a.dll")
    program = computer.add("place/a.dll b/un.exe")
    new = {**new, "UninstallString": f"{program} /x", "DisplayIcon": program}
    computer.set(old)
    script = install(make_uncertain(version="1.10.5"), update=True)
    computer.succeeds("Recorded in", script, [old, new])
    script, before = remove(make_uncertain(version="1.10.5")), len(computer.work)
    computer.fails("so it is not removed: App 1.10.5", script, [new], CHANGE=program)
    assert len(computer.work) == before + 1


@needs_powershell
def test_an_icon_that_goes_with_another_copy_does_not_matter(computer: Computer) -> None:
    _, new = record_two(computer)
    script = remove(make_uncertain(version="1.10.5"))
    computer.succeeds("App is removed", script, [new], [], CHANGE=new["DisplayIcon"])
    assert record(computer) == []


@needs_powershell
def test_what_another_script_records_meanwhile_stays(computer: Computer) -> None:
    recorded(computer, make_uncertain())
    line = f"NEW {MACHINE}\\App_is1"
    script, look = remove(make_uncertain()), "    if (-not $Lines) { return }\n"
    assert script.count(look) == 1
    write = "    Set-ItemProperty -LiteralPath (Get-RecordPath $Software) -Name 'Entries' "
    write += f"-Value @('{line}') -Type MultiString\n"
    computer.succeeds("App is removed", script.replace(look, look + write), [])
    assert record(computer) == [{"Entries": [line]}]


@needs_powershell
def test_an_entry_that_was_not_recorded_does_not_come_in(computer: Computer) -> None:
    """The older copy is known by its product code, and its program is another one now."""
    old = recorded(computer, make_uncertain())
    known = entry("1.9", Key=CODE, WindowsInstaller=1)
    changed = {**old, "DisplayVersion": "1.10.5"}
    software = make_uncertain(version="1.10.5", product_codes=(CODE,))
    computer.set(known)
    computer.succeeds("Recorded in", install(software, update=True), [known, changed])
    [content] = record(computer)
    assert len(content["Entries"]) == 1


@needs_powershell
@pytest.mark.parametrize("change", CHANGES)
def test_a_failed_removal_keeps_the_record(computer: Computer, change: dict[str, Any]) -> None:
    app = recorded(computer, make_uncertain())
    script = remove(make_uncertain())
    computer.fails("failed with exit code 7", script, [{**app, **change}], codes="7")
    assert len(record(computer)) == 1
    computer.set(app)
    computer.fails("App is still installed", script, [{**app, **change}])
    assert len(record(computer)) == 1


@needs_powershell
def test_the_record_goes_only_with_its_entry(computer: Computer) -> None:
    app = recorded(computer, make_uncertain())
    computer.set(entry("1.9", Key=CODE, WindowsInstaller=1), app)
    script = remove(make_uncertain(product_codes=(CODE,)))
    computer.fails("The uninstaller failed with exit code 7", script, [app], [app], codes="0,7")
    assert len(record(computer)) == 1
    computer.succeeds("App is removed", script, [])
    assert record(computer) == []


@needs_powershell
def test_parts_that_windows_hides_do_not_count(computer: Computer) -> None:
    part = entry("64.1", Key="part", SystemComponent=1)
    app = entry(UninstallString=computer.uninstaller)
    computer.succeeds("Recorded in", install(make_uncertain()), [app, part])


@needs_powershell
def test_the_record_waits_for_the_installer(computer: Computer) -> None:
    """Some installers write the size of the program last."""
    early, late = entry(), entry(EstimatedSize=5, UninstallString=computer.uninstaller)
    script = install(make_uncertain())
    computer.succeeds("Recorded in", script, [early], [late], [late], AFTER_SLEEP="1")
    computer.succeeds("App is removed", remove(make_uncertain()), [])
    changing = [[entry(EstimatedSize=size)] for size in range(20)]
    computer.set()
    computer.succeeds("not certain which entry", script, *changing, AFTER_SLEEP="1")


@needs_powershell
def test_only_what_needs_a_record_has_one(computer: Computer) -> None:
    computer.succeeds("Installed", install(make_software("inno")), [entry()])
    # The beta had this version too, and could write the same entry
    same = replace(CHANNEL, rivals=(Rival("Vendor.App.Beta", ("1.8", "1.10.0")),))
    beta = replace(CHANNEL, rivals=(Rival("Vendor.App.Beta", ("1.8", "1.10-beta.1")),))
    assert not make_software("inno", package=beta).can_record
    # And of these it is not known which versions they had
    for version in ("latest", "1,10", "1 Update 10"):
        rival = Rival("Vendor.App.Beta", ("1.8", "1.10"))
        package = replace(CHANNEL, version=version, versions=(version,), rivals=(rival,))
        assert not make_software("inno", package=package, version=version).can_record
    for versions in ((), ("latest",), ("1.8", "1,10")):
        unknown = replace(CHANNEL, rivals=(Rival("Vendor.App.Beta", versions),))
        assert not make_software("inno", package=unknown).can_record
    computer.set()
    computer.succeeds("Installed", install(make_software("inno", package=same)), [entry()])
    assert record(computer) == []
    # But the same product under another ID is no rival
    twin = Rival("Vendor.App.arm64", CHANNEL.versions)
    assert make_uncertain().can_record
    assert make_software(package=replace(CHANNEL, rivals=(*CHANNEL.rivals, twin))).can_record
    # A record that cannot be written changes nothing else
    computer.set()
    script = install(make_uncertain())
    app = entry(UninstallString=computer.uninstaller)
    computer.succeeds("The entry is not recorded: no access", script, [app], NO_RECORD="1")


@needs_powershell
def test_a_script_with_more_rights_does_not_trust_the_users_record(computer: Computer) -> None:
    app = entry(root=USER, UninstallString=computer.uninstaller)
    install_it = install(make_uncertain(), user=True)
    remove_it = remove(make_uncertain(), user=True)
    computer.succeeds("Installed", install_it, [app], ELEVATED="1")
    assert record(computer) == []
    computer.set()
    computer.succeeds("Recorded in HKCU:", install_it, [app])
    computer.fails(TELL, remove_it, [], ELEVATED="1")
    computer.succeeds("App is removed", remove_it, [])
    assert record(computer) == []


@needs_powershell
def test_the_code_of_this_version_is_enough(computer: Computer) -> None:
    other = CODE.replace("1}", "2}")
    beta = entry("1.10", Key=other, WindowsInstaller=1)
    this = entry("1.10", Key=CODE, WindowsInstaller=1)
    computer.set(beta, this)
    software = make_software(package=CHANNEL, product_codes=(CODE, "App_is1"))
    computer.succeeds("nothing to do", install(software))
    computer.succeeds(
        f"left alone: App 1.10 by 'Vendor, Inc.', key {other}", remove(software), [beta]
    )
    assert computer.calls == [GUID_CALL]
    # Unless the other package has the same code
    rival = replace(CHANNEL.rivals[0], shared_codes=(CODE.lower(),))
    computer.set(this)
    shared = make_software(package=replace(CHANNEL, rivals=(rival,)), product_codes=(CODE,))
    computer.fails(TELL, remove(shared))
    # A code without the name is not enough either
    computer.set(entry("1.10", DisplayName="App Tools", Key=CODE))
    computer.fails("not certain that this is App by Vendor: App Tools 1.10", remove(software))
    assert len(computer.calls) == 1


@needs_powershell
def test_an_older_version_that_winget_knows_is_updated(computer: Computer) -> None:
    """The index has the product codes of all versions, and an MSI file has a new one in each."""
    older, unknown, shared = (CODE.replace("1}", f"{digit}}}") for digit in "234")
    rival = replace(CHANNEL.rivals[0], shared_codes=(shared,))
    package = replace(
        CHANNEL, rivals=(rival,), known_codes=(older.lower(), shared.lower(), "app_is1")
    )
    software = make_software(package=package, product_codes=(CODE,))
    assert set(software.exact_codes) == {CODE, older.lower()}
    old, new = (
        entry(version, Key=key, WindowsInstaller=1)
        for version, key in (("1.9", older), ("1.10", CODE))
    )
    computer.set(old)
    computer.succeeds("Installed: App 1.10", install(software, update=True), [new])
    computer.set(old)
    computer.succeeds("App is removed", remove(software), [])
    for key in (unknown, shared, "app_is1"):
        computer.set(entry("1.9", Key=key, WindowsInstaller=1))
        computer.fails(TELL, install(software, update=True))
        computer.fails(TELL, remove(software))
    assert len(computer.work) == 2


@needs_powershell
def test_a_command_that_names_two_products_is_not_run(computer: Computer) -> None:
    other = CODE.replace("1}", "2}")
    script = remove(make_software("exe"))
    for key, command in (
        ("boot", f"msiexec.exe /x {other} /x {CODE}"),
        (CODE, f"msiexec.exe /x {other}"),
    ):
        computer.set(entry(Key=key, UninstallString=command))
        computer.fails("It is not clear which product removes App: msiexec.exe", script)
    assert computer.calls == []
    # The entry of an MSI file is its product, whatever the command says
    computer.set(entry(Key=CODE, UninstallString=f"msiexec.exe /x {other}", WindowsInstaller=1))
    computer.succeeds("App is removed", script, [])
    computer.set(entry(Key=CODE, UninstallString=f"MsiExec.exe /I{CODE.lower()}"))
    computer.succeeds("App is removed", script, [])
    assert computer.calls == [GUID_CALL, GUID_CALL.replace(CODE, CODE.lower())]


@needs_powershell
def test_what_a_failed_installation_added_is_listed(computer: Computer) -> None:
    old, tools = entry("1.0", Key="old", DisplayName="Old"), entry("3.1", DisplayName="Tools")
    computer.set(old, tools)
    new = [entry("3.2", DisplayName="Tools"), entry("7", USER, DisplayName="Suite", Key="s")]
    listed = "Tools 3.2 by 'Vendor, Inc.', key App_is1; Suite 7 by 'Vendor, Inc.', key s"
    script = install(make_software())
    result = computer.run(script, [old, *new])
    assert result.returncode == 1
    text = result.stderr.replace("\n", " ")
    added = text.partition("New in Windows' list: ")[2]
    assert sorted(listed.split("; ")) == sorted(added.strip().split("; "))
    computer.set(old)
    computer.fails("New in Windows' list: nothing", script, [old])


@needs_powershell
@pytest.mark.parametrize(
    ("architecture", "found"), [("x86", True), ("neutral", True), ("x64", False)]
)
def test_32_bit_windows_has_one_list(computer: Computer, architecture: str, found: bool) -> None:
    computer.set(entry())
    script = install(make_software(architecture=architecture))
    script = script.replace("[Environment]::Is64BitOperatingSystem", "$false")
    if found:
        computer.succeeds("nothing to do", script)
    else:
        computer.fails("Found: nothing", script)


@needs_powershell
def test_a_user_installs_in_the_own_profile(computer: Computer) -> None:
    script = install(make_software("inno"), user=True)
    computer.set(entry(root=MACHINE))
    computer.fails("as the active user", script, system=True)
    assert computer.calls == []
    computer.succeeds("Installed: App 1.10", script, [entry(root=USER)])
    computer.fails("as the active user", remove(make_software(), user=True), system=True)


@needs_powershell
def test_dependencies_come_first_unless_they_are_there(computer: Computer) -> None:
    versions = {"One": "2.0", "Two": "", "Three": "3.0"}
    dependencies = [
        replace(make_software("exe", package=make_package(name), version="9.0"), needed=version)
        for name, version in versions.items()
    ]
    one, two, three = (
        entry(version or "0.1", DisplayName=name, Key=name) for name, version in versions.items()
    )
    computer.set(two)
    script = install(make_software(), dependencies=dependencies)
    computer.succeeds(
        "Installed: App 1.10", script, [one, two], [one, two, three], [one, two, three, entry()]
    )
    first = [call.split(" | ")[1].split()[0] for call in computer.calls]
    assert first == ["/quiet", "/quiet", "/i"]


@needs_powershell
def test_the_error_names_everything_that_is_missing(computer: Computer) -> None:
    dependency = make_software(
        "exe", package=make_package("One"), version="2.0", upgrade_behavior="uninstallPrevious"
    )
    one = entry("1.0", DisplayName="One", Key="One_is1", UninstallString=computer.uninstaller)
    app = entry("1.9")
    for update in (False, True):
        script = install(make_software(), dependencies=[dependency], update=update)
        for left, names in (([app], "One"), ([], "One and App")):
            computer.set(one, app)
            message = f"The older version of {names} has already been removed"
            computer.fails(message, script, left, codes="0,1")
        # An installer before it can take the software with it. It is not installed as if new
        new = {**one, "DisplayVersion": "2.0"}
        computer.set(app)
        before = len(computer.work)
        computer.fails("App has been removed while the script ran. The older", script, [new])
        assert len(computer.work) == before + 1
        # Nothing was there before, so nothing is missing
        computer.set(app)
        result = computer.run(script, codes="1")
        assert "failed with exit code 1" in result.stderr
        assert "already been removed" not in result.stderr


@needs_powershell
def test_a_dependency_can_go_before_its_turn(computer: Computer) -> None:
    """It is needed, so it is installed again."""
    one, two = (
        make_software("exe", package=make_package(name), version="2.0") for name in ("One", "Two")
    )
    old = entry("1.0", DisplayName="Two", Key="Two")
    new = [entry("2.0", DisplayName=name, Key=name) for name in ("One", "Two")]
    script = install(make_software(), dependencies=[one, two])
    computer.set(old)
    computer.succeeds("Installed: App 1.10", script, new[:1], new, [*new, entry()])
    assert len(computer.work) == 3


@needs_powershell
def test_a_dependency_without_a_version(computer: Computer) -> None:
    """It is good enough when any version is, and never when a certain one is needed."""
    none = entry(DisplayName="One", Key="One", DisplayVersion=None)
    unknown, new = {**none, "DisplayVersion": "Unknown"}, {**none, "DisplayVersion": "2.0"}
    for there, needed, calls in ((none, "", 1), (unknown, "", 1), (none, "2.0", 2)):
        dependency = make_software("exe", package=make_package("One"), version="2.0")
        script = install(make_software(), dependencies=[replace(dependency, needed=needed)])
        computer.set(there)
        steps = [[new]] * (calls - 1)
        before = len(computer.work)
        last = [new if steps else there, entry()]
        computer.succeeds("Installed: App 1.10", script, *steps, last)
        assert len(computer.work) - before == calls


@needs_powershell
def test_a_dependency_that_nothing_tells_from_another_package(computer: Computer) -> None:
    """It is not installed over that, but it does not disturb what is there already."""
    package = make_package("One")
    package = replace(package, rivals=(Rival("Vendor.One.Beta", ("1.8", "2.1")),))
    package = replace(package, versions=("1.9", "2.0"))
    dependency = make_software("exe", package=package, version="2.0")
    one = entry("2.0", DisplayName="One", Key="One")
    script = install(make_software(), dependencies=[dependency])
    computer.succeeds("Installed: App 1.10", script, [one], [one, entry()])
    message = "App needs One, and it is not certain that this is it: One 2.0"
    computer.succeeds(message, script)
    computer.succeeds("nothing to do", script)
    assert len(computer.work) == 2
    # It does not stop the repair of something else
    other = make_software("exe", package=make_package("Two"), version="3.0")
    two = entry("3.0", DisplayName="Two", Key="Two")
    both = install(make_software(), dependencies=[dependency, other])
    result = computer.run(both, [one, two, entry()])
    assert result.returncode == 0, result.stderr
    assert "Installed: Two 3.0" in result.stdout
    assert message in result.stdout
    assert len(computer.work) == 3
    # One that is too old, and one that is there before the software
    for there in ([{**one, "DisplayVersion": "1.9"}, entry()], [one]):
        computer.set(*there)
        computer.fails("not certain what this is: One", script)
    assert len(computer.work) == 3


@needs_powershell
def test_a_dependency_that_is_missing_at_the_end(computer: Computer) -> None:
    """The installer of the software takes it away, and running the script again repairs it."""
    dependency = make_software("exe", package=make_package("One"), version="2.0")
    one = entry("2.0", DisplayName="One", Key="One")
    for update in (False, True):
        script = install(make_software(), dependencies=[dependency], update=update)
        computer.set(one, entry("1.9"))
        message = "App is installed, but this is not there any more, and it needs it: One"
        computer.fails(message, script, [entry()])
        before = len(computer.work)
        computer.succeeds("Installed: One 2.0", script, [one, entry()])
        computer.succeeds("nothing to do", script)
        assert len(computer.work) == before + 1


@needs_powershell
def test_a_failed_dependency_stops_the_installation(computer: Computer) -> None:
    dependency = make_software("exe", package=make_package("One"), version="")
    script = install(make_software(), dependencies=[dependency])
    computer.fails("The installer failed with exit code 1", script, codes="1")
    assert len(computer.calls) == 1
    # Only what is missing is named: here the older version of the dependency has a new one
    dependency = replace(
        make_software("exe", package=make_package("One"), upgrade_behavior="uninstallPrevious"),
        version="2.0",
    )
    script = install(make_software(), dependencies=[dependency])
    old = entry("1.0", DisplayName="One", UninstallString=computer.uninstaller)
    results: tuple[list[dict[str, Any]], ...] = ([], [{**old, "DisplayVersion": "2.0"}])
    computer.set(old)
    computer.fails("The older version of One has already been removed", script, [], codes="0,1")
    computer.set(old)
    result = computer.run(script, *results, codes="0,0,1")
    assert result.returncode == 1
    assert "exit code 1" in result.stderr
    assert "has already been removed" not in result.stderr


# In each program that was made with NSIS, after its own code
NSIS = bytes(516) + b"\xef\xbe\xad\xdeNullsoftInst"
GUID_CALL = f"msiexec.exe | /x {CODE} /quiet /norestart"
INNO = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"


@needs_powershell
@pytest.mark.parametrize(
    ("kind", "values", "call"),
    [
        ("msi", {"Key": CODE, "WindowsInstaller": 1}, GUID_CALL),
        ("exe", {"Key": CODE, "WindowsInstaller": 1}, GUID_CALL),
        ("exe", {"Key": "x", "UninstallString": f"MsiExec.exe /I{CODE}"}, GUID_CALL),
        (
            "inno",
            {"Key": "x", "UninstallString": rf'"C:\W\msiexec" /X {CODE} REMOVE=ALL'},
            GUID_CALL,
        ),
        # The entry decides, and not the type of the new installer
        (
            "wix",
            {"UninstallString": '"{0}"', "QuietUninstallString": '"{0}" /SILENT'},
            f"{{0}} | {INNO}",
        ),
        (
            "inno",
            {"Key": "x", "UninstallString": "{0}", "QuietUninstallString": '"{0}" /q "x y"'},
            '{0} | /q "x y"',
        ),
        ("exe", {"Key": "x", "UninstallString": "{0} /user"}, "{0} | /user /S"),
        (
            "exe",
            {"Key": "x", "QuietUninstallString": '"{0}" /uninstall /quiet', "BundleCachePath": "x"},
            "{0} | /uninstall /quiet /norestart",
        ),
        ("exe", {"Key": "x", "QuietUninstallString": "%PLACE%/unins000.exe"}, "{0} | "),
    ],
)
def test_remove(computer: Computer, kind: str, values: dict[str, Any], call: str) -> None:
    path = computer.uninstaller
    values = {k: v.replace("{0}", path) if isinstance(v, str) else v for k, v in values.items()}
    Path(path).write_bytes(NSIS)
    computer.set(entry("0.9", **values))
    env = {"PLACE": str(Path(path).parent), "PRODUCT": f"{CODE}=App=Vendor"}
    computer.succeeds("App is removed", remove(make_software(kind)), [], **env)
    assert computer.calls == [call.replace("{0}", path)]


@needs_powershell
def test_a_path_without_quotes_ends_at_the_first_file(computer: Computer) -> None:
    folder = computer.root / "a.exe folder.exeter"
    path = computer.add("a.exe folder.exeter/un.exe")
    computer.add("a.exe folder.exe")
    computer.set(entry(Key="x", QuietUninstallString=f"{path} /q x.exe"))
    script = remove(make_software("exe"))
    computer.succeeds("App is removed", script, [])
    assert computer.calls == [f"{path} | /q x.exe"]
    computer.set(entry(Key="x", QuietUninstallString=f"{folder}/gone.exe /q"))
    computer.fails("The program to remove it does not exist", script)
    # A name alone is a program of Windows
    system = computer.add("Windows/System32/rundll32.exe")
    computer.set(entry(Key="x", QuietUninstallString="rundll32.exe x.dll,Remove"))
    computer.succeeds("App is removed", script, [])
    assert Path(computer.calls[1].split(" | ")[0]) == Path(system)


@needs_powershell
def test_remove_takes_every_version_and_leaves_other_software(computer: Computer) -> None:
    values = {"UninstallString": computer.uninstaller}
    old, new = entry("1.0", **values), entry("1.10", root=MACHINE32, **values)
    other = entry(DisplayName="App Tools", Key="tools")
    computer.set(old, new, other)
    script = remove(make_software("inno"))
    computer.succeeds("App is removed", script, [new, other], [other])
    assert len(computer.calls) == 2
    # The first removal can take the other with it
    computer.set(old, new, other)
    computer.succeeds("App is removed", script, [other])
    assert len(computer.calls) == 3


@needs_powershell
def test_remove_without_the_software_does_nothing(computer: Computer) -> None:
    computer.succeeds("App is not installed: nothing to do", remove(make_software()))
    assert computer.calls == []


@needs_powershell
def test_remove_refuses_an_uninstaller_that_asks_questions(computer: Computer) -> None:
    program = Path(computer.uninstaller)
    computer.set(entry(Key="x", UninstallString=str(program)))
    # The type of the new installer says nothing about the one that is there
    script = remove(make_software("nullsoft"))
    message = "App has no command to remove it without questions"
    for content in (b"", b"About NullsoftInst", NSIS[:-1]):
        program.write_bytes(content)
        computer.fails(message, script)
    with program.open("wb") as file:
        file.write(NSIS)
        file.truncate(32 * 1024**2 + 1)
    computer.fails(message, script)
    program.write_bytes(NSIS)
    program.chmod(0)
    computer.fails("denied", script)
    computer.set(entry(Key="x"))
    computer.fails(message, script)
    assert computer.calls == []


@needs_powershell
def test_a_product_that_only_the_command_names_must_be_the_software(computer: Computer) -> None:
    script = remove(make_software("exe"))
    app = entry("1.0", Key="x", UninstallString=f"msiexec.exe /x {CODE}")
    message = "not certain that the command of App, key x, removes it and not"
    computer.set(app)
    # Another product, one without a name, one that is not installed, and no answer at all
    other = CODE.replace("1}", "2}")
    script = remove(make_software("exe", display_publisher="(?)"))
    known = f"{CODE}=App=Vendor"
    products = [f"{CODE}=App Tools=Vendor", f"{CODE}==Vendor", f"{other}=App=Vendor", ""]
    # The same name by another publisher, or by nobody. A manifest's can have no name either
    for product in (*products, f"{CODE}=App=Other", f"{CODE}=App="):
        computer.fails(message, script, PRODUCT=product)
    # A quiet command is no better
    quiet = {"UninstallString": None, "QuietUninstallString": f"msiexec.exe /x {CODE} /quiet"}
    computer.set({**app, **quiet})
    computer.fails(message, script, PRODUCT=products[0])
    computer.set({**app, "QuietUninstallString": f"msiexec.exe /x {other} /quiet"})
    computer.fails("It is not clear which product removes App", script, PRODUCT=known)
    computer.set(app)
    computer.fails(message, script, PRODUCT=known, NO_COM="1")
    assert computer.calls == []
    # A manifest can have another name for the software than the entry
    renamed = make_software("exe", product_codes=(CODE,))
    for product, software in (("App 0.9 (x64)", make_software("exe")), ("app", renamed)):
        computer.set(app)
        computer.succeeds(
            "App is removed", remove(software), [], PRODUCT=f"{CODE}={product}=Vendor Ltd"
        )
    assert computer.calls == [GUID_CALL, GUID_CALL]


@needs_powershell
def test_remove_checks_that_the_software_is_gone(computer: Computer) -> None:
    installed = entry(UninstallString=computer.uninstaller)
    computer.set(installed)
    script = remove(make_software("inno"))
    computer.fails("App is still installed", script)
    assert computer.calls.count("sleep 5") == 60
    computer.fails("The uninstaller failed with exit code 7", script, codes="7")
    # It can go on in another process, but not for long after a failure
    assert computer.calls.count("sleep 5") == 66
    computer.succeeds("App is removed", script, None, None, [], codes="7", AFTER_SLEEP="1")
    computer.set(installed)
    # Windows Installer does not know it any more, but the entry goes only later
    computer.fails("App is still installed", script, codes="1605")
    # Gone is gone, whatever the exit code says; a restart is still reported
    computer.succeeds("App is removed", script, [], codes="19")
    computer.set(installed)
    computer.succeeds("A restart is required", script, [], codes="3010")


@needs_powershell
@pytest.mark.parametrize("change", CHANGES)
def test_a_changed_entry_is_not_gone(computer: Computer, change: dict[str, Any]) -> None:
    # Only 3.x belongs to this package
    installed = entry("3.0", UninstallString=computer.uninstaller)
    software = make_software("inno", package=GIMP, version="3.2.6")
    computer.set(installed)
    changed = [{**installed, **change}]
    computer.fails("failed with exit code 7", remove(software), changed, codes="7")
    computer.set(installed)
    # Some go on in another process. This one never ends, and the failed one had half a minute
    computer.fails("App is still installed", remove(software), changed)
    assert computer.calls.count("sleep 5") == 6 + 60
    computer.set(installed)
    computer.succeeds("App is removed", remove(software), changed, changed, [], AFTER_SLEEP="1")


@needs_powershell
def test_an_entry_without_a_name_is_gone(computer: Computer) -> None:
    """Windows does not list it any more."""
    installed = entry(UninstallString=computer.uninstaller)
    computer.set(installed)
    computer.succeeds(
        "App is removed", remove(make_software("inno")), [{**installed, "DisplayName": None}]
    )


@needs_powershell
@pytest.mark.parametrize("code", ["0", "7", "3010"])
@pytest.mark.parametrize("kind", ["inno", "msi"])
@pytest.mark.parametrize("change", [{"Key": "App_is2"}, {"Root": MACHINE32}])
def test_an_entry_that_moves_is_not_gone(
    computer: Computer, change: dict[str, Any], kind: str, code: str
) -> None:
    """An MSI package looks only in one part of the list, but the entry can move to the other."""
    old = entry("1.9", UninstallString=computer.uninstaller)
    moved = [{**old, **change}]
    message = "It is in Windows' list again: App 1.9"
    computer.set(old)
    computer.fails(message, remove(make_software(kind)), moved, codes=code)
    computer.set(old)
    update = install(make_software(kind, upgrade_behavior="uninstallPrevious"), update=True)
    computer.fails(message, update, moved, [*moved, entry()], codes=f"{code},0")
    assert len(computer.work) == 2


@needs_powershell
def test_a_removal_that_brings_another_entry_back(computer: Computer) -> None:
    one, two = (
        entry(version, Key=version, UninstallString=computer.uninstaller)
        for version in ("1.0", "1.1")
    )
    computer.set(one, two)
    Path(computer.uninstaller).write_bytes(NSIS)
    script = remove(make_software("nullsoft"))
    computer.fails("in Windows' list again: App 1.0", script, [two], [one])


@needs_powershell
def test_an_entry_over_another_copy_is_not_gone(computer: Computer) -> None:
    """The software is there twice, and the uninstaller moves one entry over the other."""
    ours = entry("1.9", UninstallString=computer.uninstaller)
    other = {**ours, "Root": MACHINE32, "DisplayVersion": "1.0"}
    computer.set(ours, other)
    script = remove(make_software("msi"))
    computer.fails("in Windows' list again: App 1.9", script, [{**ours, "Root": MACHINE32}])


@needs_powershell
def test_an_entry_that_comes_back_without_its_publisher(computer: Computer) -> None:
    one, two = (
        entry(version, Key=version, QuietUninstallString=computer.uninstaller)
        for version in ("1.0", "1.1")
    )
    computer.set(one, two)
    back = [{**one, "Publisher": None}]
    computer.fails("list again: App 1.0", remove(make_software("exe")), [two], back)


@needs_powershell
def test_an_entry_that_moves_and_gets_another_name(computer: Computer) -> None:
    """Its key is still the product code of this software."""
    old = entry("1.9", Key=CODE, WindowsInstaller=1)
    computer.set(old)
    moved = [{**old, "Root": MACHINE32, "DisplayName": "Rest of it"}]
    script = remove(make_software("msi", product_codes=(CODE,)))
    computer.fails("in Windows' list again: Rest of it 1.9", script, moved)


@needs_powershell
@pytest.mark.parametrize(
    "change",
    [
        {"DisplayVersion": "2.0"},
        {"DisplayName": "Another"},
        {"Publisher": "Other"},
        {"QuietUninstallString": "other.exe /q"},
        {"UninstallString": "other.exe"},
        # These decide how to remove it
        {"WindowsInstaller": 1},
        {"BundleCachePath": "setup.exe"},
    ],
)
def test_an_entry_that_changes_before_its_turn_is_left_alone(
    computer: Computer, change: dict[str, Any]
) -> None:
    one, two = (
        entry(version, Key=version, QuietUninstallString=computer.uninstaller)
        for version in ("1.0", "1.1")
    )
    computer.set(one, two)
    script = remove(make_software("exe"))
    computer.fails("not removed: App 1.1", script, [{**two, **change}], [])
    assert len(computer.work) == 1


@needs_powershell
def test_the_other_architecture_is_left_alone(computer: Computer) -> None:
    ours = entry(Key=CODE, WindowsInstaller=1)
    other = entry("1.0", MACHINE32)
    script = remove(make_software("msi"))
    computer.set(ours, other)
    kept = "App is also installed as App 1.0 by 'Vendor, Inc.', key App_is1, which this package"
    computer.succeeds(kept, script, [other])
    # Its removal does not say that all is well, also when the entry has moved there
    message = (
        "App is installed as App 1.0 by 'Vendor, Inc.', key App_is1, which this package is not"
    )
    computer.fails(message, script)
    computer.set(ours)
    computer.fails("is not for", remove(make_software("msi", architecture="x86")))
    assert len(computer.work) == 1
    # A user's script is not for the computer, and somebody else's software is not this one
    computer.succeeds("nothing to do", remove(make_software("inno"), user=True))
    computer.set({**other, "Publisher": "Other"})
    computer.succeeds("nothing to do", script)


@needs_powershell
def test_a_list_that_cannot_be_read_is_not_empty(computer: Computer) -> None:
    scripts = (install(make_software("inno")), remove(make_software("inno")))
    for script in scripts:
        for root in (MACHINE, MACHINE32):
            computer.fails("registry access is not allowed", script, UNREADABLE=root)
            computer.fails("list of keys is not allowed", script, UNLISTED=root)
    assert computer.calls == []


@needs_powershell
def test_a_new_user_has_no_list(computer: Computer) -> None:
    app = [entry(root=USER)]
    computer.succeeds("Installed", install(make_software("inno"), user=True), app, MISSING=USER)
    computer.set()
    script = remove(make_software("inno"), user=True)
    computer.succeeds("nothing to do", script, MISSING=USER)


@needs_powershell
def test_an_entry_that_cannot_be_read_is_reported(computer: Computer) -> None:
    app = entry(UninstallString=computer.uninstaller)
    script = remove(make_software("inno"))
    for problem in ("denied", "damaged", "failed"):
        other = entry(DisplayName="Other", Key="secret", Broken=problem)
        computer.set(app, other)
        result = computer.run(script, [other])
        assert result.returncode == 0, result.stderr
        assert result.stdout.count("An entry cannot be read") == 1
        # Without another one that fits, it can be this software
        computer.set(other)
        computer.fails("not certain that it is not installed, because these entries", script)
        # Its own place is not empty when something unreadable is there
        computer.set(app)
        computer.fails("App is still installed", script, [{**app, "Broken": problem}])
    # Windows has deleted it just now: before the script gets to it, or while it reads the values
    for moment in ("deleted", "gone"):
        computer.set(app)
        result = computer.run(script, [{**app, "Broken": moment}])
        assert result.returncode == 0, result.stderr
        assert "cannot be read" not in result.stdout


@needs_powershell
def test_what_was_there_before_does_not_stop_a_removal(computer: Computer) -> None:
    """A copy of an MSI file's software in the other part, and one that is not certain."""
    installed = entry(Key=CODE, WindowsInstaller=1)
    others = [entry("1.0", MACHINE32), SIMILAR]
    computer.set(installed, *others)
    computer.succeeds("App is removed", remove(make_software()), others)
    # What comes meanwhile is of somebody else, or not in the part that a user's script changes
    computer.set(installed)
    computer.succeeds("App is removed", remove(make_software()), [SIMILAR])
    computer.set(entry(root=USER, UninstallString=computer.uninstaller))
    script = remove(make_software("inno"), user=True)
    computer.succeeds("App is removed", script, [entry(root=MACHINE)])


@needs_powershell
def test_an_entry_that_moves_and_loses_its_version_is_not_gone(computer: Computer) -> None:
    old = entry("3.0", UninstallString=computer.uninstaller)
    computer.set(old)
    script = remove(make_software("inno", package=GIMP, version="3.2.6"))
    computer.fails("list again", script, [{**old, "Key": "x", "DisplayVersion": None}])


@needs_powershell
def test_an_entry_that_loses_its_name_in_a_failure_is_not_gone(computer: Computer) -> None:
    old = entry("1.9", UninstallString=computer.uninstaller)
    nameless = [{**old, "DisplayName": None}]
    script = install(make_software("inno", upgrade_behavior="uninstallPrevious"), update=True)
    for failing in (remove(make_software("inno")), script):
        computer.set(old)
        computer.fails("failed with exit code 7", failing, nameless, [entry()], codes="7,0")
    # Windows Installer says that it does not know the product, and leaves the key for good
    computer.set(old)
    computer.fails("App is still installed", remove(make_software("inno")), nameless, codes="1605")
    # Without a failure, a key without a name is only a rest that Windows does not list
    for code in ("0", "3010", "1641"):
        computer.set(old)
        computer.succeeds("App is removed", remove(make_software("inno")), nameless, codes=code)


@needs_powershell
@pytest.mark.parametrize("change", CHANGES)
def test_a_new_version_waits_for_the_end_of_the_old_one(
    computer: Computer, change: dict[str, Any]
) -> None:
    old = entry("3.0", UninstallString=computer.uninstaller)
    new = entry("3.2.6")
    software = make_software(
        "inno", package=GIMP, version="3.2.6", upgrade_behavior="uninstallPrevious"
    )
    computer.set(old)
    changed = [{**old, **change}]
    script = install(software, update=True)
    computer.fails("failed with exit code 7", script, changed, [new], codes="7,0")
    computer.set(old)
    computer.fails("App is still installed", script, changed)
    assert len(computer.work) == 2
    # The new installer runs only after the entry has gone
    computer.set(old)
    results: tuple[list[dict[str, Any]], ...] = (changed, changed, [], [new])
    computer.succeeds("Installed: App 3.2.6", script, *results, AFTER_SLEEP="1")
    last = computer.calls[-4:]
    assert [call.startswith("sleep") for call in last] == [False, True, True, False]


@needs_powershell
def test_one_removal_can_take_another_entry_with_it(computer: Computer) -> None:
    one, two = (
        entry(version, Key=version, UninstallString=computer.uninstaller)
        for version in ("1.0", "1.1")
    )
    computer.set(one, two)
    Path(computer.uninstaller).write_bytes(NSIS)
    computer.succeeds("App is removed", remove(make_software("nullsoft")), [])
    assert len(computer.work) == 1


def provisioned(version: str, name: str = "Vendor.App") -> dict[str, Any]:
    """An MSIX app for all users."""
    package = f"app_{version}_all_id"
    return {"Root": "all", "DisplayName": name, "PackageName": package, "Version": version}


def for_a_user(version: str) -> dict[str, Any]:
    """An MSIX app that a user has."""
    package = f"app_{version}_user_id"
    return {"Root": "user", "Name": "Vendor.App", "PackageFullName": package, "Version": version}


APP = make_software("msix", identity="Vendor.App_id", arguments="")


@needs_powershell
def test_msix_for_all_users(computer: Computer) -> None:
    old, new, user = provisioned("1.9.0.0"), provisioned("1.10.0.0"), for_a_user("1.9.0.0")
    computer.set(provisioned("5.0.0.0", "Vendor.App.Other"))
    found = "Installed: Vendor.App 1.9.0.0 for all users; Vendor.App 1.10.0.0 for all users"
    computer.succeeds(found, install(APP), [old, new])
    computer.succeeds("nothing to do", install(APP))
    computer.set(old, new, user)
    computer.succeeds("App is removed", remove(APP), [new, user], [user], [])
    assert computer.calls == [
        "provision app.exe SkipLicense=True ",
        "deprovision app_1.9.0.0_all_id AllUsers=True",
        "deprovision app_1.10.0.0_all_id AllUsers=True",
        "remove app_1.9.0.0_user_id AllUsers=True",
    ]


@needs_powershell
def test_both_kinds_of_an_msix_app_can_have_one_name(computer: Computer) -> None:
    everybody, user = provisioned("1.9.0.0"), for_a_user("1.9.0.0")
    everybody["PackageName"] = user["PackageFullName"]
    computer.set(everybody, user)
    computer.succeeds("App is removed", remove(APP), [user], [])
    assert [call.split()[0] for call in computer.calls] == ["deprovision", "remove"]
    # One that stays is not hidden by the other
    computer.set(everybody, user)
    computer.fails("Vendor.App is still installed", remove(APP), [user], [user])


@needs_powershell
def test_an_msix_app_that_only_some_users_have(computer: Computer) -> None:
    """It is updated for all users, and removed from those who have it."""
    user = for_a_user("5.0.0.0")
    computer.set(user)
    computer.succeeds(
        "1.10.0.0 for all users", install(APP, update=True), [user, provisioned("1.10.0.0")]
    )
    computer.set(user)
    computer.succeeds("App is removed", remove(APP), [])
    assert computer.calls == [
        "provision app.exe SkipLicense=True ",
        "remove app_5.0.0.0_user_id AllUsers=True",
    ]


@needs_powershell
def test_an_msix_app_of_another_publisher_is_left_alone(computer: Computer) -> None:
    everybody, one = provisioned("5.0.0.0"), for_a_user("5.0.0.0")
    everybody["PackageName"] = "app_5.0.0.0_all_other"
    one["PackageFullName"] = "app_5.0.0.0_user_other"
    computer.set(everybody, one)
    for user in (False, True):
        computer.succeeds("App is not installed: nothing to do", remove(APP, user=user))
    computer.fails("App is not installed", install(APP, update=True))
    computer.succeeds("1.10.0.0 for all", install(APP), [everybody, one, provisioned("1.10.0.0")])
    assert len(computer.calls) == 1


@needs_powershell
def test_an_msix_app_that_comes_back_is_not_gone(computer: Computer) -> None:
    computer.set(provisioned("1.9.0.0"))
    again = [provisioned("1.10.0.0")]
    computer.fails("in Windows' list again: Vendor.App 1.10.0.0", remove(APP), again)


@needs_powershell
def test_entries_that_cannot_be_read_are_no_msix_apps(computer: Computer) -> None:
    app = replace(APP, installer=replace(APP.installer, upgrade_behavior="uninstallPrevious"))
    secret = entry(Key="secret", Broken="denied")
    computer.set(provisioned("1.9.0.0"), secret)
    message = "The older version of App has already been removed"
    computer.fails(message, install(app), [secret], [secret])
    computer.succeeds("Installed: Vendor.App", install(app), [secret, provisioned("1.10.0.0")])


@needs_powershell
def test_the_list_of_programs_does_not_stop_an_msix_app(computer: Computer) -> None:
    app = replace(APP, installer=replace(APP.installer, upgrade_behavior="uninstallPrevious"))
    computer.set(provisioned("1.9.0.0"))
    new = [provisioned("1.10.0.0")]
    computer.succeeds("Installed: Vendor.App", install(app), [], new, UNREADABLE=MACHINE)
    # Neither does it hide why the installation failed
    computer.set()
    computer.fails("App 1.10 is not installed", install(APP), [], UNREADABLE=MACHINE)


@needs_powershell
def test_a_user_keeps_a_newer_msix_app(computer: Computer) -> None:
    app = replace(APP, installer=replace(APP.installer, upgrade_behavior="uninstallPrevious"))
    newer, new = for_a_user("5.0.0.0"), provisioned("1.10.0.0")
    computer.set(provisioned("1.9.0.0"), newer)
    computer.succeeds("Installed: Vendor.App", install(app, update=True), [newer], [new, newer])
    # Without AllUsers, which would take it from the user too
    assert computer.calls == [
        "deprovision app_1.9.0.0_all_id AllUsers=False",
        "provision app.exe SkipLicense=True ",
    ]
    # Also when the user gets it only while the script runs
    script = install(app, update=True)
    call = "        Remove-Installed $Software $Older $Kept"
    assert script.count(call) == 1
    computer.set(provisioned("1.9.0.0"))
    calls = len(computer.calls)
    both = [provisioned("1.9.0.0"), newer]
    script = script.replace(call, f"        Set-NextState\n{call}")
    computer.succeeds("Installed: Vendor.App", script, both, [newer], [new, newer])
    assert computer.calls[calls:] == computer.calls[:calls]
    # Its own version is that of the app, and that of the package can be of a bundle
    bundle = replace(app, version="3001.1.0.0")
    computer.set(provisioned("3000.1.0.0"), newer)
    computer.succeeds("Installed: ", install(bundle), [newer], [provisioned("3001.1.0.0"), newer])
    # For one user both are versions of the app
    calls = len(computer.calls)
    computer.set(for_a_user("1.9.0.0"))
    computer.succeeds("Installed: ", install(app, user=True), [], [for_a_user("1.10.0.0")])
    assert [call.split()[0] for call in computer.calls[calls:]] == ["remove", "add"]


@needs_powershell
def test_an_msix_app_that_a_user_gets_meanwhile_is_not_gone(computer: Computer) -> None:
    everybody, user = provisioned("1.9.0.0"), for_a_user("1.9.0.0")
    everybody["PackageName"] = user["PackageFullName"]
    computer.set(everybody)
    computer.fails("list again: Vendor.App 1.9.0.0 for some users", remove(APP), [user])


@needs_powershell
def test_an_msix_app_that_appears_meanwhile_is_not_gone(computer: Computer) -> None:
    """Between the list of what to remove and the removal."""
    call = "        Remove-Installed $Main $Installed"
    script = remove(APP)
    assert script.count(call) == 1
    late = for_a_user("1.10.0.0")
    computer.set(provisioned("1.9.0.0"))
    script = script.replace(call, f"        Set-NextState\n{call}")
    computer.fails(
        "list again: Vendor.App 1.10.0.0", script, [provisioned("1.9.0.0"), late], [late]
    )


@needs_powershell
def test_an_entry_that_becomes_unreadable_stops_the_installation(computer: Computer) -> None:
    script = install(make_software("exe", package=CHANNEL))
    last = "    Assert-NoRival $Software\n    if ($Software.Identity"
    assert script.count(last) == 1
    computer.set()
    secret = entry(Key="secret", Broken="denied")
    computer.fails(
        "they cannot be read", script.replace(last, f"    Set-NextState\n{last}"), [secret]
    )
    assert computer.work == []


@needs_powershell
def test_msix_for_one_user(computer: Computer) -> None:
    app = for_a_user("1.10.0.0")
    computer.succeeds("Installed: Vendor.App 1.10.0.0", install(APP, user=True), [app])
    computer.succeeds("nothing to do", install(APP, user=True))
    computer.succeeds("App is removed", remove(APP, user=True), [])
    assert computer.calls == ["add app.exe ", "remove app_1.10.0.0_user_id AllUsers=False"]


@needs_powershell
@pytest.mark.parametrize("user", [False, True])
def test_frameworks_are_checked_and_added_with_the_app(computer: Computer, user: bool) -> None:
    framework = make_software("appx", identity="Vendor.Framework_id")
    script = install(replace(APP, frameworks=(framework, framework)), user=user)
    app = for_a_user("1.10.0.0") if user else provisioned("1.10.0.0")
    computer.succeeds("Installed: Vendor.App 1.10.0.0", script, [app])
    assert computer.calls[0].endswith(f" {computer.setup} {computer.setup}")

    computer.set()
    changed = replace(framework, installer=replace(framework.installer, sha256="00" * 32))
    computer.fails("Not the file", install(replace(APP, frameworks=(changed,)), user=user))
    assert len(computer.calls) == 1
    # Its file is checked again after the older version is removed
    other = replace(framework, file_name="framework.appx")
    part = computer.package / other.file_name
    part.write_bytes(SETUP)
    old = for_a_user("1.9.0.0") if user else provisioned("1.9.0.0")
    previous = replace(APP.installer, upgrade_behavior="uninstallPrevious")
    script = install(replace(APP, installer=previous, frameworks=(other,)), user=user)
    call = "        Remove-Installed $Software $Older $Kept\n"
    assert script.count(call) == 1
    computer.set(old)
    change = f"{call}        Set-Content -LiteralPath '{part}' 'changed'\n"
    computer.fails("Not the file", script.replace(call, change), [])
    assert len(computer.calls) == 2


@needs_powershell
@pytest.mark.parametrize(
    ("left", "right", "result"),
    [
        ("1.10", "1.9", 1),
        ("1.10", "1.10.0.0", 0),
        ("v1.2", "1.2", 0),
        ("1.2.3.4.5", "1.2.3.4.6", -1),
        ("1.0-beta", "1.0", -1),
        ("1.0", "1.0-RC", 1),
        ("1.0-beta", "1.0-RC", -1),
        ("1.0-RC", "1.0-rc", 0),
        ("2026-10-15", "2026-09-30", 1),
        ("20261015123456789", "3", 1),
        ("20261015123456788", "20261015123456789", -1),
        ("", "1", -1),
        ("", "", 0),
    ],
)
def test_versions_compare_as_in_winget(
    computer: Computer, left: str, right: str, result: int
) -> None:
    script = install(make_software())
    function = re.search(r"^function Compare-Version \{.*?^\}", script, re.DOTALL | re.MULTILINE)
    assert function
    test = f"{function[0]}\nCompare-Version '{left}' '{right}'\nCompare-Version '{right}' '{left}'"
    assert PWSH is not None
    done = subprocess.run(  # noqa: S603  fixed command
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", test],
        env={**os.environ, "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert done.stdout.split() == [str(result), str(-result)]


@needs_powershell
def test_a_32_bit_powershell_starts_the_64_bit_one(computer: Computer) -> None:
    folder = computer.root / "Windows" / "Sysnative" / "WindowsPowerShell" / "v1.0"
    folder.mkdir(parents=True)
    other = folder / "powershell.exe"
    other.write_text('#!/bin/sh\necho "64-bit: $*"\nexit 7\n')
    other.chmod(0o755)
    script = install(make_software()).replace("[Environment]::Is64BitProcess", "$false")
    result = computer.run(script)
    assert result.returncode == 7
    options = "-NoProfile -NonInteractive -ExecutionPolicy Bypass"
    expected = f"64-bit: {options} -File {computer.package / 'script.ps1'}"
    assert result.stdout.strip() == expected
    assert computer.calls == []


@needs_powershell
@pytest.mark.parametrize("quote", ["'", "\u2019"])
def test_hostile_text_is_only_text(computer: Computer, quote: str) -> None:
    evil = f"x{quote}; New-Item (Join-Path $env:STATE hacked) #> $(New-Item hacked) __MAIN__"
    software = make_software(
        "exe",
        package=replace(make_package(evil), publisher=evil),
        arguments=evil,
        product_codes=(evil,),
        upgrade_codes=(evil,),
        codes={1: evil},
        upgrade_arguments=evil,
    )
    script = install(software, dependencies=[software])
    computer.fails("exit code 1", script, codes="1")
    command = f'"{computer.uninstaller}" /q'
    computer.set(entry(DisplayName=evil, Publisher=evil, QuietUninstallString=command, Key="x"))
    computer.succeeds("is removed", remove(software), [])
    assert not list(computer.root.rglob("hacked"))
    assert computer.calls[0] == f"{computer.setup} | {evil}"


@pytest.mark.parametrize(
    ("kind", "identity"),
    [("msix", ""), ("appx", ""), ("exe", "V.App_id"), ("msix", "V.*_id"), ("msix", "V.App")],
)
def test_only_an_msix_file_has_an_identity(kind: str, identity: str) -> None:
    """Without it, a script would run the file as a program."""
    with pytest.raises(ValueError, match=re.escape(f"type {kind} has '{identity}' as identity")):
        make_software(kind, identity=identity)


def test_an_msix_package_has_no_limits() -> None:
    """Its identity is exact, and the ID's number says nothing about it."""
    package = replace(CHANNEL, id="V.App.7")
    assert make_software("msix", "V.App_id", package).limits == Limits()
    with pytest.raises(ValueError, match="for the series 7"):
        install(make_software(package=package))


def test_a_code_is_the_same_without_its_braces() -> None:
    rival = replace(CHANNEL.rivals[0], shared_codes=(CODE.strip("{}").lower(),))
    package = replace(CHANNEL, rivals=(rival,))
    assert make_software(package=package, product_codes=(CODE,)).exact_codes == ()


def test_a_rival_without_any_codes_can_have_the_same_ones() -> None:
    """Installers that are no MSI file keep their code, and winget may not say it of a rival."""
    older = CODE.replace("1}", "2}")
    rivals = (*CHANNEL.rivals, Rival("Vendor.App.Pro", ("1.8", "1.12"), lists_codes=False))
    package = replace(CHANNEL, rivals=rivals, known_codes=(older,))
    codes = {
        kind: make_software(kind, package=package, product_codes=(CODE, "App_is1")).exact_codes
        for kind in ("wix", "burn", "exe", "inno")
    }
    # A new version of an MSI file has a new code, so this one is of no other package
    assert codes == {"wix": (CODE,), "burn": (CODE,), "exe": (), "inno": ()}
    package = replace(package, rivals=CHANNEL.rivals)
    assert set(make_software("exe", package=package, product_codes=(CODE,)).exact_codes) == {
        *(CODE, older),
    }


def test_only_a_rival_makes_a_shared_code_useless() -> None:
    same = Rival("Vendor.App.arm64", CHANNEL.versions, (CODE,))
    package = replace(CHANNEL, rivals=(*CHANNEL.rivals, same))
    software = make_software(package=package, product_codes=(CODE,))
    assert (software.limits.rivals, software.exact_codes) == (("Vendor.App.Beta",), (CODE,))


def test_limits_in_words() -> None:
    words = [
        describe_limits(Limits(*pair)) for pair in (("", ""), ("1", ""), ("", "2"), ("1", "2"))
    ]
    assert words == [
        *("", " from version 1", " before version 2", " from version 1 to before 2"),
    ]


def test_where_windows_lists_the_software() -> None:
    assert make_software("wix").types(user=False) == ("64-bit HKLM",)
    assert make_software("msi", architecture="x86").types(user=False) == ("32-bit HKLM",)
    both = ("64-bit HKLM", "32-bit HKLM")
    assert make_software("msi", architecture="neutral").types(user=False) == both
    assert make_software("inno").types(user=False) == ("64-bit HKLM", "32-bit HKLM")
    assert make_software("wix").types(user=True) == ("Active User",)
    assert make_software("msix", identity="V.App_id").types(user=True) == ("MSIX/APPX",)
