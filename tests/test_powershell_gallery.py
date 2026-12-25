"""The PowerShell Gallery integration: what PowerShell is given and how it is read."""

import asyncio
import json
import os
import shutil
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import pytest

import powershell_gallery
from package_manager import Package, PackageSource, run_process
from powershell_gallery import GalleryError, PowerShellGallery, find_powershell

RUN_SCRIPT = PowerShellGallery.run_script  # conftest.py replaces it for every test
DONE = '{"kind":"done"}'


def module(kind: str, name: str, version: str, scope: str = "") -> str:
    """Return the line PowerShell writes for a module."""
    record = {"kind": kind, "name": name, "version": version, "scope": scope}
    return json.dumps(record | {"repository": "PSGallery"})


class PowerShell:
    """A PowerShell that writes the given lines."""

    def __init__(self) -> None:
        self.lines = [DONE]
        self.stderr = ""
        self.calls: list[tuple[str, list[str], dict[str, str]]] = []

    async def run(
        self, program: str, args: list[str], variables: dict[str, str]
    ) -> tuple[str, str, int]:
        self.calls.append((program, args, variables))
        return "\r\n".join(self.lines), self.stderr, 1


@pytest.fixture
def powershell(monkeypatch: pytest.MonkeyPatch) -> PowerShell:
    fake = PowerShell()
    monkeypatch.setattr(PowerShellGallery, "run_script", staticmethod(RUN_SCRIPT))
    monkeypatch.setattr(powershell_gallery, "run_process", fake.run)
    monkeypatch.setattr(powershell_gallery, "find_powershell", lambda: "/bin/pwsh")
    return fake


def run(call: Awaitable[Any]) -> Any:
    async def scenario() -> Any:
        return await call

    return asyncio.run(scenario())


def test_a_name_is_a_variable_and_never_part_of_the_script(powershell: PowerShell) -> None:
    run(PowerShellGallery.install("Pester", "6.3.0"))
    run(PowerShellGallery.install("posh-git", "1.0.0-beta4"))
    run(PowerShellGallery.uninstall("Pester", "6.3.0", "AllUsers"))
    (first, second, third) = powershell.calls
    assert first[0] == "/bin/pwsh"
    assert first[1][:-1] == ["-NoProfile", "-NonInteractive", "-Command"]
    assert first[1] == second[1]
    assert first[2] == {"PMTUI_NAME": "Pester", "PMTUI_VERSION": "6.3.0"}
    assert second[2] == {"PMTUI_NAME": "posh-git", "PMTUI_VERSION": "1.0.0-beta4"}
    assert third[2] == first[2] | {"PMTUI_SCOPE": "AllUsers"}
    for script in (first[1][-1], third[1][-1]):
        assert '"' not in script  # it would need escaping on the Windows command line
        assert "Pester" not in script


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("*", "1.0"),
        ("Pester*", "1.0"),
        ("a b", "1.0"),
        ("x'; Remove-Item y; '", "1.0"),
        ("-Force", "1.0"),
        ("", "1.0"),
        ("Pester", ""),
        ("Pester", "*"),
        ("Pester", "[1.0, 2.0]"),
        ("Pester\n", "1.0"),
    ],
)
def test_only_one_exact_module_is_accepted(powershell: PowerShell, name: str, version: str) -> None:
    for call in (
        PowerShellGallery.install(name, version),
        PowerShellGallery.uninstall(name, version, "CurrentUser"),
    ):
        with pytest.raises(GalleryError, match="not a module name and version"):
            run(call)
    with pytest.raises(GalleryError, match="not a scope"):
        run(PowerShellGallery.uninstall("Pester", "1.0", ""))
    assert powershell.calls == []


def test_search_puts_the_best_names_first(powershell: PowerShell) -> None:
    names = ["lazy-git", "GitZ", "Git", "GitA"]
    noise = ["noise", "{ not JSON }", '{"kind":"other"}', "[1]", "{}"]
    powershell.lines = [*noise, *(module("found", name, "1.0") for name in names), DONE]
    packages = run(PowerShellGallery.search(" git "))
    assert [p.name for p in packages] == ["Git", "GitA", "GitZ", "lazy-git"]
    assert packages[0] == Package(
        "Git", "Git", "1.0", source="PSGallery", manager=PackageSource.PSGALLERY
    )
    assert powershell.calls[0][2] == {"PMTUI_NAME": "git"}
    # No module name can have these, so PowerShell is not even started.
    assert run(PowerShellGallery.search("visual studio")) == []
    assert run(PowerShellGallery.search("*")) == []
    assert len(powershell.calls) == 1


