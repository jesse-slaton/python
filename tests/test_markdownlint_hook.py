"""Tests for the markdownlint-cli2 entry in .pre-commit-config.yaml.

Each test builds a throwaway repository holding the real pre-commit config and
markdownlint config, stages one Markdown file, and runs the framework's
markdownlint-cli2 hook over it.

These tests skip when pre-commit is not installed, which is always the case on
the CI Test legs. In CI the Lint job's `pre-commit run --all-files` step is what
covers the hook; these tests pin its entry, file filter and exclusions locally.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PRE_COMMIT_CONFIG = REPO / ".pre-commit-config.yaml"
MARKDOWNLINT_CONFIG = REPO / ".markdownlint-cli2.jsonc"

BROKEN = "# Broken\n\n## Section\ntext right after the heading\n"
CLEAN = "# Clean\n\n## Section\n\ntext after the heading\n"

# Names the hook must lint: other extension cases, and names that
# markdownlint-cli2 would read as a negation (!) or comment (#) if it were
# handed them as globs rather than literal paths.
LINTED_NAMES = [
    "BROKEN.MD",
    "broken.markdown",
    "BROKEN.MARKDOWN",
    "!x.md",
    "#x.md",
    "has space.md",
    "docs/env/real.md",
]
# Generated or vendored directories at the repository root are never linted.
EXCLUDED_NAMES = [
    ".venv/SKIP.MD",
    "venv/SKIP.md",
    "env/SKIP.md",
    "node_modules/pkg/SKIP.md",
    "pkg.egg-info/SKIP.md",
]


def _lint_env(tmp_path: Path) -> dict[str, str]:
    """Environment for pre-commit that a developer's shell cannot change."""
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = t\n\temail = t@example.invalid\n", encoding="utf-8")
    drop = {"SKIP", "BASH_ENV", "ENV"}
    env = {
        k: v
        for k, v in os.environ.items()
        if not (k.startswith(("GIT_", "PRE_COMMIT_")) or k in drop)
    }
    # The hook environment (Node) is cached under the pre-commit home; keep the
    # developer's location so the test does not download it again.
    if "PRE_COMMIT_HOME" in os.environ:
        env["PRE_COMMIT_HOME"] = os.environ["PRE_COMMIT_HOME"]
    env.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1")
    return env


def _git(repo: Path, env: dict[str, str], *args: str) -> None:
    git = shutil.which("git") or "/usr/bin/git"
    result = subprocess.run(  # noqa: S603 - test-controlled argv
        [git, *args], cwd=repo, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _lint(tmp_path: Path, name: str, content: str) -> subprocess.CompletedProcess[str]:
    """Stage NAME with CONTENT in a throwaway repo and run the markdownlint hook."""
    pre_commit = shutil.which("pre-commit") or ""
    if not pre_commit:
        pytest.skip("pre-commit is not installed")
    env = _lint_env(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy2(PRE_COMMIT_CONFIG, repo / ".pre-commit-config.yaml")
    shutil.copy2(MARKDOWNLINT_CONFIG, repo / ".markdownlint-cli2.jsonc")
    _git(repo, env, "init", "-q", "-b", "main")
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _git(repo, env, "add", "-f", "--", name)
    return subprocess.run(  # noqa: S603 - test-controlled argv
        [pre_commit, "run", "markdownlint-cli2", "--all-files"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("name", LINTED_NAMES)
def test_broken_markdown_is_blocked(tmp_path: Path, name: str) -> None:
    result = _lint(tmp_path, name, BROKEN)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "MD022" in output, output


@pytest.mark.parametrize("name", LINTED_NAMES)
def test_clean_markdown_passes(tmp_path: Path, name: str) -> None:
    result = _lint(tmp_path, name, CLEAN)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", EXCLUDED_NAMES)
def test_generated_directories_at_the_root_are_excluded(tmp_path: Path, name: str) -> None:
    result = _lint(tmp_path, name, BROKEN)
    assert result.returncode == 0, result.stdout + result.stderr
