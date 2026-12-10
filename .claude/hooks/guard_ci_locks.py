#!/usr/bin/env python3
"""PreToolUse (native edit tools + Gortex edit/refactor): deny hand edits of CI locks.

The hash locks under .github/ci-requirements/ and .github/ci-tools/ are
generated; a hand edit either fails the lock-freshness check or, worse, pins
something the .in source never asked for. Fails open on an internal error, but
a Gortex write whose target cannot be determined fails CLOSED (see below).

Every path (file or directory) is matched twice: lexically (normalized,
relative paths taken against the hook input `cwd`) and with its symlinks
resolved by os.path.realpath, so a symlink into a lock directory or onto a
lock file cannot hide one. A file path that EXISTS is also compared by
(st_dev, st_ino) with every current lock file (both lock directories are
listed at hook time), so a hard link to a lock (`ln lock-tools.lock
alias.lock`) is denied under any name. Only a positive match denies: a path
that does not exist yet cannot be a hard link, and a stat failure leaves the
other checks to decide.

Native tools: EVERY path field present is checked (PATH_KEYS: `file_path`,
`notebook_path`, `path`, ...), not the first one set, so a NotebookEdit with a
harmless `file_path` and a lock in `notebook_path` is denied in either order.
A field that is not a non-empty string is skipped (it names no file).

Every Gortex call is also scanned the same way (args, `target`, `options` and
each `changes[]` / `edits[]` item): a stray path field that names a lock or a
lock directory denies, on top of the per-operation fields below.

Gortex tools (`mcp__gortex__{edit,refactor}` and the plugin prefix
`mcp__plugin_gortex_gortex__`), per `operation` (facade-v1 schemas):

* `dry_run: true` on any operation writes nothing and is allowed.
* edit `file` / `write`: `target.file`; refactor `apply_code_action` /
  `fix_all`: `target.file`. A missing or non-string file fails closed.
* edit `batch`: every `changes[]` item; `edit_file` / `delete_file` check
  `path`, `move_file` checks `source` and `destination` (the destination also
  as a directory: it may name one to move into), `edit_symbol` checks the file
  in `id`. A missing path, an `id` that names no file (missing, empty, not a
  string, no `::`, or an empty file part), a non-object item or an unknown
  `op` fails closed. A call with no `changes` is a transaction status query (no write).
* edit `symbol` / `scaffold`, refactor `rename` / `delete` / `inline`: the
  file in `target.symbol` (`<repo>/<repo-relative path>::<name>`). A lock file
  holds no symbols, so these cannot write one: a missing id is allowed (Gortex
  rejects it), and a rename's edits to OTHER files are symbol references,
  never lock content. A present `target.symbol` that names no file (empty,
  not a string, no `::`, or an empty file part) fails closed.
* refactor `move`: the symbol's file and `destination` (also as a
  directory); a missing `destination` fails closed (it is the file written).
* edit `docs` (`options.output_path`) and `export_graph`
  (`options.output_path` / `options.output_dir`), `wiki` (`options.output_dir`)
  and `skill` (`options.output_dir`): inline output when unset; a file target
  is checked as a path (an `output_path` also as a directory), a directory is
  denied when it is or is inside a lock directory (the file names it writes
  there are Gortex's choice).
* edit `apply_overlay` writes unsaved overlay buffers for files the input does
  not name, so it fails closed. Any unknown `operation` fails closed. A
  missing `operation` on edit with a string `target.file` is treated as
  `file` (Gortex infers it from that selector); any other missing
  `operation` fails closed.

Legacy Gortex write tools (`edit_file`, `write_file`, `edit_symbol`,
`batch_edit`, `apply_code_action`, `export_graph`, `generate_docs`,
`generate_wiki`, `generate_skill`, `move_symbol`, `scaffold`,
`inline_symbol`, `safe_delete_symbol`, both prefixes): their schemas are not
all confirmed, so every likely path field is checked: `path`, `file_path`,
`file`, `source`, `destination`, `output_path`, `target_file` as files
(`destination`, `output_path` and `target_file` also as directories, since
each may name one), `output_dir` as a directory, `id` as a
symbol id (the file before `::`; `scaffold`, `inline_symbol` and
`safe_delete_symbol` write that file), and the same fields in each `edits[]`
/ `changes[]` item. A call with no recognized field, a non-string field, an
`id` with no file part (no `::`, or nothing before it), or an item with
no path fails CLOSED. An `edits` /
`changes` given as a JSON-encoded string is decoded first (a decode failure
fails closed), and a `batch_edit` with only a `transaction_id` is a status
query and is allowed (`export_graph`
and the `generate_*` tools with no output field return inline and are
allowed). `move_symbol` needs both `id` and `target_file`, and the three
symbol-id tools need `id`: a missing one fails closed. `dry_run` is not
honored for them.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import stat
import sys
from pathlib import Path, PurePath
from typing import Any

sys.path.insert(0, str(PurePath(__file__).parent))

from _hookio import deny, read_input, tool_input

LOCK_DIRS = {(".github", "ci-requirements"), (".github", "ci-tools")}
LEGACY_TOOLS = (
    "edit_file",
    "write_file",
    "edit_symbol",
    "batch_edit",
    "apply_code_action",
    "export_graph",
    "generate_docs",
    "generate_wiki",
    "generate_skill",
    "move_symbol",
    "scaffold",
    "inline_symbol",
    "safe_delete_symbol",
)
# Legacy tools that return their output inline when no output field is set.
INLINE_OK_TOOLS = {"export_graph", "generate_docs", "generate_wiki", "generate_skill"}
# Legacy tools whose write target is in these fields: a missing one fails closed.
LEGACY_REQUIRED = {
    "move_symbol": ("id", "target_file"),
    "scaffold": ("id",),
    "inline_symbol": ("id",),
    "safe_delete_symbol": ("id",),
}
GORTEX_TOOL = re.compile(
    rf"mcp__(?:plugin_gortex_)?gortex__(edit|refactor|{'|'.join(LEGACY_TOOLS)})"
)
# Legacy tools: fields that may name a written file, and batch item lists.
LEGACY_FILE_KEYS = (
    "path",
    "file_path",
    "file",
    "output_path",
    "source",
    "destination",
    "target_file",
)
LEGACY_LIST_KEYS = ("edits", "changes")
# The only fields a facade `edit` with no operation may carry for the guard to
# infer operation `file` (the facade-v1 `file` request shape, plus `content`,
# which a write-shaped call may send). An allowlist, not a blocklist: any other
# field (changes, edits, destination, files, targets, a future one) could make
# Gortex pick another operation, so it keeps the call failing closed.
FILE_INFERENCE_KEYS = frozenset(
    ("target", "match", "replacement", "content", "dry_run", "guard", "options", "view")
)
# A destination or output path may name a directory (move into it, write into
# it), so it is checked as a file AND as a directory (any write into a lock
# directory is denied).
DIRECTORY_SHAPED_KEYS = ("destination", "output_path", "target_file")
# Every field that may name a written file, on any tool: each one present is
# checked (never only the first one set), on native and Gortex inputs alike.
# `notebook_path` is checked wherever it appears but never counts as a legacy
# Gortex tool's write target: such a call with no other path field still
# fails closed.
PATH_KEYS = (*LEGACY_FILE_KEYS, "notebook_path")
# Sub-objects of a Gortex input scanned for stray path fields too.
NESTED_KEYS = ("target", "options")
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
REASON_UNKNOWN = (
    "Blocked: this Gortex {tool} call ({what}) writes to disk, and the guard cannot tell "
    "from its input which files it writes, so it could hit a generated CI hash lock under "
    ".github/ci-requirements/ or .github/ci-tools/. Name the target file explicitly "
    "(edit operation file/write/batch with every path set), or pass dry_run: true to preview."
)
# Legacy tools do not honor dry_run here, so their denial names the missing
# or unreadable field instead of suggesting a preview.
REASON_UNKNOWN_LEGACY = (
    "Blocked: this Gortex {tool} call ({what}) writes to disk, and the guard cannot tell "
    "from its input which files it writes, so it could hit a generated CI hash lock under "
    ".github/ci-requirements/ or .github/ci-tools/. Supply the missing or malformed field "
    "named above as a non-empty path (for move_symbol both `id` and `target_file`). A "
    "dry_run flag does not help: this guard does not trust it on legacy tools."
)
REASON_LOCK_DIR = (
    "Blocked: {path} is a generated CI hash lock directory; Gortex output written there "
    "could overwrite a lock. Choose another output directory."
)


class Unknown(Exception):  # noqa: N818 - a signal, not an error condition
    """The write target of a Gortex call cannot be determined."""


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


def _str(value: object, what: str) -> str:
    """VALUE when it is a non-empty string, else raise Unknown(WHAT)."""
    if isinstance(value, str) and value:
        return value
    raise Unknown(what)


def _get(obj: object, key: str) -> object:
    """obj[key] when OBJ is a dict, else None."""
    return obj.get(key) if isinstance(obj, dict) else None


def symbol_file(symbol: object) -> list[str]:
    """The file part of a Gortex symbol id (`repo/path::name`), as a path list.

    Empty when SYMBOL is not a string, has no `::`, or has an empty file part
    (`::name`): no file can be told, and every caller fails closed on that.
    """
    if isinstance(symbol, str) and "::" in symbol:
        path = symbol.split("::", 1)[0]
        return [path] if path else []
    return []


def symbol_target(symbol: object, what: str) -> list[str]:
    """The file a facade symbol operation writes, from its `target.symbol`.

    A missing symbol writes nothing (Gortex rejects the call), so it gives no
    file; a present one that names no file (see symbol_file) raises Unknown.
    """
    if symbol is None:
        return []
    files = symbol_file(symbol)
    if not files:
        raise Unknown(f"{what} with target.symbol {symbol!r}, which names no file")
    return files


def batch_targets(changes: object, dirs: list[str]) -> list[str]:
    """Every path an edit `batch` writes; raise Unknown when one cannot be told.

    A `move_file` destination is also added to DIRS: it may name a directory
    (move into it), so it is checked both as a file and as a directory.
    """
    if changes is None:
        return []  # status query: options.transaction_id only
    if not isinstance(changes, list):
        raise Unknown("batch changes is not a list")
    paths: list[str] = []
    for item in changes:
        op = _get(item, "op")
        if not isinstance(op, str):
            raise Unknown(f"batch change with op {op!r}")
        if op in {"edit_file", "delete_file"}:
            paths.append(_str(_get(item, "path"), f"batch {op} without a path"))
        elif op == "move_file":
            paths.append(_str(_get(item, "source"), "batch move_file without a source"))
            paths.append(_str(_get(item, "destination"), "batch move_file without a destination"))
            dirs.append(paths[-1])
        elif op == "edit_symbol":
            files = symbol_file(_get(item, "id"))
            if not files:
                raise Unknown("batch edit_symbol without an id that names a file")
            paths.extend(files)
        else:
            raise Unknown(f"batch change with op {op!r}")
    return paths


def legacy_fields(obj: object, files: list[str], dirs: list[str]) -> bool:
    """Collect the path fields of a legacy Gortex input OBJ; True when one was found.

    A present field that is not a non-empty string raises Unknown.
    """
    found = False
    for key in LEGACY_FILE_KEYS:
        if _get(obj, key) is not None:
            files.append(_str(_get(obj, key), f"non-string {key}"))
            if key in DIRECTORY_SHAPED_KEYS:
                dirs.append(files[-1])
            found = True
    if _get(obj, "output_dir") is not None:
        dirs.append(_str(_get(obj, "output_dir"), "non-string output_dir"))
        found = True
    if _get(obj, "id") is not None:
        symbol = symbol_file(_get(obj, "id"))
        if not symbol:
            raise Unknown("id without a file part")
        files.extend(symbol)
        found = True
    return found


def legacy_targets(tool: str, args: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(file paths, directories) a legacy Gortex write TOOL can write; fails closed.

    The legacy schemas are not all confirmed, so every likely path field is
    checked and a call with none recognized raises Unknown (except the
    INLINE_OK_TOOLS, which then return inline). dry_run is not trusted here.
    """
    files: list[str] = []
    dirs: list[str] = []
    for key in LEGACY_REQUIRED.get(tool, ()):
        if args.get(key) is None:
            raise Unknown(f"{tool} without {key}")
    found = legacy_fields(args, files, dirs)
    for key in LEGACY_LIST_KEYS:
        items = args.get(key)
        if items is None:
            continue
        if isinstance(items, str):
            # batch_edit accepts `edits` as a JSON-encoded string.
            try:
                items = json.loads(items)
            except (ValueError, RecursionError):
                raise Unknown(f"{key} is not valid JSON") from None
        if not isinstance(items, list) or not items:
            raise Unknown(f"{key} is not a non-empty list")
        for item in items:
            if not legacy_fields(item, files, dirs):
                raise Unknown(f"{key} item without a path")
        found = True
    if not found and tool == "batch_edit" and args.get("transaction_id") is not None:
        return files, dirs  # a transaction status query: nothing is written
    if not found and tool not in INLINE_OK_TOOLS:
        raise Unknown(f"{tool} without a recognized path field")
    return files, dirs