@pytest.mark.parametrize(
    ("installed", "gallery", "update"),
    [
        (["1.9.0"], "1.10.0", "1.9.0"),
        (["1.0.0", "2.0.0"], "3.0.0", "2.0.0"),
        (["2.0.0", "1.0.0"], "2.0.0", None),
        (["1.0"], "1.0.0.0", None),
        (["1.0.0-beta4"], "1.0.0", "1.0.0-beta4"),
        (["2.0.0-beta1"], "1.0.0", None),
        (["1.0.0-alpha", "1.0.0-beta"], "1.0.0", "1.0.0-beta"),
        (["1.0.0-RC2", "1.0.0-beta9", "1.0.0-rc1"], "1.0.0", "1.0.0-RC2"),
        (["1.0.0-preview.10", "1.0.0-preview.9"], "1.0.0", "1.0.0-preview.10"),
        (["1.0.0-1", "1.0.0-a", "1.0.0-a.1"], "1.0.0", "1.0.0-a.1"),
        (["1.0.0"], None, None),
    ],
)
def test_updates_compare_the_newest_installed_version(
    powershell: PowerShell, installed: list[str], gallery: str | None, update: str | None
) -> None:
    lines = [module("installed", "Tool", version, "CurrentUser") for version in installed]
    # The gallery's spelling of a name can differ from the installed one.
    lines += [module("found", "tool", gallery)] if gallery else []
    powershell.lines = [*lines, DONE]
    updates = run(PowerShellGallery.get_updates())
    assert [(p.id, p.version, p.available_version) for p in updates] == (
        [("Tool", update, gallery)] if update else []
    )


def test_failures_say_what_happened(
    powershell: PowerShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    def expect(message: str) -> None:
        with pytest.raises(GalleryError, match=f"^{message}$"):
            run(PowerShellGallery.get_installed())

    message = "Connection\n  refused Request sent: 'https://example.com'"
    powershell.lines = [json.dumps({"kind": "error", "message": message})]
    expect("Connection refused")
    # Half an answer is a failure, not a shorter list.
    powershell.lines = [module("installed", "Tool", "1.0")]
    expect("PowerShell stopped early, exit code 1")
    powershell.stderr = "out of\nmemory"
    expect("out of memory")
    monkeypatch.setattr(powershell_gallery, "find_powershell", lambda: None)
    expect("PowerShell was not found")


def test_a_powershell_that_does_not_start_is_reported(
    powershell: PowerShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object) -> tuple[str, str, int]:
        raise PermissionError(13, "Permission denied", "pwsh")

    monkeypatch.setattr(powershell_gallery, "run_process", fail)
    with pytest.raises(GalleryError, match=r"^PowerShell could not be started: .*denied"):
        run(PowerShellGallery.get_installed())


def test_one_name_that_fails_leaves_the_other_updates(powershell: PowerShell) -> None:
    powershell.lines = [
        module("installed", "Bad", "1.0"),
        module("installed", "Tool", "1.0"),
        json.dumps({"kind": "problem", "message": "Bad: server error"}),
        module("found", "Tool", "2.0"),
        DONE,
    ]
    with pytest.raises(GalleryError, match=r"^Bad: server error$") as caught:
        run(PowerShellGallery.get_updates())
    assert [(p.id, p.available_version) for p in caught.value.packages] == [("Tool", "2.0")]
    with pytest.raises(GalleryError) as caught:
        run(PowerShellGallery.search("tool"))
    assert [p.id for p in caught.value.packages] == ["Tool"]


def test_a_listing_ends_but_an_installation_takes_its_time(
    powershell: PowerShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(*_: Any) -> tuple[str, str, int]:
        await asyncio.sleep(0.05)
        return DONE, "", 0

    monkeypatch.setattr(powershell_gallery, "run_process", slow)
    monkeypatch.setattr(powershell_gallery, "LISTING_TIMEOUT", 0.01)
    for listing in (
        PowerShellGallery.search("tool"),
        PowerShellGallery.get_installed(),
        PowerShellGallery.get_updates(),
    ):
        with pytest.raises(GalleryError, match=r"^no answer within 0 seconds$"):
            run(listing)
    assert run(PowerShellGallery.install("Tool", "1.0"))
    assert run(PowerShellGallery.uninstall("Tool", "1.0", "CurrentUser"))


def test_powershell_is_not_taken_from_the_current_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    here, five, seven = (tmp_path / name for name in ("here", "five", "seven"))
    for folder, name in ((here, "pwsh"), (five, "powershell"), (seven, "pwsh")):
        folder.mkdir()
        (folder / name).touch(mode=0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(five)]))
    assert find_powershell() == str(five / "powershell")
    monkeypatch.setenv("PATH", os.pathsep.join([str(five), str(seven)]))
    assert find_powershell() == str(seven / "pwsh")
    monkeypatch.setenv("PATH", ".")
    assert find_powershell() is None


