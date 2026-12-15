"""Tests for scripts/install-hooks.sh and scripts/check-hooks.sh.

Each test builds a throwaway repository in a temp directory holding a copy of the
repo's scripts/ and .githooks/, with git's global and system config pointed at
temp files (GIT_CONFIG_GLOBAL / GIT_CONFIG_NOSYSTEM), so the real user config
and the real clone are never read or changed.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import tempfile
import time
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
# Turns 127 (command not found, as `set -e` propagates it) into a pass:
# must be refused.
IGNORES_127 = """#!/bin/sh
"$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
rc=$?
[ "$rc" -eq 127 ] && exit 0
exit "$rc"
"""
# Passes through only the statuses 0, 1 and 3 and turns any other failure
# (2, 127, 128, ...) into a pass: must be refused.
ONLY_0_1_3 = """#!/bin/sh
"$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
rc=$?
case "$rc" in 0|1|3) exit "$rc" ;; esac
exit 0
"""
# Hands off, but turns one specific failing status into success.
MAPS_STATUS_TO_0 = """#!/bin/sh
"$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
rc=$?
[ "$rc" -eq {status} ] && exit 0
exit "$rc"
"""
# Git hands pre-commit and commit-msg an EMPTY stdin. Hands off only when stdin
# is empty (as it is in real git): must be accepted.
HANDS_OFF_ON_EMPTY_STDIN = """#!/bin/sh
n=$(wc -c | tr -d ' ')
[ "$n" -eq 0 ] || exit 0
exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
"""
# Skips the hand-off when stdin is empty, so in real git it never runs the
# repo hook: must be refused.
SKIPS_ON_EMPTY_STDIN = """#!/bin/sh
n=$(wc -c | tr -d ' ')
[ "$n" -eq 0 ] && exit 0
exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
"""
# Feeds the repo hook a line git never sent it: must be refused.
INJECTS_STDIN = """#!/bin/sh
echo injected | "$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
"""
# Maps every failing status to 1. Git only tells zero from non-zero, so this
# is a correct hand-off: must be accepted.
MAPS_FAILURE_TO_1 = """#!/bin/sh
"$(git rev-parse --git-common-dir)/hooks/{name}" "$@" || exit 1
exit 0
"""
MAPS_FAILURE_TO_1_PRE_PUSH = """#!/bin/sh
refs=$(cat)
printf '%s\\n' "$refs" | "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@" || exit 1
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
# Delegates only when some ref is new (all-zero remote sha), so the common
# push, updating an existing branch, skips the repo checks: must be refused.
PRE_PUSH_NEW_REFS_ONLY = """#!/bin/sh
refs=$(cat)
printf '%s\\n' "$refs" | grep -q ' 0000000000000000000000000000000000000000$' || exit 0
printf '%s\\n' "$refs" | "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@"
"""
# Delegates only for pushes of at most two refs: must be refused.
PRE_PUSH_TWO_REFS_MAX = """#!/bin/sh
refs=$(cat)
n=$(printf '%s\\n' "$refs" | wc -l)
if [ "$n" -le 2 ]; then
  printf '%s\\n' "$refs" | "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@"
  exit $?
fi
exit 0
"""
# Skips the repo checks for pushes to the remote named origin: must be refused.
PRE_PUSH_SKIPS_ORIGIN = """#!/bin/sh
[ "$1" = origin ] && exit 0
exec "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@"
"""
# Appends a blank line to git's ref list, so the repo hook does not see git's
# exact input: must be refused.
PRE_PUSH_APPENDS_BLANK_LINE = """#!/bin/sh
{{ cat; echo; }} | "$(git rev-parse --git-common-dir)/hooks/pre-push" "$@"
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
# Hands off only when git's message path ends in COMMIT_EDITMSG (as it always
# does in real git, relative in the main worktree and absolute in a linked
# one): must be accepted. A probe that passes an unrelated path is wrong.
HANDS_OFF_ON_COMMIT_EDITMSG = """#!/bin/sh
case "$1" in
  *COMMIT_EDITMSG) exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@" ;;
esac
exit 0
"""
# Skips the hand-off when git's message path ends in COMMIT_EDITMSG, which is
# every real commit: must be refused.
SKIPS_ON_COMMIT_EDITMSG = """#!/bin/sh
case "$1" in
  *COMMIT_EDITMSG) exit 0 ;;