def gortex_targets(tool: str, args: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(file paths, directories) a Gortex TOOL call can write; raise Unknown if unsure."""
    if tool in LEGACY_TOOLS:
        return legacy_targets(tool, args)
    return facade_targets(tool, args)


def facade_operation(tool: str, args: dict[str, Any]) -> str:
    """The facade `operation` of ARGS; raise Unknown when it is missing or not a string.

    Gortex infers operation `file` from a target.file selector when the
    operation is omitted (facade-v1), so an `edit` with no operation and a
    string target.file is a file edit. Only that shape was verified live, so
    the inference needs the `operation` key ABSENT (not empty or null), a
    target whose ONLY selector is a string `file`, and no field outside
    FILE_INFERENCE_KEYS; anything else fails closed. No other selector is
    inferred.
    """
    target = args.get("target")
    if (
        tool == "edit"
        and "operation" not in args
        and isinstance(target, dict)
        and set(target) == {"file"}
        and isinstance(target["file"], str)
        and set(args) <= FILE_INFERENCE_KEYS
    ):
        return "file"
    op = args.get("operation")
    if not isinstance(op, str):
        raise Unknown(f"operation {op!r}")
    return op


def facade_targets(tool: str, args: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(file paths, directories) a facade-v1 `edit` / `refactor` call can write."""
    if args.get("dry_run") is True:
        return [], []
    op = facade_operation(tool, args)
    target = args.get("target")
    options = args.get("options")
    files: list[str] = []
    dirs: list[str] = []
    if tool == "edit" and op in {"file", "write"}:
        files.append(_str(_get(target, "file"), f"{op} without target.file"))
    elif tool == "edit" and op == "batch":
        files.extend(batch_targets(args.get("changes"), dirs))
    elif (tool == "edit" and op in {"symbol", "scaffold"}) or (
        tool == "refactor" and op in {"rename", "delete", "inline"}
    ):
        files.extend(symbol_target(_get(target, "symbol"), op))
    elif tool == "refactor" and op == "move":
        files.extend(symbol_target(_get(target, "symbol"), op))
        files.append(_str(args.get("destination"), "move without destination"))
        dirs.append(files[-1])
    elif tool == "refactor" and op in {"apply_code_action", "fix_all"}:
        files.append(_str(_get(target, "file"), f"{op} without target.file"))
    elif tool == "edit" and op in {"docs", "export_graph", "wiki", "skill"}:
        out_path = _get(options, "output_path")
        out_dir = _get(options, "output_dir")
        if op == "wiki" and out_dir is None:
            out_dir = "wiki"
        if out_path is not None:
            files.append(_str(out_path, f"{op} with a non-string output_path"))
            dirs.append(files[-1])
        if out_dir is not None:
            dirs.append(_str(out_dir, f"{op} with a non-string output_dir"))
    else:
        raise Unknown(f"operation {op!r}")
    return files, dirs


def path_fields(obj: object, files: list[str], dirs: list[str]) -> None:
    """Add every PATH_KEYS field of OBJ that is a non-empty string to FILES.

    Directory-shaped fields go to DIRS too, and `output_dir` to DIRS only. A
    field that is not a non-empty string names no file and is skipped.
    """
    for key in PATH_KEYS:
        value = _get(obj, key)
        if isinstance(value, str) and value:
            files.append(value)
            if key in DIRECTORY_SHAPED_KEYS:
                dirs.append(value)
    value = _get(obj, "output_dir")
    if isinstance(value, str) and value:
        dirs.append(value)


def stray_paths(args: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(files, dirs) named by any path field anywhere in a Gortex input ARGS.

    ARGS itself, its `target` and `options`, and each item of `changes` /
    `edits` (a list; a JSON string is left to the per-tool rules). Checked on
    top of the per-operation fields, so a field the operation does not name
    cannot carry a lock past the guard.
    """
    files: list[str] = []
    dirs: list[str] = []
    objects: list[object] = [args, *(args.get(k) for k in NESTED_KEYS)]
    for key in LEGACY_LIST_KEYS:
        items = args.get(key)
        if isinstance(items, list):
            objects.extend(items)
    for obj in objects:
        path_fields(obj, files, dirs)
    return files, dirs


def check(data: dict[str, Any]) -> str | None:
    """Return a deny reason for the hook input DATA, or None to allow it."""
    args = tool_input(data)
    cwd = data.get("cwd")
    cwd = cwd if isinstance(cwd, str) else ""
    name = data.get("tool_name")
    match = GORTEX_TOOL.fullmatch(name) if isinstance(name, str) else None
    if match:
        try:
            files, dirs = gortex_targets(match.group(1), args)
        except Unknown as exc:
            reason = REASON_UNKNOWN_LEGACY if match.group(1) in LEGACY_TOOLS else REASON_UNKNOWN
            return reason.format(tool=match.group(1), what=exc)
        # A facade dry run writes nothing; legacy tools do not honor dry_run.
        if match.group(1) in LEGACY_TOOLS or args.get("dry_run") is not True:
            more_files, more_dirs = stray_paths(args)
            files, dirs = [*files, *more_files], [*dirs, *more_dirs]
    else:
        files, dirs = [], []
        path_fields(args, files, dirs)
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
