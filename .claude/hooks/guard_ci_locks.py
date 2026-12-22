#!/usr/bin/env python3
"""PreToolUse (native edit tools): deny hand edits of CI locks.

The hash locks under .github/ci-requirements/ and .github/ci-tools/ are
generated; a hand edit either fails the lock-freshness check or, worse, pins
something the .in source never asked for. Fails open on an internal error.

Every path (file or directory) is matched twice: lexically (normalized,
relative paths taken against the hook input `cwd`) and with its symlinks
resolved by os.path.realpath, so a symlink into a lock directory or onto a
lock file cannot hide one. A file path that EXISTS is also compared by
(st_dev, st_ino) with every current lock file (both lock directories are
listed at hook time), so a hard link to a lock (`ln lock-tools.lock
alias.lock`) is denied under any name. Only a positive match denies: a path
that does not exist yet cannot be a hard link, and a stat failure leaves the
other checks to decide.

EVERY path field present is checked (PATH_KEYS: `file_path`, `notebook_path`,
`path`, ..., and `output_dir` as a directory), not the first one set, so a
NotebookEdit with a harmless `file_path` and a lock in `notebook_path` is
denied in either order. A field that is not a non-empty string is skipped (it
names no file).
"""

from __future__ import annotations

import itertools
import os
import stat
import sys
from pathlib import Path, PurePath
from typing import Any

sys.path.insert(0, str(PurePath(__file__).parent))

from _hookio import deny, read_input, tool_input

LOCK_DIRS = {(".github", "ci-requirements"), (".github", "ci-tools")}
# A destination or output path may name a directory (move into it, write into
# it), so it is checked as a file AND as a directory (any write into a lock
# directory is denied).
DIRECTORY_SHAPED_KEYS = ("destination", "output_path", "target_file")
# Every field that may name a written file: each one present is checked (never
# only the first one set).
PATH_KEYS = (
    "path",
    "file_path",
    "file",
    "output_path",
    "source",
    "destination",
    "target_file",
    "notebook_path",
)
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
REASON_LOCK_DIR = (
    "Blocked: {path} is a generated CI hash lock directory; output written there "
    "could overwrite a lock. Choose another output directory."
)


def _parts(path: str, cwd: str) -> tuple[str, ...]:
    """Lowercased parts of PATH resolved against CWD when relative, normalized."""
    path = path.replace("\\", "/")
    if cwd and not PurePath(path).is_absolute():
        path = str(PurePath(cwd) / path)
    return tuple(p.lower() for p in PurePath(os.path.normpath(path)).parts)


def _resolved_parts(path: str, cwd: str) -> tuple[str, ...] | None:
    """Lowercased parts of PATH with every symlink resolved (os.path.realpath).

    A relative PATH is taken against CWD, else $CLAUDE_PROJECT_DIR, else the
    hook's own working directory (Claude Code runs hooks in the session cwd).
    realpath resolves the existing part of the path and keeps the rest, so a
    file that does not exist yet still resolves through its parent
    directories. None when the path cannot be resolved (a NUL byte).
    """
    path = path.replace("\\", "/")
    base = cwd or os.environ.get("CLAUDE_PROJECT_DIR", "")
    if base and not PurePath(path).is_absolute():
        path = str(PurePath(base) / path)
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return None
    return tuple(p.lower() for p in PurePath(real).parts)


def _all_parts(path: str, cwd: str) -> list[tuple[str, ...]]:
    """The lexical parts of PATH, then its symlink-resolved parts when they differ.

    Matching both means a symlink cannot hide a lock (`alias/lint.lock` where
    `alias` points at .github/ci-requirements, or a link whose target is a lock
    file), and a symlinked checkout (the lexical path) still matches.
    """
    lexical = _parts(path, cwd)
    resolved = _resolved_parts(path, cwd)
    return [lexical] if resolved in {None, lexical} else [lexical, resolved]


def _family(parts: tuple[str, ...]) -> str | None:
    """The lock family when PARTS end in .github/<lock dir>/<x>.lock, else None."""
    if len(parts) < 3:  # noqa: PLR2004 - .github, dir, file
        return None
    if (parts[-3], parts[-2]) in LOCK_DIRS and parts[-1].endswith(".lock"):
        return parts[-2]
    return None


def lock_family(path: str, cwd: str = "") -> str | None:
    """The lock directory ("ci-requirements" / "ci-tools") PATH names, else None.

    Matches <anything>/.github/ci-requirements|ci-tools/<x>.lock. PATH is resolved
    against CWD when relative and normalized (so `..` segments cannot hide a lock),
    then checked again with its symlinks resolved; the family comes from the
    first of those that matches. The directory names and extension match
    case-insensitively (macOS default filesystems are case-insensitive).
    """
    return next(filter(None, map(_family, _all_parts(path, cwd))), None)


