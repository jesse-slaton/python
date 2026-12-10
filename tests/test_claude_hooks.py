"""Tests for the Claude Code project hooks in .claude/hooks/.

Each hook is run as Claude Code runs it: a subprocess with the hook input JSON
on stdin. A PreToolUse deny is exit 0 plus a hookSpecificOutput JSON object on
stdout.
"""

from __future__ import annotations

import importlib.util
import json
import random
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
HOOKS = REPO / ".claude" / "hooks"
NATIVE_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
GORTEX_PREFIXES = ("mcp__gortex__", "mcp__plugin_gortex_gortex__")
# The facade-v1 tools plus the legacy write tools the user's global settings match.
GORTEX_LEGACY_TOOLS = (
    "edit_file",
    "write_file",
    "edit_symbol",
    "batch_edit",
    "apply_code_action",
    "export_graph",
    # CG4-4: more disk-writing tools in the Gortex catalog.
    "generate_docs",
    "generate_wiki",
    "generate_skill",
    "move_symbol",
    "scaffold",
    "inline_symbol",
    "safe_delete_symbol",
)
GORTEX_WRITE_TOOLS = tuple(
    f"{p}{t}" for p in GORTEX_PREFIXES for t in ("edit", "refactor", *GORTEX_LEGACY_TOOLS)
)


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


def load_hook(name: str) -> Any:
    """Import hook module NAME from .claude/hooks/ (it imports _hookio by path)."""
    sys.path.insert(0, str(HOOKS))
    try:
        spec = importlib.util.spec_from_file_location(name, HOOKS / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(HOOKS))
    return module


def make_symlinks(case: unittest.TestCase, links: tuple[tuple[Path, Path, bool], ...]) -> None:
    """Create each (link, target, target is a directory) symlink, or skip CASE.

    Windows without the symlink privilege (or Developer Mode) raises OSError,
    and a platform without symlinks NotImplementedError: the test is skipped
    then, naming the cause. Any other error is a real failure and propagates.
    """
    for link, target, is_dir in links:
        try:
            link.symlink_to(target, target_is_directory=is_dir)
        except (OSError, NotImplementedError) as exc:
            case.skipTest(f"symlinks are unavailable here ({type(exc).__name__}: {exc})")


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

    def test_settings_wire_each_hook_exactly(self) -> None:
        # CR-75-R7g: each PreToolUse entry runs its script with the exact
        # command string (interpreter included) as a command hook, under its
        # matcher; a changed interpreter, path, type or timeout fails here.
        data = json.loads((REPO / ".claude" / "settings.json").read_text())
        self.assertEqual(set(data), {"hooks"})
        self.assertEqual(set(data["hooks"]), {"PreToolUse"})
        matchers = {
            "guard_git_bypass.py": ["Bash"],
            "guard_ci_locks.py": sorted((*NATIVE_EDIT_TOOLS, *GORTEX_WRITE_TOOLS)),
        }
        entries = data["hooks"]["PreToolUse"]
        self.assertEqual(len(entries), len(matchers))
        seen = set()
        for entry in entries:
            self.assertEqual(set(entry), {"matcher", "hooks"})
            self.assertEqual(len(entry["hooks"]), 1)
            hook = entry["hooks"][0]
            script = hook["command"].rsplit("/", 1)[-1].rstrip('"')
            with self.subTest(script=script):
                self.assertIn(script, matchers)
                seen.add(script)
                self.assertEqual(sorted(entry["matcher"].split("|")), matchers[script])
                self.assertEqual(
                    hook,
                    {
                        "type": "command",
                        "command": f'python3 "${{CLAUDE_PROJECT_DIR}}/.claude/hooks/{script}"',
                        "timeout": 10,
                    },
                )
        self.assertEqual(seen, set(matchers))

    def test_lock_guard_matcher_covers_native_and_gortex_edit_tools(self) -> None:
        data = json.loads((REPO / ".claude" / "settings.json").read_text())
        entries = data["hooks"]["PreToolUse"]
        lock = [e for e in entries if "guard_ci_locks.py" in json.dumps(e["hooks"])]
        git = [e for e in entries if "guard_git_bypass.py" in json.dumps(e["hooks"])]
        self.assertEqual(len(lock), 1)
        self.assertEqual([e["matcher"] for e in git], ["Bash"])
        alternatives = lock[0]["matcher"].split("|")
        self.assertEqual(len(alternatives), len(set(alternatives)), "duplicate alternative")
        self.assertEqual(sorted(alternatives), sorted((*NATIVE_EDIT_TOOLS, *GORTEX_WRITE_TOOLS)))
        matcher = re.compile(lock[0]["matcher"])
        for tool in (*NATIVE_EDIT_TOOLS, *GORTEX_WRITE_TOOLS):
            with self.subTest(tool):
                self.assertTrue(matcher.fullmatch(tool), tool)
        for tool in (
            "Bash",
            "Read",
            "mcp__gortex__read",
            "mcp__gortex__search",
            "mcp__gortex__edit_memory",
            "mcp__gortex__generate_docsx",
            "mcp__gortex__get_symbol",
        ):
            with self.subTest(tool):
                self.assertIsNone(matcher.fullmatch(tool), tool)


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

    def test_symlink_into_lock_dir_denied(self) -> None:
        # CP-75-R3d: a symlink that resolves into a lock directory, or onto a lock
        # file, is denied; the path is matched lexically AND after realpath.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            for family in ("ci-requirements", "ci-tools"):
                (repo / ".github" / family).mkdir(parents=True)
                (repo / ".github" / family / "lint.lock").write_text("x")
            make_symlinks(
                self,
                (
                    (repo / "req-alias", repo / ".github" / "ci-requirements", True),
                    (repo / "tools-alias", repo / ".github" / "ci-tools", True),
                    (repo / "gh-alias", repo / ".github", True),
                    (repo / "lock-link.txt", repo / ".github" / "ci-tools" / "lint.lock", False),
                    (Path(tmp) / "checkout-link", repo, True),
                    (repo / "dangling", repo / "scripts-missing", True),
                ),
            )
            cases = (
                ("Edit", {"file_path": "req-alias/lint.lock"}, "Edit the matching .in"),
                ("Edit", {"file_path": f"{repo}/req-alias/lint.lock"}, "Edit the matching .in"),
                ("Write", {"file_path": "req-alias/new.lock"}, "Edit the matching .in"),
                ("Edit", {"file_path": "tools-alias/lint.lock"}, "header comment"),
                ("Write", {"file_path": "tools-alias/new.lock"}, "header comment"),
                ("Edit", {"file_path": "gh-alias/ci-tools/lint.lock"}, "header comment"),
                ("Edit", {"file_path": "lock-link.txt"}, "header comment"),
                ("Edit", {"file_path": f"{tmp}/checkout-link/.github/ci-tools/lint.lock"}, None),
                ("Edit", {"file_path": "sub/../req-alias/lint.lock"}, "Edit the matching .in"),
            )
            for tool, args, expected in cases:
                with self.subTest(args=args):
                    payload = {"tool_name": tool, "tool_input": args, "cwd": str(repo)}
                    result = run_hook("guard_ci_locks.py", payload)
                    self.assertEqual(self.decision(result), "deny")
                    if expected:
                        self.assertIn(expected, result.stdout)
            for out_dir in ("req-alias", "tools-alias", "gh-alias/ci-tools", "req-alias/sub"):
                with self.subTest(output_dir=out_dir):
                    payload = {
                        "tool_name": "mcp__gortex__edit",
                        "tool_input": {"operation": "skill", "options": {"output_dir": out_dir}},
                        "cwd": str(repo),
                    }
                    self.assertEqual(self.decision(run_hook("guard_ci_locks.py", payload)), "deny")
            for path in ("gh-alias/workflows/ci.yml", "dangling/x.lock", "req-alias/../x.lock"):
                with self.subTest(allowed=path):
                    payload = {"tool_name": "Edit", "tool_input": {"file_path": path}}
                    payload["cwd"] = str(repo)
                    self.assertIsNone(self.decision(run_hook("guard_ci_locks.py", payload)))

    def test_hard_link_to_lock_denied(self) -> None:
        # CP-75-R5b: a hard link shares the lock's inode, so editing it edits
        # the lock. An existing target whose (st_dev, st_ino) is a lock's is
        # denied, one case per lock directory, inside and outside the repo.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            req = repo / ".github" / "ci-requirements" / "lint.lock"
            tools = repo / ".github" / "ci-tools" / "lock-tools.lock"
            for lock in (req, tools):
                lock.parent.mkdir(parents=True)
                lock.write_text("x")
            (repo / "sub").mkdir()
            (repo / "alias.lock").hardlink_to(tools)
            (repo / "sub" / "notes.txt").hardlink_to(req)
            (Path(tmp) / "outside.txt").hardlink_to(tools)
            (repo / "a.txt").write_text("a")
            (repo / "b.txt").hardlink_to(repo / "a.txt")
            cases = (
                ("Edit", "alias.lock", str(repo), "header comment"),
                ("Write", f"{repo}/alias.lock", "", "header comment"),
                ("Edit", "sub/notes.txt", str(repo), "Edit the matching .in"),
                ("Edit", "notes.txt", str(repo / "sub"), "Edit the matching .in"),
                ("Edit", f"{tmp}/outside.txt", str(repo), "header comment"),
                ("mcp__gortex__edit_file", "alias.lock", str(repo), "header comment"),
            )
            for tool, path, cwd, expected in cases:
                with self.subTest(tool=tool, path=path, cwd=cwd):
                    key = "path" if tool.startswith("mcp__") else "file_path"
                    payload = {"tool_name": tool, "tool_input": {key: path}, "cwd": cwd}
                    result = run_hook("guard_ci_locks.py", payload)
                    self.assertEqual(self.decision(result), "deny")
                    self.assertIn(expected, result.stdout)
                    self.assertIn("hard link", result.stdout)
            # CR-75-R7c: a Gortex edit with no `operation` but a target.file
            # is a file edit, so a hard link to a lock is denied there too.
            for prefix in GORTEX_PREFIXES:
                with self.subTest(prefix=prefix, no_operation="alias.lock"):
                    args = {"target": {"file": "alias.lock"}, "match": "x", "replacement": "y"}
                    payload = {"tool_name": prefix + "edit", "tool_input": args}
                    payload["cwd"] = str(repo)
                    result = run_hook("guard_ci_locks.py", payload)
                    self.assertEqual(self.decision(result), "deny")
                    self.assertIn("hard link", result.stdout)
            # A hard link between two non-lock files, and a target that does
            # not exist yet, stay allowed.
            for path in ("b.txt", "a.txt", "missing.lock", "sub/new.txt"):
                with self.subTest(allowed=path):
                    payload = {"tool_name": "Edit", "tool_input": {"file_path": path}}
                    payload["cwd"] = str(repo)
                    result = run_hook("guard_ci_locks.py", payload)
                    self.assertIsNone(self.decision(result))
                    self.assertEqual(result.stdout + result.stderr, "")

    def test_every_native_path_field_checked(self) -> None:
        # CP-75-R6a: every path field a native tool carries is checked, not the
        # first truthy one; a stray field naming a lock denies in either order.
        rows = (
            ("NotebookEdit", {"file_path": SRC, "notebook_path": REQ_LOCK}),
            ("NotebookEdit", {"notebook_path": REQ_LOCK, "file_path": SRC}),
            ("NotebookEdit", {"notebook_path": SRC, "file_path": LOCK}),
            ("NotebookEdit", {"file_path": LOCK, "notebook_path": SRC}),
            ("Edit", {"file_path": SRC, "notebook_path": LOCK}),
            ("Edit", {"notebook_path": REQ_LOCK, "file_path": SRC}),
            ("Write", {"file_path": SRC, "notebook_path": REQ_LOCK, "content": "x"}),
            ("Write", {"notebook_path": LOCK, "file_path": SRC, "content": "x"}),
            ("MultiEdit", {"file_path": SRC, "notebook_path": LOCK, "edits": []}),
            ("Edit", {"file_path": SRC, "path": REQ_LOCK}),
            ("NotebookEdit", {"notebook_path": SRC, "path": LOCK}),
            ("Edit", {"file_path": 3, "notebook_path": LOCK}),
            ("NotebookEdit", {"file_path": ["x"], "notebook_path": REQ_LOCK}),
        )
        for tool, args in rows:
            with self.subTest(tool=tool, args=args):
                payload = {"tool_name": tool, "tool_input": args, "cwd": "/r"}
                self.assertEqual(self.decision(run_hook("guard_ci_locks.py", payload)), "deny")
        allowed: tuple[tuple[str, dict[str, object]], ...] = (
            ("NotebookEdit", {"file_path": SRC, "notebook_path": "nb/a.ipynb"}),
            ("Edit", {"file_path": SRC, "notebook_path": "", "path": None}),
            ("Write", {"file_path": SRC, "notebook_path": 3, "content": "x"}),
        )
        for tool, args in allowed:
            with self.subTest(allowed=args):
                payload = {"tool_name": tool, "tool_input": args, "cwd": "/r"}
                result = run_hook("guard_ci_locks.py", payload)
                self.assertIsNone(self.decision(result))
                self.assertEqual(result.stdout + result.stderr, "")

    def test_symlink_fixture_skips_only_when_symlinks_are_unavailable(self) -> None:
        # CR-75-R7h: a missing symlink privilege (OSError, as on Windows) or no
        # symlink support (NotImplementedError) skips; any other error stays
        # visible; directory links are created with target_is_directory=True.
        # A throwaway case receives the skip, so this test itself keeps running.
        probe = unittest.TestCase()
        link, target = Path("l"), Path("t")
        for exc in (OSError("A required privilege is not held"), NotImplementedError()):
            with (
                self.subTest(exc=type(exc).__name__),
                mock.patch.object(Path, "symlink_to", side_effect=exc),
                self.assertRaises(unittest.SkipTest),
            ):
                make_symlinks(probe, ((link, target, True),))
        for other in (ValueError("bad"), TypeError("bad")):
            with mock.patch.object(Path, "symlink_to", side_effect=other):
                try:
                    make_symlinks(probe, ((link, target, True),))
                except unittest.SkipTest:
                    self.fail(f"{type(other).__name__} was skipped, not raised")
                except type(other):
                    pass
                else:
                    self.fail(f"{type(other).__name__} was swallowed")
        with mock.patch.object(Path, "symlink_to") as made:
            make_symlinks(probe, ((link, target, True), (link, target, False)))
        self.assertEqual(
            made.call_args_list,
            [
                mock.call(target, target_is_directory=True),
                mock.call(target, target_is_directory=False),
            ],
        )

    def test_fails_open(self) -> None:
        for payload in ("not json", "[]", {"tool_input": "oops"}, {}):
            with self.subTest(payload=payload):
                self.assertIsNone(self.decision(run_hook("guard_ci_locks.py", payload)))


