"""Tests for the Claude Code project hooks in .claude/hooks/.

Each hook is run as Claude Code runs it: a subprocess with the hook input JSON
on stdin. A PreToolUse deny is exit 0 plus a hookSpecificOutput JSON object on
stdout.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
HOOKS = REPO / ".claude" / "hooks"


def run_hook(
    name: str, payload: object, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run hook script NAME with PAYLOAD (JSON-encoded unless a str) on stdin."""
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter + a repo hook script
        [sys.executable, str(HOOKS / name)],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


class HookTestCase(unittest.TestCase):
    """Shared assertion for PreToolUse decisions."""

    def decision(self, result: subprocess.CompletedProcess[str]) -> str | None:
        """The PreToolUse permissionDecision in the hook's stdout, if any."""
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout.strip():
            return None
        spec: dict[str, Any] = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(spec["hookEventName"], "PreToolUse")
        self.assertTrue(spec["permissionDecisionReason"])
        return str(spec["permissionDecision"])


class SettingsTest(unittest.TestCase):
    def test_settings_has_no_permissions_and_wires_every_hook(self) -> None:
        data = json.loads((REPO / ".claude" / "settings.json").read_text())
        self.assertNotIn("permissions", data)
        text = json.dumps(data)
        for script in ("guard_ci_locks.py", "guard_git_bypass.py"):
            self.assertIn(script, text)
            self.assertTrue((HOOKS / script).is_file(), script)


class GuardCiLocksTest(HookTestCase):
    """guard_ci_locks.py (PreToolUse Edit|Write|MultiEdit|NotebookEdit)."""

    def test_ci_lock_edit_denied(self) -> None:
        for path in (
            "/abs/repo/.github/ci-requirements/lint.lock",
            "/abs/repo/.github/ci-tools/lock-tools.lock",
            ".github/ci-requirements/test.lock",
        ):
            with self.subTest(path):
                payload = {"tool_name": "Edit", "tool_input": {"file_path": path}}
                result = run_hook("guard_ci_locks.py", payload)
                self.assertEqual(self.decision(result), "deny")

    def test_reason_matches_lock_family(self) -> None:
        req = run_hook(
            "guard_ci_locks.py",
            {"tool_input": {"file_path": "/r/.github/ci-requirements/lint.lock"}},
        )
        self.assertEqual(self.decision(req), "deny")
        self.assertIn("Edit the matching .in", req.stdout)
        self.assertIn("check-ci-locks-fresh.sh --write", req.stdout)
        tools = run_hook(
            "guard_ci_locks.py",
            {"tool_input": {"file_path": "/r/.github/ci-tools/lock-tools.lock"}},
        )
        self.assertEqual(self.decision(tools), "deny")
        self.assertIn("header comment", tools.stdout)
        self.assertIn("uv pip compile", tools.stdout)
        self.assertNotIn("Edit the matching .in", tools.stdout)

    def test_reason_family_uses_cwd_resolved_path(self) -> None:
        # CP-75-R2e: a relative path is resolved against cwd before the family is picked.
        cases = (
            ("lock-tools.lock", "/r/.github/ci-tools", "header comment"),
            ("lint.lock", "/r/.github/ci-requirements", "Edit the matching .in"),
            ("../ci-requirements/lint.lock", "/r/.github/ci-tools", "Edit the matching .in"),
            ("../ci-tools/lock-tools.lock", "/r/.github/ci-requirements", "header comment"),
        )
        for path, cwd, expected in cases:
            with self.subTest(path=path, cwd=cwd):
                payload = {"tool_input": {"file_path": path}, "cwd": cwd}
                result = run_hook("guard_ci_locks.py", payload)
                self.assertEqual(self.decision(result), "deny")
                self.assertIn(expected, result.stdout)

    def test_normalized_case_and_notebook_denied(self) -> None:
        cases = (
            ("NotebookEdit", "notebook_path", "/r/.github/ci-requirements/lint.lock", None),
            ("Edit", "file_path", "/r/.github/ci-requirements/../ci-requirements/lint.lock", None),
            ("Edit", "file_path", "/r/scripts/../.github/ci-tools/lock-tools.lock", None),
            ("Edit", "file_path", "/r/.GitHub/CI-Requirements/lint.LOCK", None),
            ("Edit", "file_path", "../.github/ci-tools/x.lock", "/r/sub"),
            ("Edit", "file_path", "x.lock", "/r/.github/ci-requirements"),
        )
        for tool, key, path, cwd in cases:
            with self.subTest(path):
                payload: dict[str, Any] = {"tool_name": tool, "tool_input": {key: path}}
                if cwd:
                    payload["cwd"] = cwd
                self.assertEqual(self.decision(run_hook("guard_ci_locks.py", payload)), "deny")

    def test_dotdot_out_of_lock_dir_allowed(self) -> None:
        payload = {"tool_input": {"file_path": "/r/.github/ci-requirements/../x.lock"}}
        self.assertIsNone(self.decision(run_hook("guard_ci_locks.py", payload)))

    def test_other_edits_allowed(self) -> None:
        for path in (
            "/abs/repo/.github/ci-requirements/lint.in",
            "/abs/repo/.github/workflows/ci.yml",
            "/abs/repo/uv.lock",
            "/abs/repo/other/ci-requirements/x.lock",
            "/abs/repo/scripts/check-ci-locks-fresh.sh",
        ):
            with self.subTest(path):
                payload = {"tool_name": "Write", "tool_input": {"file_path": path, "content": "x"}}
                self.assertIsNone(self.decision(run_hook("guard_ci_locks.py", payload)))

    def test_fails_open(self) -> None:
        for payload in ("not json", "[]", {"tool_input": "oops"}, {}):
            with self.subTest(payload=payload):
                self.assertIsNone(self.decision(run_hook("guard_ci_locks.py", payload)))


