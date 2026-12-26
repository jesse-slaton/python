#!/usr/bin/env python3
"""The test shards: which pytest suites run together in one CI job.

`SHARDS` is the only list. `nox -s tests` runs all of them, or the ones named after
`--`, and `ci.yml` starts one job for each shard and Python version from the matrix
that this script prints. A project folder or a test file that is in no shard stops both.

    python3 scripts/ci_shards.py    # check the list, then print the matrix as JSON

Standard library only: CI runs it before anything is installed.
"""

import json
import re
import subprocess  # nosec B404  # fixed argv, no shell
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent

# The declared floor (the root requires-python) and the newest stable release with broad
# wheel support.
PYTHONS = ("3.12", "3.14")

# Same as python_files in the root pyproject.toml.
TEST_FILE = re.compile(r"test_.*\.py|.*_test\.py")
# The folders that pytest does not look into on its own (norecursedirs).
SKIPPED_FOLDER = re.compile(r"\..*|.*\.egg|build|dist|venv|node_modules|_darcs|CVS|\{arch\}")


class Shard(NamedTuple):
    """The suites of one CI job."""

    # Folders with a pyproject.toml. Each is one pytest run, with its coverage floor.
    projects: tuple[str, ...] = ()
    # Files of the repository's own tests/, all in one pytest run without coverage.
    files: tuple[str, ...] = ()
    # Processes of each project's run (pytest-xdist). The files always run in one: the TUI
    # and hook tests have time limits, and the slowest are single long tests.
    workers: int = 1


SHARDS = {
    "winget-packager": Shard(projects=("winget-packager",), workers=4),
    # The Package Manager TUI has no pyproject.toml; its tests are in tests/.
    "tui": Shard(
        files=(
            "tests/test_glyphs.py",
            "tests/test_package_manager.py",
            "tests/test_powershell_gallery.py",
            "tests/test_settings.py",
            "tests/test_tui_actions.py",
            "tests/test_tui_cli.py",
            "tests/test_tui_columns.py",
            "tests/test_tui_settings.py",
            "tests/test_tui_shortcuts.py",
            "tests/test_tui_sources.py",
            "tests/test_tui_theme.py",
            "tests/test_updater.py",
            "tests/test_widgets.py",
        ),
    ),
    # The small projects, and the tests of the scripts, hooks and workflows.
    "other": Shard(
        projects=("m365-apps-packager", "tanium-common", "update-catalog-fetcher"),
        files=(
            "tests/test_check_chars.py",
            "tests/test_check_docs_site.py",
            "tests/test_ci_shards.py",
            "tests/test_claude_hooks.py",
            "tests/test_docs_reference.py",
            "tests/test_git_env_isolation.py",
            "tests/test_grammar_hook.py",
            "tests/test_install_hooks.py",
            "tests/test_markdownlint_hook.py",
        ),
        workers=4,
    ),
}


def _listed(root: Path) -> list[PurePosixPath]:
    """Return the files git tracks, and new ones it does not ignore."""
    listing = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [PurePosixPath(name) for name in listing.split("\0") if name and (root / name).exists()]


def problems(root: Path = ROOT, shards: Mapping[str, Shard] = SHARDS) -> list[str]:
    """Return what is wrong with the shards, one line for each problem.

    Every project folder and every test file outside of them must be in exactly one shard.
    A test file in a project must be where pytest finds it.
    """
    listed = _listed(root)
    projects = {str(p.parent) for p in listed if p.name == "pyproject.toml" and len(p.parts) > 1}
    tests = [p for p in listed if TEST_FILE.fullmatch(p.name)]
    files = {str(p) for p in tests if not projects & {str(parent) for parent in p.parents}}
    used = Counter(name for shard in shards.values() for name in (*shard.projects, *shard.files))
    found = [f"{name}: in no shard" for name in sorted((projects | files) - used.keys())]
    found += [
        f"{p}: in a folder that pytest skips"
        for p in tests
        if str(p) not in files and any(map(SKIPPED_FOLDER.fullmatch, p.parts[:-1]))
    ]
    found += [f"{name}: in {count} shards" for name, count in sorted(used.items()) if count > 1]
    for title, shard in shards.items():
        if not (shard.projects or shard.files):
            found.append(f"{title}: an empty shard")
        found += [f"{p}: not a project folder" for p in shard.projects if p not in projects]
        found += [f"{f}: not a test file" for f in shard.files if f not in files]
    return found if shards else ["there are no shards"]


def runs(names: Iterable[str] = ()) -> list[tuple[str, list[str]]]:
    """Return the pytest runs of the named shards, or of all, as (folder, arguments).

    Raises:
        ValueError: If a name is not a shard.
    """
    names = list(names) or list(SHARDS)
    if unknown := [name for name in names if name not in SHARDS]:
        msg = f"no such shard: {', '.join(map(repr, unknown))} (there are {', '.join(SHARDS)})"
        raise ValueError(msg)
    found: list[tuple[str, list[str]]] = []
    for shard in (SHARDS[name] for name in names):
        parallel = ["-n", str(shard.workers)] if shard.workers > 1 else []
        found += [(project, parallel) for project in shard.projects]
        if shard.files:
            # Coverage is not meaningful for these tests, so clear the root addopts.
            found.append((".", [*shard.files, "-o", "addopts="]))
    return found


def main() -> int:
    """Print the matrix for ci.yml, or the problems and exit 1."""
    if found := problems():
        print("scripts/ci_shards.py: fix SHARDS:", *found, sep="\n  ", file=sys.stderr)
        return 1
    print(json.dumps({"python-version": PYTHONS, "shard": list(SHARDS)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