LOCK = ".github/ci-tools/lock-tools.lock"
REQ_LOCK = ".github/ci-requirements/lint.lock"
SRC = "scripts/run.py"
# (tool, tool_input) rows for the Gortex edit/refactor MCP tools; each runs
# under both tool-name prefixes. Shapes follow the Gortex facade-v1 schemas.
GORTEX_DENIED: list[tuple[str, dict[str, Any]]] = [
    ("edit", {"operation": "file", "target": {"file": LOCK}, "match": "a", "replacement": "b"}),
    ("edit", {"operation": "file", "target": {"file": f"/abs/r/{REQ_LOCK}"}}),
    ("edit", {"operation": "file", "target": {"file": REQ_LOCK}, "dry_run": False}),
    ("edit", {"operation": "file", "target": {"file": "scripts/../.GitHub/CI-Tools/x.LOCK"}}),
    ("edit", {"operation": "write", "target": {"file": LOCK}, "content": "x"}),
    ("edit", {"operation": "write", "target": {"file": f"python/{LOCK}"}, "content": "x"}),
    ("edit", {"operation": "symbol", "target": {"symbol": f"python/{LOCK}::x"}}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_file", "path": LOCK}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "delete_file", "path": REQ_LOCK}]}),
    (
        "edit",
        {
            "operation": "batch",
            "changes": [{"op": "move_file", "source": LOCK, "destination": "x"}],
        },
    ),
    (
        "edit",
        {
            "operation": "batch",
            "changes": [
                {"op": "edit_file", "path": SRC},
                {"op": "move_file", "source": "/abs/x", "destination": REQ_LOCK},
            ],
        },
    ),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": f"python/{LOCK}::x"}]}),
    ("edit", {"operation": "scaffold", "target": {"symbol": f"python/{LOCK}::x"}}),
    ("edit", {"operation": "docs", "options": {"output_path": REQ_LOCK}}),
    ("edit", {"operation": "export_graph", "options": {"output_path": f"/r/{LOCK}"}}),
    ("edit", {"operation": "export_graph", "options": {"output_dir": "/r/.github/ci-tools"}}),
    ("edit", {"operation": "wiki", "options": {"output_dir": ".github/ci-requirements"}}),
    ("edit", {"operation": "skill", "options": {"output_dir": ".github/ci-tools/"}}),
    ("refactor", {"operation": "rename", "target": {"symbol": f"python/{LOCK}::x"}}),
    ("refactor", {"operation": "delete", "target": {"symbol": f"python/{REQ_LOCK}::x"}}),
    ("refactor", {"operation": "inline", "target": {"symbol": f"python/{LOCK}::x"}}),
    (
        "refactor",
        {"operation": "move", "target": {"symbol": f"python/{SRC}::f"}, "destination": LOCK},
    ),
    ("refactor", {"operation": "apply_code_action", "target": {"file": LOCK}}),
    ("refactor", {"operation": "fix_all", "target": {"file": REQ_LOCK}}),
    # Fail closed: the write target cannot be determined but could be a lock.
    ("edit", {"operation": "file", "target": {}}),
    ("edit", {"operation": "write", "target": "oops"}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_file"}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "move_file", "source": SRC}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "future_op", "path": SRC}]}),
    ("edit", {"operation": "batch", "changes": ["oops"]}),
    ("edit", {"operation": "batch", "changes": {"op": "edit_file"}}),
    ("edit", {"operation": "apply_overlay", "options": {"from": "feature"}}),
    ("edit", {"operation": "future_write_op", "target": {"file": SRC}}),
    # CR-75-R7c: Gortex infers operation `file` from a target.file selector
    # when `operation` is omitted, so such an edit is checked as a file edit
    # (a lock is denied); any other selector without `operation` fails closed.
    ("edit", {"target": {"file": LOCK}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"file": REQ_LOCK}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"file": f"/abs/r/{LOCK}"}, "content": "x"}),
    ("edit", {"match": "a", "replacement": "b"}),
    ("edit", {"target": {"file": None}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"file": ""}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"file": 3}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"symbol": f"python/{SRC}::f"}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"query": "f"}, "match": "a", "replacement": "b"}),
    # The file inference must not hide another operation field: a changes/edits
    # (list or JSON string) or destination beside target.file fails closed.
    (
        "edit",
        {"target": {"file": SRC}, "changes": json.dumps([{"op": "edit_file", "path": REQ_LOCK}])},
    ),
    ("edit", {"target": {"file": SRC}, "edits": json.dumps([{"path": LOCK}])}),
    ("edit", {"target": {"file": SRC}, "changes": [{"op": "edit_file", "path": SRC}]}),
    ("edit", {"target": {"file": SRC}, "content": "x", "destination": SRC}),
    # Allowlist, not blocklist: an unverified field or a second target selector beside
    # target.file also fails closed.
    ("edit", {"target": {"file": SRC}, "files": [REQ_LOCK]}),
    ("edit", {"target": {"file": SRC}, "targets": [{"file": LOCK}]}),
    ("edit", {"target": {"file": SRC, "files": [LOCK]}}),
    ("edit", {"target": {"file": SRC, "symbol": f"python/{LOCK}::f"}, "content": "x"}),
    # Only an ABSENT operation key was verified to infer `file`; a present empty or
    # null operation fails closed.
    ("edit", {"operation": "", "target": {"file": SRC}, "match": "a", "replacement": "b"}),
    ("edit", {"operation": None, "target": {"file": SRC}, "match": "a", "replacement": "b"}),
    ("refactor", {"target": {"file": SRC}}),
    ("refactor", {"operation": "move", "target": {"symbol": f"python/{SRC}::f"}}),
    ("refactor", {"operation": "fix_all"}),
    ("refactor", {"operation": "apply_code_action", "target": {"file": 3}}),
    ("refactor", {"operation": "future_op", "target": {"symbol": "python/x.py::f"}}),
    # FZ-1 (fuzz): a non-string operation or batch op fails closed, not open.
    ("edit", {"operation": ["write"], "target": {"file": LOCK}}),
    ("edit", {"operation": {"op": "file"}, "target": {"file": REQ_LOCK}}),
    ("refactor", {"operation": ["move"], "destination": LOCK}),
    ("edit", {"operation": "batch", "changes": [{"op": ["edit_file"], "path": LOCK}]}),
    # CG3-7: legacy Gortex write tools (path fields: path, file_path, file, id,
    # edits[] / changes[] items, output_path / output_dir).
    ("edit_file", {"path": LOCK, "old_string": "a", "new_string": "b"}),
    ("edit_file", {"file_path": f"/abs/r/{REQ_LOCK}", "old_string": "a", "new_string": "b"}),
    ("edit_file", {"file": REQ_LOCK}),
    ("edit_file", {"path": SRC, "file_path": LOCK}),
    ("write_file", {"path": REQ_LOCK, "content": "x"}),
    ("write_file", {"file_path": LOCK, "content": "x"}),
    ("edit_symbol", {"id": f"python/{LOCK}::x", "new_source": "y"}),
    ("batch_edit", {"edits": [{"op": "edit_file", "path": LOCK}]}),
    ("batch_edit", {"edits": [{"op": "edit_file", "path": SRC}, {"path": REQ_LOCK}]}),
    ("batch_edit", {"changes": [{"op": "move_file", "source": SRC, "destination": LOCK}]}),
    ("batch_edit", {"edits": [{"op": "edit_symbol", "id": f"python/{REQ_LOCK}::x"}]}),
    ("apply_code_action", {"path": LOCK, "index": 0, "start_line": 1}),
    ("export_graph", {"output_path": f"/r/{REQ_LOCK}"}),
    ("export_graph", {"output_dir": "/r/.github/ci-tools"}),
    # Fail closed: no recognized path field, or a non-string one.
    ("edit_file", {"old_string": "a", "new_string": "b"}),
    ("edit_file", {"path": 3}),
    ("write_file", {"content": "x"}),
    ("edit_symbol", {"new_source": "y"}),
    ("edit_symbol", {"id": "no-file-part"}),
    ("batch_edit", {}),
    ("batch_edit", {"edits": []}),
    ("batch_edit", {"edits": [{"old_string": "a"}]}),
    ("batch_edit", {"edits": "oops"}),
    ("apply_code_action", {"index": 0}),
    ("export_graph", {"output_path": 7}),
    # The legacy tools do not honor dry_run here (their schema is not confirmed).
    ("edit_file", {"path": LOCK, "dry_run": True}),
    # CG3-8: a destination or output path that names a lock directory.
    (
        "edit",
        {
            "operation": "batch",
            "changes": [
                {"op": "move_file", "source": "tmp/lint.lock", "destination": ".github/ci-tools/"}
            ],
        },
    ),
    (
        "edit",
        {
            "operation": "batch",
            "changes": [
                {
                    "op": "move_file",
                    "source": "tmp/lint.lock",
                    "destination": ".github/ci-requirements",
                }
            ],
        },
    ),
    (
        "refactor",
        {
            "operation": "move",
            "target": {"symbol": f"python/{SRC}::f"},
            "destination": ".github/ci-tools/",
        },
    ),
    ("edit", {"operation": "export_graph", "options": {"output_path": ".github/ci-tools/"}}),
    ("edit", {"operation": "docs", "options": {"output_path": "/r/.github/ci-requirements"}}),
    ("export_graph", {"output_path": "/r/.github/ci-requirements/"}),
    (
        "batch_edit",
        {"edits": [{"op": "move_file", "source": SRC, "destination": ".github/ci-tools"}]},
    ),
    # CG4-4: generate_* output fields, move_symbol target_file (also a directory),
    # and the symbol-id tools (the file before `::` in `id`).
    ("generate_docs", {"output_path": REQ_LOCK}),
    ("generate_docs", {"format": "json", "output_path": "/r/.github/ci-tools/"}),
    ("generate_wiki", {"output_dir": ".github/ci-requirements"}),
    ("generate_skill", {"directory": "scripts", "output_dir": ".github/ci-tools/sub"}),
    ("move_symbol", {"id": f"python/{SRC}::f", "target_file": LOCK}),
    ("move_symbol", {"id": f"python/{SRC}::f", "target_file": ".github/ci-requirements"}),
    ("move_symbol", {"id": f"python/{LOCK}::f", "target_file": "pkg/b.go"}),
    ("scaffold", {"id": f"python/{LOCK}::x", "new_name": "y"}),
    ("inline_symbol", {"id": f"python/{REQ_LOCK}::x"}),
    ("safe_delete_symbol", {"id": f"python/{LOCK}::x", "dry_run": False}),
    # Fail closed: a required target missing, an id with no file part, a non-string.
    ("move_symbol", {"id": f"python/{SRC}::f"}),
    ("move_symbol", {"target_file": "pkg/b.go"}),
    ("scaffold", {"new_name": "y"}),
    ("inline_symbol", {"id": "no-file-part"}),
    ("safe_delete_symbol", {}),
    ("generate_docs", {"output_path": 3}),
    ("generate_skill", {"output_dir": ["x"]}),
    # CG4-5: `edits` as a JSON-encoded string is decoded; a bad one fails closed.
    ("batch_edit", {"edits": json.dumps([{"op": "edit_file", "path": LOCK}])}),
    ("batch_edit", {"edits": json.dumps([{"path": SRC}, {"path": REQ_LOCK}])}),
    ("batch_edit", {"edits": "[{"}),
    # Deep nesting: json.loads raises RecursionError on Python <= 3.12 (CI runs
    # 3.12); it must fail closed, not reach the fail-open top-level handler.
    ("batch_edit", {"edits": "[" * 100_000 + "]" * 100_000}),
    ("batch_edit", {"edits": json.dumps({"path": SRC})}),
    ("batch_edit", {"edits": "[]"}),
    ("batch_edit", {"transaction_id": "t1", "edits": json.dumps([{"path": LOCK}])}),
    ("edit_file", {"transaction_id": "t1"}),
    # CP-75-R4b: a batch edit_symbol whose id names no file fails closed, as
    # legacy batch_edit does; so does a symbol id with an empty file part, and
    # a present but malformed target.symbol on the facade symbol operations.
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol"}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": ""}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": 3}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": None}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": ["a::b"]}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": "no-file-part"}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": "::x"}]}),
    (
        "edit",
        {
            "operation": "batch",
            "changes": [
                {"op": "edit_file", "path": SRC},
                {"op": "edit_symbol", "id": "no-file-part"},
            ],
        },
    ),
    ("edit_symbol", {"id": "::x", "new_source": "y"}),
    ("batch_edit", {"edits": [{"op": "edit_symbol", "id": "::x"}]}),
    ("edit", {"operation": "symbol", "target": {"symbol": "no-file-part"}}),
    ("edit", {"operation": "symbol", "target": {"symbol": ""}}),
    ("edit", {"operation": "symbol", "target": {"symbol": 3}}),
    ("edit", {"operation": "scaffold", "target": {"symbol": "::x"}}),
    ("refactor", {"operation": "rename", "target": {"symbol": "no-file-part"}}),
    ("refactor", {"operation": "delete", "target": {"symbol": ["x"]}}),
    ("refactor", {"operation": "inline", "target": {"symbol": ""}}),
    ("refactor", {"operation": "move", "target": {"symbol": "f"}, "destination": "b.py"}),
    # CP-75-R6a: every path field present is checked, not only the one the
    # operation names (a stray field naming a lock denies in either order).
    ("edit", {"operation": "file", "target": {"file": SRC, "path": LOCK}}),
    ("edit", {"operation": "write", "target": {"path": REQ_LOCK, "file": SRC}}),
    ("edit", {"operation": "file", "target": {"file": SRC, "file_path": REQ_LOCK}}),
    ("edit", {"operation": "file", "target": {"file": SRC}, "file_path": LOCK}),
    ("edit", {"operation": "file", "target": {"file": SRC}, "notebook_path": LOCK}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_file", "path": SRC, "file": LOCK}]}),
    (
        "edit",
        {"operation": "batch", "changes": [{"op": "delete_file", "file_path": LOCK, "path": SRC}]},
    ),
    (
        "edit",
        {
            "operation": "batch",
            "changes": [{"op": "edit_symbol", "id": f"python/{SRC}::f", "path": REQ_LOCK}],
        },
    ),
    ("refactor", {"operation": "fix_all", "target": {"file": SRC, "path": LOCK}}),
    ("refactor", {"operation": "rename", "target": {"symbol": f"python/{SRC}::f", "file": LOCK}}),
    ("edit_file", {"path": SRC, "notebook_path": REQ_LOCK}),
    # A legacy tool whose only path field is notebook_path (not a legacy
    # field) still fails closed.
    ("write_file", {"notebook_path": SRC}),
]
GORTEX_ALLOWED: list[tuple[str, dict[str, Any]]] = [
    # CR-75-R7c: no `operation` with a target.file is a file edit (inferred).
    ("edit", {"target": {"file": SRC}, "match": "a", "replacement": "b"}),
    ("edit", {"target": {"file": SRC}}),
    ("edit", {"target": {"file": ".github/ci-requirements/lint.in"}, "content": "x"}),
    ("edit", {"operation": "file", "target": {"file": SRC}, "match": "a", "replacement": "b"}),
    ("edit", {"operation": "file", "target": {"file": ".github/ci-requirements/lint.in"}}),
    ("edit", {"operation": "write", "target": {"file": "uv.lock"}, "content": "x"}),
    ("edit", {"operation": "file", "target": {"file": LOCK}, "dry_run": True}),
    ("edit", {"operation": "write", "target": {"file": REQ_LOCK}, "dry_run": True}),
    ("edit", {"operation": "symbol", "target": {"symbol": f"python/{SRC}::main"}}),
    ("edit", {"operation": "symbol", "target": {}}),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_file", "path": SRC}]}),
    ("edit", {"operation": "batch", "changes": [{"op": "delete_file", "path": "old.py"}]}),
    (
        "edit",
        {"operation": "batch", "changes": [{"op": "move_file", "source": SRC, "destination": "b"}]},
    ),
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": f"python/{SRC}::f"}]}),
    (
        "edit",
        {"operation": "batch", "changes": [{"op": "edit_file", "path": LOCK}], "dry_run": True},
    ),
    ("edit", {"operation": "batch", "options": {"transaction_id": "t1", "status_only": True}}),
    ("edit", {"operation": "scaffold", "target": {"symbol": f"python/{SRC}::f"}}),
    ("edit", {"operation": "docs"}),
    ("edit", {"operation": "docs", "options": {"output_path": "docs/api.md"}}),
    ("edit", {"operation": "export_graph", "options": {"output_dir": "/abs/graph"}}),
    ("edit", {"operation": "wiki"}),
    ("edit", {"operation": "skill", "options": {"directory": ".github/ci-tools"}}),
    (
        "refactor",
        {"operation": "rename", "target": {"symbol": f"python/{SRC}::f"}, "new_name": "g"},
    ),
    ("refactor", {"operation": "delete", "target": {"symbol": f"python/{SRC}::f"}}),
    ("refactor", {"operation": "inline", "target": {"symbol": "python/x.go::f"}}),
    (
        "refactor",
        {"operation": "move", "target": {"symbol": f"python/{SRC}::f"}, "destination": "b.py"},
    ),
    ("refactor", {"operation": "apply_code_action", "target": {"file": SRC}}),
    ("refactor", {"operation": "fix_all", "target": {"file": SRC}}),
    ("refactor", {"operation": "move", "target": {"symbol": "x"}, "dry_run": True}),
    # CG3-7: legacy tools on ordinary files.
    ("edit_file", {"path": SRC, "old_string": "a", "new_string": "b"}),
    ("edit_file", {"file_path": ".github/ci-requirements/lint.in"}),
    ("write_file", {"path": "uv.lock", "content": "x"}),
    ("edit_symbol", {"id": f"python/{SRC}::main", "new_source": "y"}),
    ("batch_edit", {"edits": [{"op": "edit_file", "path": SRC}, {"path": "docs/a.md"}]}),
    ("batch_edit", {"changes": [{"op": "move_file", "source": SRC, "destination": "b.py"}]}),
    ("apply_code_action", {"path": SRC, "index": 0, "start_line": 1}),
    ("export_graph", {}),
    ("export_graph", {"format": "mermaid", "output_path": "/abs/graph.mmd"}),
    # CG3-8: a destination next to, not in, a lock directory stays allowed.
    ("edit", {"operation": "export_graph", "options": {"output_path": ".github/graph.cypher"}}),
    (
        "refactor",
        {"operation": "move", "target": {"symbol": f"python/{SRC}::f"}, "destination": ".github/"},
    ),
    # CG4-4: the generate tools return inline with no output field.
    ("generate_docs", {}),
    ("generate_docs", {"format": "json", "output_path": "docs/living.md"}),
    ("generate_wiki", {}),
    ("generate_wiki", {"output_dir": "wiki"}),
    ("generate_skill", {"directory": ".github/ci-tools"}),
    ("generate_skill", {"directory": "scripts", "output_dir": ".gortex/generated-skills/s"}),
    ("move_symbol", {"id": "python/a.go::F", "target_file": "pkg/b.go"}),
    ("scaffold", {"id": f"python/{SRC}::f", "new_name": "g"}),
    ("inline_symbol", {"id": "python/x.go::f"}),
    ("safe_delete_symbol", {"id": f"python/{SRC}::f", "dry_run": False}),
    # CG4-5: a JSON-string `edits` on ordinary files, and a status query.
    ("batch_edit", {"edits": json.dumps([{"op": "edit_file", "path": "x.md"}])}),
    ("batch_edit", {"transaction_id": "t1"}),
    # CP-75-R4b: a well-formed edit_symbol id on a non-lock file stays allowed.
    ("edit", {"operation": "batch", "changes": [{"op": "edit_symbol", "id": "python/a.go::T.m"}]}),
    ("edit", {"operation": "symbol", "target": {"symbol": "python/pkg/b.py::C.f"}}),
    ("refactor", {"operation": "rename", "target": {}, "new_name": "g"}),
]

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
    # CG3-3: --unset of a core key is denied by the action rule itself (no hooksPath text).
    "git config --unset core.bare",
    "git config --global --unset core.editor",
    # CG3-2: git config accepts `--` before its positionals (verified on real git).
    "git config --remove-section -- core",
    "git config remove-section -- core",
    "git config --global --remove-section -- core",
    "git config set -- core.bare true",
    "git config --rename-section -- foo core",
    "git config --rename-section -- core foo",
    "git config --unset -- core.bare",
    "git config -- core.bare true",
    # CG3-1: shell reserved words, redirections and process substitution before git
    # (each skipped a failing hook on real git).
    "{ git commit -n -m x; }",
    "if true; then git commit -n -m x; fi",
    "for i in 1; do git commit -n -m x; done",
    "while true; do git commit -n -m x; break; done",
    "until false; do git commit -n -m x; break; done",
    "! git commit -n -m x",
    "if false; then :; else git commit -n -m x; fi",
    "if false; then :; elif true; then git commit -n -m x; fi",
    ">/dev/null git commit -n -m x",
    "> /dev/null git commit -n -m x",
    "2>&1 git commit -n -m x",
    "2>/dev/null git commit -n -m x",
    "</dev/null git commit -n -m x",
    "&>/dev/null git commit -n -m x",
    ">>log git push --no-verify origin HEAD",
    "git 2>/dev/null commit -n -m x",
    "git >/dev/null commit -n -m x",
    "cat <(git commit -n -m x)",
    "function f { git commit -n -m x; }; f",
    "f() { git commit -n -m x; }; f",
    "coproc git commit -n -m x; wait",
    "true;>x git commit -n -m x",
    "true&&2>x git commit -n -m x",
    "{ git config --remove-section core; }",
    "if :; then git config --remove-section core; fi",
    "2>&1 git config --remove-section core",
    # CG3-4: $'...' / $"..." quoting (bash expands it before git sees the word).
    "git commit $'--no-verify' -m x",
    'git commit $"--no-verify" -m x',
    "git commit $'-n' -m x",
    "git commit --no-$'v'erify -m x",
    "git $'commit' -n -m x",
    "$'git' commit -n -m x",
    "git push $'--no-verify' origin HEAD",
    "git config $'--remove-section' core",
    # CG3-9: merge / pull --no-verify skip pre-merge-commit and commit-msg (real git).
    "git merge --no-verify --no-edit side",
    "git merge side --no-verify",
    "git pull --no-verify --no-edit . side",
    "git -C /tmp/r merge --no-verify side",
    # CG3-6: git global options that take a separate value (git 2.56.1).
    "git --attr-source HEAD commit -n -m x",
    "git --shallow-file x commit -n -m x",
    "git --attr-source HEAD push --no-verify origin HEAD",
    "git --shallow-file x config --remove-section core",
    # CG3-5: an apostrophe in a comment or heredoc makes the line unparsable.
    "git commit -n -m x # don't",
    "git commit -n -F - <<'EOF'\nfix: don't crash\nEOF",
    "git commit --no-verify -F - <<EOF\nfix: won't crash\nEOF",
    "bash <<'EOF'\ngit commit -n -m x # don't\nEOF",
    "git push --no-verify origin HEAD # it's fine",
    "git config --remove-section core # don't",
    "git config --edit # it's quick",
    # CG4-1: the fallback keeps quoted text together and drops backslashes
    # (each committed past a failing hook on real git, bash and zsh).
    'git commit -m "a -m" -n # don\'t',
    'git commit -m "a -- b" -n # don\'t',
    "\\git commit -n -m x # don't",
    "g\\it commit -n -m x # don't",
    # A quoted run stops at a newline, so a heredoc apostrophe cannot pair with
    # one on a later command line and hide it (both commit on real git).
    "git commit -F - <<'EOF'\nfix: don't crash\nEOF\ngit commit -n -m y # it's",
    'git commit -F - <<"EOF"\nfix: say "hi\nEOF\ngit commit -n -m y # say "bye',
    # CG4-2: git inside a command substitution in double quotes (each committed
    # past a failing hook, or emptied core.hooksPath, on real git, bash and zsh).
    'out="$(git commit -n -m x 2>&1)"',
    'echo "$(git commit -n -m x)"',
    'echo "`git commit -n -m x`"',
    'x=$(echo "$(git commit -n -m x)")',
    'printf "%s" "$(git config --remove-section core)"',
    # CG4-3: a `{name}` fd before a redirection (committed on real bash 5.3).
    "{x}>/dev/null git commit -n -m x",
    "{fd}>&1 git commit -n -m x",
    "git {x}>/dev/null commit -n -m x",
    # Already denied, and real bypasses: kept as regression rows.
    "NULLV=/dev/null git --config-env=core.hooksPath=NULLV commit -m x",
    "NULLV=/dev/null git --config-env core.hooksPath=NULLV commit -m x",
    "git --attr-source=HEAD commit -n -m x",
    "git commit -$'n' -m x",
    "(git commit -n -m x)",
    "time git commit -n -m x",
    "time -p git commit -n -m x",
    "exec git commit -n -m x",
    "command git commit -n -m x",
    # include.path / includeIf.*.path pull in a file that can set core.hooksPath.
    "git -c include.path=/tmp/inc commit -m x",
    "git -c includeIf.onbranch:main.path=/tmp/inc commit -m x",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path GIT_CONFIG_VALUE_0=/f git commit",
    "git config include.path /tmp/inc",
    "git config --global includeIf.gitdir:~/w/.path /tmp/inc",
    "git config --rename-section foo include",
    "printf '[include]\\n\\tpath = /x\\n' >> .git/config",
    # CP-75-R3a: a shell -c script, eval, xargs and find -exec run their
    # argument as a command (each committed past a failing hook, or rewired
    # core.hooksPath, on real git 2.56.1 with bash 5.3, zsh, dash and ksh).
    "bash -c 'git commit -n -m x'",
    "sh -c 'git commit -n -m x'",
    "zsh -c 'git commit -n -m x'",
    "dash -c 'git commit -n -m x'",
    "ksh -c 'git commit -n -m x'",
    "mksh -c 'git commit -n -m x'",
    "busybox sh -c 'git commit -n -m x'",
    "/bin/bash -c 'git commit -n -m x'",
    "bash -lc 'git commit -n -m x'",
    "bash -ec 'git commit -n -m x'",
    "bash -o pipefail -c 'git commit -n -m x'",
    "bash -c -- 'git commit -n -m x'",
    "bash -c $'git commit -n -m x'",
    "env bash -c 'git commit -n -m x'",
    "/usr/bin/env bash -c 'git commit -n -m x'",
    "nice -n 5 bash -c 'git commit -n -m x'",
    "timeout 60 sh -c 'git commit -n -m x'",
    "bash -c 'git commit --no-verify -m x'",
    "bash -c 'git push --no-verify origin HEAD'",
    "bash -c \"bash -c 'git commit -n -m x'\"",
    "bash -c 'git config core.hooksPath /dev/null'",
    "bash -c 'git config --remove-section core'",
    "eval 'git commit -n -m x'",
    'eval "git commit -n -m x"',
    "eval git commit -n -m x",
    "command eval 'git commit -n -m x'",
    "echo x | xargs git commit -n -m",
    "echo x | xargs sh -c 'git commit -n -m x'",
    "find . -maxdepth 0 -exec git commit -n -m x {} \\;",
    "find . -maxdepth 0 -execdir git commit -n -m x {} \\;",
    "find . -maxdepth 0 -exec sh -c 'git commit -n -m x' \\;",
    # CP-75-R3b: a backslash-newline continuation inside a word (each committed
    # past a failing hook, or set core.hooksPath, on real git 2.56.1 and bash 5.3).
    "git -c core.hooks\\\nPath=/dev/null commit -m x",
    "git -c core.hooksP\\\nath= commit -m x",
    "git config core.hooks\\\nPath /dev/null",
    "git commit --no-ver\\\nify -m x",
    "gi\\\nt commit -n -m x",
    "gi\\\nt -c core.hooksPath=/dev/null commit -m x",
    "git -c inc\\\nlude.path=/tmp/inc commit -m x",
    # CP-75-R3c: git.exe and Windows paths (Git for Windows, WSL interop). By
    # specification: no Windows git here to confirm on. GIT on macOS's
    # case-insensitive default filesystem does run git.
    "git.exe commit -n -m x",
    "GIT.EXE commit -n -m x",
    "Git.Exe push --no-verify origin HEAD",
    "GIT commit -n -m x",
    "git.cmd commit -n -m x",
    "git.bat commit -n -m x",
    '"C:\\Program Files\\Git\\cmd\\git.exe" commit -n -m x',
    "'C:\\Program Files\\Git\\bin\\GIT.EXE' commit --no-verify -m x",
    "/mnt/c/Program\\ Files/Git/cmd/git.exe commit -n -m x",
    "git.exe config core.autocrlf false",
    "git-commit.exe -n -m x",
    # CP-75-R4a: a wrapper option value named git or bash is not the wrapped
    # command. Each env / exec / xargs / time / bash -c row committed past a
    # failing hook on real bash 5.3 and git 2.56.1; sudo needs a password and
    # doas is not installed here, so those rows are by specification, as is
    # the first timeout row (GNU timeout rejects the signal name `git`).
    "sudo -u git git commit -n -m x",
    "sudo -u bash bash -c 'git commit -n -m x'",
    "sudo --user git git commit -n -m x",
    "sudo --us git git commit -n -m x",
    "sudo -nu git git commit -n -m x",
    "sudo -u git -- git commit -n -m x",
    "sudo -u git HOME=/x git commit --no-verify -m x",
    "env -u git git commit -n -m x",
    "env -u bash bash -c 'git commit -n -m x'",
    "env -S 'git commit -n -m x'",
    "env --split-string='git commit -n -m x'",
    "timeout -s git 5 git commit -n -m x",
    "timeout -k 1 -s KILL 5 git commit -n -m x",
    "doas -u git git commit -n",
    "exec -a git git commit -n -m x",
    "echo git | xargs -I git git commit -n -m x",
    "/usr/bin/time -o git git commit -n -m x",
    "nice -n 5 env -u git git commit -n -m x",
    "sudo -u git env -u git git commit -n -m x",
    "stdbuf -o L nohup git commit -n -m x",
    # An option the guard cannot read: every git word after the wrapper is checked.
    "sudo --frobnicate git git commit -n -m x",
    "sudo --frobnicate git commit -n -m x",
    # CP-75-R5a: a git word ANYWHERE in a simple command is checked as a git
    # invocation, not only after a wrapper the guard knows, so a wrapper missing
    # from the table cannot hide one. script and watch were confirmed on real
    # bash 5.3 / git 2.56.1 (a failing pre-commit hook was skipped); setsid,
    # flock, unbuffer, parallel and run-one are not installed here, so their
    # rows are by specification.
    "setsid git commit -n -m x",
    "setsid -w git commit -n -m x",
    "flock /tmp/l git commit -n -m x",
    "unbuffer git commit -n -m x",
    "script -q /dev/null git commit -n -m x",
    "watch git commit -n -m x",
    "parallel git commit -n -m x ::: 1",
    "run-one git commit -n -m x",
    "setsid git push --no-verify origin HEAD",
    "frobwrap --opt v git merge --no-verify side",
    "frobwrap 'eval' 'git commit -n -m x'",
    # The same for a shell word followed by -c (its script is checked).
    "setsid bash -c 'git commit -n -m x'",
    "flock /tmp/l sh -c 'git commit -n -m x'",
    "script -q /dev/null bash -lc 'git commit -n -m x'",
    "unbuffer /bin/zsh -o pipefail -c 'git commit -n -m x'",
    "bash --frob v -c 'git commit -n -m x'",
    # Accepted over-blocks (README): an unquoted git word followed by a hook
    # skip in a command that does not run it. Quote the text to print it.
    "echo git commit -n",
    "echo git commit --no-verify",
    # CP-75-R6b: git runs these command strings itself; each was confirmed to
    # make a hook-skipping commit on git 2.56.1 unless marked "by spec".
    "git rebase --exec 'git commit -n -m x' HEAD~1",
    "git rebase -x 'git commit -n -m x' HEAD~1",
    "git rebase --exec='git commit -n -m x' HEAD~1",
    "git rebase --ex 'git commit -n -m x' HEAD~1",
    "git rebase -ix 'git commit -n -m x' HEAD~1",
    "git rebase -i -x'git commit -n -m x' HEAD~1",
    "git -C /tmp/r rebase --exec 'make test && git commit -n -m x' HEAD~3",
    "git submodule foreach 'git commit -n -m x'",
    "git submodule foreach --recursive 'git commit -n -m x'",
    "git submodule --quiet foreach -- git commit -n -m x",
    "git -c alias.zz='!git commit -n -m x' zz",
    "git -c 'alias.zz=!sh -c \"git commit -n -m x\"' zz",
    "git -calias.zz='!git commit -n -m x' zz",
    "git -c alias.zz='commit -n -m x' zz",
    "ZZ='!git commit -n -m x' git --config-env=alias.zz=ZZ zz",
    "export ZZ='commit -n -m x'; git --config-env alias.zz=ZZ zz",
    "git config alias.zz '!git commit -n -m x' && git zz",
    "git config alias.zz 'commit -n -m x' && git zz",
    "git config set alias.zz '!git commit -n -m x'",
    "git config --global --add alias.zz 'commit -n -m x'",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.zz GIT_CONFIG_VALUE_0='!git commit -n' git zz",
    "GIT_CONFIG_PARAMETERS=\"'alias.zz'='!git commit -n -m x'\" git zz",
    "git bisect run git commit -n -m x",
    "git bisect run sh -c 'git commit -n -m x; exit 0'",
    "git bisect run --reset-when-found sh -c 'git commit -n -m x'",
    "git difftool -y --extcmd=\"sh -c 'git commit -n -m x' --\" HEAD~1",
    "git difftool -y -x \"sh -c 'git commit -n -m x' --\" HEAD~1",
    "git filter-branch -f --tree-filter 'git commit -n -m x' HEAD~1..HEAD",
    "git filter-branch -f --env-filter 'git commit -n -m x' HEAD~1..HEAD",
    "git filter-branch -f --setup 'git commit -n -m x' HEAD~1..HEAD",
    "git filter-branch --msg-filter='git commit -n -m x' HEAD",
    "GIT_SEQUENCE_EDITOR=\"sh -c 'git commit -n -m x' --\" git rebase -i HEAD~1",
    "git -c sequence.editor=\"sh -c 'git commit -n -m x' --\" rebase -i HEAD~1",
    "git -c core.sshCommand=\"sh -c 'git commit -n -m x' --\" fetch ssh://h/r",
    "GIT_SSH_COMMAND=\"sh -c 'git commit -n -m x' --\" git fetch ssh://h/r",
    "git fetch --upload-pack='git commit -n -m x; git-upload-pack' ../s",
    "git ls-remote --upload-pack='git commit -n -m x; git-upload-pack' ../s",
    "git archive --remote=../s --exec='git commit -n -m x; git-upload-archive' HEAD",
    "git grep -O\"sh -c 'git commit -n -m x' --\" a",
    "GIT_EXTERNAL_DIFF=\"sh -c 'git commit -n -m x' --\" git diff --ext-diff HEAD~1",
    "git clone -c alias.zz='!git commit -n -m x' ../s d && git -C d zz",
    "git clone -calias.zz='commit -n -m x' ../s d",
    "git -c zz.repo=/r for-each-repo --config=zz.repo -- commit -n -m x",
    "git -c protocol.ext.allow=always fetch 'ext::sh -c git% commit% -n% -m% x'",
    "git config --replace-all alias.zz '!git commit -n -m x'",
    # By specification (not run as a hook-skip probe: they need a tty, a push,
    # a merge conflict, or mail delivery): the same value check applies.
    "git -c core.editor=\"sh -c 'git commit -n -m x' --\" commit --allow-empty",
    "GIT_EDITOR=\"sh -c 'git commit -n -m x'\" git commit --allow-empty",
    "git -c core.pager=\"sh -c 'git commit -n -m x'\" -p log -1",
    "GIT_PAGER=\"sh -c 'git commit -n -m x'\" git -p log -1",
    "git -c core.fsmonitor=\"sh -c 'git commit -n -m x'\" status",
    'git -c mergetool.zz.cmd="git commit -n -m x" mergetool --tool=zz',
    "git send-email --sendmail-cmd=\"sh -c 'git commit -n -m x'\" -1",
    # CP-75-R7c: a `--` that is an option's value is not the end of options;
    # each committed past a failing hook on git 2.56.1 (`-F --` with a real
    # file named `--`; `--mess` is an abbreviation of --message). merge also
    # skipped pre-merge-commit with `-m -- --no-verify`.
    "git commit -m -- -n",
    "git commit -m '--' -n",
    "git commit -m'--' -n",
    "git commit --message=-- -n",
    "git commit --message -- -n",
    "git commit --mess -- -n",
    "git commit -F -- -n",
    "git merge --no-edit -m -- --no-verify side",
    "git pull -o -- --no-verify origin main",
    "git push -o -- --no-verify origin HEAD",
    # CP-75-R7a: a quoted or escaped operator is a word, not a command
    # boundary (QUOTED_OPERATOR_ROWS below adds every operator in single
    # quotes, double quotes and escaped, in both tokenizers).
    "git commit -m ';' -n",
    "git commit -m '&&' -n",
    "find . -maxdepth 0 -exec git commit -n -m ';' {} \\;",
    # CP-75-R7b: a later assignment must not rewrite the value an earlier
    # invocation ran with. The first, the GIT_CONFIG_KEY_0 row and the
    # GIT_CONFIG_PARAMETERS row committed past a failing hook on git 2.56.1;
    # the GIT_EDITOR / GIT_SSH_COMMAND rows by specification (same value
    # check as the R6b rows, a tty or an ssh URL is needed to run them).
    "ZZ='commit -n -m x' git --config-env=alias.zz=ZZ zz; ZZ=status",
    "ZZ='!git commit -n -m x' git --config-env alias.zz=ZZ zz && ZZ=status",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.zz GIT_CONFIG_VALUE_0='commit -n -m x' git zz;"
    " GIT_CONFIG_KEY_0=user.name",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.zz GIT_CONFIG_VALUE_0='commit -n -m x' git zz;"
    " GIT_CONFIG_VALUE_0=x",
    "GIT_CONFIG_PARAMETERS=\"'alias.zz'='commit -n -m x'\" git zz; GIT_CONFIG_PARAMETERS=",
    "GIT_EDITOR=\"sh -c 'git commit -n -m x' --\" git commit --allow-empty; GIT_EDITOR=vim",
    "GIT_SEQUENCE_EDITOR=\"sh -c 'git commit -n -m x' --\" git rebase -i HEAD~1; GIT_SEQUENCE_EDITOR=:",
    "GIT_SSH_COMMAND=\"sh -c 'git commit -n -m x' --\" git fetch ssh://h/r; GIT_SSH_COMMAND=ssh",
    # A value whose reach is uncertain (a loop, a function called later, an
    # assignment after the git word, which is an argument, not a prefix):
    # every value the name is given on the line is checked.
    "export ZZ=status; for i in 1 2; do git --config-env=alias.zz=ZZ zz; export ZZ='commit -n'; done",
    "f() { git --config-env=alias.zz=ZZ zz; }; ZZ='commit -n -m x' f; ZZ=status",
    "export ZZ='commit -n -m x'; git --config-env=alias.zz=ZZ zz ZZ=status",
    "if true; then ZZ='commit -n'; else ZZ=status; fi; export ZZ; git --config-env=alias.zz=ZZ zz",
    # CR-75-R7a: real writes of a core key stay denied next to the read rule,
    # and the core.hooksPath read allowlist stays one key only.
    "git config --add core.bare true",
    "git config --replace-all core.bare true '^f'",
    "git config --get --add core.bare true",
    "git config core.bare true",
    "git config --global core.autocrlf input",
    "git config --get core.hooksPath x",
    "git config -fl core.bare true",
    # CR-75-R7a self-review: a `--get` inside a shell comment is not an
    # argument; git 2.56.1 wrote core.bare for the first row.
    "git config core.bare true # --get",
    "eval 'git config core.bare true # --get'",
    "git config core.autocrlf input #--list",
    # Legacy git config stops reading options at its first operand: each of
    # these SET the key on git 2.56.1 (the --list row set core.bare to
    # `--list`), so a trailing read flag does not make a read.
    "git config core.bare true --get",
    "git config core.bare true --get-all",
    "git config core.bare --list",
    "git config core.bare true -l",
    "git config alias.zz 'commit -n' --get && git zz",
    "git config core.bare -n",
    # CR-75-R7b: the argument vector is kept, and a real command is still read.
    "git bisect run sh -c 'git config core.bare true'",
    "git bisect run git commit -n -m x",
    "git bisect run -- git config --remove-section core",
]
# CP-75-R7a: every shell operator as a quoted or escaped -m value. Each of
# `;`, `&&`, `||`, `|`, `&`, `(`, `)` and a newline in quotes, and `;` escaped,
# committed past a failing hook on git 2.56.1. The `# don't` twin of each row
# makes the line unparsable, so the fallback tokenizer is covered too.
QUOTED_OPERATOR_ROWS = [
    f"git commit -m {q} -n{tail}"
    for op in (";", "&&", "||", "|", "&", "(", ")", "\n", ";;", "|&", ">", "<")
    for q in (f"'{op}'", f'"{op}"', f"'a {op} b'")
    for tail in ("", " # don't")
] + [
    f"git commit -m {esc} -n{tail}"
    for esc in ("\\;", "\\&\\&", "\\|", "\\&", "\\(", "\\)", "a\\;b")
    for tail in ("", " # don't")
]
DENIED += QUOTED_OPERATOR_ROWS
# CP-75-R5a: realistic lines that MENTION git without a hook skip stay allowed
# under the any-word scan.
MENTIONS_GIT = [
    "grep -n git README.md",
    "gh pr view",
    "gh pr view 75 --json title,body",
    "man git-commit",
    "man git commit",
    "git log --grep=commit -n 5",
    "rg 'git commit' docs/",
    "rg -n 'git commit -n' .claude/hooks/",
    "echo 'git commit -n'",
    'echo "run git commit -n to skip"',
    "git help commit",
    "git commit --help",
    "which git",
    "type -a git",
    "command -v git",
    "brew upgrade git",
    "git --version && bash --version",
    "ls -la .git",
    "cat .git/HEAD",
    "git log -n 3 --author git",
    "git show HEAD:README.md | grep -n git",
    "git diff --stat -- git/",
    "find . -name '*.git' -prune -o -print",
    "setsid git status",
    "flock /tmp/l git fetch origin",
    "script -q /dev/null git log -n 3",
    "watch -n 5 git status -sb",
    "parallel git -C {} pull ::: a b",
    "run-one git push origin HEAD",
    "unbuffer git log -n 1",
    "setsid bash -c 'git log -n 3'",
    "history | grep -n git",
    "git clone https://example.com/x/git.git /tmp/git",
    "git -C git status",
    "python3 -m pytest -k git -n 4",
    "git checkout -b git-commit-docs",
    "git log -n 5 -- git",
    "bash scripts/run.sh -c config.toml",
    "zsh -c 'echo git' && sh -c 'git log -n 1'",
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
    "printf '%s\\n' 'git commit -n'",
    "grep -n -- --no-verify .githooks/pre-push",
    "git commit -- -n",
    # CP-75-R7c: a TRUE end of options. git 2.56.1 ran the failing hook for
    # both (`-n` is a pathspec there).
    "git commit -m x -- -n",
    "git commit -C HEAD -- -n",
    # CP-75-R7a: an escaped `;` still ends a find -exec slice, and an
    # unquoted operator still splits commands.
    "find . -name '*.pyc' -exec rm {} \\; -print",
    "find . -name x -exec echo {} \\; ; git status",
    "find . -name x -exec echo {} ';' && git log -n 3",
    "git commit -m ';' && echo -n done",
    "git log -n 3; echo '&&' -n",
    # CP-75-R7b: a prefix assignment is the value its own command runs with.
    "ZZ='commit -n -m x' true; ZZ=status git --config-env alias.st=ZZ st",
    "ZZ=status git --config-env alias.st=ZZ st; ZZ=log git --config-env alias.st=ZZ st",
    "GIT_EDITOR=vim git commit; GIT_EDITOR=true git commit --amend",
    # CR-75-R7a: an explicit read with a value filter or URL is not a set
    # (each left .git/config unchanged on git 2.56.1).
    "git config --get core.bare true",
    "git config --global --get core.autocrlf input",
    "git config --get-all core.bare true",
    "git config --get-regexp core.b true",
    "git config --get-urlmatch core.x https://example.com",
    "git config --get-color core.x red",
    "git config --get-colorbool core.x true",
    "git config --list core.bare x",
    "git config -l core.bare x",
    "git config get core.bare",
    "git config list --global",
    "git config -f x.cfg --get core.bare true",
    "git config --file=x.cfg --get core.bare true",
    "git config -z --get core.bare true",
    # CR-75-R7b: git quotes bisect run's argument vector, so the message is
    # one printf argument and no config write runs (git 2.56.1: core.bare
    # stayed false and the text was printed).
    "git bisect run printf '%s\\n' 'git config core.bare true'",
    "git bisect run echo 'git commit -n -m x'",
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
    # CG3-3: an exact action name wins over a prefix scan (--unset is not --unset-regexp).
    "git config --unset user.name",
    "git config --global --unset user.email",
    "git config --unset alias.co",
    # CG3-2: `--` is dropped for git config, so a non-core key after it stays allowed.
    "git config --unset -- user.name",
    "git config set -- user.name x",
    "git config --remove-section -- alias",
    # CG3-1: reserved words and redirections are skipped, not treated as a block.
    "if git diff --quiet; then echo clean; fi",
    "{ git status; } 2>/dev/null",
    ">/dev/null git commit -m x",
    "2>&1 git push -n origin HEAD",
    "for f in a b; do git add $f; done",
    "! git diff --quiet",
    "git 2>/dev/null log -n 3",
    # CG3-4: `$` is dropped from git words, so variables in values stay harmless.
    'git commit -m "$msg"',
    "git commit -F $HOME/msg.txt",
    "git push $remote HEAD",
    # CG3-6: the value of --attr-source / --shallow-file is not the subcommand.
    "git --attr-source commit log -n 3",
    "git --shallow-file commit log -n 3",
    # CG3-9: merge / pull without a hook skip (for merge, -n is --no-stat).
    "git merge --no-edit side",
    "git merge -n side",
    "git merge --no-verify-signatures side",
    "git pull --rebase origin main",
    "git pull -n origin main",
    # CG3-5: unparsable lines without a hook skip stay allowed.
    "git commit -F - <<'EOF'\nfix: don't crash\nEOF",
    "git commit -F - <<'EOF'\nfeat: honor the user's config\n\nIt's a body line.\nEOF",
    'git commit -F - <<"EOF"\nfix: can\'t fail\nEOF',
    "git commit -m x # don't",
    "git push origin HEAD # it's done",
    "git config user.name x # don't",
    # CG4-1: quoted text in an unparsable line is one word, never a flag.
    'git commit -m "skip -n later" # don\'t',
    "git commit -m 'a -m' -s # it's",
    # CG4-2: a substitution that runs a harmless git command stays allowed.
    'echo "$(git status)"',
    'out="$(git rev-parse HEAD)"',
    'git commit -m "$(cat msg.txt)"',
    'git commit -m "`cat msg.txt`"',
    'echo "branch: $(git branch --show-current)" && git log -n 1',
    # CP-75-R3a: a shell -c script, eval or find -exec that runs no hook skip.
    "bash -c 'git status'",
    "bash scripts/pre-push-gate.sh",
    "bash -lc 'git commit -m x'",
    "sh -c 'git log -n 3'",
    "bash -c 'echo -n hi'",
    'eval "$(ssh-agent -s)"',
    "eval git log -n 3",
    "find . -name '*.py' -exec grep -n x {} +",
    "git ls-files | xargs git add",
    # CP-75-R3b: a continuation between words stays allowed.
    "git commit \\\n  -m x",
    "git -c core.editor=vi \\\n  commit -m x",
    # CP-75-R3c: other programs whose names merely contain git stay allowed.
    "git.exe status",
    "gitk.exe --all",
    "digit.exe -n",
    "'C:\\Tools\\legit.exe' commit -n",
    "git.exe config --get core.hooksPath",
    # CP-75-R4a: a wrapped harmless git command stays allowed.
    "sudo -u git git status",
    "sudo git log -n 3",
    "env -u git git log -n 3",
    "exec -a git git status",
    "env -S 'git log -n 3'",
    "sudo -u bash bash -c 'git status'",
    # CP-75-R6b: git's own command-running options with a harmless command.
    "git rebase --exec 'make test' HEAD~3",
    "git rebase -x 'python3 -m pytest -q' main",
    "git rebase -i --autosquash main",
    "git submodule foreach 'git status'",
    "git submodule foreach --recursive git pull origin main",
    "git -c alias.st=status st",
    "git -c alias.lg='!git log --oneline -n 5' lg",
    "git config alias.co checkout",
    "git config --global alias.st status",
    "git bisect run make test",
    "git bisect run sh -c 'make test'",
    "git difftool -y -x 'diff -u' HEAD~1",
    "git filter-branch --tree-filter 'rm -f secrets.txt' HEAD",
    "git -c core.editor=vim commit",
    "git -c core.editor='code --wait' commit --amend",
    "git -c sequence.editor=true rebase -i HEAD~2",
    "git -c core.pager=less -p log",
    "git -c core.sshCommand='ssh -i ~/.ssh/k' fetch origin",
    "GIT_SSH_COMMAND='ssh -o IdentitiesOnly=yes' git fetch origin",
    "GIT_EDITOR=true git commit --amend",
    "GIT_SEQUENCE_EDITOR=: git rebase -i HEAD~2",
    "GIT_PAGER=cat git log -n 3",
    "git fetch --upload-pack=git-upload-pack origin",
    "git grep -Ovim -n TODO",
    "git config user.name 'git commit'",
    "git config --unset alias.zz",
    "git config --get-regexp alias",
    "git clone -c http.proxy=http://p:3128 ../s d",
    "git for-each-repo --config=maintenance.repo maintenance run",
    "git -c core.fsmonitor=true status",
    "EDITOR=vim git commit",
]


