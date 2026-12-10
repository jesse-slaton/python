# Claude Code project hooks

Wired up in `.claude/settings.json` (project scope, committed). That file holds
hooks only; permission grants stay in each user's own settings. Every script
is Python 3 stdlib, reads the hook input JSON on stdin, and FAILS OPEN: a
malformed input or an internal error never blocks a tool call, it just means
the hook did nothing.

| Script | Event / matcher | What it does |
| --- | --- | --- |
| `guard_ci_locks.py` | PreToolUse `Edit\|Write\|MultiEdit\|NotebookEdit` | Denies edits of the generated hash locks (`.github/ci-requirements/*.lock`, `.github/ci-tools/*.lock`) and points at `bash scripts/check-ci-locks-fresh.sh --write` for the `ci-requirements` locks (edit the `.in` first) and at the regeneration recipe in the file's header comment for `ci-tools/lock-tools.lock` (it has no `.in`). Paths are normalized (`..` collapsed, relative paths resolved against the hook input `cwd`) and the directory names match case-insensitively. `MultiEdit` is kept in the matchers: Context7 was not reachable during this round, so its removal from current Claude Code was not confirmed (a stale matcher alternative is harmless). |
| `guard_git_bypass.py` | PreToolUse `Bash` | Denies commands that skip or rewire the repo's git hooks (the local gate): hook-skipping `git commit` / `git push` flags, and anything that can change `core.hooksPath`. Rules below. |
| `_hookio.py` | (shared) | stdin parsing and the PreToolUse deny output. |

A deny is exit 0 with `{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"permissionDecision": "deny", "permissionDecisionReason": ...}}` on stdout; the
reason is shown to Claude.

## `guard_git_bypass.py` rules

It does not try to parse every git, env and config syntax (two review rounds
found bypasses in that approach). It uses a few simple rules that fail toward
DENY. It catches honest mistakes, not deliberate evasion; the server-side
ruleset on main is the enforcement.

1. **Commit / push hook skips** (token-based, `shlex` split; backslash-newline
   continuations are joined first). Denied: `git commit` with `--no-verify`, or
   `-n` alone or inside a short-flag cluster (`-nm`, `-sn`); `git push` with
   `--no-verify` (for push, `-n` is `--dry-run` and stays allowed). Any
   abbreviation of `--no-verify` of 6+ characters is denied too: git accepts
   unambiguous prefixes (`--no-veri` works; `--no-v` .. `--no-ver` are
   ambiguous with `--no-verbose` in git 2.56 and are denied anyway). git is
   found at the start of a command, after `NAME=VALUE` prefixes, after any
   wrapper (`env`, `env -i`, `sudo -u x`, `nice -n 5`, `timeout 60`, `xargs`,
   ...; wrapper options are skipped by searching for the git word), and as
   `git-commit`. Quoted text (a commit message) is one token and never matches.
2. **core.hooksPath, by text.** A line is denied when its text (quotes,
   backslashes and `$` removed, lowercased) mentions `hookspath`,
   `include.path`, `includeif.` or an `[include` section AND mentions git (a
   `git` word, `GIT_CONFIG_*`, `gitconfig`). This covers `-c` / `-ccore...` /
   `--config-env`, `GIT_CONFIG_COUNT` / `GIT_CONFIG_KEY_<n>` /
   `GIT_CONFIG_PARAMETERS` whatever sets them (a prefix, `env -i`,
   `env --ignore-environment`, `env -u X`, `export`, `declare -x`), quote or
   escape splitting (`core.hoo''ksPath`, `core.hoo$'k'sPath`), hand edits of
   `.git/config`, and `sh -c '...'` strings. Config includes are in scope
   because an included file can set `core.hooksPath`. Only exception: a
   **plain read**, where every command on the line that mentions the key is
   `git [-C dir] config [--get|--get-all|get] [--global|--system|--local|--worktree|--show-origin|--show-scope] <one key>`
   with nothing else in that command (no redirection).
3. **`git config` actions on the core section.** Denied always: `--edit`, `-e`
   (also in a cluster such as `-ze`), `git config edit`, and `--unset-regexp`
   with any regex (a regex can match `core.hooksPath` in ways a text check
   cannot decide). Denied when any argument is the `core`, `include` or
   `includeIf` section or a key in it (case-insensitive): set (`git config
   core.x v`, `set`), `--add`, `--replace-all`, `--unset`, `--unset-all`,
   `unset`, `--remove-section` / `remove-section`, and `--rename-section` /
   `rename-section` in EITHER direction (`--rename-section foo core` moves
   `foo.hooksPath` into core). Long action flags match any prefix of 2+
   characters (`--edi`, `--ren`, `--rem`, `--rep`, `--unset-a`), as git's
   parse-options accepts unambiguous prefixes; an ambiguous one (`--re`,
   `--un`) is a git error, so denying it costs nothing. Checked against every
   option in `git config -h` (git 2.56.1): the only other real option sharing
   a 2+ char prefix is `--regexp`, which exists only under `git config get`,
   and `get` / `list` are never denied by this rule.

Named false positives (accepted; each fails toward deny):

- Any line that mentions `hookspath` (or `include.path` / `includeIf.`) next to
  git and is not the plain read, even harmlessly: a commit message such as
  `git commit -m "core.hooksPath ..."`, `export GIT_CONFIG_KEY_0=core.hooksPath`
  on its own, `GIT_CONFIG_VALUE_0=core.hooksPath` as a value, and a plain read
  with a redirect (`git config --get core.hooksPath 2>/dev/null`). Use the bare
  read. File names such as `lib-hookspath.sh` and `hookspath_scan` do not match.
- Any `git config` write to any `core.*` key (`git config core.autocrlf false`),
  not only `core.hooksPath`: the section is shared and renames/regex unsets
  make per-key reasoning unreliable. Reads of `core.*` stay allowed.
- `git config --unset-regexp` for any regex, and every `--edit` / `-e`.
- `#` is not treated as a comment, so `git commit -m x # --no-verify` is denied
  (treating it as a comment would also cut `fix#1` and hide a later `-n`).

Accepted gaps (a text guard cannot see these):

- `GIT_CONFIG_GLOBAL` / `GIT_CONFIG_SYSTEM` pointing at another file, which
  could carry `core.hooksPath`. The file's content cannot be inspected from the
  command line (it may not exist yet, or be written by an earlier command), and
  denying every redirect would break legitimate scripted use such as isolated
  test configs.
- Commands built at runtime: a key assembled from variables
  (`k=core.hooks; git config "${k}Path" x`), `eval`, base64 or other decoding,
  aliases, and scripts or files run from the command line.
- An unparsable line (an unterminated quote) skips rules 1 and 3; rule 2 still
  applies to its raw text.

Tests: `tests/test_claude_hooks.py`. They run in CI through the repo-level `pytest tests` step added by the separate PR #73 (not yet merged, so until it lands CI does not run them); run locally with `python3 -m unittest tests.test_claude_hooks`.
