"""Make scripts/ and packagemanager-tui/ importable for the repo-level tests.

Also strip every inherited GIT_* variable for each test (#86).
"""

import os
import sys
from pathlib import Path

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
