"""Make scripts/ and packagemanager-tui/ importable for the repo-level tests."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "packagemanager-tui"):
    path = str(ROOT / sub)
    if path not in sys.path:
        sys.path.insert(0, path)