def is_ci_lock(path: str, cwd: str = "") -> bool:
    """True when PATH (resolved against CWD) names a generated CI hash lock."""
    return lock_family(path, cwd) is not None


def _absolute(path: str, cwd: str) -> Path:
    """PATH taken against CWD, else $CLAUDE_PROJECT_DIR, else the process cwd."""
    path = path.replace("\\", "/")
    base = cwd or os.environ.get("CLAUDE_PROJECT_DIR", "")
    if base and not PurePath(path).is_absolute():
        path = str(PurePath(base) / path)
    return Path(path).absolute()


def _lock_roots(target: Path, cwd: str) -> set[Path]:
    """Directories that may hold this repo's .github lock directories.

    The checkout this hook lives in, $CLAUDE_PROJECT_DIR, and every ancestor of
    the hook input CWD and of TARGET (a link outside the repo still has a cwd
    inside it).
    """
    roots = {Path(__file__).resolve().parents[2]}
    starts = [os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd]
    for start in [*(Path(s).absolute() for s in starts if s), target.parent]:
        roots.update((start, *start.parents))
    return roots


def _lock_inodes(target: Path, cwd: str) -> dict[tuple[int, int], tuple[str, str]]:
    """(st_dev, st_ino) -> (lock family, lock path) for every current CI lock file.

    Each lock directory under each root (see _lock_roots) is listed at hook
    time (the set is small); a directory or file that cannot be read is skipped.
    """
    inodes: dict[tuple[int, int], tuple[str, str]] = {}
    for root in _lock_roots(target, cwd):
        for parent, family in LOCK_DIRS:
            try:
                entries = list(os.scandir(root / parent / family))
            except OSError:
                continue
            for entry in entries:
                if not entry.name.lower().endswith(".lock"):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                inodes[(st.st_dev, st.st_ino)] = (family, entry.path)
    return inodes


def hard_link_lock(path: str, cwd: str = "") -> tuple[str, str] | None:
    """(lock family, lock path) when existing file PATH is a hard link to a CI lock.

    A hard link shares the lock's inode, so writing it writes the lock whatever
    its name. PATH (taken against CWD like lock_family, symlinks followed) is
    compared by (st_dev, st_ino) with every lock file. Only a positive match
    counts: a path that does not exist (it cannot be a hard link yet), is not a
    regular file, or cannot be stat'ed gives None, and the other checks decide.
    """
    try:
        target = _absolute(path, cwd)
        st = target.stat()
        if not stat.S_ISREG(st.st_mode):
            return None
        return _lock_inodes(target, cwd).get((st.st_dev, st.st_ino))
    except (OSError, ValueError):
        return None


def in_lock_dir(path: str, cwd: str = "") -> bool:
    """True when directory PATH (lexical or symlink-resolved) is or is inside a lock dir."""
    return any(
        pair in LOCK_DIRS for parts in _all_parts(path, cwd) for pair in itertools.pairwise(parts)
    )


def path_fields(args: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(files, dirs) named by the PATH_KEYS fields and `output_dir` of ARGS.

    Directory-shaped fields go to dirs too, and `output_dir` to dirs only. A
    field that is not a non-empty string names no file and is skipped.
    """
    files: list[str] = []
    dirs: list[str] = []
    for key in PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value:
            files.append(value)
            if key in DIRECTORY_SHAPED_KEYS:
                dirs.append(value)
    value = args.get("output_dir")
    if isinstance(value, str) and value:
        dirs.append(value)
    return files, dirs


def check(data: dict[str, Any]) -> str | None:
    """Return a deny reason for the hook input DATA, or None to allow it."""
    args = tool_input(data)
    cwd = data.get("cwd")
    cwd = cwd if isinstance(cwd, str) else ""
    files, dirs = path_fields(args)
    for path in files:
        family = lock_family(path, cwd)
        if family:
            return (REASON_TOOLS if family == "ci-tools" else REASON_REQUIREMENTS).format(path=path)
        linked = hard_link_lock(path, cwd)
        if linked:
            family, lock = linked
            shown = f"{path} (a hard link to {lock}, so it is the same file)"
            return (REASON_TOOLS if family == "ci-tools" else REASON_REQUIREMENTS).format(
                path=shown
            )
    for path in dirs:
        if in_lock_dir(path, cwd):
            return REASON_LOCK_DIR.format(path=path)
    return None


def main() -> int:
    """Deny the tool call when it can write a CI lock; otherwise print nothing."""
    data = read_input()
    if data is None:
        return 0
    reason = check(data)
    if reason:
        deny(reason)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