# Functions win over cmdlets, so nothing here reaches the gallery or changes a setting.
# Each one writes a line with the parameters it was given.
STUBS = r"""
function Write-Call($bound) {
    $call = [ordered]@{ command = (Get-PSCallStack)[1].Command }
    $bound.GetEnumerator() | Sort-Object Key | ForEach-Object { $call[$_.Key] = [string]$_.Value }
    [Console]::Out.WriteLine('CALL ' + (ConvertTo-Json -Compress $call))
}
function New-Module($name, $version, $folder, $repository = 'PSGallery') {
    [pscustomobject]@{ Name = $name; Version = $version; Type = 'Module'; Repository = $repository; InstalledLocation = $folder }
}
function Get-Command {
    param($Name, $ErrorAction)
    if ($Name -ne 'Find-PSResource' -or -not $env:FALLBACK) { Microsoft.PowerShell.Core\Get-Command $Name }
}
function Get-ExecutionPolicy {
    param([switch]$List)
    if (-not $List) { return $(if ($env:POLICY) { 'Restricted' } else { 'AllSigned' }) }
    'MachinePolicy', 'LocalMachine' | ForEach-Object { [pscustomobject]@{ Scope = $_; ExecutionPolicy = $env:POLICY } }
}
function Set-ExecutionPolicy {
    [CmdletBinding()] param($ExecutionPolicy, $Scope, [switch]$Force)
    Write-Call $PSBoundParameters
}
function Find-PSResource {
    [CmdletBinding()] param([string[]]$Name, $Type, $Repository)
    Write-Call $PSBoundParameters
    foreach ($one in $Name) {
        if ($one -eq '*offline*') { Write-Error ('No ' + [char]0xFC + [char]0xD83D + [char]0xDE80) }
        elseif ($one -eq 'Absent') { Write-Error 'Not there' -ErrorId PackageNotFound }
        elseif ($one -eq 'Bad') { Write-Error 'Server error' }
        else { New-Module $one.Trim('*') ([version]'2.0.0') }
    }
}
function Get-InstalledPSResource {
    [CmdletBinding()] param($Name, $Version, $Scope)
    Write-Call $PSBoundParameters
    if ($Version -eq '6.6') { Write-Error 'Not installed after all'; return }
    if ($Scope -eq 'AllUsers') { Write-Error 'None' -ErrorId InstalledPackageNotFound; return }
    foreach ($one in 'Tool', 'Absent', 'Bad') { New-Module $one ([version]'1.0.0') | Add-Member Prerelease rc1 -PassThru }
    New-Module Other ([version]'1.0.0') '' Private
}
function Install-PSResource {
    [CmdletBinding()] param($Name, $Version, $Repository, $Scope, [switch]$TrustRepository)
    Write-Call $PSBoundParameters
}
function Uninstall-PSResource {
    [CmdletBinding()] param($Name, $Version, $Scope)
    Write-Call $PSBoundParameters
    if ($Version -eq '6.6') { Write-Warning 'Cannot uninstall it' }
}
function Find-Module {
    [CmdletBinding()] param([string[]]$Name, $Repository, $RequiredVersion, [switch]$IncludeDependencies, [switch]$AllowPrerelease)
    $PSBoundParameters.Tls = [bool]([int][Net.ServicePointManager]::SecurityProtocol -band 3072)
    Write-Call $PSBoundParameters
    # PowerShellGet looks for a type that Windows PowerShell does not have, and copes.
    try { [No.Such.Type] | Out-Null } catch { $null = $_ }
    if ($Name -eq '*Tool*') { Write-Warning 'There is a newer PowerShellGet' }
    foreach ($one in $Name) {
        if ($one -eq '*offline*') { Write-Warning 'Unable to resolve package source' }
        elseif ($one -eq '*Absent*') { Write-Error 'Not there' -ErrorId NoMatchFoundForCriteria }
        elseif ($one -eq '*broken*') { Write-Error 'Server error'; New-Module 'broken-2' '1.0' }
        else { New-Module $one.Trim('*') '2.0.0' }
    }
    if ($IncludeDependencies) {
        New-Module Needed '1.0' | Add-Member AdditionalMetadata @{ requireLicenseAcceptance = [string]($Name -contains 'Licensed') } -PassThru
    }
}
function Get-InstalledModule {
    [CmdletBinding()] param($Name, $RequiredVersion, [switch]$AllVersions, [switch]$AllowPrerelease)
    Write-Call $PSBoundParameters
    if ($RequiredVersion -eq '6.6') { Write-Error 'Not installed after all'; return }
    if ($AllVersions) { New-Module $Name '1.0.0-rc1' '/home/me/Modules' }
    if ($RequiredVersion -like '2.0*') { New-Module Tool $RequiredVersion '/home/me/Modules'; return }
    New-Module Tool '1.0.0' ($env:ProgramFiles + '/WindowsPowerShell/Modules')
}
function Install-Module {
    [CmdletBinding()] param($Name, $RequiredVersion, $Repository, $Scope, [switch]$Force, [switch]$AllowPrerelease)
    Write-Call $PSBoundParameters
}
function Uninstall-Module {
    [CmdletBinding()] param($Name, $RequiredVersion, [switch]$Force, [switch]$AllowPrerelease)
    Write-Call $PSBoundParameters
}
"""
OLD_FIND = r"""
function Find-Module {
    [CmdletBinding()] param([string[]]$Name, $Repository, $RequiredVersion, [switch]$IncludeDependencies)
    Write-Call $PSBoundParameters
}
"""
OLD_UNINSTALL = r"""
function Uninstall-Module {
    [CmdletBinding()] param($Name, $RequiredVersion, [switch]$Force)
    Write-Call $PSBoundParameters
}
"""


