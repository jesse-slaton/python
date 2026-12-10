#!/usr/bin/env python3
"""PreToolUse (Edit|Write|MultiEdit|NotebookEdit): deny hand edits of CI locks.

The hash locks under .github/ci-requirements/ and .github/ci-tools/ are
generated; a hand edit either fails the lock-freshness check or, worse, pins
something the .in source never asked for. Fails open on any internal error.
"""

from __future__ import annotations

import os
import sys
from pathlib import PurePath

sys.path.insert(0, str(PurePath(__file__).parent))

from _hookio import deny, read_input, tool_input

LOCK_DIRS = {(".github", "ci-requirements"), (".github", "ci-tools")}
REASON = (
    "{path} is a generated CI hash lock; never edit it by hand. Edit the matching "
    ".in source under .github/ci-requirements/ (or advance EXCLUDE_NEWER in "
    "scripts/check-ci-locks-fresh.sh), then regenerate every lock with: "
    "bash scripts/check-ci-locks-fresh.sh --write (run it via the pinned uv, see "
    "DEVELOPMENT.md 'Updating CI tool pins')."
)


def is_ci_lock(path: str, cwd: str = "") -> bool:
    """True when PATH names <anything>/.github/ci-requirements|ci-tools/<x>.lock.

    PATH is resolved against CWD when relative and normalized (so `..` segments
    cannot hide a lock); the directory names and extension match case-insensitively
    (macOS default filesystems are case-insensitive).
    """
    path = path.replace("\\", "/")
    if cwd and not PurePath(path).is_absolute():
        path = str(PurePath(cwd) / path)
    parts = tuple(p.lower() for p in PurePath(os.path.normpath(path)).parts)
    if len(parts) < 3:  # noqa: PLR2004 - .github, dir, file
        return False
    return (parts[-3], parts[-2]) in LOCK_DIRS and parts[-1].endswith(".lock")


def main() -> int:
    """Deny the tool call when it targets a CI lock; otherwise do nothing."""
    data = read_input()
    if data is None:
        return 0
    args = tool_input(data)
    path = args.get("file_path") or args.get("notebook_path")
    cwd = data.get("cwd")
    if isinstance(path, str) and is_ci_lock(path, cwd if isinstance(cwd, str) else ""):
        deny(REASON.format(path=path))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