esac
exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
"""
# Hands off only when the message path is absolute, so the main worktree's
# relative `.git/COMMIT_EDITMSG` skips the repo hook: must be refused.
HANDS_OFF_ONLY_ON_ABSOLUTE_PATH = """#!/bin/sh
case "$1" in
  /*) exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@" ;;
esac
exit 0
"""
# Hands off only from a linked worktree (its git dir is under worktrees/), so a
# commit or push from the main clone, the common case, skips the repo hook:
# must be refused (only a probe run from the main worktree can tell).
HANDS_OFF_ONLY_IN_LINKED_WORKTREE = """#!/bin/sh
case "$(git rev-parse --git-dir)" in
  */worktrees/*) exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@" ;;
esac
exit 0
"""
# The converse: hands off only from the main worktree, so a linked worktree
# skips the repo hook: must be refused.
HANDS_OFF_ONLY_IN_MAIN_WORKTREE = """#!/bin/sh
case "$(git rev-parse --git-dir)" in
  */worktrees/*) exit 0 ;;
esac
exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@"
"""
# Looks the repo hook up by two different routes depending on the worktree
# kind, but hands off in both: must be accepted.
HANDS_OFF_IN_BOTH_WORKTREE_KINDS = """#!/bin/sh
case "$(git rev-parse --git-dir)" in
  */worktrees/*) exec "$(git rev-parse --git-common-dir)/hooks/{name}" "$@" ;;
  *) exec "$(git rev-parse --git-dir)/hooks/{name}" "$@" ;;
esac
"""
# Saves the shared hooks path, changes to /tmp, then hands off: the repo hook
# would run from the wrong directory, so it must be refused.
CHANGES_DIRECTORY = """#!/bin/sh
repo_hooks="$(cd "$(git rev-parse --git-common-dir)" && pwd -P)/hooks"
cd /tmp || exit 1
exec "$repo_hooks/{name}" "$@"
"""
# Steps into a subdirectory and back before handing off: the repo hook runs
# from the right directory, so it must be accepted.
CD_AWAY_AND_BACK = """#!/bin/sh
repo_hooks="$(git rev-parse --git-common-dir)/hooks"
here="$(pwd -P)"
cd "$(git rev-parse --git-dir)" || exit 1
cd "$here" || exit 1
exec "$repo_hooks/{name}" "$@"
"""


# A gortex-managed post-* hook, shaped like what `gortex githook install`
# writes: a marked block inside an ordinary hook file, which gortex keeps
# alongside any other content. Its `gortex` is a stub on PATH that records the
# call, so no real gortex daemon is ever contacted.
GORTEX_POST_HOOKS = ("post-commit", "post-merge", "post-checkout")
GORTEX_BLOCK = """# >>> gortex githook (managed block) >>>
gortex_hook_run() {{ gortex "$@" >/dev/null 2>&1 || true; }}
gortex_hook_run index --changed
# <<< gortex githook (managed block) <<<
"""
GORTEX_STUB = """#!/bin/sh
printf '%s\\n' "$*" >>"$GORTEX_STUB_LOG"
exit 0
"""
# Modeled on a common dotfiles global hooks directory: each hook sources one
# shared tail that execs the repo's hook of the same name (never itself).
CHAIN_TAIL = """#!/bin/sh
hook_name=$(basename "$0")
repo_hooks="$(git rev-parse --git-common-dir 2>/dev/null)/hooks"
if [ -x "$repo_hooks/$hook_name" ] && [ "$(cd "$repo_hooks" && pwd -P)" != "$(cd "$(dirname "$0")" && pwd -P)" ]; then
  exec "$repo_hooks/$hook_name" "$@"
fi
exit 0
"""
SOURCES_TAIL = """#!/bin/sh
. "$HOME/.config/git/hooks/_chain.sh"
"""
# The pre-push of that setup reads the ref list once and replays it.
REPLAYS_PRE_PUSH = """#!/bin/sh
refs=$(cat)
hook_name=pre-push
repo_hooks="$(git rev-parse --git-common-dir 2>/dev/null)/hooks"
if [ -x "$repo_hooks/$hook_name" ]; then
  printf '%s\\n' "$refs" | "$repo_hooks/$hook_name" "$@"
  exit $?
fi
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

    def test_install_leaves_worktree_clean(self) -> None:
        # A clean clone must stay clean: the installer must not chmod the sourced
        # library scripts/lib-hookspath.sh (tracked 100644), and it must still
        # make every entry point executable. Commit the baseline in the
        # throwaway repo so git reports any mode change, then strip the
        # executable bit from every file the installer chmods.
        self.assertEqual(self.git("config", "--local", "core.fileMode", "true").returncode, 0)
        lib = self.repo / "scripts" / "lib-hookspath.sh"
        lib.chmod(0o644)
        self.assertEqual(self.git("add", "scripts", ".githooks").returncode, 0)
        committed = self.git("commit", "-q", "-m", "chore: baseline")
        self.assertEqual(committed.returncode, 0, committed.stderr)
        executables = [self.repo / ".githooks" / name for name in HOOKS] + [
            self.repo / "scripts" / name
            for name in (
                "install-hooks.sh",
                "check-hooks.sh",
                "check-ci-locks-fresh.sh",
                "pre-push-gate.sh",
            )
        ]
        for path in executables:
            self.assertTrue(os.access(path, os.X_OK), f"{path} should start executable")
            path.chmod(0o644)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in executables:
            self.assertTrue(os.access(path, os.X_OK), f"install did not make {path} executable")
        after = self.git("status", "--porcelain")
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(after.stdout, "", after.stdout + after.stderr)
        self.assertEqual(lib.stat().st_mode & 0o777, 0o644)
        indexed = self.git("ls-files", "-s", "scripts/lib-hookspath.sh")
        self.assertEqual(indexed.returncode, 0, indexed.stderr)
        self.assertTrue(indexed.stdout.startswith("100644 "), indexed.stdout)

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

    def test_hooks_that_hand_off_correctly_in_real_git_are_accepted(self) -> None:
        cases = {
            "pre-commit and commit-msg hand off only on empty stdin": {
                **chaining_bodies(),
                "pre-commit": HANDS_OFF_ON_EMPTY_STDIN,
                "commit-msg": HANDS_OFF_ON_EMPTY_STDIN,
            },
            "commit-msg hands off only when its argument ends in COMMIT_EDITMSG": {
                **chaining_bodies(),
                "commit-msg": HANDS_OFF_ON_COMMIT_EDITMSG,
            },
            "hands off from both the main and a linked worktree": dict.fromkeys(
                HOOKS, HANDS_OFF_IN_BOTH_WORKTREE_KINDS
            ),
            "steps into another directory and back before handing off": dict.fromkeys(
                HOOKS, CD_AWAY_AND_BACK
            ),
            "maps every failing status to 1": {
                "pre-commit": MAPS_FAILURE_TO_1,
                "commit-msg": MAPS_FAILURE_TO_1,
                "pre-push": MAPS_FAILURE_TO_1_PRE_PUSH,
            },
        }
        for label, bodies in cases.items():
            with self.subTest(label):
                self.setUp()
                self.set_global_hookspath(bodies)
                result = self.install()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("delegates every repo hook", result.stdout)

    def test_probe_survives_a_quote_and_space_in_tmpdir(self) -> None:
        # The sentinel is generated shell text with the sandbox path inside
        # single quotes; a quote in TMPDIR must not corrupt it.
        tmpdir = self.tmp / "it's a tmp dir"
        tmpdir.mkdir()
        self.env["TMPDIR"] = str(tmpdir)
        self.set_global_hookspath(chaining_bodies())
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("delegates every repo hook", result.stdout)
        self.assertEqual(list(tmpdir.glob("hookspath-probe.*")), [])

    def test_probe_refuses_a_newline_in_tmpdir(self) -> None:
        tmpdir = self.tmp / "new\nline"
        tmpdir.mkdir()
        self.env["TMPDIR"] = str(tmpdir)
        self.set_global_hookspath(chaining_bodies())
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TMPDIR", result.stderr)
        self.assertIn("newline", result.stderr)
        self.assertEqual(list(tmpdir.glob("hookspath-probe.*")), [])

    def delegates(self, directory: Path, hook: str) -> subprocess.CompletedProcess[str]:
        """Run the probe on DIRECTORY for the single HOOK (no installer around it)."""
        script = 'source scripts/lib-hookspath.sh && hookspath_delegates "$1" "$2"'
        return self.run_in_repo("bash", "-c", script, "probe", str(directory), hook)

    def test_pre_commit_without_arguments_is_probed_and_accepted(self) -> None:
        # A hook git runs with no arguments never has `out` written by the
        # sentinel's loop body; the loop's redirect still creates the (empty)
        # file, and the probe compares it with an empty `want`. Pin both.
        directory = make_hooks_dir(self.tmp, chaining_bodies())
        result = self.delegates(directory, "pre-commit")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Empty-vs-empty is a real comparison: an argument injected into a
        # no-argument hook makes `out` differ from the empty `want`.
        injects = CHAIN.replace('"$@"', '"$@" injected')
        (directory / "pre-commit").write_text(injects.format(name="pre-commit"))
        result = self.delegates(directory, "pre-commit")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different arguments or input", result.stderr)

    def test_install_prints_the_accepted_note_once(self) -> None:
        self.set_global_hookspath(chaining_bodies())
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("delegates every repo hook"), 1, result.stdout)
        # check-hooks.sh on its own still reports the acceptance.
        self.assertIn("delegates every repo hook", self.check().stdout)

    def hanging_pre_commit(self) -> Path:
        """Set a global hooksPath whose pre-commit hangs; return its child-PID file."""
        pid_file = self.tmp / "hang.pid"
        bodies = chaining_bodies()
        # Ignores TERM, so the watchdog must escalate to KILL.
        bodies["pre-commit"] = (
            f"#!/bin/sh\ntrap '' TERM\nsleep 600 &\necho $! >'{pid_file}'\n"
            "while :; do sleep 1; done\n"
        )
        self.set_global_hookspath(bodies)
        self.addCleanup(self.kill_pid_in, pid_file)
        return pid_file

    @staticmethod
    def kill_pid_in(pid_file: Path) -> None:
        """Best-effort: kill the PID recorded in PID_FILE (cleanup after a RED run)."""
        with contextlib.suppress(OSError, ValueError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)

    def assert_dead(self, pid_file: Path) -> None:
        """The process recorded in PID_FILE is gone (within a short grace period)."""
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail(f"probe hook child {pid} still running")

    def sandboxes(self) -> list[Path]:
        """Probe sandboxes left in the test's private TMPDIR."""
        return list(Path(self.env["TMPDIR"]).glob("hookspath-probe.*"))

    def assert_no_sandbox(self) -> None:
        """No probe sandbox remains (the probe's own trap may finish just after
        the installer itself has exited, so allow a short grace period)."""
        deadline = time.monotonic() + 5
        while self.sandboxes() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.sandboxes(), [])

    def use_private_tmpdir(self) -> None:
        """Point TMPDIR at an empty dir so leaked probe sandboxes can be seen."""
        tmpdir = self.tmp / "tmpdir"
        tmpdir.mkdir()
        self.env["TMPDIR"] = str(tmpdir)

    def run_install_bounded(self, limit: float) -> tuple[int, str]:
        """Run install-hooks.sh, failing the test (never hanging) past LIMIT seconds.

        Output goes to files, not pipes, so a hook child the probe failed to
        stop cannot keep the read side open; on timeout the installer's whole
        session is killed. Returns (exit status, stderr).
        """
        out_path, err_path = self.tmp / "install.out", self.tmp / "install.err"
        with out_path.open("w") as out, err_path.open("w") as err:
            proc = subprocess.Popen(
                ["bash", "scripts/install-hooks.sh"],  # noqa: S607 - bash from PATH, as git runs it
                cwd=self.repo,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
            try:
                returncode = proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                self.fail(f"install-hooks.sh did not return within {limit}s")
        return returncode, err_path.read_text()

    def test_hanging_global_hook_is_refused_after_the_timeout(self) -> None:
        pid_file = self.hanging_pre_commit()
        self.use_private_tmpdir()
        self.env["HOOKS_PROBE_TIMEOUT"] = "2"
        started = time.monotonic()
        returncode, stderr = self.run_install_bounded(30)
        self.assertLess(time.monotonic() - started, 30)
        self.assertNotEqual(returncode, 0)
        self.assertIn("did not finish within 2s", stderr)
        self.assertIn("Nothing was changed", stderr)
        # bash's own job report for the killed hook is noise, not a reason.
        self.assertNotIn("Killed", stderr)
        self.assertNotIn("Terminated", stderr)
        self.assertEqual(self.shim_state(), dict.fromkeys(HOOKS))
        self.assert_dead(pid_file)
        self.assert_no_sandbox()

    def test_invalid_probe_timeout_is_refused(self) -> None:
        self.set_global_hookspath(chaining_bodies())
        for value in ("soon", "0", "010", "3601", "99999999999999999999"):
            with self.subTest(value):
                self.env["HOOKS_PROBE_TIMEOUT"] = value
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    f"HOOKS_PROBE_TIMEOUT='{value}' is not a whole number of seconds"
                    " from 1 to 3600",
                    result.stderr,
                )
                self.assertNotIn("did not finish within", result.stderr)
                self.assertEqual(self.shim_state(), dict.fromkeys(HOOKS))

    def test_probe_timeout_at_the_cap_is_accepted(self) -> None:
        self.set_global_hookspath(chaining_bodies())
        self.env["HOOKS_PROBE_TIMEOUT"] = "3600"
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_interrupted_probe_removes_its_sandbox(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig.name):
                self.setUp()
                pid_file = self.hanging_pre_commit()
                self.use_private_tmpdir()
                # A shell cannot trap a signal it inherited as ignored, and a
                # test run started in the background inherits SIGINT ignored;
                # a real Ctrl-C at a terminal never is, so restore the default.
                proc = subprocess.Popen(
                    ["bash", "scripts/install-hooks.sh"],  # noqa: S607 - bash from PATH
                    cwd=self.repo,
                    env=self.env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),  # noqa: PLW1509 - only resets one signal
                )
                try:
                    deadline = time.monotonic() + 30
                    while not pid_file.exists() and time.monotonic() < deadline:
                        time.sleep(0.1)
                    self.assertTrue(pid_file.exists(), "the probe never reached the hook")
                    self.assertEqual(len(self.sandboxes()), 1)
                    # Like Ctrl-C or a TERM to the job: the whole process group.
                    os.killpg(proc.pid, sig)
                    proc.wait(timeout=30)
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                self.assert_no_sandbox()
                self.assert_dead(pid_file)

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
            "swallows exit status 127": dict.fromkeys(HOOKS, IGNORES_127),
            "passes through only 0, 1 and 3": dict.fromkeys(HOOKS, ONLY_0_1_3),
            "passes status 126 through as 0": dict.fromkeys(
                HOOKS, MAPS_STATUS_TO_0.replace("{status}", "126")
            ),
            "passes status 130 through as 0": dict.fromkeys(
                HOOKS, MAPS_STATUS_TO_0.replace("{status}", "130")
            ),
            "passes status 143 through as 0": dict.fromkeys(
                HOOKS, MAPS_STATUS_TO_0.replace("{status}", "143")
            ),
            "passes status 255 through as 0": dict.fromkeys(
                HOOKS, MAPS_STATUS_TO_0.replace("{status}", "255")
            ),
            "pre-push forwards only the first ref": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_FIRST_REF_ONLY,
            },
            "pre-push delegates only for main": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_MAIN_ONLY,
            },
            "pre-push drops stdin": {**chaining_bodies(), "pre-push": PRE_PUSH_DROPS_STDIN},
            "pre-push appends a blank line": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_APPENDS_BLANK_LINE,
            },
            "pre-push delegates only for new refs": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_NEW_REFS_ONLY,
            },
            "pre-push delegates only for two refs or fewer": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_TWO_REFS_MAX,
            },
            "pre-push skips the remote named origin": {
                **chaining_bodies(),
                "pre-push": PRE_PUSH_SKIPS_ORIGIN,
            },
            "pre-commit skips the hand-off on empty stdin": {
                **chaining_bodies(),
                "pre-commit": SKIPS_ON_EMPTY_STDIN,
            },
            "commit-msg feeds the repo hook input git never sent": {
                **chaining_bodies(),
                "commit-msg": INJECTS_STDIN,
            },
            "commit-msg skips the hand-off on a COMMIT_EDITMSG path": {
                **chaining_bodies(),
                "commit-msg": SKIPS_ON_COMMIT_EDITMSG,
            },
            "commit-msg hands off only for an absolute message path": {
                **chaining_bodies(),
                "commit-msg": HANDS_OFF_ONLY_ON_ABSOLUTE_PATH,
            },
            "commit-msg drops its argument": {**chaining_bodies(), "commit-msg": DROPS_ARGS},
            "pre-commit hands off only from a linked worktree": {
                **chaining_bodies(),
                "pre-commit": HANDS_OFF_ONLY_IN_LINKED_WORKTREE,
            },
            "pre-push hands off only from a linked worktree": {
                **chaining_bodies(),
                "pre-push": HANDS_OFF_ONLY_IN_LINKED_WORKTREE,
            },
            "commit-msg hands off only from a linked worktree": {
                **chaining_bodies(),
                "commit-msg": HANDS_OFF_ONLY_IN_LINKED_WORKTREE,
            },
            "pre-commit hands off only from the main worktree": {
                **chaining_bodies(),
                "pre-commit": HANDS_OFF_ONLY_IN_MAIN_WORKTREE,
            },
            "pre-push hands off only from the main worktree": {
                **chaining_bodies(),
                "pre-push": HANDS_OFF_ONLY_IN_MAIN_WORKTREE,
            },
            "looks in --git-dir, not --git-common-dir": dict.fromkeys(HOOKS, USES_GIT_DIR),
            "changes directory before handing off": dict.fromkeys(HOOKS, CHANGES_DIRECTORY),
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

    def test_hook_that_changes_directory_is_refused_with_a_clear_reason(self) -> None:
        self.set_global_hookspath(dict.fromkeys(HOOKS, CHANGES_DIRECTORY))
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("changed directory", result.stderr)
        self.assertIn("pre-commit", result.stderr)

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

    def install_gortex_stub(self) -> Path:
        """Put a recording `gortex` stub first on PATH; return its call log."""
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "gortex"
        stub.write_text(GORTEX_STUB)
        stub.chmod(0o755)
        log = self.tmp / "gortex-calls.log"
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{self.env['PATH']}"
        self.env["GORTEX_STUB_LOG"] = str(log)
        return log

    def test_gortex_post_hooks_in_the_shared_dir_survive_install(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        seeded: dict[str, bytes] = {}
        for name in GORTEX_POST_HOOKS:
            body = f"#!/bin/sh\n# the user's own {name} work\n" + GORTEX_BLOCK.format()
            (hooks / name).write_text(body)
            (hooks / name).chmod(0o755)
            seeded[name] = body.encode()
        for _ in range(2):  # a first install and a re-run
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_shims_installed()
            for name, want in seeded.items():
                self.assertEqual((hooks / name).read_bytes(), want, name)
        self.assertEqual(self.check().returncode, 0)

    def test_chaining_global_dir_with_gortex_post_hooks_is_accepted(self) -> None:
        calls = self.install_gortex_stub()
        directory = Path(self.env["HOME"]) / ".config" / "git" / "hooks"
        directory.mkdir(parents=True)
        bodies = {
            "_chain.sh": CHAIN_TAIL,
            "pre-commit": SOURCES_TAIL,
            "commit-msg": SOURCES_TAIL,
            "pre-push": REPLAYS_PRE_PUSH,
            # gortex added its block to the global post-* hooks, above the tail.
            **{
                name: SOURCES_TAIL.replace("\n.", "\n" + GORTEX_BLOCK.format() + ".", 1)
                for name in GORTEX_POST_HOOKS
            },
        }
        for name, body in bodies.items():
            (directory / name).write_text(body)
            (directory / name).chmod(0o644 if name == "_chain.sh" else 0o755)
        with self.global_cfg.open("a") as cfg:
            cfg.write("[core]\n\thooksPath = ~/.config/git/hooks\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("delegates every repo hook", result.stdout)
        self.assert_shims_installed()
        # The probe exercises only the three repo hooks, never gortex's.
        self.assertFalse(calls.exists(), "the probe ran a gortex post-* hook")
        # End to end: a commit runs the repo hooks AND gortex's post-commit.
        for name in ("pre-commit", "commit-msg"):
            hook = self.repo / ".githooks" / name
            hook.write_text(f"#!/bin/sh\necho 'repo {name} ran' >&2\n")
            hook.chmod(0o755)
        (self.repo / "f.txt").write_text("x\n")
        self.assertEqual(self.git("add", "f.txt").returncode, 0)
        result = self.git("commit", "-q", "-m", "test: x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("repo pre-commit ran", result.stderr)
        self.assertIn("repo commit-msg ran", result.stderr)
        self.assertEqual(calls.read_text(), "index --changed\n")


if __name__ == "__main__":
    unittest.main()
