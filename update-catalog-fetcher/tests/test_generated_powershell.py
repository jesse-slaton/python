"""Generated scripts are valid PowerShell, checked with PowerShell's own parser."""

import os
import shutil
import subprocess
from datetime import datetime
from itertools import product
from pathlib import Path

import pytest

from update_catalog_fetcher.models import WindowsUpdate
from update_catalog_fetcher.script_generator import PowerShellScriptGenerator, _literal

PWSH = shutil.which("pwsh")
HOSTILE = "Update #> injected <#"
HOSTILE_FILE = "a b $(injected) ' \u2019; injected \" `n.msu"
# Prints one line per script: its parse error count, its switch's clause count,
# and how many commands named "injected" the hostile text turned into.
PARSE = """
foreach ($file in Get-ChildItem -LiteralPath $env:SCRIPT_DIR -Filter *.ps1 | Sort-Object Name) {
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile(
        $file.FullName, [ref]$tokens, [ref]$errors)
    $isSwitch = { $args[0] -is [System.Management.Automation.Language.SwitchStatementAst] }
    $clauses = $ast.FindAll($isSwitch, $true) | ForEach-Object { $_.Clauses.Count }
    $isInjected = { $args[0] -is [System.Management.Automation.Language.CommandAst] -and
        $args[0].GetCommandName() -eq 'injected' }
    $injected = @($ast.FindAll($isInjected, $true)).Count
    "$($file.BaseName) errors=$($errors.Count) clauses=$clauses injected=$injected"
}
"""


def scripts() -> dict[str, str]:
    update = WindowsUpdate(
        title=HOSTILE,
        kb="KB5034441",
        products=HOSTILE,
        classification=HOSTILE,
        last_updated=datetime(2024, 1, 9),
        version=None,
        size="1 MB",
        update_id=HOSTILE,
        architecture="x64",
    )
    generator = PowerShellScriptGenerator
    found = {}
    for quiet, no_restart in product((True, False), repeat=2):
        name = f"{quiet}-{no_restart}"
        found[f"install-{name}"] = generator.generate_install_script(
            update, HOSTILE_FILE, quiet=quiet, no_restart=no_restart
        )
        found[f"remove-{name}"] = generator.generate_remove_script(
            update, quiet=quiet, no_restart=no_restart
        )
    return found


@pytest.mark.parametrize("name", scripts())
def test_no_python_format_escapes_are_left(name: str) -> None:
    script = scripts()[name]
    assert "{{" not in script
    assert "}}" not in script
    assert script.count("{") == script.count("}")


@pytest.mark.parametrize("name", scripts())
def test_catalog_text_stays_inside_the_header_comment(name: str) -> None:
    script = scripts()[name]
    assert script.count("#>") == 1
    assert script.index("injected") < script.index("#>")
    assert HOSTILE.replace("#>", "# >") in script


@pytest.mark.parametrize("quote", ["'", "\u2018", "\u2019", "\u201a", "\u201b"])
def test_a_quote_cannot_end_the_file_name(quote: str) -> None:
    assert _literal(f"a{quote}; injected") == f"'a{quote}{quote}; injected'"


def test_the_update_path_is_never_a_wildcard() -> None:
    script = scripts()["install-True-True"]
    for command in ("Test-Path", "Get-Item"):
        assert f"{command} -LiteralPath $UpdateFile" in script
        assert f"{command} $UpdateFile" not in script


@pytest.mark.skipif(PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed")
@pytest.mark.parametrize(
    ("dism_exit", "script_exit"), [(0, 0), (42, 1)], ids=["not installed", "DISM failed"]
)
def test_a_failed_dism_listing_is_not_success(
    tmp_path: Path, dism_exit: int, script_exit: int
) -> None:
    """Run the remove script with every Windows command replaced by a stub."""
    script = scripts()["remove-True-True"]
    script = script.replace("[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem", "$false")
    remove = tmp_path / "remove.ps1"
    PowerShellScriptGenerator.save_script(script, remove)
    stubs = (
        "function Get-HotFix { }; function Start-Process { throw 'must not run' }; "
        f"function dism {{ $global:LASTEXITCODE = {dism_exit} }}; & '{remove}'"
    )
    assert PWSH is not None
    result = subprocess.run(  # noqa: S603  fixed command; every Windows command is a stub
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", stubs],
        env={**os.environ, "TEMP": str(tmp_path), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == script_exit, result.stdout + result.stderr


@pytest.mark.skipif(PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed")
@pytest.mark.parametrize(
    ("packages", "removed"),
    [
        (["Package_for_KB50344410~1", "Package_for_KB5034441~2"], "Package_for_KB5034441~2"),
        (["Package_for_KB50344410~1"], None),
    ],
)
def test_only_the_package_of_this_kb_is_removed(
    tmp_path: Path, packages: list[str], removed: str | None
) -> None:
    script = scripts()["remove-True-True"]
    script = script.replace("[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem", "$false")
    remove, log = tmp_path / "remove.ps1", tmp_path / "calls.txt"
    PowerShellScriptGenerator.save_script(script, remove)
    log.touch()
    listing = "; ".join(f"'Package Identity : {name}'" for name in packages)
    stubs = (
        "function Get-HotFix { }; "
        f"function dism {{ $global:LASTEXITCODE = 0; {listing} }}; "
        "function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, "
        "[switch]$PassThru, [switch]$NoNewWindow) "
        f"Add-Content -LiteralPath '{log}' $ArgumentList[2]; "
        f"[pscustomobject]@{{ ExitCode = 0 }} }}; & '{remove}'"
    )
    assert PWSH is not None
    result = subprocess.run(  # noqa: S603  fixed command; every Windows command is a stub
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", stubs],
        env={**os.environ, "TEMP": str(tmp_path), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    expected = [f"/PackageName:{removed}"] if removed else []
    assert log.read_text().splitlines() == expected


def test_the_update_path_is_quoted_for_the_installers() -> None:
    script = scripts()["install-True-True"]
    assert '"`"$UpdateFile`""' in script
    assert '"/PackagePath:`"$UpdateFile`""' in script


# CI must run this, so there a missing PowerShell is a failure, not a skip.
@pytest.mark.skipif(PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed")
def test_powershell_parses_every_script(tmp_path: Path) -> None:
    for name, script in scripts().items():
        PowerShellScriptGenerator.save_script(script, tmp_path / f"{name}.ps1")
    assert PWSH is not None
    result = subprocess.run(  # noqa: S603  fixed command; the scripts are only parsed, never run
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", PARSE],
        # Invariant mode: PowerShell needs no ICU libraries for parsing.
        env={
            **os.environ,
            "SCRIPT_DIR": str(tmp_path),
            "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
        },
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    lines = result.stdout.splitlines()
    assert len(lines) == 8
    for line in lines:
        # An install script has one switch: .msu, .cab and .exe, plus default.
        clauses = "3" if line.startswith("install") else ""
        assert line.endswith(f" errors=0 clauses={clauses} injected=0"), line
