"""Tests for the text of generated PowerShell scripts."""

from pathlib import Path

import pytest

from tanium_common.powershell import (
    in_comment,
    literal,
    log_setup,
    save_script,
    script_command,
    script_end,
)


@pytest.mark.parametrize("quote", ["'", "\u2018", "\u2019", "\u201a", "\u201b"])
def test_no_quote_ends_a_literal(quote: str) -> None:
    assert literal(f"a{quote}; injected") == f"'a{quote}{quote}; injected'"


def test_text_cannot_close_a_comment() -> None:
    assert "#>" not in in_comment("a #> b #> c")


def test_the_log_is_named_after_the_script() -> None:
    assert '"Install-KB1.log"' in log_setup("Install-KB1")
    assert '"Install-KB1.log"' in log_setup("Install-KB1", user=True)


def test_a_user_script_logs_to_the_users_folder() -> None:
    assert "SUPPORT_LOGS_PATH" in log_setup("Install-X")
    assert "SUPPORT_LOGS_PATH" not in log_setup("Install-X", user=True)


def test_scripts_have_a_byte_order_mark(tmp_path: Path) -> None:
    """Windows PowerShell reads a script without one in the local code page."""
    path = save_script("Write-Host '\u00e9'", tmp_path / "new" / "script.ps1")
    assert path.read_bytes().startswith(b"\xef\xbb\xbfWrite-Host")


def test_the_end_names_the_action_and_the_command_the_script() -> None:
    assert '"Install failed: $_" -ErrorAction Continue' in script_end("Install")
    expected = 'powershell.exe -ExecutionPolicy Bypass -File ".\\Install-X.ps1"'
    assert script_command("Install-X.ps1") == expected