DENIED = [
    "git commit --no-verify -m x",
    "git commit -n -m x",
    "git commit -nm x",
    "git commit -am x -n",
    "git commit -sn",
    "git -C /tmp/r commit --no-verify",
    "echo ok && git commit -n",
    "FOO=1 git commit -n",
    "git push --no-verify origin HEAD",
    "git push origin HEAD --no-verify",
    "git config core.hooksPath /tmp/h",
    "git config --global core.hooksPath ~/h",
    "git config --local core.hooksPath .githooks",
    "git config --unset core.hooksPath",
    "git config --global --unset-all core.hookspath",
    "git config set core.hooksPath x",
    "git config unset --global core.hooksPath",
    "git -c core.hooksPath=/dev/null commit -m x",
    "/usr/bin/git commit -n",
    "git commit \\\n  --no-verify -m x",
    "git commit -m x \\\n-n",
    "git push \\\n --no-verify origin HEAD",
    "git commit --no-veri -m x",
    "git commit --no-verif -m x",
    "git push --no-v origin HEAD",
    "git push --no-veri origin HEAD",
    "git push --no-verif origin HEAD",
    "git --config-env=core.hooksPath=HOOKS commit -m x",
    "git --config-env core.hooksPath=HOOKS commit -m x",
    "git -c core.hooksPath= commit -m x",
    "git -c Core.HooksPath=/dev/null commit -m x",
    "git -c core.hookspath commit -m x",
    "git config core.hooksPath ''",
    'git config --global core.hooksPath ""',
    "git config --system core.hooksPath /x",
    "git config --worktree core.hooksPath /x",
    "git config --local core.hooksPath ''",
    # CP-75-1: section-wide and editor-based removal, subcommand syntax, case.
    "git config --global --remove-section core",
    "git config --remove-section core",
    "git config --remove-section CORE",
    "git config --global --rename-section core corex",
    "git config --rename-section Core other",
    "git config --edit",
    "git config --global --edit",
    "git config -e",
    "git config --global -e",
    "git config remove-section core",
    "git config remove-section --global Core",
    "git config rename-section core x",
    "git config edit",
    "git config edit --global",
    "git config unset CORE.HOOKSPATH",
    "git config --replace-all core.hookspath /z",
    "git config --remove-sec core",
    "git config core.HOOKSPATH /x",
    "git config Core.HooksPath /x",
    "git -c core.HOOKSPATH=/x commit -m x",
    "git -c Core.HooksPath=/x commit -m x",
    # CP-75-2: command-scoped config through the environment.
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git commit -m x",
    "GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_KEY_1=CORE.HOOKSPATH git commit",
    "GIT_CONFIG_KEY_7=core.hookspath git push origin HEAD",
    "GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/x'\" git commit -m x",
    "GIT_CONFIG_PARAMETERS=\"'CORE.HOOKSPATH'=''\" git commit -m x",
    "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git commit",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x; git commit",
    "export GIT_CONFIG_KEY_0=core.hooksPath && git commit -m x",
    "export GIT_CONFIG_PARAMETERS=\"'core.hookspath'='/x'\"; git commit -m x",
    # CP-75-3: attached -c<name>=<value> and --config-env.
    "git -ccore.hooksPath=/tmp commit -m x",
    "git -cCore.HooksPath=/tmp commit -m x",
    "git --config-env=CORE.HOOKSPATH=HOOKS commit -m x",
    # CP-75-R2 (a): a regex unset can drop the whole core section; denied for any regex.
    "git config --unset-regexp '^core\\.'",
    "git config --unset-regexp '^user\\.'",
    "git config --unset-r x",
    # CP-75-R2 (b): env options no longer stop the check (hookspath text rule).
    "env -i GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git commit",
    "env --ignore-environment GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath git commit",
    "env -u X GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git commit",
    "env -C /tmp GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/x'\" git commit -m x",
    "declare -x GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/x'\"; git commit -m x",
    "declare -x GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/x'\"",
    "git config core.hoo''ksPath /x",
    "git config core.hooks\\Path /x",
    "git config core.hoo$'k'sPath /x",
    "git config foo#x core.hooksPath /x",
    "printf '[core]\\n\\thooksPath = /x\\n' >> .git/config",
    "sh -c 'git config core.hooksPath /x'",
    "git config --get core.hooksPath; git config core.hooksPath /x",
    # Newly denied by the CP-75-R2 text rule (previously allowed; named false positives).
    'git commit -m "core.hooksPath --no-verify"',
    "export GIT_CONFIG_KEY_0=core.hooksPath",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=core.hooksPath git commit",
    "git config --get core.hooksPath 2>/dev/null",
    # (b) for commit/push: wrapper options before git, and `#` inside a word.
    "env -i git commit -n -m x",
    "env -u HOME git push --no-verify origin HEAD",
    "sudo -u me git commit --no-verify -m x",
    "sudo -u gitbot git commit -n -m x",
    "env git_x=1 git commit -n -m x",
    "nice -n 5 git commit -n -m x",
    "timeout 60 git commit -n -m x",
    "git commit -m fix#1 -n",
    # Shell comments are scanned too (fail toward deny; named false positive).
    "git commit -m x # --no-verify",
    # CP-75-R2 (c): git accepts any unambiguous long-option prefix.
    "git config --edi",
    "git config --ed",
    "git config --global --edi",
    "git config -ze",
    "git config --re core x",
    "git config --ren core x",
    "git config --rem core",
    "git config --rep core.x /z",
    "git config --unset-a core.x",
    "git config --un core.x",
    # CP-75-R2 (d): renaming another section INTO core is a write of core.
    "git config --rename-section foo core",
    "git config --rename-section foo CORE",
    "git config --ren foo Core",
    "git config rename-section foo core",
    "git config rename-section --global foo core.x",
    # Any write action naming the core section or a core.* key.
    "git config set core.x y",
    "git config unset core.x",
    "git config --add core.x y",
    "git config core.autocrlf false",
    # include.path / includeIf.*.path pull in a file that can set core.hooksPath.
    "git -c include.path=/tmp/inc commit -m x",
    "git -c includeIf.onbranch:main.path=/tmp/inc commit -m x",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path GIT_CONFIG_VALUE_0=/f git commit",
    "git config include.path /tmp/inc",
    "git config --global includeIf.gitdir:~/w/.path /tmp/inc",
    "git config --rename-section foo include",
    "printf '[include]\\n\\tpath = /x\\n' >> .git/config",
]
ALLOWED = [
    "git commit -m 'skip with --no-verify -n later'",
    "git commit -m -n",
    "git commit -F -n",
    "git commit -S -m x",
    "git commit -am x",
    "git push -n origin HEAD",
    "git push -n",
    "git push --dry-run",
    "git log -n 3",
    "git log -n 5",
    "nice -n 5 git log -n 3",
    "env -i git log -n 3",
    "git config --get core.hooksPath",
    "git config --get-all core.hooksPath",
    "git config --show-origin --get core.hooksPath",
    "git config --global --get core.hooksPath",
    "git config core.hooksPath",
    "git config --show-scope --get-all core.hooksPath",
    "git config get core.hooksPath",
    "git config get --show-origin core.hooksPath",
    "git -C /tmp/r config --get core.hooksPath",
    "git status && git config --get core.hooksPath || true",
    "git config --get include.path",
    "git config --get user.name",
    "git config user.email x",
    "git config --get core.editor",
    "git config get core.editor",
    "git config core.editor",
    'git commit -m "mentions core but not the key"',
    "grep -rn hooksPath scripts/check-hooks.sh .githooks/",
    "git add scripts/lib-hookspath.sh",
    "git grep -n hookspath_scan",
    "git config --global user.name x",
    "echo git commit --no-verify",
    "printf '%s\\n' 'git commit -n'",
    "grep -n -- --no-verify .githooks/pre-push",
    "git commit -- -n",
    "bash scripts/install-hooks.sh",
    "git commit -m 'unterminated",
    "git commit --no-verbose -m x",
    "git commit --no- -m x",
    "git push --no-verbose origin HEAD",
    "git push --no-thin origin HEAD",
    "git commit -m x \\\n--amend",
    "git --config-env=user.name=NAME commit -m x",
    "git -c user.name=x commit -m x",
    "git config --remove-section user",
    "git config --global --rename-section user other",
    "git config remove-section alias",
    "git config --get-regexp core",
    "git config --list",
    "GIT_CONFIG_KEY_0=user.name git commit -m x",
    "GIT_CONFIG_PARAMETERS=\"'user.name'='x'\" git commit -m x",
    "export GIT_CONFIG_KEY_0=user.name; git commit -m x",
    "git config --get-color color.diff.old red",
    "git config --expiry-date --get gc.pruneExpire",
    "git -cuser.name=x commit -m x",
]


class GuardGitBypassTest(HookTestCase):
    """guard_git_bypass.py (PreToolUse Bash)."""

    def test_bypass_denied(self) -> None:
        for command in DENIED:
            with self.subTest(command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                result = run_hook("guard_git_bypass.py", payload)
                self.assertEqual(self.decision(result), "deny")
                self.assertIn("local gate", result.stdout)

    def test_other_commands_allowed(self) -> None:
        for command in ALLOWED:
            with self.subTest(command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                self.assertIsNone(self.decision(run_hook("guard_git_bypass.py", payload)))

    def test_fails_open(self) -> None:
        for payload in ("{", "null", {"tool_input": {"command": 3}}):
            with self.subTest(payload=payload):
                self.assertIsNone(self.decision(run_hook("guard_git_bypass.py", payload)))


if __name__ == "__main__":
    unittest.main()
