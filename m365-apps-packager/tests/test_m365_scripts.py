"""The generated scripts run in PowerShell, with the Windows commands replaced by stubs."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from m365_apps_packager.filelist_client import FileList, OfficeFile
from m365_apps_packager.script_generator import (
    CONFIGURATION_FILE,
    FILE_LIST_FILE,
    REMOVE_CONFIGURATION_FILE,
    SETUP_FILE,
    generate_file_list,
    generate_install_script,
    generate_remove_script,
)
from tanium_common.powershell import literal, save_script

PWSH = shutil.which("pwsh")
# CI must run these, so there a missing PowerShell is a failure, not a skip.
needs_powershell = pytest.mark.skipif(
    PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed"
)
PRODUCT = "O365ProPlusRetail"
OLD, VERSION, NEW = "16.0.20527.20278", "16.0.20625.20206", "16.0.20729.20116"
CURRENT = "492350f6-3a01-4f97-b9c0-c7c6ddf67d60"
MONTHLY = "55336b82-a18d-4dd6-b5f6-9e5095c314a6"
CDN = f"https://officecdn.microsoft.com/pr/{CURRENT}/office/data"
SETUP, STREAM = b"setup", b"the apps"
SETUP_HASH = hashlib.sha256(SETUP).hexdigest()
HASH = hashlib.sha256(STREAM).hexdigest().upper()
DESCRIPTOR = f'<Version><Available Build="{VERSION}" /></Version>'

FILE_LIST = FileList(
    "Current",
    VERSION,
    "x64",
    ("en-us",),
    (
        OfficeFile("office/data/v64.cab", f"{CDN}/v64.cab", 1),
        OfficeFile("office/data/s640.cab", f"{CDN}/s640.cab", 1),
        OfficeFile("office/data/a.dat", f"{CDN}/a.dat", 1, "s640.cab", "a.hash"),
    ),
)

# The computer: $env:STATE holds installed.json (values of the registry), cdn/ and calls.txt.
# A cabinet in cdn/ holds the text of its only file; one that starts with "bad" is unsigned.
STUBS = r"""
$Calls = Join-Path $env:STATE 'calls.txt'
$State = Join-Path $env:STATE 'installed.json'
function Set-Installed { param($Version)
    @{ OfficePackageVersion = $Version; OfficeProductReleaseIds = 'VisioProRetail,O365ProPlusRetail'
        Platform = 'x64'; UpdateChannel = $env:CHANNEL } | ConvertTo-Json | Set-Content $State
}
$FakeHive = [pscustomobject]@{}
$FakeHive | Add-Member ScriptMethod OpenSubKey { param($Name)
    if ($Name -notin 'SOFTWARE\Microsoft\Office\ClickToRun\Inventory\Office\16.0',
        'SOFTWARE\Microsoft\Office\ClickToRun\Configuration') { throw $Name }
    if (-not (Test-Path $State)) { return $null }
    $Key = Get-Content $State -Raw | ConvertFrom-Json
    $Key | Add-Member ScriptMethod GetValue { param($Value) $this.$Value } -PassThru
}
function Get-Name { param($Text) [Security.Cryptography.X509Certificates.X500DistinguishedName]$Text }
function Get-AuthenticodeSignature { param($LiteralPath)
    $Bad = (Get-Content -LiteralPath $LiteralPath -Raw) -match '^bad'
    $Microsoft = 'CN=x, O=Microsoft Corporation, C=US'
    [pscustomobject]@{ Status = $(if ($Bad) { 'HashMismatch' } else { 'Valid' })
        SignerCertificate = [pscustomobject]@{
            SubjectName = Get-Name $(if ($env:SIGNER) { $env:SIGNER } else { $Microsoft })
            IssuerName = Get-Name $(if ($env:ISSUER) { $env:ISSUER } else { $Microsoft }) } }
}
function Get-BitsTransfer { param($Name, $ErrorAction) "job $Name" }
function Remove-BitsTransfer { param([Parameter(ValueFromPipeline)]$Job)
    process { Add-Content $Calls "cancel $Job" } }
