"""Tests for the PowerShell script generator."""

from datetime import datetime

import pytest

from update_catalog_fetcher.models import WindowsUpdate
from update_catalog_fetcher.script_generator import PowerShellScriptGenerator


@pytest.fixture
def update():
    return WindowsUpdate(
        title="Test Update",
        kb="KB5034441",
        products="Windows 10",
        classification="Security Updates",
        last_updated=datetime.now(),
        version="1.0",
        size="100 MB",
        update_id="12345",
        architecture="x64",
    )


class TestLogPath:
    """Generated scripts log to SUPPORT_LOGS_PATH, falling back to TEMP."""

    @pytest.mark.parametrize(
        ("prefix", "generate"),
        [
            ("Install", lambda u: PowerShellScriptGenerator.generate_install_script(u, "u.msu")),
            ("Remove", PowerShellScriptGenerator.generate_remove_script),
        ],
    )
    def test_prefers_support_logs_path(self, update, prefix, generate):
        script = generate(update)

        machine_read = "[Environment]::GetEnvironmentVariable('SUPPORT_LOGS_PATH', 'Machine')"
        assert machine_read in script
        assert script.index(machine_read) < script.index("$env:TEMP")
        assert "New-Item -ItemType Directory" in script
        assert f'Join-Path $LogDir "{prefix}-KB5034441.log"' in script
        assert "Join-Path $env:TEMP" not in script
        assert script.index("$LogPath = ") < script.index("Start-Transcript")
