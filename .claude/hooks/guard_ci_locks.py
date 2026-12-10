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
REASON_REQUIREMENTS = (
    "{path} is a generated CI hash lock; never edit it by hand. Edit the matching "
    ".in source under .github/ci-requirements/ (or advance EXCLUDE_NEWER in "
    "scripts/check-ci-locks-fresh.sh), then regenerate every lock with: "
    "bash scripts/check-ci-locks-fresh.sh --write (run it via the pinned uv, see "
    "DEVELOPMENT.md 'Updating CI tool pins')."
)
REASON_TOOLS = (
    "{path} is a generated CI hash lock; never edit it by hand. It has no .in source: "
    "its source is the pinned uv version in the regeneration recipe in the lock's own "
    "header comment (an `echo 'uv==X' | uv pip compile --generate-hashes ... -o "
    ".github/ci-tools/lock-tools.lock` command, then re-add the header block). Follow "
    "that header comment; see DEVELOPMENT.md 'Updating CI tool pins'."
)


def lock_family(path: str, cwd: str = "") -> str | None:
    """The lock directory ("ci-requirements" / "ci-tools") PATH names, else None.

    Matches <anything>/.github/ci-requirements|ci-tools/<x>.lock. PATH is resolved
    against CWD when relative and normalized (so `..` segments cannot hide a lock),
    and the family comes from that same resolved path; the directory names and
    extension match case-insensitively (macOS default filesystems are
    case-insensitive).
    """
    path = path.replace("\\", "/")
    if cwd and not PurePath(path).is_absolute():
        path = str(PurePath(cwd) / path)
    parts = tuple(p.lower() for p in PurePath(os.path.normpath(path)).parts)
    if len(parts) < 3:  # noqa: PLR2004 - .github, dir, file
        return None
    if (parts[-3], parts[-2]) in LOCK_DIRS and parts[-1].endswith(".lock"):
        return parts[-2]
    return None


def is_ci_lock(path: str, cwd: str = "") -> bool:
    """True when PATH (resolved against CWD) names a generated CI hash lock."""
    return lock_family(path, cwd) is not None


def main() -> int:
    """Deny the tool call when it targets a CI lock; otherwise do nothing."""
    data = read_input()
    if data is None:
        return 0
    args = tool_input(data)
    path = args.get("file_path") or args.get("notebook_path")
    cwd = data.get("cwd")
    family = (
        lock_family(path, cwd if isinstance(cwd, str) else "") if isinstance(path, str) else None
    )
    if family:
        reason = REASON_TOOLS if family == "ci-tools" else REASON_REQUIREMENTS
        deny(reason.format(path=path))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
