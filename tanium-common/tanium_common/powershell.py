"""Text for generated PowerShell scripts."""

import re
from pathlib import Path

_LOG_SETUP_TEMPLATE = r"""# Set up logging: SUPPORT_LOGS_PATH (machine scope), else TEMP (machine TEMP as SYSTEM)
$LogDir = [Environment]::GetEnvironmentVariable('SUPPORT_LOGS_PATH', 'Machine')
if ([string]::IsNullOrWhiteSpace($LogDir)) {
    $LogDir = $env:TEMP
    if ([Security.Principal.WindowsIdentity]::GetCurrent().IsSystem) {
        # Never the SYSTEM profile's temp: machine TEMP, else %SystemRoot%\Temp
        $LogDir = Join-Path $env:SystemRoot 'Temp'
        $MachineTemp = [Environment]::GetEnvironmentVariable('TEMP', 'Machine')
        if (-not [string]::IsNullOrWhiteSpace($MachineTemp)) { $LogDir = $MachineTemp }
    }
}
if (-not (Test-Path -LiteralPath $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}
$LogPath = Join-Path $LogDir "__LOG_NAME__.log"
Start-Transcript -Path $LogPath -Append"""


_USER_LOG_SETUP_TEMPLATE = r"""# Set up logging in the user's own folder
$LogDir = $env:TEMP
$LogPath = Join-Path $LogDir "__LOG_NAME__.log"
Start-Transcript -Path $LogPath -Append"""

_SCRIPT_END = r"""    Stop-Transcript
    exit 0
}
catch {
    # Continue: with Stop, Write-Error would end the script before the cleanup
    Write-Error "__ACTION__ failed: $_" -ErrorAction Continue
    Stop-Transcript
    exit 1
}
"""


def log_setup(name: str, user: bool = False) -> str:
    """Return the lines that start a transcript in ``<name>.log``.

    Args:
        name: Name of the log without its extension
        user: The script runs as a user, who may not write to the machine's folders
    """
    template = _USER_LOG_SETUP_TEMPLATE if user else _LOG_SETUP_TEMPLATE
    return template.replace("__LOG_NAME__", name)


def script_end(action: str) -> str:
    """Return the lines that end a script whose work is in an open ``try`` block."""
    return _SCRIPT_END.replace("__ACTION__", action)


def script_command(script: str) -> str:
    """Return the command that runs a script of the package."""
    return f'powershell.exe -ExecutionPolicy Bypass -File ".\\{script}"'


def in_comment(text: str) -> str:
    """Make catalog text safe inside a ``<# #>`` comment: it cannot close it."""
    return text.replace("#>", "# >")


def literal(text: str) -> str:
    """Quote text as a PowerShell string in which nothing is expanded.

    PowerShell also accepts the curly single quotes as quote characters.
    """
    return "'" + re.sub("['\u2018\u2019\u201a\u201b]", r"\g<0>\g<0>", text) + "'"


def save_script(script_content: str, output_path: Path) -> Path:
    """Save a PowerShell script to disk.

    Args:
        script_content: The PowerShell script content
        output_path: Path to save the script

    Returns:
        Path to the saved script
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8-sig") as f:
        f.write(script_content)

    return output_path
