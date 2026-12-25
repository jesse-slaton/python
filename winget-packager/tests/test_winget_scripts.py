"""The generated scripts run in PowerShell, with the Windows commands replaced by stubs."""

import hashlib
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

# $env:STATE is a folder for calls.txt. A program returns $env:CODE.
STUBS = r"""
$Calls = Join-Path $env:STATE 'calls.txt'
function Add-Call { param($Text) Add-Content -LiteralPath $Calls $Text }
function Start-Process { param($FilePath, $ArgumentList, [switch]$PassThru)
    Add-Call "$FilePath | $ArgumentList"
    if (Test-Path -LiteralPath $FilePath) { Copy-Item -LiteralPath $FilePath (Join-Path $env:STATE 'ran') }
    # As in Windows PowerShell: no exit code before the program ends, or without a handle
    $Process = [pscustomobject]@{ Code = [int]$env:CODE; HasHandle = $false; Ended = $false }
    $Process | Add-Member ScriptProperty Handle { $this.HasHandle = $true; 1 }
    $Process | Add-Member ScriptMethod WaitForExit { $this.Ended = $true }
    $Process | Add-Member ScriptProperty ExitCode {
        if ($this.HasHandle -and $this.Ended) { $this.Code } else { -99 } } -PassThru
}
"""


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

    def add(self, name: str) -> str:
        """Create a file and return its path."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return str(path)

    @property
    def calls(self) -> list[str]:
        log = self.root / "calls.txt"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def run(
        self,
        script: str,
        code: str = "0",
        system: bool = False,
        **env: str,
    ) -> subprocess.CompletedProcess[str]:
        """Run a script, in which the installer ends with a code."""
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
                "CODE": code,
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

    def succeeds(self, message: str, script: str, **options: Any) -> None:
        result = self.run(script, **options)
        assert result.returncode == 0, result.stdout + result.stderr
        assert message in result.stdout

    def fails(self, message: str, script: str, **options: Any) -> None:
        result = self.run(script, **options)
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
    computer.succeeds("Installed: App 1.10", install(software))
    log = computer.root / "Install-App.app.exe.log"
    assert computer.calls == [
        f'msiexec.exe | /i "{computer.setup}" /quiet /norestart /log "{log}" ALLUSERS=1'
    ]


@needs_powershell
@pytest.mark.parametrize("arguments", ["/S", ""])
def test_a_program_is_run_with_its_switches(computer: Computer, arguments: str) -> None:
    software = make_software("nullsoft", arguments=arguments)
    computer.succeeds("Installed: App 1.10", install(software))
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
            result = computer.run(install(software, user=user), code=code)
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
@pytest.mark.parametrize(
    ("code", "restart"), [("0", False), ("3010", True), ("1641", True), ("77", False), ("5", True)]
)
def test_exit_codes_that_mean_success(computer: Computer, code: str, restart: bool) -> None:
    software = make_software(
        success_codes=(77,),
        codes={3010: "rebootRequiredToFinish", 1641: "rebootInitiated", 5: "rebootInitiated"},
    )
    result = computer.run(install(software), code=code)
    assert result.returncode == 0, result.stderr
    assert ("A restart is required" in result.stdout) is restart


@needs_powershell
def test_a_restart_is_reported_when_its_code_is_a_success(computer: Computer) -> None:
    script = install(make_software(success_codes=(3010,), codes={}))
    computer.succeeds("A restart is required", script, code="3010")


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
    computer.fails(f"The installer failed with exit {message}", install(software), code=code)


@needs_powershell
def test_a_user_installs_in_the_own_profile(computer: Computer) -> None:
    script = install(make_software("inno"), user=True)
    computer.fails("as the active user", script, system=True)
    assert computer.calls == []
    computer.succeeds("Installed: App 1.10", script)


# In each program that was made with NSIS, after its own code
NSIS = bytes(516) + b"\xef\xbe\xad\xdeNullsoftInst"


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
        codes={1: evil},
    )
    script = install(software)
    computer.fails("exit code 1", script, code="1")
    assert not list(computer.root.rglob("hacked"))
    assert computer.calls[0] == f"{computer.setup} | {evil}"
