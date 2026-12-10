# Claude Code project hooks

Wired up in `.claude/settings.json` (project scope, committed). That file holds
hooks only; permission grants stay in each user's own settings. Every script
is Python 3 stdlib, reads the hook input JSON on stdin, and FAILS OPEN: a
malformed input or an internal error never blocks a tool call, it just means
the hook did nothing. The one deliberate exception is a well-formed Gortex
write whose target cannot be determined, which the lock guard denies (below).

| Script | Event / matcher | What it does |
| --- | --- | --- |
| `guard_ci_locks.py` | PreToolUse `Edit\|Write\|MultiEdit\|NotebookEdit` plus the Gortex write tools `edit`, `refactor`, `edit_file`, `write_file`, `edit_symbol`, `batch_edit`, `apply_code_action`, `export_graph`, `generate_docs`, `generate_wiki`, `generate_skill`, `move_symbol`, `scaffold`, `inline_symbol`, `safe_delete_symbol` under both prefixes (`mcp__gortex__`, `mcp__plugin_gortex_gortex__`), spelled out in the matcher | Denies edits of the generated hash locks (`.github/ci-requirements/*.lock`, `.github/ci-tools/*.lock`) and points at `bash scripts/check-ci-locks-fresh.sh --write` for the `ci-requirements` locks (edit the `.in` first) and at the regeneration recipe in the file's header comment for `ci-tools/lock-tools.lock` (it has no `.in`). Paths are normalized (`..` collapsed, relative paths resolved against the hook input `cwd`), then matched a second time with every symlink resolved (`os.path.realpath`; a relative path without a `cwd` is taken against `$CLAUDE_PROJECT_DIR`), so `alias/lint.lock` where `alias` links to `.github/ci-requirements`, or a link whose target is a lock file, is denied, and a symlinked checkout still matches on its lexical path. A path that does not exist yet resolves through its existing parents. A file path that exists is also compared by `(st_dev, st_ino)` with every current lock file (both lock directories are listed at hook time, under the checkout the hook lives in, `$CLAUDE_PROJECT_DIR`, and every ancestor of the hook input `cwd` and of the target), so a hard link to a lock (`ln .github/ci-tools/lock-tools.lock alias.lock`, then an edit of `alias.lock`) is denied whatever its name or directory; the message names the lock it links to. Only a positive match denies: a target that does not exist yet cannot be a hard link, and a stat failure leaves the other checks to decide. A hard link between two non-lock files stays allowed. Every path field a tool input carries is checked (`file_path`, `notebook_path`, `path`, `file`, `source`, `destination`, `output_path`, `target_file`, and `output_dir` as a directory), never only the first one set: a `NotebookEdit` with a harmless `file_path` and a lock in `notebook_path` is denied, whichever comes first. A Gortex input is scanned the same way (the input, its `target` and `options`, and each `changes[]` / `edits[]` item) on top of the per-operation fields below. The message family comes from the first path that matches, and the directory names match case-insensitively. Directory-shaped targets (below) get the same two checks. The Gortex MCP edit tools are covered too (Gortex section below). `MultiEdit` is kept in the matchers: Context7 was not reachable during this round, so its removal from current Claude Code was not confirmed (a stale matcher alternative is harmless). |
| `guard_git_bypass.py` | PreToolUse `Bash` | Denies commands that skip or rewire the repo's git hooks (the local gate): hook-skipping `git commit` / `git push` / `git merge` / `git pull` flags, and anything that can change `core.hooksPath`. Rules below. |
| `_hookio.py` | (shared) | stdin parsing and the PreToolUse deny output. |

A deny is exit 0 with `{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"permissionDecision": "deny", "permissionDecisionReason": ...}}` on stdout; the
reason is shown to Claude.

## `guard_ci_locks.py` and the Gortex tools