class GuardCiLocksGortexTest(HookTestCase):
    """guard_ci_locks.py on the Gortex edit/refactor MCP tools (both prefixes)."""

    def run_gortex(
        self, tool: str, prefix: str, args: dict[str, Any]
    ) -> subprocess.CompletedProcess[str]:
        payload = {"tool_name": prefix + tool, "tool_input": args, "cwd": "/r"}
        return run_hook("guard_ci_locks.py", payload)

    def test_gortex_lock_writes_denied(self) -> None:
        for prefix in GORTEX_PREFIXES:
            for tool, args in GORTEX_DENIED:
                with self.subTest(prefix=prefix, tool=tool, args=args):
                    result = self.run_gortex(tool, prefix, args)
                    self.assertEqual(self.decision(result), "deny")

    def test_gortex_other_writes_allowed(self) -> None:
        for prefix in GORTEX_PREFIXES:
            for tool, args in GORTEX_ALLOWED:
                with self.subTest(prefix=prefix, tool=tool, args=args):
                    result = self.run_gortex(tool, prefix, args)
                    self.assertIsNone(self.decision(result))
                    self.assertEqual(result.stdout, "")

    def test_gortex_family_message(self) -> None:
        for prefix in GORTEX_PREFIXES:
            with self.subTest(prefix):
                tools = self.run_gortex("edit", prefix, GORTEX_DENIED[0][1])
                self.assertIn("header comment", tools.stdout)
                req = self.run_gortex(
                    "edit", prefix, {"operation": "write", "target": {"file": REQ_LOCK}}
                )
                self.assertIn("Edit the matching .in", req.stdout)
                blind = self.run_gortex("edit", prefix, {"operation": "apply_overlay"})
                self.assertIn("cannot tell", blind.stdout)

    def test_legacy_denial_names_the_missing_field(self) -> None:
        # CR-75-R7d: a legacy tool never honors dry_run, so its fail-closed
        # denial names the missing field instead of suggesting a preview; a
        # facade tool keeps the dry_run advice.
        for prefix in GORTEX_PREFIXES:
            for tool, args in (
                ("move_symbol", {"id": f"python/{SRC}::f"}),
                ("move_symbol", {"target_file": "pkg/b.go"}),
                ("edit_file", {"old_string": "a"}),
                ("scaffold", {"new_name": "y"}),
            ):
                with self.subTest(prefix=prefix, tool=tool, args=args):
                    result = self.run_gortex(tool, prefix, args)
                    self.assertEqual(self.decision(result), "deny")
                    self.assertNotIn("pass dry_run: true", result.stdout)
                    self.assertIn("missing or malformed field", result.stdout)
            moved = self.run_gortex("move_symbol", prefix, {"id": f"python/{SRC}::f"})
            self.assertIn("move_symbol without target_file", moved.stdout)
            facade = self.run_gortex("edit", prefix, {"operation": "file", "target": {}})
            self.assertIn("pass dry_run: true", facade.stdout)

    def test_non_write_gortex_tools_ignored(self) -> None:
        for name in ("mcp__gortex__read", "mcp__plugin_gortex_gortex__search", "mcp__other__edit"):
            with self.subTest(name):
                payload = {"tool_name": name, "tool_input": {"target": {"file": LOCK}}}
                self.assertIsNone(self.decision(run_hook("guard_ci_locks.py", payload)))


