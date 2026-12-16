"""Tests that run git never touch the repository named by an inherited GIT_DIR (#86)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which("git") or "/usr/bin/git"


def _clean_env(tmp_path: Path) -> dict[str, str]:
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = t\n\temail = t@example.invalid\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1")
    return env


def _git(repo: Path, env: dict[str, str], *args: str) -> str:
    result = subprocess.run(  # noqa: S603 - test-controlled argv
        [GIT, *args], cwd=repo, env=env, capture_output=True, text=True, check=True
    )
    return result.stdout


def test_inherited_git_dir_does_not_reach_the_real_repository(tmp_path: Path) -> None:
    env = _clean_env(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    _git(victim, env, "init", "-q", "-b", "main")
    (victim / "kept.txt").write_text("kept\n", encoding="utf-8")
    _git(victim, env, "add", "kept.txt")
    _git(victim, env, "commit", "-q", "-m", "x")
    # A test that runs git init and git add in a temporary folder, as
    # tests/test_check_chars.py does, run the way the pre-push hook runs it.
    inner_env = dict(env, GIT_DIR=str(victim / ".git"))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "tests/test_check_chars.py::test_cli_exit_codes_and_output",
        ],
        cwd=ROOT,
        env=inner_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(victim, env, "config", "--get", "core.bare").strip() == "false"
    assert _git(victim, env, "status", "--porcelain") == ""