In this environment most edits go through the Gortex MCP tools, not the native
ones, so the lock guard also matches `edit` and `refactor` under both tool-name
prefixes (`mcp__gortex__` and the plugin form `mcp__plugin_gortex_gortex__`),
plus the legacy write tools (the same set the user's global Gortex hook
matches, and `apply_code_action` / `export_graph`), plus the catalog tools
that write to disk: `generate_docs`, `generate_wiki`, `generate_skill`,
`move_symbol`, and `scaffold` / `inline_symbol` / `safe_delete_symbol` (which
write the file named in their symbol `id`). Their schemas are not all
confirmed (`gortex tools describe` does not list the preset-gated ones), so
they fail closed when no path field is recognized. Gortex tools that write
nothing to the repo are not matched. Per `operation` (facade tools) or tool name (legacy):

| Operation | Paths checked | When the target is unknown |
| --- | --- | --- |
| any, with `dry_run: true` | none (nothing is written) | allowed |
| edit `file`, `write`; refactor `apply_code_action`, `fix_all` | `target.file` | deny (fail closed) |
| edit with the `operation` key absent, `target.file` (a string) as the only selector, and only the fields of the verified `file` shape (`target`, `match`, `replacement`, `content`, `dry_run`, `guard`, `options`, `view`) | `target.file`, as for edit `file` (Gortex infers `file` from that selector) | deny for an empty `target.file`; any other field (`changes`, `edits`, `destination`, ...), a second selector, or an empty or null `operation` fails closed |
| edit `batch` | each `changes[]` item: `edit_file` / `delete_file` `path`, `move_file` `source` and `destination`, `edit_symbol` the file in `id` | deny for a missing path, an `edit_symbol` `id` that names no file (missing, empty, not a string, no `::`, or nothing before it), a non-object item or an unknown `op`; no `changes` is a status query and is allowed |
| edit `symbol`, `scaffold`; refactor `rename`, `delete`, `inline` | the file part of `target.symbol` (`<repo>/<repo-relative path>::<name>`) | allowed: a lock file holds no symbols, so these cannot write one (a rename's edits to other files touch only symbol references); a missing `target.symbol` is allowed (Gortex rejects it), but one that names no file (empty, not a string, no `::`, or nothing before it) is denied |
| refactor `move` | the symbol's file and `destination` | deny when `destination` is missing |
| edit `docs`, `export_graph` | `options.output_path` as a file; `options.output_dir` as a directory | inline output when unset: allowed |
| edit `wiki`, `skill` | `options.output_dir` as a directory (`wiki` defaults to `wiki`) | allowed: the defaults are outside the lock dirs |
| edit `apply_overlay`, any unknown operation, a missing operation on refactor or with no string `target.file` (for example only `target.symbol` or `target.query`) | none can be read from the input | deny (fail closed) |
| legacy `edit_file`, `write_file`, `edit_symbol`, `batch_edit`, `apply_code_action`, `export_graph`, `generate_docs`, `generate_wiki`, `generate_skill`, `move_symbol`, `scaffold`, `inline_symbol`, `safe_delete_symbol` | every likely path field: `path`, `file_path`, `file`, `source`, `destination`, `output_path`, `target_file` (files), `output_dir` (directory), `id` (the symbol's file, the part before `::`), and the same in each `edits[]` / `changes[]` item; `dry_run` is not honored | deny when no field is recognized, a field is not a string, an `id` has no file part (no `::`, or nothing before it), or an item has no path (an `edits` / `changes` given as a JSON-encoded string is decoded first; a decode failure is denied; a `batch_edit` with only a `transaction_id` is a status query: allowed); `move_symbol` without `id` or `target_file` and `scaffold` / `inline_symbol` / `safe_delete_symbol` without `id` are denied too (`export_graph` and the `generate_*` tools with no output field return inline: allowed) |

A directory is denied when it is a lock directory or inside one. A
`move_file` / refactor `move` destination, an `output_path` (both tool
families) and a `move_symbol` `target_file` may name a directory, so each is checked as a file AND as a
directory: `.github/ci-tools/` (with or without the slash) is denied. Symbol ids
carry the repo name first (`python/.github/...`); the check matches the last
three path parts, so the prefix does not matter. The schemas come from the
Gortex `capabilities` tool (facade-v1). Coexisting with Gortex's own hooks
(`gortex hook` on PreToolUse `*` and the other events, from the user's global
settings): this hook never modifies `tool_input`, prints nothing unless it
denies, and runs in about 25 ms. Do not run `gortex init` here: it would merge
permissions into this tracked settings file, which must hold hooks only.

## `guard_git_bypass.py` rules

It does not try to parse every git, env and config syntax (two review rounds
found bypasses in that approach). It uses a few simple rules that fail toward
DENY. It catches honest mistakes, not deliberate evasion; the server-side
ruleset on main is the enforcement.

Before any rule runs, backslash-newline continuations are removed from the
line, as the shell does before it splits words, so a continuation inside a
word (`core.hooks\<newline>Path`, `--no-ver\<newline>ify`, `gi\<newline>t`)
hides nothing from the text rule or the token rules.

1. **Commit / push / merge hook skips** (token-based, `shlex` split).
   Denied: `git commit`
   with `--no-verify`, or `-n` alone or inside a short-flag cluster (`-nm`,
   `-sn`); `git push`, `git merge` and `git pull` with `--no-verify` (merge
   and pull skip pre-merge-commit and commit-msg with it, verified on git
   2.56.1; for push `-n` is `--dry-run`, for merge and pull `--no-stat`, and
   stays allowed). Any
   abbreviation of `--no-verify` of 6+ characters is denied too: git accepts
   unambiguous prefixes (`--no-veri` works; `--no-v` .. `--no-ver` are
   ambiguous with `--no-verbose` in git 2.56 and are denied anyway). git is
   found at the start of a command, after shell reserved words (`{`, `!`,
   `if`, `then`, `elif`, `else`, `do`, `while`, `until`), after redirections
   and their targets (`>/dev/null`, `2>&1`, `<f`, `&>log`, a bash `{fd}>x`), after `NAME=VALUE`
   prefixes, after any wrapper (`env`, `env -i`, `sudo -u x`, `nice -n 5`,
   `timeout 60`, `time`, `exec`, `command`, `coproc`, `function`, `xargs`,
   `doas`, `stdbuf`, `ionice`, `chrt`, `taskset`, `nohup`, ...; each
   wrapper's own options and their values are stepped over from a table of
   its options, short and long, so `sudo -u git git commit -n`, `env -u git
   git commit -n` and `xargs -I git git commit -n` check the git that runs,
   not the option value; the first git word after the wrapper is checked as
   well, and a wrapper option not in the table makes the guard check every
   later word; `env -S '...'` / `--split-string` is checked as a script), and,
   as the backstop that closes the class, after ANY word: every word of a
   simple command that is a git program name is checked as the start of a git
   invocation wherever it stands, so a wrapper missing from the tables
   (`setsid`, `setsid -w`, `flock FILE`, `unbuffer`, `script -q FILE`,
   `watch`, `parallel ... ::: 1`, `run-one`, or any other) cannot hide one
   (`script` and `watch` were confirmed to skip a failing hook on bash 5.3 /
   git 2.56.1; the others are not installed on the test machine), inside a
   subshell or `<(...)`, inside a command substitution `$(...)` or backticks
   (also inside double quotes: `out="$(git commit -n)"`, `echo "`...`"`), and
   as `git-commit`. Program names match on the basename (`/` or `\`
   separators), case-insensitively and without a `.exe` / `.cmd` / `.bat`
   suffix: `GIT`, `git.exe`, `GIT.EXE`, `"C:\Program Files\Git\cmd\git.exe"`
   (Git for Windows, WSL interop; by specification, not confirmed on a
   Windows git). A script passed as text is checked by all three rules,
   recursively: the `-c` script of a shell (`sh`, `bash`, `zsh`, `dash`,
   `ksh`, `mksh`, `ash`, `yash`, `rbash`, as a bare name, a path such as
   `/bin/bash`, or `busybox sh`, also after a wrapper such as `env` or
   `nice`, or after any word at all as above, `setsid bash -c '...'`;
   combined flags `-lc` / `-ec`, `-o pipefail -c` and `-c -- 'cmd'`
   included, and for a shell word after any word also the token after any
   later `-c` cluster, past options the guard cannot read) and the joined
   arguments of `eval` (`eval 'git commit -n'`).
   The command a `find -exec` / `-execdir` / `-ok` / `-okdir` runs is
   checked as a command, as is the one `xargs` runs. Scripts nested deeper
   than 8 levels, or more than 256 nested checks on one line (each script and
   each `find -exec` slice counts), are denied
   (the guard would otherwise stop looking). A redirection between `git` and its subcommand
   (`git 2>/dev/null commit`) is skipped too. `$` is dropped from every word
   first, so ANSI-C and locale quoting (`$'--no-verify'`, `$"-n"`,
   `--no-$'v'erify`) match like the bare word. Only an unquoted operator
   ends a command: a quoted or escaped `;`, `&&`, `||`, `|`, `&`, `(`, `)` or
   newline (`git commit -m ';' -n`, `-m \;`) is a word, in the normal
   tokenizer (shlex's words, plus a mark on each unquoted operator run) and
   in the fallback one. Quoted text (a commit message)
   is one token and never matches, EXCEPT the text after a `$(` or backtick:
   that is read as commands up to the end of the line, so a quoted message
   that spells out a substitution running a hook-skipping git command
   (`git commit -m "see $(git commit -n)"`) is denied (fails toward deny).
   Reading every tail is quadratic in the number of markers, so the tails
   of one line (nested scripts included) share a budget of 4,000,000
   characters, charged before any tail is parsed; past it the line is
   denied with the nesting message. Real PR bodies passed as
   `--body "$(cat <<'EOF' ...)"` read about 0.1 M; 5,000 `$(true)` markers
   are denied in milliseconds. A command the tails repeat is checked once,
   and each repeat is charged the nested-check budget its first check used,
   so the 256-check cap falls at the same point as before.
   **Commands git runs itself** are checked by all three rules too, as a
   class (each counts against the same nesting budget): the value of every
   git option that takes a command, `rebase --exec` / `-x` (also `--exec=`,
   an abbreviation such as `--ex`, and a cluster such as `-ix`), `difftool
   --extcmd` / `-x`, `filter-branch --setup` and every `--*-filter`,
   `--upload-pack` (fetch, pull, clone, ls-remote), `--receive-pack` / `push
   --exec`, `archive --exec`, `grep -O<pager>`, `send-email --sendmail-cmd`
   and the other `--*-cmd`; the command of `submodule foreach [--recursive]`
   and of `bisect run`; the git command `for-each-repo` runs; an `ext::`
   URL's command; and EVERY config value set on the line, by global `-c` /
   `--config-env`, `clone -c`, `git config <key> <value>` (and `set`,
   `--add`, `--replace-all`), `GIT_CONFIG_KEY_<n>` / `GIT_CONFIG_VALUE_<n>`
   or `GIT_CONFIG_PARAMETERS`. An alias body is checked as a shell command
   when it starts with `!` and as git arguments otherwise (`alias.c=commit
   -n` makes `git c` a `git commit -n`); any other value is checked as a
   shell command as it stands, which covers every key whose value git runs
   (`core.editor`, `sequence.editor`, `core.pager`, `pager.<cmd>`,
   `core.sshCommand`, `core.fsmonitor`, `diff.external`,
   `difftool.<tool>.cmd`, `mergetool.<tool>.cmd`, `credential.helper`,
   ...) without a list that could miss one, while a value such as
   `core.editor=vim` or a user name stays allowed. The values of
   `GIT_EDITOR`, `GIT_SEQUENCE_EDITOR`, `GIT_PAGER`, `GIT_SSH`,
   `GIT_SSH_COMMAND`, `GIT_EXTERNAL_DIFF`, `GIT_ASKPASS`, `EDITOR`,
   `VISUAL` and `PAGER` assigned on the line are checked as shell commands.
   `--config-env alias.<name>=<VAR>` takes its value from `VAR` when the
   line assigns it, and is denied when it does not (the alias cannot be
   read). Environment values are resolved per invocation: a `NAME=VALUE`
   prefix of the command that runs git is the one value that command sees,
   and any other name is checked with EVERY value it is given anywhere on
   the line (a bare `X=v` statement, `export`, a loop, a branch, a function
   called later), so a later `ZZ=status` cannot rewrite the value an earlier
   `git --config-env alias.zz=ZZ zz` ran with. The same holds for
   `GIT_CONFIG_KEY_<n>` / `GIT_CONFIG_VALUE_<n>` (every key paired with every
   value), `GIT_CONFIG_PARAMETERS` and the `GIT_*_EDITOR` / SSH variables. Confirmed to make a hook-skipping commit on git 2.56.1: rebase
   `--exec` / `-x` / `--exec=` / `--ex` / `-ix`, `submodule foreach` (with
   and without `--recursive`), a `!` alias and a plain alias by `-c`,
   `--config-env`, `clone -c`, `git config alias.x` then use,
   `GIT_CONFIG_KEY_0` / `VALUE_0` and `GIT_CONFIG_PARAMETERS`, `bisect run`,
   `difftool -x` / `--extcmd`, `filter-branch --setup` / `--env-filter` /
   `--tree-filter`, `GIT_SEQUENCE_EDITOR` and `-c sequence.editor` on
   `rebase -i`, `-c core.sshCommand` and `GIT_SSH_COMMAND`, `fetch` /
   `ls-remote --upload-pack`, `archive --exec`, `grep -O`,
   `GIT_EXTERNAL_DIFF` and `for-each-repo`; an `ext::` URL ran its command.
   By specification (not run as a probe: they need a tty, a push, a merge
   conflict or mail): `core.editor` / `GIT_EDITOR`, `core.pager` /
   `GIT_PAGER` (seen running under a tty), `core.fsmonitor`,
   `mergetool.<tool>.cmd`, `--receive-pack` and `send-email --*-cmd`.
2. **core.hooksPath, by text.** A line is denied when its text (quotes,
   backslashes and `$` removed, lowercased) mentions `hookspath`,
   `include.path`, `includeif.` or an `[include` section AND mentions git (a
   `git` word, `GIT_CONFIG_*`, `gitconfig`). This covers `-c` / `-ccore...` /
   `--config-env`, `GIT_CONFIG_COUNT` / `GIT_CONFIG_KEY_<n>` /
   `GIT_CONFIG_PARAMETERS` whatever sets them (a prefix, `env -i`,
   `env --ignore-environment`, `env -u X`, `export`, `declare -x`), quote or
   escape splitting (`core.hoo''ksPath`, `core.hoo$'k'sPath`), hand edits of
   `.git/config` that spell out `hooksPath` (or an include), and `bash -c` /
   `eval` scripts (the rule runs on the whole line and again on each nested
   script). A git global `-c key[=value]`, `-ckey=value` or `--config-env`
   that sets `core.hooksPath`, `include.path` or `includeIf.*.path` is also
   denied from the parsed tokens, independently of the text match. Config includes are in scope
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
   and `get` / `list` are never denied by this rule. An explicit legacy read
   (`--get`, `--get-all`, `--get-regexp`, `--get-urlmatch`, `--get-color`,
   `--get-colorbool`, `--list` / `-l`) is classified before the two-operand
   form is read as a set, so `git config --get core.bare true` (a read with a
   value filter) is allowed; a write action next to it (`--get --add`, a git
   error anyway) is still denied. Only a read flag BEFORE the first operand
   counts: legacy `git config` reads every word after its first operand as an
   operand (on git 2.56.1 `git config core.bare true --get` sets core.bare and
   `git config core.bare --list` sets it to `--list`), so those are denied as
   the sets they are, as is a read flag after `--` or after a `#` word.

Named false positives (accepted; each fails toward deny):

- Any line that mentions `hookspath` (or `include.path` / `includeIf.`) next to
  git and is not the plain read, even harmlessly: a commit message such as
  `git commit -m "core.hooksPath ..."`, `export GIT_CONFIG_KEY_0=core.hooksPath`
  on its own, `GIT_CONFIG_VALUE_0=core.hooksPath` as a value, and a plain read
  with a redirect (`git config --get core.hooksPath 2>/dev/null`). Use the bare
  read. File names such as `lib-hookspath.sh` and `hookspath_scan` do not match.
- Any `git config` write to any `core.*` key (`git config core.autocrlf false`),
  not only `core.hooksPath`: the section is shared and renames/regex unsets
  make per-key reasoning unreliable. Reads of `core.*` stay allowed. The deny
  message says that every `core.*` write is blocked and that an intended
  change is for the maintainer to run outside Claude Code.
- `git config --unset-regexp` for any regex, and every `--edit` / `-e`.
- A command that only MENTIONS git, unquoted, followed by a hook-skip shape:
  `echo git commit -n`, `printf '%s' git push --no-verify`, `grep -n git
  commit -n`, `man git commit -n`, `make -C x git commit -n`, and the same
  for a rule 3 write (`echo git config core.autocrlf false`). The any-word
  scan cannot tell a program that runs its arguments from one that prints
  them. Quote the text (`echo 'git commit -n'`) and it is one word, allowed.
  `ssh host git commit -n` and `docker exec c git commit -n` are denied too;
  they do run the skip, on another machine or in a container. Lines that
  mention git without a hook skip (`grep -n git README.md`, `man git-commit`,
  `git log --grep=commit -n 5`, `rg 'git commit' docs/`, `setsid git
  status`, `watch -n 5 git status -sb`) stay allowed.
- Any config value set on the line (and any `GIT_EDITOR`-style variable) is read as a command, whatever the key, so a value that spells out a hook skip is denied even under a key git never runs: `git -c user.name='git commit -n' log`. A key list could miss a key git does run; a value such as `vim`, `less`, a name or an e-mail address passes.
- `#` is not treated as a comment, so `git commit -m x # --no-verify` is denied
  (treating it as a comment would also cut `fix#1` and hide a later `-n`).
- A line `shlex` cannot parse (an apostrophe in a `#` comment or in heredoc
  text, such as `git commit -F - <<'EOF'` with `fix: don't crash` in the body)
  is split by a rougher fallback: words are runs of non-space text in which a
  quoted run on one line stays together (as the shell reads it), with quote
  characters and backslashes then dropped (`\git`, `g\it`), so rules 1 and 3
  still run on it (and rule 2 on its raw text). A lone unbalanced quote is
  dropped. A line with a heredoc (`<<`) and a newline is checked with BOTH
  splits, because `shlex` can pair an apostrophe in the heredoc body with one
  on a later command line and read that command as quoted text; so a git
  command word on a heredoc body line can be denied. A heredoc commit without
  a hook-skip flag stays allowed.

Accepted gaps (a text guard cannot see these):

- `GIT_CONFIG_GLOBAL` / `GIT_CONFIG_SYSTEM` pointing at another file, and
  `HOME` / `XDG_CONFIG_HOME` pointing at a directory whose `.gitconfig` /
  `git/config` is another file; any of these could carry `core.hooksPath`. The file's content cannot be inspected from the
  command line (it may not exist yet, or be written by an earlier command), and
  denying every redirect would break legitimate scripted use such as isolated
  test configs.
- Hand edits of `.git/config` that do not spell out `hooksPath` or an
  include: `sed -i '' 's|.githooks|/dev/null|' .git/config` or deleting the
  `[core]` header with sed, a script that rewrites the file, or a glob such as
  `.gi?/config`. Denying every write to `.git/config` is not possible with a
  text rule.
- `git am --no-verify` (skips applypatch hooks); only commit, push, merge and
  pull are checked.
- Commands built at runtime: a key assembled from variables
  (`k=core.hooks; git config "${k}Path" x`), word splitting on `$IFS`
  (`git commit$IFS-n -m x` runs `git commit -n` in bash), an `eval` or
  `bash -c` string assembled from variables (`eval "$cmd"`), base64 or other
  decoding, and aliases defined in a config file rather than on the line. A literal `bash -c '...'` / `eval '...'` script is
  checked (rule 1 above); a script FILE is not: `bash x.sh`, `sh ./x.sh`,
  `source x.sh` or `./x.sh` where the file skips the hooks. The guard sees
  only the command line; the file may not exist yet or may be written by an
  earlier command on the same line, so its content is not read.

Tests: `tests/test_claude_hooks.py`. They run in CI through the repo-level `pytest tests` step added by the separate PR #73 (not yet merged, so until it lands CI does not run them); run locally from the repository root with `python3 -m unittest discover -s tests -p test_claude_hooks.py` (directory discovery: `tests/` has no `__init__.py`, so the module form `tests.test_claude_hooks` can import another package named `tests` instead). No CI step or script uses the module form; `scripts/pre-push-gate.sh` and CI run pytest in `update-catalog-fetcher/`.