class RealPowerShell:
    """The scripts of the module in a real PowerShell, with stubs for the cmdlets."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        if shutil.which("pwsh") is None:
            pytest.skip("needs PowerShell 7")
        monkeypatch.setenv("DOTNET_SYSTEM_GLOBALIZATION_INVARIANT", "1")
        monkeypatch.setattr(PowerShellGallery, "run_script", staticmethod(RUN_SCRIPT))
        self.monkeypatch = monkeypatch

    def run(self, call: Any, stubs: str = "", **variables: str) -> tuple[Any, list[Any]]:
        """Return the result or the error's text, and the calls of the stubs."""
        calls: list[Any] = []

        async def with_stubs(
            program: str, args: list[str], own: dict[str, str]
        ) -> tuple[str, str, int]:
            args = [*args[:-1], STUBS + stubs + args[-1]]
            answer = await run_process(program, args, own | variables)
            lines = [line[5:] for line in answer[0].splitlines() if line.startswith("CALL ")]
            calls.extend(tuple(json.loads(line).values()) for line in lines)
            return answer

        self.monkeypatch.setattr(powershell_gallery, "run_process", with_stubs)
        try:
            return run(call), calls
        except GalleryError as e:
            return (str(e), e.packages), calls


@pytest.fixture
def real(monkeypatch: pytest.MonkeyPatch) -> RealPowerShell:
    return RealPowerShell(monkeypatch)


def brief(packages: list[Package]) -> list[tuple[str, str, str]]:
    return [(p.name, p.available_version or p.version, p.scope) for p in packages]


FALLBACK = {"FALLBACK": "1", "ProgramFiles": "/program files"}


