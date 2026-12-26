"""No script may take the software of another package: checked with real packages.

``data/packages.json`` has the fields that matter from winget's manifests and index of
December 2026: packages that are easy to confuse, and common ones. ``listed`` is what a
package's installers put in Windows' list, as [name, version, publisher, key, upgrade code,
list]. The versions are only those that decide where a package begins and ends.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tanium_common.powershell import save_script
from winget_packager.manifest import Installer, Package
from winget_packager.script_generator import Software, _describe, generate_remove_script
from winget_packager.versions import Rival

PWSH = shutil.which("pwsh")
PACKAGES: dict[str, dict[str, Any]] = json.loads(
    (Path(__file__).parent / "data" / "packages.json").read_text(encoding="utf-8")
)
# The same product under several IDs: another language, architecture or file type
SAME = (
    {"GIMP.GIMP", "GIMP.GIMP.3"},
    {"Foxit.FoxitReader", "Foxit.FoxitReader.Inno"},
    {"Microsoft.DotNet.DesktopRuntime.8", "Microsoft.DotNet.DesktopRuntime.8.x86"},
    {"Mozilla.Firefox", "Mozilla.Firefox.de"},
    {"Postman.Postman", "Postman.Postman.arm64"},
)
# Nothing in Windows' list shows the 7 or the 2026 of their IDs
REFUSED = {"AFAS.ProfitCommunicationCenter.7", "Quark.QuarkXPress.2026"}
# Neither the name nor the version tells them from a rival, and they have no product code
# that is a GUID and that no rival has. So their scripts remove nothing, not even their own.
UNCERTAIN = {
    *("Citrix.Workspace", "Citrix.Workspace.LTSR", "Microsoft.VCRedist.2005.x64"),
    *("JetBrains.PyCharm.Community", "JetBrains.PyCharm.Community.EAP"),
    *("Mozilla.Thunderbird", "Mozilla.Thunderbird.ESR"),
    *("SublimeHQ.SublimeMerge", "SublimeHQ.SublimeMerge.Dev"),
    *("Vivaldi.Vivaldi", "Vivaldi.Vivaldi.Snapshot", "WinMerge.WinMerge", "WinMerge.WinMerge.Beta"),
    *("buxuku.SmartSub.CUDA.11.8", "buxuku.SmartSub.CUDA.11.8.Optimized"),
    *("ESET.Security", "ESET.Security.SmallBusiness", "Piriform.CCleaner"),
    *("Piriform.CCleaner.Slim", "InTheLoop.LoopEmail", "InTheLoop.LoopEmail.Beta", "KDE.Kate"),
    *("MullvadVPN.MullvadVPN", "MullvadVPN.MullvadVPN.beta"),
}
# Runs the function of the remove script that decides, for every package and every entry
SCRIPT = r"""
$Entries = Get-Content -Raw -LiteralPath $env:ENTRIES | ConvertFrom-Json
foreach ($Entry in $Entries) {
    $Entry | Add-Member ScriptMethod GetValueNames { 'DisplayName' }
    $Entry | Add-Member ScriptMethod GetValue { param($Name) $this.$Name }
}
function Get-ChildItem { param($LiteralPath, $ErrorAction)
    $Entries | Where-Object { $_.Root -eq $LiteralPath } }
function Get-ItemProperty {}
function Test-Path { $true }
function Get-Item { [pscustomobject]@{} | Add-Member ScriptMethod GetSubKeyNames {} -PassThru }
function New-Object { param($ComObject)
    [pscustomobject]@{} | Add-Member ScriptMethod RelatedProducts { param($Code)
        $Entries | Where-Object { $_.UpgradeCode -eq $Code } | ForEach-Object { $_.PSChildName }
    } -PassThru }
foreach ($Software in $All) {
    foreach ($Entry in Get-Listed $Software) { "LISTED $($Software.Id) $($Entry.Path) $($Entry.Certain)" }
}
"""


def make_software(package_id: str) -> Software:
    data = PACKAGES[package_id]
    values: dict[str, Any] = {
        k: tuple(v) if isinstance(v, list) else v for k, v in data["installer"].items()
    }
    installer = Installer(scope="machine", locale="", url="", sha256="", **values)
    rivals = (
        Rival(name, tuple(texts), tuple(codes), lists)
        for name, texts, codes, lists in data["rivals"]
    )
    package = Package(
        *(package_id, data["version"], data["name"], data["publisher"], "", "", ()),
        versions=tuple(data["versions"]),
        rivals=tuple(rivals),
        known_codes=tuple(data["known_codes"]),
    )
    return Software(package, installer.display_version or package.version, "", installer)


def find_certain(folder: Path) -> dict[str, set[str]]:
    """Return the packages whose software each package's script would touch."""
    entries = [(owner, entry) for owner, data in PACKAGES.items() for entry in data["listed"]]
    # And the other versions of each, in every part of the list that has one
    entries += [
        (owner, [data["listed"][0][0], version, data["listed"][0][2], "", "", bits])
        for owner, data in PACKAGES.items()
        for version in data["versions"]
        for bits in sorted({entry[5] for entry in data["listed"]})
    ]
    view = r"HKLM:\Software\{}Microsoft\Windows\CurrentVersion\Uninstall"
    listed = [
        {
            **{"PSPath": number, "PSChildName": key or "none", "UpgradeCode": upgrade_code},
            **{"DisplayName": name, "DisplayVersion": version, "Publisher": publisher},
            "Root": view.format("WOW6432Node\\" if bits == "32" else ""),
        }
        for number, (_, entry) in enumerate(entries)
        for name, version, publisher, key, upgrade_code, bits in [entry]
    ]
    (folder / "entries.json").write_text(json.dumps(listed), encoding="utf-8")
    programs = [make_software(name) for name in PACKAGES if name not in REFUSED]
    functions = generate_remove_script("Remove", programs[0]).split("\ntry {\n")[0]
    functions = functions.replace(
        "[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem", "$false"
    )
    described = ",\n".join(_describe(software, user=False) for software in programs)
    script = save_script(f"{functions}\n$All = @({described})\n{SCRIPT}", folder / "script.ps1")
    assert PWSH is not None
    result = subprocess.run(  # noqa: S603  fixed command; every Windows command is a stub
        [PWSH, "-NoProfile", "-NonInteractive", "-File", script],
        env={
            **os.environ,
            "ENTRIES": str(folder / "entries.json"),
            "TEMP": str(folder),
            "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert (result.returncode, result.stderr) == (0, "")
    certain: dict[str, set[str]] = {software.package.id: set() for software in programs}
    for line in result.stdout.splitlines():
        if not line.startswith("LISTED "):
            continue
        _, package_id, number, is_certain = line.split()
        if is_certain == "True":
            certain[package_id].add(entries[int(number)][0])
    return certain


@pytest.mark.skipif(PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed")
def test_no_package_takes_the_software_of_another(tmp_path: Path) -> None:
    certain = find_certain(tmp_path)
    same = {name: group for group in SAME for name in group}
    assert {name: found - same.get(name, {name}) for name, found in certain.items()} == {
        name: set() for name in certain
    }
    # And those that something identifies still know themselves
    assert {name for name, found in certain.items() if name not in found} == UNCERTAIN


@pytest.mark.parametrize("package_id", sorted(REFUSED))
def test_a_package_without_its_series_is_not_built(package_id: str) -> None:
    with pytest.raises(ValueError, match="Nothing there tells it from another series"):
        generate_remove_script("Remove", make_software(package_id))
