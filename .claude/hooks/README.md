# Claude Code project hooks

Wired up in `.claude/settings.json` (project scope, committed). That file holds
hooks only; permission grants stay in each user's own settings. Every script
is Python 3 stdlib, reads the hook input JSON on stdin, and FAILS OPEN: a
malformed input or an internal error never blocks a tool call, it just means
the hook did nothing.

| Script | Event / matcher | What it does |
| --- | --- | --- |
| `guard_ci_locks.py` | PreToolUse `Edit\|Write\|MultiEdit\|NotebookEdit` | Denies edits of the generated hash locks (`.github/ci-requirements/*.lock`, `.github/ci-tools/*.lock`) and points at `bash scripts/check-ci-locks-fresh.sh --write` for the `ci-requirements` locks (edit the `.in` first) and at the regeneration recipe in the file's header comment for `ci-tools/lock-tools.lock` (it has no `.in`). Paths are normalized (`..` collapsed, relative paths resolved against the hook input `cwd`) and the directory names match case-insensitively. `MultiEdit` is kept in the matchers: Context7 was not reachable during this round, so its removal from current Claude Code was not confirmed (a stale matcher alternative is harmless). |
| `guard_git_bypass.py` | PreToolUse `Bash` | Denies `git commit --no-verify` / `-n` (also inside a short-flag cluster such as `-nm`), `git push --no-verify`, abbreviations of it of 6+ characters (`--no-v`...; git accepts any unambiguous prefix, and denying the ambiguous short forms too is deliberate), backslash-newline continued command lines, and writes of `core.hooksPath` (`git config [--global|--system|--local|--worktree] core.hooksPath VALUE` including an empty value, `--unset`, `--replace-all`, `--remove-section core`, `--rename-section core X`, `--edit`, `git config set/unset/remove-section/rename-section/edit`, `git -c core.hooksPath=...` and the attached `-ccore.hooksPath=...`, `git --config-env[=| ]core.hooksPath=ENV`, and the environment forms `GIT_CONFIG_KEY_<n>=core.hooksPath` and `GIT_CONFIG_PARAMETERS` mentioning it, as a prefix, after `env`, or via `export` earlier on the line). Names compare case-insensitively. The repo's git hooks are the local gate. |
| `_hookio.py` | (shared) | stdin parsing and the PreToolUse deny output. |

A deny is exit 0 with `{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"permissionDecision": "deny", "permissionDecisionReason": ...}}` on stdout; the
reason is shown to Claude.

`guard_git_bypass.py` matches tokens from a `shlex` split, so text inside a
quoted argument (a commit message mentioning `--no-verify`) never matches, and
an unparsable line is allowed. It is conservative by design: it catches honest
mistakes, not deliberate evasion (`bash -c '...'`, aliases, scripts). The
server-side ruleset on main is the enforcement.

Accepted gap: `GIT_CONFIG_GLOBAL` / `GIT_CONFIG_SYSTEM` pointing at another file (which could carry `core.hooksPath`) is not denied. The file's content cannot be inspected reliably from the command line (it may not exist yet, or be written by an earlier command), and denying every redirect would break legitimate scripted use such as isolated test configs.

Tests: `tests/test_claude_hooks.py`. They run in CI through the repo-level `pytest tests` step added by the separate PR #73 (not yet merged, so until it lands CI does not run them); run locally with `python3 -m unittest tests.test_claude_hooks`.
