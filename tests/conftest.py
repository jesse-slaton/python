"""Make scripts/ and packagemanager-tui/ importable for the repo-level tests.

Also strip every inherited GIT_* variable for each test (#86), and never let a test
reach the PowerShell Gallery or the user's settings.
"""

import os
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "packagemanager-tui"):
    path = str(ROOT / sub)
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture(autouse=True)
def _no_inherited_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop GIT_* variables so no test can reach the real repository.

    Git exports GIT_DIR to hooks. A test that runs `git init` in a temporary
    folder with it set re-initializes the real repository as bare (#86).
    """
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _no_real_gallery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test an empty gallery: the TUI asks for it at the start."""

    async def nothing(script: str, **values: str) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr("powershell_gallery.PowerShellGallery.run_script", nothing)


@pytest.fixture(autouse=True)
def settings_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep the TUI's settings of every test in a folder of its own."""
    path = tmp_path / "config" / "settings.toml"
    monkeypatch.setattr("settings.settings_path", lambda: path)
    return path