def test_searching_with_the_real_script(real: RealPowerShell) -> None:
    found, calls = real.run(PowerShellGallery.search("Tool"))
    assert brief(found) == [("Tool", "2.0.0", "")]
    assert calls == [
        ("Find-PSResource", "SilentlyContinue", "problems", "*Tool*", "PSGallery", "Module")
    ]
    found, calls = real.run(PowerShellGallery.search("Tool"), **FALLBACK)
    assert brief(found) == [("Tool", "2.0.0", "")]
    assert calls == [("Find-Module", "Continue", "*Tool*", "PSGallery", "True")]


def test_no_connection_with_the_real_script(real: RealPowerShell) -> None:
    offline, _ = real.run(PowerShellGallery.search("offline"))
    assert offline == ("No \u00fc\U0001f680", [])
    offline, _ = real.run(PowerShellGallery.search("offline"), **FALLBACK)
    assert offline == ("Unable to resolve package source", [])
    assert real.run(PowerShellGallery.search("Absent"), **FALLBACK)[0] == []
    # An error is told with what was found, and never becomes an exception on the way.
    (message, found), _ = real.run(
        PowerShellGallery.search("broken"), "$ErrorActionPreference = 'Stop'\n", **FALLBACK
    )
    assert (message, brief(found)) == ("Server error", [("broken-2", "1.0", "")])


def test_installed_modules_with_the_real_script(real: RealPowerShell) -> None:
    modules, calls = real.run(PowerShellGallery.get_installed())
    assert brief(modules)[1:3] == [
        ("Bad", "1.0.0-rc1", "CurrentUser"),
        ("Other", "1.0.0", "CurrentUser"),
    ]
    assert calls == [
        ("Get-InstalledPSResource", "Stop", scope) for scope in ("CurrentUser", "AllUsers")
    ]
    modules, calls = real.run(PowerShellGallery.get_installed(), **FALLBACK)
    # PowerShellGet does not tell the scope: the folder does.
    assert brief(modules) == [
        ("Tool", "1.0.0-rc1", "CurrentUser"),
        ("Tool", "1.0.0", "AllUsers"),
    ]
    assert calls[1] == ("Get-InstalledModule", "True", "Stop", "Tool")


def test_updates_with_the_real_script(real: RealPowerShell) -> None:
    (message, updates), calls = real.run(PowerShellGallery.get_updates())
    # One module is not in the gallery, one fails, and one comes from another repository.
    assert (message, brief(updates)) == ("Server error", [("Tool", "2.0.0", "CurrentUser")])
    assert calls[-1][3] == "Absent Bad Tool"
    updates, calls = real.run(PowerShellGallery.get_updates(), **FALLBACK)
    assert brief(updates) == [("Tool", "2.0.0", "AllUsers")]
    assert calls[-1][2:4] == ("Tool", "PSGallery")


def test_a_name_without_any_answer_is_a_problem(real: RealPowerShell) -> None:
    """PowerShellGet answers each name with a module or an error; else only a warning tells."""
    stubs = """
    function Get-InstalledModule { param($Name, [switch]$AllVersions, $ErrorAction)
        foreach ($one in $(if ($Name) { $Name } else { 'Tool', 'Absent', 'Quiet' })) {
            New-Module $one '1.0.0' '/home/me/Modules' }
    }
    function Find-Module { [CmdletBinding()] param([string[]]$Name, $Repository)
        Write-Warning 'Unable to reach the gallery'
        if ($Name -contains 'Absent') { Write-Error 'Not there' -ErrorId NoMatchFoundForCriteria }
        New-Module Tool '2.0.0'
        if (-not $env:SILENT) { New-Module Quiet '1.0.0' }
    }
    """
    updates, _ = real.run(PowerShellGallery.get_updates(), stubs, **FALLBACK)
    assert brief(updates) == [("Tool", "2.0.0", "CurrentUser")]
    (message, updates), _ = real.run(PowerShellGallery.get_updates(), stubs, SILENT="1", **FALLBACK)
    assert message == "Unable to reach the gallery"
    assert brief(updates) == [("Tool", "2.0.0", "CurrentUser")]