function Start-BitsTransfer { param($Source, $Destination, $DisplayName, $RetryInterval, $RetryTimeout)
    $Name = Split-Path -Leaf $Source
    Add-Content $Calls "download $Name as $DisplayName, retry $RetryInterval/$RetryTimeout"
    Copy-Item (Join-Path $env:STATE "cdn/$Name") $Destination
    if ($env:DURING_DOWNLOAD) { Set-Installed $env:DURING_DOWNLOAD }
}
function expand.exe { param($Cab, $Filter, $Folder)
    $Name = $Filter.Substring(3)
    $global:LASTEXITCODE = 0
    if ($env:EXPAND_FAILS -eq $Name) { $global:LASTEXITCODE = [int]$env:EXPAND_EXIT; return }
    $Encoding = New-Object Text.UnicodeEncoding $false, $false
    if ($Name -like '*.xml') { $Encoding = [Text.Encoding]::UTF8 }
    $Text = Get-Content -LiteralPath $Cab -Raw
    [IO.File]::WriteAllText((Join-Path $Folder $Name), $Text, $Encoding)
}
function Start-Sleep { param($Seconds) Add-Content $Calls "sleep $Seconds"
    $Sleeps = @(Get-Content $Calls | Where-Object { $_ -like 'sleep*' }).Count
    if ($env:AFTER_LAST_SLEEP -and $Sleeps -eq 10) { Set-Installed $env:AFTER_LAST_SLEEP }
}
function Start-Process {
    param($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru, [switch]$NoNewWindow)
    Add-Content $Calls "$(Split-Path -Leaf $FilePath) $ArgumentList wait=$Wait"
    Copy-Item $ArgumentList[1].Trim('"') (Join-Path $env:STATE 'used.xml')
    if ($env:RESULT -eq 'removed') { Remove-Item $State }
    elseif ($env:RESULT) { Set-Installed $env:RESULT }
    [pscustomobject]@{ ExitCode = [int]$env:SETUP_EXIT }
}
if ($env:STAGE_STAYS) {
    function Remove-Item { [CmdletBinding()] param($LiteralPath, [switch]$Recurse, [switch]$Force)
        Write-Error "$LiteralPath is in use" }
}
if ($env:OTHER_RUNS) {
    $Other = New-Object IO.FileStream "$env:ProgramFiles/M365AppsStage.lock", 'Create', 'Write', 'None'
}
"""
CANCEL = "cancel job M365AppsStage"


class Computer:
    """A fake endpoint with a package on it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.package = root / "the package"
        self.stage = root / "Program Files" / "M365AppsStage"
        (root / "cdn").mkdir()
        self.package.mkdir()
        self.stage.parent.mkdir()
        self.publish("v64.cab", DESCRIPTOR.encode())
        self.publish("s640.cab", HASH.encode())
        self.publish("a.dat", STREAM)
        (self.package / SETUP_FILE).write_bytes(SETUP)
        (self.package / FILE_LIST_FILE).write_text(generate_file_list(FILE_LIST))
        for name in (CONFIGURATION_FILE, REMOVE_CONFIGURATION_FILE):
            (self.package / name).write_text(
                '<Configuration><Add Channel="Current"/></Configuration>'
            )

    def publish(self, name: str, content: bytes) -> None:
        (self.root / "cdn" / name).write_bytes(content)

    def install(
        self,
        version: str,
        products: str = PRODUCT,
        platform: str = "x64",
        channel: str = CURRENT,
        value: str = "UpdateChannel",
    ) -> None:
        """Put an Office in the registry."""
        values = {
            "OfficePackageVersion": version,
            "OfficeProductReleaseIds": products,
            "Platform": platform,
            value: f"http://officecdn.microsoft.com/pr/{channel}" if channel else "",
        }
        (self.root / "installed.json").write_text(json.dumps(values))

    @property
    def calls(self) -> list[str]:
        log = self.root / "calls.txt"
        return log.read_text().splitlines() if log.exists() else []

    @property
    def work(self) -> list[str]:
        """The calls that download or change something."""
        return [call for call in self.calls if call.startswith(("download", SETUP_FILE))]

    def run(self, script: str, **env: Any) -> subprocess.CompletedProcess[str]:
        """Run a script; RESULT is the version that setup.exe installs, or 'removed'."""
        for real, fake in (
            ("[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem", "$false"),
            (
                "[Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')",
                "$FakeHive",
            ),
        ):
            assert real in script
            script = script.replace(real, fake)
        path = save_script(script, self.package / "script.ps1")
        assert PWSH is not None
        return subprocess.run(  # noqa: S603  fixed command; every Windows command is a stub
            [PWSH, "-NoProfile", "-NonInteractive", "-Command", f"{STUBS}; & {literal(str(path))}"],
            env={
                **os.environ,
                "STATE": str(self.root),
                "TEMP": str(self.root),
                "CHANNEL": f"http://officecdn.microsoft.com/pr/{CURRENT}",
                "ProgramFiles": str(self.stage.parent),
                "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
                **{name: str(value) for name, value in env.items()},
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def fails(self, message: str, script: str, **env: Any) -> None:
        result = self.run(script, **env)
        assert result.returncode == 1, result.stdout
        assert message in result.stderr
        assert "OTHER_RUNS" in env or not list(self.stage.parent.glob("*.lock"))

    def succeeds(self, message: str, script: str, **env: Any) -> None:
        result = self.run(script, **env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert message in result.stdout
        assert list(self.stage.parent.iterdir()) == []  # neither downloads nor the lock


@pytest.fixture
def computer(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


INSTALL = generate_install_script(FILE_LIST, PRODUCT, SETUP_HASH)
UPDATE = generate_install_script(FILE_LIST, PRODUCT, SETUP_HASH, update=True)
SWITCH = generate_install_script(FILE_LIST, PRODUCT, SETUP_HASH, switch_channel=True)
REMOVE = generate_remove_script(PRODUCT, SETUP_HASH)
DONE = f"{PRODUCT} {VERSION} is installed"


@needs_powershell
def test_install_stages_checks_and_cleans_up(computer: Computer) -> None:
    computer.succeeds(DONE, INSTALL, RESULT=VERSION)
    assert computer.calls == [
        CANCEL,
        "download v64.cab as M365AppsStage, retry 60/900",
        "download s640.cab as M365AppsStage, retry 60/900",
        "download a.dat as M365AppsStage, retry 60/900",
        f'setup.exe /configure "{computer.stage / CONFIGURATION_FILE}" wait=True',
        CANCEL,
    ]
    stage = computer.stage / f"Current-{VERSION}-x64"
    assert f'<Add Channel="Current" SourcePath="{stage}" />' in (
        computer.root / "used.xml"
    ).read_text(encoding="utf-8-sig")


@needs_powershell
@pytest.mark.parametrize("script", [INSTALL, UPDATE], ids=["install", "update"])
@pytest.mark.parametrize(("installed", "channel"), [(VERSION, CURRENT), (NEW, MONTHLY)])
def test_the_same_or_a_newer_version_is_left_alone(
    computer: Computer, script: str, installed: str, channel: str
) -> None:
    computer.install(installed, f"VisioProRetail,{PRODUCT}", channel=channel)
    computer.succeeds("nothing to do", script)
    assert computer.work == []


@needs_powershell
def test_an_office_that_updated_itself_meanwhile_is_not_downgraded(computer: Computer) -> None:
    computer.install(OLD)
    computer.succeeds("nothing to do", UPDATE, DURING_DOWNLOAD=NEW, RESULT=VERSION)
    assert [call.split()[0] for call in computer.work] == ["download"] * 3


@needs_powershell
@pytest.mark.parametrize("value", ["UpdateChannel", "CDNBaseUrl"])
def test_update_replaces_an_older_version(computer: Computer, value: str) -> None:
    computer.install(OLD, value=value)
    computer.succeeds(DONE, UPDATE, RESULT=VERSION)


@needs_powershell
@pytest.mark.parametrize(
    ("script", "office", "message"),
    [
        (UPDATE, None, f"{PRODUCT} is not installed"),
        (UPDATE, {"products": "VisioProRetail"}, f"{PRODUCT} is not installed"),
        (INSTALL, {"platform": "x86"}, "Office 'x86' is installed, and this package is x64"),
        (INSTALL, {"version": NEW, "platform": "x86"}, "Office 'x86' is installed"),
        (INSTALL, {"channel": MONTHLY}, "Office is on another channel"),
        (INSTALL, {"channel": ""}, "Office is on another channel, ''"),
        (INSTALL, {"version": NEW, "products": "VisioProRetail"}, "has the newer version"),
    ],
)
def test_a_computer_that_does_not_fit_downloads_nothing(
    computer: Computer, script: str, office: dict[str, str] | None, message: str
) -> None:
    if office is not None:
        computer.install(**{"version": OLD, **office})
    computer.fails(message, script)
    assert computer.work == []


@needs_powershell
def test_a_channel_changes_only_when_asked(computer: Computer) -> None:
    computer.install(OLD, channel=MONTHLY)
    computer.succeeds(DONE, SWITCH, RESULT=VERSION)


@needs_powershell
def test_the_same_version_can_change_its_channel(computer: Computer) -> None:
    computer.install(VERSION, channel=MONTHLY)
    computer.succeeds(DONE, SWITCH, RESULT=VERSION)
    assert computer.work[-1].startswith(SETUP_FILE)
    computer.succeeds("nothing to do", SWITCH)


@needs_powershell
def test_a_channel_change_never_downgrades(computer: Computer) -> None:
    computer.install(NEW, channel=MONTHLY)
    computer.fails(f"has the newer version {NEW}", SWITCH)
    assert computer.work == []


@needs_powershell
def test_a_channel_change_must_arrive(computer: Computer) -> None:
    computer.install(OLD, channel=MONTHLY)
    old_channel = f"http://officecdn.microsoft.com/pr/{MONTHLY}"
    computer.fails("on this channel", SWITCH, RESULT=VERSION, CHANNEL=old_channel)


@needs_powershell
@pytest.mark.parametrize("script", [INSTALL, UPDATE, REMOVE], ids=["install", "update", "remove"])
def test_only_one_package_runs_at_a_time(computer: Computer, script: str) -> None:
    computer.install(OLD)
    download = computer.stage / "of the other package"
    download.mkdir(parents=True)
    computer.fails("Another one may be running", script, OTHER_RUNS=1)
    assert computer.calls == []
    assert download.exists()


@needs_powershell
@pytest.mark.parametrize("content", [b"another setup", b"bad"], ids=["other hash", "unsigned"])
@pytest.mark.parametrize("remove", [False, True])
def test_a_changed_setup_is_not_run(computer: Computer, content: bytes, remove: bool) -> None:
    computer.install(OLD)
    (computer.package / SETUP_FILE).write_bytes(content)
    # A package that was built with the unsigned file still does not run it
    known = hashlib.sha256(b"bad").hexdigest()
    script = (
        generate_remove_script(PRODUCT, known)
        if remove
        else generate_install_script(FILE_LIST, PRODUCT, known)
    )
    unsigned = content == b"bad"
    computer.fails("No valid Microsoft" if unsigned else "Not the setup.exe", script)
    assert computer.work == []


@needs_powershell
@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("a.dat", b"changed on the way", "does not match Microsoft's SHA-256"),
        ("s640.cab", b"bad signature", "No valid Microsoft signature"),
        ("v64.cab", DESCRIPTOR.replace(VERSION, OLD).encode(), f"It is for version {OLD}"),
    ],
)
def test_a_wrong_download_is_deleted_and_never_installed(
    computer: Computer, name: str, content: bytes, message: str
) -> None:
    computer.publish(name, content)
    computer.fails(message, INSTALL, RESULT=VERSION)
    assert not any(call.startswith(SETUP_FILE) for call in computer.calls)
    assert not list(computer.stage.rglob(name))


@needs_powershell
@pytest.mark.parametrize("variable", ["SIGNER", "ISSUER"])
@pytest.mark.parametrize(
    "name",
    [
        'CN="a, O=Microsoft Corporation, b", O=Someone',
        "CN=Microsoft Corporation",
        "O=microsoft corporation",
    ],
)
def test_only_microsoft_may_sign(computer: Computer, variable: str, name: str) -> None:
    computer.fails("No valid Microsoft signature", INSTALL, **{variable: name})


@needs_powershell
@pytest.mark.parametrize("problem", ["exit 1", "exit 0", "no hash"])
def test_an_unreadable_hash_does_not_cost_the_download(computer: Computer, problem: str) -> None:
    computer.fails("exit code 17002", INSTALL, SETUP_EXIT=17002)
    if problem == "no hash":
        next(computer.stage.rglob("s640.cab")).write_text("not a hash")
        computer.fails("No SHA-256 in a.hash", INSTALL)
    else:
        computer.fails(
            "Could not read a.hash", INSTALL, EXPAND_FAILS="a.hash", EXPAND_EXIT=problem[-1]
        )
    assert list(computer.stage.rglob("a.dat"))


@needs_powershell
def test_a_second_run_uses_the_files_of_the_first(computer: Computer) -> None:
    computer.fails("exit code 17002", INSTALL, SETUP_EXIT=17002)
    leftover = computer.stage / "Current-16.0.1.1-x64"
    leftover.mkdir()
    computer.fails("exit code 17002", INSTALL, SETUP_EXIT=17002)
    assert sum(call.startswith("download") for call in computer.calls) == 3
    assert not leftover.exists()


@needs_powershell
@pytest.mark.parametrize("result", [OLD, ""])
def test_success_needs_the_new_version(computer: Computer, result: str) -> None:
    computer.fails(f"{PRODUCT} {VERSION} is not installed", INSTALL, RESULT=result)
    assert computer.calls.count("sleep 30") == 10


@needs_powershell
def test_the_last_wait_is_not_in_vain(computer: Computer) -> None:
    computer.succeeds(DONE, INSTALL, AFTER_LAST_SLEEP=VERSION)


@needs_powershell
@pytest.mark.parametrize("version", [VERSION, ""])
def test_remove(computer: Computer, version: str) -> None:
    computer.install(version)
    computer.stage.mkdir()
    computer.succeeds(f"{PRODUCT} is removed", REMOVE, RESULT="removed")
    configuration = computer.package / REMOVE_CONFIGURATION_FILE
    assert computer.calls == [f'setup.exe /configure "{configuration}" wait=True', CANCEL]


@needs_powershell
def test_remove_fails_when_the_product_stays(computer: Computer) -> None:
    computer.install(VERSION)
    computer.fails(f"{PRODUCT} is still installed", REMOVE)


@needs_powershell
@pytest.mark.parametrize("products", ["", "VisioProRetail"])
def test_remove_without_the_product_clears_old_downloads(computer: Computer, products: str) -> None:
    if products:
        computer.install(VERSION, products)
    computer.stage.mkdir()
    computer.succeeds("nothing to do", REMOVE)
    assert computer.calls == [CANCEL]


@needs_powershell
def test_downloads_that_cannot_be_deleted_are_reported(computer: Computer) -> None:
    computer.stage.mkdir()
    result = computer.run(REMOVE, STAGE_STAYS=1)
    assert result.returncode == 0
    assert "WARNING: Office is done, but" in result.stdout
    assert "could not be deleted" in result.stdout


@pytest.mark.parametrize("script", [INSTALL, UPDATE, REMOVE], ids=["install", "update", "remove"])
def test_every_placeholder_is_filled(script: str) -> None:
    assert "__" not in script


def test_the_file_list_names_the_hash_of_each_stream() -> None:
    content = json.loads(generate_file_list(FILE_LIST))
    assert (content["channel"], content["version"]) == ("Current", VERSION)
    assert content["files"][2] == {
        "path": "office/data/a.dat",
        "url": f"{CDN}/a.dat",
        "hashCab": "s640.cab",
        "hashFile": "a.hash",
    }
