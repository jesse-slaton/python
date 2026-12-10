"""Tests for scripts/install-hooks.sh and scripts/check-hooks.sh.

Each test builds a throwaway repository in a temp directory holding a copy of the
repo's scripts/ and .githooks/, with git's global and system config pointed at
temp files (GIT_CONFIG_GLOBAL / GIT_CONFIG_NOSYSTEM), so the real user config
and the real clone are never read or changed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOOKS = ("pre-commit", "commit-msg", "pre-push")
MARKER = "# installed by scripts/install-hooks.sh"

# A chaining global hooks directory, modeled on a common dotfiles setup: each
# hook does its own work, then hands off to the repo's shared hooks directory.
CHAIN = """#!/bin/sh
repo_hooks="$(git rev-parse --git-common-dir)/hooks"
if [ -x "$repo_hooks/{name}" ]; then
  exec "$repo_hooks/{name}" "$@"
fi
exit 0
"""
CHAIN_PRE_PUSH = """#!/bin/sh
refs=$(cat)
repo_hooks="$(git rev-parse --git-common-dir)/hooks"
if [ -x "$repo_hooks/pre-push" ]; then
  printf '%s\\n' "$refs" | "$repo_hooks/pre-push" "$@"
  exit $?
fi
exit 0
"""
# Runs the repo hook but throws its verdict away: must be refused.
IGNORES_RESULT = """#!/bin/sh
"$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
exit 0
"""
NO_OP = "#!/bin/sh\nexit 0\n"
# Passes on only exit statuses >= 2. The repo hooks fail with 1, so this lets
# a failing repo hook through: must be refused.
SWALLOWS_RC1 = """#!/bin/sh
"$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
rc=$?
[ "$rc" -ge 2 ] && exit "$rc"
exit 0
"""
# Forwards only the first ref of a multi-ref push: must be refused.
PRE_PUSH_FIRST_REF_ONLY = """#!/bin/sh
IFS= read -r first
printf '%s\\n' "$first" | "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@"
"""
# Delegates only when the push includes main, so feature-branch pushes skip
# the repo checks: must be refused.
PRE_PUSH_MAIN_ONLY = """#!/bin/sh
refs=$(cat)
case "$refs" in
  *refs/heads/main*)
    printf '%s\\n' "$refs" | "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@"
    exit $?
    ;;