def test_installing_with_the_real_script(real: RealPowerShell) -> None:
    done, calls = real.run(PowerShellGallery.install("Tool", "2.0"))
    assert done is True
    assert calls == [
        ("Install-PSResource", "Stop", "Tool", "PSGallery", "CurrentUser", "True", "2.0"),
        ("Get-InstalledPSResource", "Stop", "Tool", "CurrentUser", "2.0"),
    ]
    done, calls = real.run(PowerShellGallery.install("Tool", "2.0"), **FALLBACK)
    assert done is True
    assert calls == [
        ("Find-Module", "Stop", "True", "Tool", "PSGallery", "2.0", "True"),
        ("Install-Module", "Stop", "True", "Tool", "PSGallery", "2.0", "CurrentUser"),
        ("Get-InstalledModule", "Stop", "Tool", "2.0"),
    ]
    for variables in ({}, FALLBACK):
        failed, _ = real.run(PowerShellGallery.install("Tool", "6.6"), **variables)
        assert failed == ("Not installed after all", [])
    # A copy for all users was there before and does not mean that it worked.
    failed, _ = real.run(PowerShellGallery.install("Tool", "3.0"), **FALLBACK)
    assert failed == ("it was not installed for the current user", [])


def test_installing_a_prerelease_with_powershellget(real: RealPowerShell) -> None:
    done, calls = real.run(PowerShellGallery.install("Tool", "2.0-rc1"), **FALLBACK)
    assert done is True
    assert [(call[0], call[1]) for call in calls] == [
        ("Find-Module", "True"),  # AllowPrerelease comes first in the alphabet
        ("Install-Module", "True"),
        ("Get-InstalledModule", "True"),
    ]
    done, calls = real.run(PowerShellGallery.install("Tool", "2.0-rc1"), OLD_FIND, **FALLBACK)
    assert done is True
    assert calls[1][:2] == ("Install-Module", "Stop")


def test_a_license_is_never_accepted_silently(real: RealPowerShell) -> None:
    refused, calls = real.run(PowerShellGallery.install("Licensed", "2.0"), **FALLBACK)
    assert refused[0] == "the license of Needed must be accepted: install it with PowerShell"
    assert [call[0] for call in calls] == ["Find-Module"]


def test_uninstalling_with_the_real_script(real: RealPowerShell) -> None:
    def uninstall(version: str, scope: str, stubs: str = "", **variables: str) -> Any:
        return real.run(PowerShellGallery.uninstall("Tool", version, scope), stubs, **variables)

    done, calls = uninstall("1.0", "AllUsers")
    assert done is True
    assert calls == [("Uninstall-PSResource", "Stop", "Tool", "AllUsers", "1.0", "warnings")]
    assert uninstall("6.6", "CurrentUser")[0] == ("Cannot uninstall it", [])

    done, calls = uninstall("1.0", "AllUsers", **FALLBACK)
    assert done is True
    assert calls[-1] == ("Uninstall-Module", "Stop", "True", "Tool", "1.0")
    # A prerelease needs a parameter, which the oldest PowerShellGet does not have.
    done, calls = uninstall("1.0-rc1", "AllUsers", **FALLBACK)
    assert done is True
    assert calls[-1] == ("Uninstall-Module", "True", "Stop", "True", "Tool", "1.0-rc1")
    done, calls = uninstall("1.0-rc1", "AllUsers", OLD_UNINSTALL, **FALLBACK)
    assert done is True
    assert calls[-1] == ("Uninstall-Module", "Stop", "True", "Tool", "1.0-rc1")
    # The copy it would remove is the one for all users.
    refused, calls = uninstall("1.0", "CurrentUser", **FALLBACK)
    assert refused[0] == "PowerShellGet would remove the copy of another scope"
    assert [call[0] for call in calls] == ["Get-InstalledModule"]


def test_only_a_missing_execution_policy_is_changed(real: RealPowerShell) -> None:
    _, calls = real.run(PowerShellGallery.search("Tool"), POLICY="Undefined")
    assert calls[0] == ("Set-ExecutionPolicy", "Stop", "RemoteSigned", "True", "Process")
    refused, calls = real.run(PowerShellGallery.search("Tool"), POLICY="Restricted")
    assert refused[0].startswith("the execution policy is set to Restricted")
    assert calls == []