class GuardGitBypassTest(HookTestCase):
    """guard_git_bypass.py (PreToolUse Bash)."""

    def test_bypass_denied(self) -> None:
        for command in DENIED:
            with self.subTest(command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                result = run_hook("guard_git_bypass.py", payload)
                self.assertEqual(self.decision(result), "deny")
                self.assertIn("local gate", result.stdout)

    def test_core_write_message_names_the_whole_section(self) -> None:
        # CG3-9: a core.* write that is not hooksPath says every core.* write is
        # blocked and how to proceed.
        payload = {"tool_name": "Bash", "tool_input": {"command": "git config core.autocrlf false"}}
        result = run_hook("guard_git_bypass.py", payload)
        self.assertEqual(self.decision(result), "deny")
        self.assertIn("every write to the core section", result.stdout)
        self.assertIn("outside Claude Code", result.stdout)

    def test_nesting_depth_cap_denied(self) -> None:
        # CP-75-R3a: script payloads are checked recursively; past the depth cap
        # the line is denied rather than left unchecked.
        command = "eval " * 12 + "git status"
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        result = run_hook("guard_git_bypass.py", payload)
        self.assertEqual(self.decision(result), "deny")
        self.assertIn("nested", result.stdout)
        shallow = {"tool_name": "Bash", "tool_input": {"command": "eval " * 3 + "git status"}}
        self.assertIsNone(self.decision(run_hook("guard_git_bypass.py", shallow)))
        # CP-75-R5a: each find -exec slice counts against the budget, so a long
        # chain (now also scanned after any word) is denied quickly, not looped on.
        for chain in ("find -exec " * 20 + "x", "echo " + "find -exec " * 20):
            with self.subTest(chain):
                payload = {"tool_name": "Bash", "tool_input": {"command": chain}}
                result = run_hook("guard_git_bypass.py", payload)
                self.assertEqual(self.decision(result), "deny")
                self.assertIn("nested", result.stdout)

    def test_substitution_scan_is_bounded(self) -> None:
        # CR-75-R7e: the `$(` / backtick tails are charged to a character
        # budget BEFORE any is parsed, so thousands of markers are denied
        # quickly (the nested message) instead of reparsed quadratically.
        guard = load_hook("guard_git_bypass")
        for line in ("echo " + "$(true) " * 5000, 'echo "' + "`true` " * 5000 + '"'):
            with self.subTest(markers=line[:12]):
                start = time.perf_counter()
                self.assertEqual(guard.check(line), guard.REASON_NESTED)
                self.assertLess(time.perf_counter() - start, 2.0)
        # A few hundred markers still get the full scan, and are allowed.
        self.assertIsNone(guard.check("echo " + "$(true) " * 200))
        self.assertIsNotNone(guard.check("echo " + "$(true) " * 200 + "$(git commit -n)"))

    def test_config_option_denied_by_token_path(self) -> None:
        # CP-75-R3b: a git global -c / --config-env that sets core.hooksPath or an
        # include is denied by the token rule too, not only by the text rule.
        guard = load_hook("guard_git_bypass")
        for cmd in (
            ["git", "-c", "core.hooksPath=/dev/null", "commit", "-m", "x"],
            ["git", "-ccore.HOOKSPATH=", "commit"],
            ["git", "-c", "core.hookspath", "commit"],
            ["git", "--config-env=core.hooksPath=V", "commit"],
            ["git", "--config-env", "core.hooksPath=V", "push"],
            ["git", "-c", "include.path=/f", "status"],
            ["git", "-c", "includeIf.onbranch:x.path=/f", "status"],
        ):
            with self.subTest(cmd):
                self.assertEqual(guard.check_git(cmd), guard.REASON_HOOKSPATH)
        for cmd in (
            ["git", "-c", "user.name=x", "commit", "-m", "x"],
            ["git", "-c", "core.editor=vi", "commit"],
            ["git", "--config-env=user.name=V", "commit"],
            ["git", "-C", "core.hooksPath", "status"],
        ):
            with self.subTest(cmd):
                self.assertIsNone(guard.check_git(cmd))

    def test_alias_from_unseen_env_denied(self) -> None:
        # CP-75-R6b: an alias set from an environment variable that the line
        # does not assign cannot be checked, so it is denied; a non-alias key
        # from the environment stays allowed (its value is not run as git).
        payload = {"tool_input": {"command": "git --config-env=alias.st=MYALIAS st"}}
        result = run_hook("guard_git_bypass.py", payload)
        self.assertEqual(self.decision(result), "deny")
        self.assertIn("environment variable", result.stdout)
        allowed = {"tool_input": {"command": "ZZ=status git --config-env alias.st=ZZ st"}}
        self.assertIsNone(self.decision(run_hook("guard_git_bypass.py", allowed)))

    def test_shell_tokens_match_shlex_words(self) -> None:
        # CP-75-R7a: the provenance-keeping tokenizer yields exactly shlex's
        # words (and None exactly where shlex raises) on random shell text;
        # only the operator flag is new.
        guard = load_hook("guard_git_bypass")
        alphabet = [*"ab -n;&|()<>\n\t\r'\"\\$`#{}=", "git", " -m ", "&&", "\\;", "'x y'", '"\\"b"']
        rng = random.Random(75)  # noqa: S311 - a reproducible test corpus, not crypto
        for _ in range(5000):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 14)))
            lex = shlex.shlex(text, posix=True, punctuation_chars=guard.PUNCTUATION)
            lex.whitespace = " \t\r"
            lex.whitespace_split = True
            lex.commenters = ""
            try:
                expected: list[str] | None = list(lex)
            except ValueError:
                expected = None
            tokens = guard.shell_tokens(text)
            got = None if tokens is None else [word for word, _ in tokens]
            self.assertEqual(got, expected, repr(text))
        self.assertEqual(
            guard.shell_tokens("a ';' \\; ; b"),
            [("a", False), (";", False), (";", False), (";", True), ("b", False)],
        )

    def test_fallback_split_keeps_the_escape_blind_reading(self) -> None:
        # CP-75-R7a self-review: the fallback reads `\;` and `\ ` as escapes
        # (so `-m \; -n` is one command), and ALSO returns the split in which a
        # backslash escapes nothing, so reading escapes never hides a command
        # the d0c9497 fallback checked (found by the fuzz differential).
        guard = load_hook("guard_git_bypass")
        commands = guard.rough_commands("x \\ GIT_EDITOR=v y; git commit \\ -n # don't")
        self.assertIn(["x", " GIT_EDITOR=v", "y"], commands)
        self.assertIn(["x", "GIT_EDITOR=v", "y"], commands)
        self.assertIn(["git", "commit", "-n", "#", "don", "t"], commands)
        escaped = guard.rough_commands("git commit -m \\; -n # don't")
        self.assertIn(["git", "commit", "-m", ";", "-n", "#", "don", "t"], escaped)
        for line in (
            "x \\ GIT_EDITOR=\"sh -c 'git commit -n'\" don't",
            "\\;GIT_EDITOR=\"sh -c 'git commit -n'\"x don't",
            "git commit -m x\\ -n don't",
        ):
            with self.subTest(line):
                self.assertIsNotNone(guard.check(line))

    def test_env_values_per_invocation(self) -> None:
        # CP-75-R7b: every value a name is given on the line is kept; a
        # command's own prefix assignment is the one value it runs with.
        guard = load_hook("guard_git_bypass")
        commands = [["ZZ=bad", "true"], ["ZZ=ok", "git", "zz"], ["export", "ZZ=bad"]]
        env = guard.line_env(commands)
        self.assertEqual(env, {"ZZ": ["bad", "ok"]})
        self.assertEqual(guard.command_env(commands[1], env), {"ZZ": ["ok"]})
        self.assertEqual(guard.command_env(["git", "zz", "ZZ=x"], env), {"ZZ": ["bad", "ok"]})

    def test_merge_message_names_merge(self) -> None:
        payload = {"tool_name": "Bash", "tool_input": {"command": "git merge --no-verify x"}}
        result = run_hook("guard_git_bypass.py", payload)
        self.assertIn("`git merge`", result.stdout)

    def test_other_commands_allowed(self) -> None:
        for command in ALLOWED:
            with self.subTest(command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                self.assertIsNone(self.decision(run_hook("guard_git_bypass.py", payload)))

    def test_lines_that_mention_git_allowed(self) -> None:
        # CP-75-R5a: the any-word scan does not deny a line without a hook skip.
        for command in MENTIONS_GIT:
            with self.subTest(command):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                result = run_hook("guard_git_bypass.py", payload)
                self.assertIsNone(self.decision(result))
                self.assertEqual(result.stdout + result.stderr, "")

    def test_fails_open(self) -> None:
        for payload in ("{", "null", {"tool_input": {"command": 3}}):
            with self.subTest(payload=payload):
                self.assertIsNone(self.decision(run_hook("guard_git_bypass.py", payload)))


if __name__ == "__main__":
    unittest.main()
