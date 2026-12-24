"""Generated scripts are valid PowerShell, checked with PowerShell's own parser."""

import os
import shutil
import subprocess
from datetime import datetime
from itertools import product
from pathlib import Path

import pytest

from tanium_common.powershell import literal
from update_catalog_fetcher.models import WindowsUpdate
from update_catalog_fetcher.script_generator import PowerShellScriptGenerator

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


def make_update() -> WindowsUpdate:
    return WindowsUpdate(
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


def run_with_stubs(script: str, path: Path, stubs: str) -> subprocess.CompletedProcess[str]:
    """Run a generated script after defining stubs for the Windows commands it calls."""
    script = script.replace("[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem", "$false")
    PowerShellScriptGenerator.save_script(script, path)
    assert PWSH is not None
    return subprocess.run(  # noqa: S603  fixed command; every Windows command is a stub
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", f"{stubs}; & '{path}'"],
        env={**os.environ, "TEMP": str(path.parent), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def scripts() -> dict[str, str]:
    update = make_update()
    update.required_files = update.alternative_files = [HOSTILE_FILE]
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
    assert literal(f"a{quote}; injected") == f"'a{quote}{quote}; injected'"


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
    stubs = (
        "function Get-HotFix { }; function Start-Process { throw 'must not run' }; "
        f"function dism {{ $global:LASTEXITCODE = {dism_exit} }}"
    )
    result = run_with_stubs(scripts()["remove-True-True"], tmp_path / "remove.ps1", stubs)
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
    log = tmp_path / "calls.txt"
    log.touch()
    listing = "; ".join(f"'Package Identity : {name}'" for name in packages)
    stubs = (
        "function Get-HotFix { }; "
        f"function dism {{ $global:LASTEXITCODE = 0; {listing} }}; "
        "function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, "
        "[switch]$PassThru, [switch]$NoNewWindow) "
        f"Add-Content -LiteralPath '{log}' $ArgumentList[2]; "
        "[pscustomobject]@{ ExitCode = 0 } }"
    )
    result = run_with_stubs(scripts()["remove-True-True"], tmp_path / "remove.ps1", stubs)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = [f"/PackageName:{removed}"] if removed else []
    assert log.read_text().splitlines() == expected


NOT_APPLICABLE = -2145124329


def run_install(
    tmp_path: Path, update: WindowsUpdate, exit_codes: dict[str, int], **options: bool
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run an install script whose installers return the given code per file.

    Returns:
        The finished process, and each installer call with its arguments
    """
    main = next(name for name in exit_codes if name.startswith("main"))
    script = PowerShellScriptGenerator.generate_install_script(update, main, **options)
    log = tmp_path / "calls.txt"
    for name in exit_codes:
        (tmp_path / name).write_bytes(b"x")
    codes = "; ".join(f"'{name}' = {code}" for name, code in exit_codes.items())
    stubs = (
        "function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, "
        "[switch]$PassThru, [switch]$NoNewWindow) "
        '$call = "$FilePath $ArgumentList"; '
        f"Add-Content -LiteralPath '{log}' $call; $codes = @{{ {codes} }}; "
        "foreach ($name in $codes.Keys) { if ($call.Contains($name)) { $code = $codes[$name] } } "
        "[pscustomobject]@{ ExitCode = $code } }"
    )
    result = run_with_stubs(script, tmp_path / "install.ps1", stubs)
    return result, log.read_text().replace(f"{tmp_path}{os.sep}", "").splitlines()


needs_powershell = pytest.mark.skipif(
    PWSH is None and "CI" not in os.environ, reason="PowerShell is not installed"
)


@needs_powershell
@pytest.mark.parametrize(
    ("codes", "script_exit", "installed"),
    [
        ((0, 0, 0), 0, 3),
        ((2359302, NOT_APPLICABLE, 3010), 0, 3),
        ((0, 5, 0), 1, 2),
        ((0, 0, NOT_APPLICABLE), 1, 3),
    ],
)
def test_required_updates_go_first(
    tmp_path: Path, codes: tuple[int, int, int], script_exit: int, installed: int
) -> None:
    names = ["b first kb1.msu", "a second kb2.msu", "main kb3.msu"]
    update = make_update()
    update.required_files = names[:2]
    result, calls = run_install(tmp_path, update, dict(zip(names, codes, strict=True)))
    assert result.returncode == script_exit, result.stdout + result.stderr
    expected = [f'wusa.exe "{name}" /quiet /norestart' for name in names]
    assert calls == expected[:installed]


@needs_powershell
def test_only_the_update_itself_may_restart_or_show_windows(tmp_path: Path) -> None:
    update = make_update()
    update.required_files = ["first kb1.msu"]
    codes = {"first kb1.msu": 3010, "main kb2.msu": 0}
    result, calls = run_install(tmp_path, update, codes, quiet=False, no_restart=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ['wusa.exe "first kb1.msu" /quiet /norestart', 'wusa.exe "main kb2.msu"']
    assert "A restart is required" in result.stdout


@needs_powershell
@pytest.mark.parametrize("main", [5, NOT_APPLICABLE])
def test_a_pending_restart_is_reported_with_a_failure(tmp_path: Path, main: int) -> None:
    update = make_update()
    update.required_files = ["first kb1.msu"]
    result, _ = run_install(tmp_path, update, {"first kb1.msu": 3010, "main kb2.msu": main})
    assert result.returncode == 1
    assert "A restart is pending" in result.stdout


@needs_powershell
def test_only_the_last_file_may_restart(tmp_path: Path) -> None:
    update = make_update()
    update.alternative_files = ["other kb2.msu"]
    codes = {"main kb1.msu": 0, "other kb2.msu": 0}
    _, calls = run_install(tmp_path, update, codes, no_restart=False)
    assert calls == [
        'wusa.exe "main kb1.msu" /quiet /norestart',
        'wusa.exe "other kb2.msu" /quiet',
    ]


@needs_powershell
@pytest.mark.parametrize(
    ("hotfix", "package", "call"),
    [
        ("KB5034441", "", "wusa.exe /uninstall /kb:5034441 /quiet /norestart"),
        ("KB22", "", "wusa.exe /uninstall /kb:22 /quiet /norestart"),
        ("", "Package_for_KB22~1", "/PackageName:Package_for_KB22~1 /quiet /norestart"),
        ("", "Package_for_KB222~1", None),
    ],
)
def test_the_remove_script_finds_the_recorded_kb(
    tmp_path: Path, hotfix: str, package: str, call: str | None
) -> None:
    update = make_update()
    update.file_kb_numbers = ["11", "22"]
    log = tmp_path / "calls.txt"
    log.touch()
    stubs = (
        f"function Get-HotFix {{ param($Id) if ($Id -eq '{hotfix}') {{ $Id }} }}; "
        f"function dism {{ $global:LASTEXITCODE = 0; 'Package Identity : {package}' }}; "
        "function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, "
        "[switch]$PassThru, [switch]$NoNewWindow) "
        f"Add-Content -LiteralPath '{log}' \"$FilePath $ArgumentList\"; "
        "[pscustomobject]@{ ExitCode = 0 } }"
    )
    script = PowerShellScriptGenerator.generate_remove_script(update)
    result = run_with_stubs(script, tmp_path / "remove.ps1", stubs)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = log.read_text().splitlines()
    assert len(calls) == (0 if call is None else 1)
    assert call is None or calls[0].endswith(call)


@needs_powershell
@pytest.mark.parametrize(
    ("second_exit", "script_exit", "message"),
    [
        (0, 0, "A restart is required"),
        (2359303, 0, "A restart is required"),
        (5, 1, "Removal failed with exit code: 5"),
    ],
)
def test_every_recorded_kb_is_removed(
    tmp_path: Path, second_exit: int, script_exit: int, message: str
) -> None:
    """Such as updates for .NET Framework 3.5 and 4.8 on one computer."""
    update = make_update()
    update.file_kb_numbers = ["11", "22"]
    log = tmp_path / "calls.txt"
    stubs = (
        "function Get-HotFix { param($Id) if ($Id -eq 'KB11') { $Id } }; "
        "function dism { $global:LASTEXITCODE = 0; "
        "'Package Identity : Package_for_KB11~1'; 'Package Identity : Package_for_KB22~1'; "
        "'Package Identity : Package_1_for_KB22~1' }; "
        "function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, "
        "[switch]$PassThru, [switch]$NoNewWindow) "
        f"Add-Content -LiteralPath '{log}' \"$FilePath $ArgumentList\"; "
        "[pscustomobject]@{ ExitCode = if ($FilePath -eq 'wusa.exe') { 3010 } "
        f"else {{ {second_exit} }} }} }}"
    )
    script = PowerShellScriptGenerator.generate_remove_script(update, no_restart=False)
    result = run_with_stubs(script, tmp_path / "remove.ps1", stubs)
    assert result.returncode == script_exit, result.stdout + result.stderr
    assert message in result.stdout + result.stderr
    # Only the last removal may restart the computer, or the others would be skipped
    assert log.read_text().splitlines() == [
        "wusa.exe /uninstall /kb:11 /quiet /norestart",
        "dism.exe /Online /Remove-Package /PackageName:Package_for_KB22~1 /quiet",
    ]


@needs_powershell
@pytest.mark.parametrize(
    ("main", "other", "script_exit"),
    [
        (NOT_APPLICABLE, 0, 0),
        (0, NOT_APPLICABLE, 0),
        (NOT_APPLICABLE, NOT_APPLICABLE, 1),
        (0, 5, 1),
    ],
)
def test_one_file_for_this_computer_is_enough(
    tmp_path: Path, main: int, other: int, script_exit: int
) -> None:
    update = make_update()
    update.alternative_files = ["other kb2.msu"]
    result, calls = run_install(tmp_path, update, {"main kb1.msu": main, "other kb2.msu": other})
    assert result.returncode == script_exit, result.stdout + result.stderr
    assert len(calls) == 2


@needs_powershell
@pytest.mark.parametrize(
    ("name", "options", "call"),
    [
        (
            "main.cab",
            True,
            'dism.exe /Online /Add-Package /PackagePath:"main.cab" /quiet /norestart',
        ),
        ("main.exe", True, "main.exe /quiet /norestart"),
        ("main.exe", False, "main.exe "),
    ],
)
def test_other_installers(tmp_path: Path, name: str, options: bool, call: str) -> None:
    result, calls = run_install(
        tmp_path, make_update(), {name: 0}, quiet=options, no_restart=options
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [call]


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


@needs_powershell
def test_the_removal_tool_gets_only_switches_it_knows(tmp_path: Path) -> None:
    update = make_update()
    update.kb = "KB890830"
    result, calls = run_install(tmp_path, update, {"main.exe": 0})
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["main.exe /quiet"]


@needs_powershell
def test_nothing_is_removed_for_the_removal_tool(tmp_path: Path) -> None:
    update = make_update()
    update.kb = "KB890830"
    stubs = "; ".join(
        f"function {name} {{ throw 'must not run' }}"
        for name in ("Get-HotFix", "dism", "Start-Process")
    )
    script = PowerShellScriptGenerator.generate_remove_script(update)
    result = run_with_stubs(script, tmp_path / "remove.ps1", stubs)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Nothing to remove" in result.stdout