esac
exit 0
"""
# Runs the repo pre-push without git's ref list on stdin: must be refused.
PRE_PUSH_DROPS_STDIN = """#!/bin/sh
exec "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@" </dev/null
"""
# Runs the repo hook without git's arguments: must be refused.
DROPS_ARGS = """#!/bin/sh
exec "$(git rev-parse --git-common-dir)/hooks/{name}"
"""
# Looks for the repo hook in the per-worktree git dir instead of the common
# dir, so in a linked worktree it finds nothing and runs nothing: must be
# refused (only a probe run from a linked worktree can tell).
USES_GIT_DIR = """#!/bin/sh
r="$(git rev-parse --git-dir)/hooks/{name}"
[ -x "$r" ] && exec "$r" "$@"
exit 0
"""


def make_hooks_dir(root: Path, bodies: dict[str, str]) -> Path:
    """Create a hooks directory with the given executable hook bodies."""
    directory = root / "global-hooks"
    directory.mkdir()
    for name, body in bodies.items():
        hook = directory / name
        hook.write_text(body.format(name=name))
        hook.chmod(0o755)
    return directory


def chaining_bodies() -> dict[str, str]:
    """Hook bodies for a correctly delegating global hooks directory."""
    return {"pre-commit": CHAIN, "commit-msg": CHAIN, "pre-push": CHAIN_PRE_PUSH}


class InstallHooksTest(unittest.TestCase):
    """install-hooks.sh / check-hooks.sh against a throwaway repo."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        home = self.tmp / "home"
        home.mkdir()
        self.global_cfg = self.tmp / "gitconfig"
        self.global_cfg.write_text(
            "[user]\n\tname = t\n\temail = t@example.invalid\n[commit]\n\tgpgsign = false\n"
        )
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            HOME=str(home),
            GIT_CONFIG_GLOBAL=str(self.global_cfg),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
        )
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.assertEqual(self.git("init", "-q", "-b", "main").returncode, 0)
        shutil.copytree(REPO / "scripts", self.repo / "scripts")
        shutil.copytree(REPO / ".githooks", self.repo / ".githooks")

    def run_in_repo(self, *cmd: str) -> subprocess.CompletedProcess[str]:
        """Run CMD in the throwaway repo with the isolated environment."""
        return subprocess.run(  # noqa: S603 - test-controlled argv (git or bash + repo script)
            list(cmd), cwd=self.repo, env=self.env, capture_output=True, text=True, check=False
        )

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run git ARGS in the throwaway repo."""
        return self.run_in_repo("git", *args)

    def install(self) -> subprocess.CompletedProcess[str]:
        """Run scripts/install-hooks.sh."""
        return self.run_in_repo("bash", "scripts/install-hooks.sh")

    def check(self) -> subprocess.CompletedProcess[str]:
        """Run scripts/check-hooks.sh."""
        return self.run_in_repo("bash", "scripts/check-hooks.sh")

    def set_global_hookspath(self, bodies: dict[str, str], *, under_home: bool = False) -> None:
        """Point the (temp) global core.hooksPath at a new dir holding BODIES.

        With UNDER_HOME the dir is created in $HOME and configured as
        `~/global-hooks`, so the installer must expand the tilde itself.
        """
        directory = make_hooks_dir(Path(self.env["HOME"]) if under_home else self.tmp, bodies)
        value = "~/global-hooks" if under_home else str(directory)
        with self.global_cfg.open("a") as cfg:
            cfg.write(f"[core]\n\thooksPath = {value}\n")

    def shim_state(self) -> dict[str, str | None]:
        """The content of each hook in the shared hooks dir (None if absent)."""
        hooks = self.repo / ".git" / "hooks"
        return {h: (hooks / h).read_text() if (hooks / h).exists() else None for h in HOOKS}

    def assert_shims_installed(self) -> None:
        """Every shim exists in the shared hooks dir and carries the marker."""
        for hook, text in self.shim_state().items():
            self.assertIsNotNone(text, hook)
            self.assertIn(MARKER, text or "", hook)

    def test_unset_hookspath_installs_and_checks(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_shims_installed()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK: hook shims installed", result.stdout)

    def test_check_fails_before_install(self) -> None:
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing", result.stderr)

    def test_delegating_global_hookspath_is_accepted(self) -> None:
        self.set_global_hookspath(chaining_bodies())
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("delegates every repo hook", result.stdout)
        self.assert_shims_installed()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_delegating_global_hookspath_runs_repo_hooks_end_to_end(self) -> None:
        self.set_global_hookspath(chaining_bodies())
        self.assertEqual(self.install().returncode, 0)
        # Swap the worktree's hooks for stand-ins (pre-commit passes, commit-msg
        # rejects), then commit: the global hook -> shared shim -> .githooks
        # chain must run both and refuse the commit.
        stubs = {
            "pre-commit": "#!/bin/sh\necho 'repo pre-commit ran' >&2\nexit 0\n",
            "commit-msg": "#!/bin/sh\necho 'repo commit-msg ran' >&2\nexit 1\n",
        }
        for name, body in stubs.items():
            hook = self.repo / ".githooks" / name
            hook.write_text(body)
            hook.chmod(0o755)
        (self.repo / "f.txt").write_text("x\n")
        self.assertEqual(self.git("add", "f.txt").returncode, 0)
        result = self.git("commit", "-q", "-m", "test")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("repo pre-commit ran", result.stderr)
        self.assertIn("repo commit-msg ran", result.stderr)

    def test_non_delegating_global_hookspath_is_refused(self) -> None:
        cases = {
            "no-op hooks": dict.fromkeys(HOOKS, NO_OP),
            "ignores the repo hook's result": dict.fromkeys(HOOKS, IGNORES_RESULT),
            "pre-push missing": {"pre-commit": CHAIN, "commit-msg": CHAIN},
            "empty directory": {},
            "swallows exit status 1": dict.fromkeys(HOOKS, SWALLOWS_RC1),
            "pre-push forwards only the first ref": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_FIRST_REF_ONLY,
            },
            "pre-push delegates only for main": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_MAIN_ONLY,
            },
            "pre-push drops stdin": {**chaining_bodies(), "pre-push": PRE_PUSH_DROPS_STDIN},
            "commit-msg drops its argument": {**chaining_bodies(), "commit-msg": DROPS_ARGS},
            "looks in --git-dir, not --git-common-dir": dict.fromkeys(HOOKS, USES_GIT_DIR),
        }
        for label, bodies in cases.items():
            with self.subTest(label):
                self.setUp()
                self.set_global_hookspath(bodies)
                before = self.shim_state()
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("would bypass the shared hook shims", result.stderr)
                self.assertIn("Nothing was changed", result.stderr)
                self.assertEqual(self.shim_state(), before)
                result = self.check()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("would bypass the shared hook shims", result.stderr)

    def test_check_refuses_non_delegating_hookspath_after_install(self) -> None:
        self.assertEqual(self.install().returncode, 0)
        self.set_global_hookspath(dict.fromkeys(HOOKS, NO_OP))
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("would bypass the shared hook shims", result.stderr)

    def test_tilde_hookspath_is_expanded_and_accepted(self) -> None:
        self.set_global_hookspath(chaining_bodies(), under_home=True)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("core.hooksPath='~/global-hooks'", result.stdout)
        self.assertIn("delegates every repo hook", result.stdout)
        self.assert_shims_installed()

    def test_relative_hookspath_is_refused(self) -> None:
        self.assertEqual(self.git("config", "--local", "core.hooksPath", "my-hooks").returncode, 0)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("relative or empty value", result.stderr)
        self.assertEqual(self.shim_state(), dict.fromkeys(HOOKS))

    def test_legacy_local_githooks_is_migrated(self) -> None:
        self.assertEqual(self.git("config", "--local", "core.hooksPath", ".githooks").returncode, 0)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_shims_installed()
        self.assertEqual(self.git("config", "--local", "--get", "core.hooksPath").returncode, 1)

    def test_check_refuses_legacy_local_githooks(self) -> None:
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.git("config", "--local", "core.hooksPath", ".githooks").returncode, 0)
        self.assertNotEqual(self.check().returncode, 0)


if __name__ == "__main__":
    unittest.main()
