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
from winget_packager.script_generator import Software, generate_install_script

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
function Get-ChildItem { param($LiteralPath, $ErrorAction)
    foreach ($Entry in Get-State | Where-Object { $_.Root -eq $LiteralPath }) {
        $Entry | Add-Member PSChildName $Entry.Key
        $Entry | Add-Member PSPath "$LiteralPath\$($Entry.Key)"
        $Entry | Add-Member ScriptMethod GetValue { param($Name) $this.$Name } -PassThru
    }
}
function Start-Sleep { param($Seconds) Add-Call "sleep $Seconds"
    if ($env:AFTER_SLEEP) { Set-NextState } }
function Start-Process { param($FilePath, $ArgumentList, [switch]$PassThru)
    Add-Call "$FilePath | $ArgumentList"
    if (Test-Path -LiteralPath $FilePath) { Copy-Item -LiteralPath $FilePath (Join-Path $env:STATE 'ran') }
    $Code = ([int[]]($env:CODES -split ','))[$global:Runs]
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
            # $env:PRODUCT is the only product that Windows Installer knows, as {code}=name
            $Known, $Value = $env:PRODUCT -split '=', 2
            if ($Code -ne $Known -or $Name -ne 'InstalledProductName') { throw 'unknown product' }
            $Value } -PassThru
}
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
    return Software(package or make_package(), version, file_name, installer)


class Computer:
    """A fake endpoint with a package on it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.package = root / "the package"
        self.package.mkdir()
        self.setup = self.package / "app.exe"
        self.setup.write_bytes(SETUP)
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

    def run(
        self,
        script: str,
        *results: list[dict[str, Any]] | None,
        codes: str = "0,0,0",
        system: bool = False,
        **env: str,
    ) -> subprocess.CompletedProcess[str]:
        """Run a script; each result is what is installed after a program."""
        identity = "[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem"
        assert identity in script
        script = script.replace(identity, f"${str(system).lower()}")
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


def test_an_msix_file_is_not_run_as_a_program() -> None:
    with pytest.raises(ValueError, match="type msix is not supported yet"):
        install(make_software("msix"))


@needs_powershell
def test_a_changed_file_is_not_run(computer: Computer) -> None:
    computer.setup.write_bytes(b"something else")
    computer.fails("Not the file that this package was built with", install(make_software()))
    assert computer.calls == []


@needs_powershell
@pytest.mark.parametrize("version", ["1.10", "1.10.0", "2.0"])
def test_the_same_or_a_newer_version_is_left_alone(computer: Computer, version: str) -> None:
    computer.set(entry("1.0", Key="old"), entry(version))
    computer.succeeds("nothing to do", install(make_software()))
    assert computer.calls == []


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
    script = install(make_software()).replace("$Try -lt 60", "$Try -lt 1")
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
    computer.fails("Found: nothing. Not certain: App 1.10 by ''", install(software))


@needs_powershell
def test_an_upgrade_code_counts_only_for_windows_installer(computer: Computer) -> None:
    for kind, code in (("exe", UP), ("msi", "{UP}")):
        computer.set(entry(Publisher=None, UpgradeCode=code))
        script = install(make_software(kind, upgrade_codes=(code,)))
        computer.succeeds("left alone: App 1.10", script, [entry()])
    # Without Windows Installer's answer, the name and the publisher still count
    computer.set(entry())
    script = install(make_software(upgrade_codes=(UP,)))
    computer.succeeds("nothing to do", script, NO_COM="1")


SIMILAR = entry("1.0", Key="fake", Publisher="Someone else")


@needs_powershell
def test_another_publishers_software_is_left_alone(computer: Computer) -> None:
    software = make_software("inno")
    known = "App 1.0 by 'Someone else', key fake"
    computer.set(SIMILAR)
    computer.succeeds(f"left alone: {known}", install(software), [SIMILAR, entry()])
    computer.set()
    computer.fails(
        f"Found: nothing. Not certain: {known}",
        install(software),
        [SIMILAR],
    )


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


# In each program that was made with NSIS, after its own code
NSIS = bytes(516) + b"\xef\xbe\xad\xdeNullsoftInst"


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
    )
    script = install(software)
    computer.fails("exit code 1", script, codes="1")
    computer.set(entry(DisplayName=evil, Publisher=evil))
    computer.succeeds("nothing to do", install(software))
    assert not list(computer.root.rglob("hacked"))
    assert computer.calls[0] == f"{computer.setup} | {evil}"


def test_where_windows_lists_the_software() -> None:
    assert make_software("wix").types(user=False) == ("64-bit HKLM",)
    assert make_software("msi", architecture="x86").types(user=False) == ("32-bit HKLM",)
    both = ("64-bit HKLM", "32-bit HKLM")
    assert make_software("msi", architecture="neutral").types(user=False) == both
    assert make_software("inno").types(user=False) == ("64-bit HKLM", "32-bit HKLM")
    assert make_software("wix").types(user=True) == ("Active User",)
