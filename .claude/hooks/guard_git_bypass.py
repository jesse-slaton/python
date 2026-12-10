#!/usr/bin/env python3
"""PreToolUse (Bash): deny command lines that skip or rewire the repo's git hooks.

Two mechanisms, both deliberately conservative: they fail toward DENY, and the
false positives that buys are named in README.md. Backslash-newline
continuations are removed from the line before any rule runs, as the shell
does before splitting words (a continuation inside `hooksPath` hides nothing).

1. Commit / push / merge hook skips (token-based). `git commit` with
   --no-verify (or a 6+ char abbreviation of it), or -n alone or inside a short
   flag cluster; `git push`, `git merge` and `git pull` with --no-verify or
   such an abbreviation (for them -n is --dry-run / --no-stat and stays
   allowed). git is found at the start of a simple command,
   after shell reserved words (`{`, `!`, `if`, `then`, `do`, ...), redirections
   (`>/dev/null`, `2>&1`) and NAME=VALUE prefixes, or after a wrapper such
   as `env -i`, `sudo -u x`, `nice -n 5`, `timeout 60`, `coproc` or
   `function`. Each wrapper's own options and their values are stepped over
   (`sudo -u git git commit` runs the second git), and the first git word
   after the wrapper is checked too; a wrapper option the guard does not know
   makes it check every later word. Behind those tables is a backstop that
   closes the class: EVERY word of a simple command that is a git program
   name starts a git invocation that is checked, wherever it stands, so a
   wrapper no table lists (`setsid`, `flock FILE`, `script -q FILE`, `watch`,
   `parallel`, `run-one`, `unbuffer`, ...) cannot hide one. The same holds
   for every word that names a shell (its `-c` script, read loosely), `eval`
   or `find`. A word that only names git (`echo git commit -n`) is read the
   same way: an accepted over-block. `env -S` runs its value as a command
   line, which is checked as a script. `git-commit` counts too, and names match case-insensitively
   on the basename (`/` or a backslash) without a .exe / .cmd / .bat suffix. Redirections between git and its
   subcommand are skipped as well. Only an UNQUOTED operator ends a
   command: a quoted or escaped `;`, `&&`, `|`, `(` or newline (`-m ';'`,
   `\\;`) is a word, in both the shlex-equivalent tokenizer and the fallback
   one. The text after every `$(` and backtick
   is checked as commands too, so a substitution inside double quotes
   (`out="$(git commit -n)"`) is seen. A script given as text is checked
   by this whole function, recursively: the `-c` script of a shell (sh,
   bash, zsh, dash, ksh, mksh, ...; a bare name or a path, `busybox sh`,
   also after a wrapper; `-lc`, `-o pipefail -c`, `-c --` included) and the
   joined arguments of `eval`. The commands `find -exec` / `-execdir` run
   are checked as commands. Nesting past MAX_SCRIPT_DEPTH levels (or more
   than MAX_SCRIPT_CHECKS nested checks, each script and each find -exec
   slice counting, on one line) is denied.

   Commands git runs itself are checked the same way, as a class: the
   value of every git option that takes a command (rebase --exec / -x,
   difftool --extcmd / -x, filter-branch --setup and every --*-filter,
   --upload-pack, --receive-pack / push --exec, archive --exec, grep -O,
   send-email --*-cmd), the command of `submodule foreach` and `bisect run`,
   the git command `for-each-repo` runs, an `ext::` URL, and EVERY config
   value set on the line (global -c / --config-env, `clone -c`, `git config
   <key> <value>`, GIT_CONFIG_KEY_n/VALUE_n, GIT_CONFIG_PARAMETERS): an
   alias body as a shell command when it starts with `!`, else as git
   arguments; any other value as a shell command, which covers every key
   whose value git runs (core.editor, sequence.editor, core.pager,
   core.sshCommand, core.fsmonitor, diff.external, *.cmd, ...) with no list
   to miss one. The values of GIT_EDITOR, GIT_SEQUENCE_EDITOR, GIT_PAGER,
   GIT_SSH(_COMMAND), GIT_EXTERNAL_DIFF and the like are checked as shell
   commands too. An alias taken from an environment variable the line does
   not assign is denied. Each counts against the nesting budget.

2. core.hooksPath (text rules instead of a full git/env/config parser).
   a. Deny any line whose text (quotes, backslashes and `$` removed, lowercased)
      mentions `hookspath`, `include.path`, `includeif.` or an `[include`
      section AND mentions git (a `git` word, `git_config`, `gitconfig`),
      unless every command on the line that mentions it is a plain read:
      `git [-C dir] config [--get|--get-all|get] [scope/origin flags] <one key>`.
      This covers GIT_CONFIG_COUNT/KEY_n/PARAMETERS whatever wrapper sets them
      (`env -i`, `export`, `declare -x`), `-c`, `--config-env` and hand edits
      of .git/config. A git global `-c` / `--config-env` that sets one of
      these keys is also denied from the parsed tokens (defense in depth).
   b. Deny `git config` that edits (`--edit`, `-e`, `edit`), unsets by regex
      (`--unset-regexp`, any regex), or acts on the core / include / includeIf
      section or a key in it (set, add, replace-all, unset, unset-all,
      remove-section, and rename-section in EITHER direction). A long action
      flag matches any prefix of 2+ characters, since git's parse-options
      accepts unambiguous prefixes (an ambiguous one is a git error anyway).

Commands built at runtime (variables, base64, an eval or `bash -c` string
assembled from variables, aliases, script FILES such as `bash x.sh`) are
invisible to a text guard (an alias set in a config FILE, not on the
line, included): this catches honest mistakes, not deliberate
evasion. Fails open on any internal error.
"""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import PurePath

sys.path.insert(0, str(PurePath(__file__).parent))

from _hookio import deny, read_input, tool_input

SEPARATORS = {";", "&", "&&", "|", "||", "|&", "\n", "(", ")"}


class Opts:
    """The options of a wrapper: how to step over them to the command it runs.

    VALUE: short options whose value is the rest of the cluster or the next
    token; ATTACHED: short options with an optional value that may only be
    attached (`-hhost`); FLAGS: short options without a value. LONG_VALUE /
    LONG_FLAGS: long options that take a value (`--user x`, `--user=x`) or not;
    a long option with an optional value (`--preserve-env[=list]`) is a flag,
    since its value can only be attached. OPERANDS: operands before the
    command (timeout's duration, chrt's priority, taskset's mask). DIGITS: `-5`
    is an option (nice's obsolete form). Built from the getopt strings of
    sudo 1.9, doas, GNU coreutils 9 and BSD (macOS) env / time / xargs,
    util-linux 2.40 (ionice, chrt, taskset) and bash builtins. Where the GNU
    and BSD tools disagree on a letter, it is listed as taking a value; the
    first-git-word scan kept in candidate_starts still covers a wrong guess.
    """

    def __init__(  # noqa: PLR0913 - one field per kind of option
        self,
        *,
        value: str = "",
        attached: str = "",
        flags: str = "",
        long_value: tuple[str, ...] = (),
        long_flags: tuple[str, ...] = (),
        operands: int = 0,
        digits: bool = False,
    ) -> None:
        self.value = value
        self.attached = attached
        self.flags = flags
        self.long = dict.fromkeys(long_value, True) | dict.fromkeys(long_flags, False)
        self.operands = operands
        self.digits = digits


# Commands that run another command given in their arguments, with their
# options. An option the table does not know (or a wrapper with no table,
# None) makes the guard check every word after the wrapper instead (see
# command_starts).
WRAPPER_OPTIONS: dict[str, Opts | None] = {
    "builtin": Opts(),
    "caffeinate": Opts(value="tw", flags="dimsu"),
    "command": Opts(flags="pvV"),
    # coproc NAME and function NAME take a name, not a command: always scanned.
    "coproc": None,
    "doas": Opts(value="aCu", flags="Lns"),
    "env": Opts(
        value="aCLPSUu",
        flags="0iv",
        long_value=("argv0", "chdir", "split-string", "unset"),
        long_flags=(
            "block-signal",
            "debug",
            "default-signal",
            "help",
            "ignore-environment",
            "ignore-signal",
            "list-signal-handling",
            "null",
            "version",
        ),
    ),
    "exec": Opts(value="a", flags="cl"),
    "function": None,
    "ionice": Opts(
        value="cnpPu",
        flags="tVh",
        long_value=("class", "classdata", "pid", "pgid", "uid"),
        long_flags=("ignore", "help", "version"),
    ),
    "nice": Opts(
        value="n", long_value=("adjustment",), long_flags=("help", "version"), digits=True
    ),
    "nohup": Opts(long_flags=("help", "version")),
    "stdbuf": Opts(
        value="ioe", long_value=("input", "output", "error"), long_flags=("help", "version")
    ),
    "sudo": Opts(
        value="aCcDgpRrTtUu",
        attached="h",
        flags="ABbEeHiKklNnPSsVv",
        long_value=(
            "auth-type",
            "chdir",
            "chroot",
            "close-from",
            "command-timeout",
            "group",
            "host",
            "login-class",
            "other-user",
            "prompt",
            "role",
            "type",
            "user",
        ),
        long_flags=(
            "askpass",
            "background",
            "bell",
            "edit",
            "help",
            "list",
            "login",
            "no-update",
            "non-interactive",
            "preserve-env",
            "preserve-groups",
            "remove-timestamp",
            "reset-timestamp",
            "set-home",
            "shell",
            "stdin",
            "validate",
            "version",
        ),
    ),
    "taskset": Opts(
        flags="acphV",
        long_flags=("all-tasks", "cpu-list", "pid", "help", "version"),
        operands=1,
    ),
    "chrt": Opts(
        value="TPD",
        flags="abdefimoprRvhV",
        long_value=("sched-runtime", "sched-period", "sched-deadline"),
        long_flags=(
            "all-tasks",
            "batch",
            "deadline",
            "ext",
            "fifo",
            "idle",
            "max",
            "other",
            "pid",
            "rr",
            "reset-on-fork",
            "verbose",
            "help",
            "version",
        ),
        operands=1,
    ),
    "time": Opts(
        value="of",
        flags="ahlpqvV",
        long_value=("format", "output"),
        long_flags=("append", "help", "portability", "quiet", "verbose", "version"),
    ),
    "timeout": Opts(
        value="ks",
        flags="fpv",
        long_value=("kill-after", "signal"),
        long_flags=("foreground", "help", "preserve-status", "verbose", "version"),
        operands=1,
    ),
    "xargs": Opts(
        value="adEIJLnPRSs",
        attached="eil",
        flags="0oprtx",
        long_value=(
            "arg-file",
            "delimiter",
            "max-args",
            "max-chars",
            "max-procs",
            "process-slot-var",
        ),
        long_flags=(
            "eof",
            "exit",
            "help",
            "interactive",
            "max-lines",
            "no-run-if-empty",
            "null",
            "open-tty",
            "replace",
            "show-limits",
            "verbose",
            "version",
        ),
    ),
}
WRAPPERS = set(WRAPPER_OPTIONS)
# env options whose value is a command line env splits and runs (`env -S 'git commit -n'`).
SPLIT_STRING = {"S", "split-string"}
# Shells whose `-c` option takes a script to run (`busybox sh` counts too).
SHELLS = {"sh", "bash", "rbash", "zsh", "dash", "ksh", "mksh", "ash", "yash"}
# Commands that run text or arguments as commands: a shell -c script, eval, find -exec.
RUNNERS = SHELLS | {"busybox", "eval", "find"}
# Shell short options that consume the next token (`-o pipefail`, `-O extglob`).
SHELL_SHORT_WITH_VALUE = set("oO")
SHELL_LONG_WITH_VALUE = {"--rcfile", "--init-file"}
# find actions that run the rest of their arguments, up to `;` or `{} +`, as a command.
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
# A script nested deeper than this (`bash -c "eval '...'"`), or more nested
# checks than the budget on one line, is denied: an unchecked script could
# hide a hook skip.
MAX_SCRIPT_DEPTH = 8
MAX_SCRIPT_CHECKS = 256
# Characters of `$(` / backtick tails (see all_commands) read on one line,
# nested scripts included; past it the line is denied like a too-deep one.
# Real PR bodies in a `gh pr create --body "$(cat <<EOF ...)"` line read up
# to about 0.1 M; 4 M (a 10 KB body with 700 backticks) parses in about 1 s.
MAX_SUBST_CHARS = 4_000_000
# A Windows executable suffix on a program name (`git.exe`, `GIT.EXE`, `git.cmd`).
WINDOWS_SUFFIX = re.compile(r"\.(?:exe|cmd|bat)$")
# Shell reserved words that can start a command segment before the command word.
RESERVED = {"{", "}", "!", "if", "then", "elif", "else", "do", "while", "until", "fi", "done"}
# A redirection operator token (its target is the next token): `>`, `>>`, `<`,
# `<<`, `<<<`, `<>`, `>&`, `<&`, `>|`, `&>`, `&>>`.
REDIRECT = re.compile(r"<<<|<<|<>|>>|>\||[<>]&|[<>]|&>>?")
# The fd before a redirection: digits (`2>`) or a bash `{name}` (`{x}>/dev/null`).
FD = re.compile(r"\d+|\{[A-Za-z_]\w*\}")
PUNCTUATION = ";&|()<>\n"
# The start of a command substitution, `$(` or a backtick. Inside double quotes
# shlex keeps it in one quoted word, so the text after each one is parsed again.
SUBST = re.compile(r"\$\(|`")
# shlex returns a run of punctuation as one token (`;>`, `<(`, `)>&`); this
# splits a run into shell operators, longest first.
OPERATOR = re.compile(r"&&|\|\||;;|\|&|&>>?|<<<|<<|<>|>>|>\||[<>]&|[;&|()<>\n]")
# Fallback tokenizer for an unparsable line: an operator, a word (a run of
# non-space, non-operator text in which a balanced quote on one line stays whole,
# spaces included, and a backslash keeps the next character in the word), or a
# lone unbalanced quote. A quote never spans a newline here, so a heredoc
# apostrophe cannot swallow a later command line; ROUGH_TOKEN_SPAN lets a
# quote span lines (a quoted newline in a message) and both splits are checked.
ROUGH_TOKEN = re.compile(
    rf"(?P<op>{OPERATOR.pattern})"
    r"|(?:\"[^\"\n]*\"|'[^'\n]*'|\\[\s\S]|[^\s;&|()<>'\"\\])+|['\"\\]"
)
ROUGH_TOKEN_SPAN = re.compile(
    rf"(?P<op>{OPERATOR.pattern})"
    r"|(?:\"[^\"]*\"|'[^']*'|\\[\s\S]|[^\s;&|()<>'\"\\])+|['\"\\]"
)
# The fallback split before escapes were read: a backslash is an ordinary
# word character (dropped later), so `\ ` and `\;` still split. Checked too,
# so reading escapes can only add commands to check, never hide one.
ROUGH_TOKEN_PLAIN = re.compile(
    rf"(?P<op>{OPERATOR.pattern})|(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|()<>'\"])+|['\"]"
)
# Characters split_commands treats as blanks between words.
BLANKS = " \t\r"
Token = tuple[str, bool]  # (text, is an unquoted operator run)
# A heredoc operator (`<<`, `<<-`; not the `<<<` here-string). Its body lines
# are literal text to the shell but shlex may pair quotes across them.
HEREDOC = re.compile(r"(?<!<)<<(?!<)")
# Removed from fallback words: quotes and backslashes (`\git`, `g\it` run git).
QUOTES = str.maketrans("", "", "'\"\\")
# git global options that consume the next token. Checked against `git -h`
# and by probing git 2.56.1: global options take no abbreviations, and of the ones
# with a value only --exec-path requires the attached `=` form (bare
# --exec-path prints the path and exits). --config-env sets config, so rule 2a
# also scans its text.
GIT_OPTS_WITH_VALUE = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--attr-source",
    "--shallow-file",
}
# git commit options that consume the next token (when not given as --opt=value).
COMMIT_LONG_WITH_VALUE = {
    "--message",
    "--file",
    "--author",
    "--date",
    "--template",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--trailer",
    "--cleanup",
    "--pathspec-from-file",
}
# Long commit options without a value (git 2.56.1 `git commit -h`). Together
# with COMMIT_LONG_WITH_VALUE they let an abbreviation (`--mess`) be resolved
# as git's parse-options does: a prefix that names exactly one option.
# --unified / --inter-hunk-context take a number; listed here so their value
# is never skipped (`--unified -n` is a git error either way; fails toward deny).
COMMIT_LONG_FLAGS = {
    "--quiet",
    "--verbose",
    "--reset-author",
    "--signoff",
    "--edit",
    "--status",
    "--gpg-sign",
    "--all",
    "--include",
    "--interactive",
    "--patch",
    "--unified",
    "--inter-hunk-context",
    "--only",
    "--no-verify",
    "--verify",
    "--post-rewrite",
    "--dry-run",
    "--short",
    "--branch",
    "--ahead-behind",
    "--porcelain",
    "--long",
    "--null",
    "--amend",
    "--untracked-files",
    "--pathspec-file-nul",
}
# Short commit options whose value is the rest of the cluster or the next token.
COMMIT_SHORT_WITH_VALUE = set("mFCct")
# Short commit options whose value may only be attached (-S<key>, -u<mode>).
COMMIT_SHORT_OPTIONAL_VALUE = set("Su")
NO_VERIFY = "--no-verify"
# git's parse-options accepts any unambiguous prefix of a long option. For
# commit and push, `--no-v` .. `--no-ver` also prefix --no-verbose, so git
# rejects them as ambiguous (verified on git 2.56.1); they are still denied
# (a bypass attempt either way). `--no-` and `--no-verbose` stay allowed.
NO_VERIFY_MIN_PREFIX = len("--no-v")

# Rule 2a: text that names core.hooksPath or pulls in a config file that could.
# The lookahead keeps names such as `lib-hookspath.sh` / `hookspath_scan` out.
SENSITIVE = re.compile(r"hookspath(?![\w.-])|include\.path|includeif\.|\[\s*include")
# Rule 2a: the line involves git or its config. `\bgit\b` also matches
# `.git/config` and `git-config`; `.githooks` does not match.
GIT_CONTEXT = re.compile(r"\bgit\b|git_config|gitconfig")
SQUASH = str.maketrans("", "", "'\"\\$")
# Rule 2a plain-read allowlist: flags allowed next to the one key.
READ_FLAGS = {
    "--get",
    "--get-all",
    "--global",
    "--system",
    "--local",
    "--worktree",
    "--show-origin",
    "--show-scope",
}
# Rule 2b: long `git config` actions that can change core.hooksPath. A token
# `--<body>` selects one when BODY (2+ chars) is a prefix of it. Checked against
# every option in `git config -h` (git 2.56.1): the only other real option
# sharing a 2+ char prefix is `--regexp` (`--re`), which exists only under the
# `get` subcommand, where rule 2b does not apply; in the legacy syntax git
# rejects `--re` as ambiguous (rename-section / remove-section).
CONFIG_ACTIONS = (
    "edit",
    "unset-regexp",
    "rename-section",
    "remove-section",
    "replace-all",
    "unset-all",
    "unset",
    "add",
)
# `--edit` opens any config file; `--unset-regexp` takes a regex that can match
# core.hooksPath in ways a text check cannot decide, so both are always denied.
CONFIG_ALWAYS_DENY = {"edit", "unset-regexp"}
CONFIG_WRITE_SUBCOMMANDS = {"set", "unset", "rename-section", "remove-section", "edit"}
CONFIG_READ_SUBCOMMANDS = {"get", "list"}
CONFIG_OPTS_WITH_VALUE = {"-f", "--file", "--blob", "-t", "--type", "--default", "--comment"}
PROTECTED_SECTIONS = ("core", "include", "includeif")
MIN_ACTION_PREFIX = 2

# Options with which a git subcommand runs a command string it is given
# (verified on git 2.56.1): subcommand -> (long options, short options). The
# value is checked as a shell script. A long option also matches a prefix of
# MIN_GIT_PREFIX+ characters (git's parse-options accepts an unambiguous one;
# filter-branch, a shell script, takes only full names, so a prefix there
# just over-reads).
GIT_EXEC_OPTIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "rebase": (("exec",), "x"),
    "difftool": (("extcmd",), "x"),
    "fetch": (("upload-pack",), ""),
    "pull": (("upload-pack",), ""),
    "clone": (("upload-pack",), "u"),
    "ls-remote": (("upload-pack", "exec"), ""),
    "push": (("receive-pack", "exec"), ""),
    "archive": (("exec",), ""),
    "grep": (("open-files-in-pager",), "O"),
    "send-email": (("sendmail-cmd", "to-cmd", "cc-cmd", "header-cmd", "smtp-server"), ""),
    "filter-branch": (
        (
            "setup",
            "env-filter",
            "tree-filter",
            "index-filter",
            "parent-filter",
            "msg-filter",
            "commit-filter",
            "tag-name-filter",
        ),
        "",
    ),
}
MIN_GIT_PREFIX = 2
# Long options whose value may only be attached (`--open-files-in-pager=vim`).
GIT_LONG_ATTACHED = {"open-files-in-pager"}
# Short options of those subcommands that take a value (the rest of the
# cluster or the next token), so a cluster such as `-ix` or `-s ours` is read
# right; an option that only takes an attached value (`-S<key>`, `-O<pager>`)
# ends the cluster.
GIT_SHORT_WITH_VALUE = {"rebase": "sXCx", "difftool": "tx", "clone": "obcju", "grep": "efmABC"}
GIT_SHORT_ATTACHED = {"rebase": "S", "grep": "O"}
# Subcommands that take a git command (alias body style) as their operands.
FOREACH_SKIP = {"--recursive", "--quiet", "-q", "--"}
# Environment variables whose value git (or ssh) runs as a shell command.
EXEC_ENV = {
    "GIT_EDITOR",
    "GIT_SEQUENCE_EDITOR",
    "GIT_PAGER",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "GIT_EXTERNAL_DIFF",
    "GIT_ASKPASS",
    "SSH_ASKPASS",
    "GIT_PROXY_COMMAND",
    "EDITOR",
    "VISUAL",
    "PAGER",
}
ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)
CONFIG_VALUE_ENV = re.compile(r"GIT_CONFIG_VALUE_(\d+)")
# `git config` flags under which positionals are not a key and a value to set.
CONFIG_NO_SET_ACTIONS = {"unset", "unset-all", "unset-regexp", "rename-section", "remove-section"}

REASON_VERIFY = (
    "Blocked: `{cmd}` with {flag} skips this repo's git hooks. The hooks in .githooks/ "
    "(pre-commit, commit-msg, pre-push with the full local gate) are the local gate for "
    "every commit and push; fix what they report instead of bypassing them."
)
REASON_HOOKSPATH = (
    "Blocked: this command can change core.hooksPath (directly, through a config "
    "include, the core section, or `git config --edit`), which re-routes or disables "
    "this repo's git hooks, the local gate for every commit and push. "
    "scripts/install-hooks.sh owns the hook wiring and scripts/check-hooks.sh verifies "
    "it; leave core.hooksPath to the maintainer. Reading it on its own is allowed: "
    "`git config --get core.hooksPath`."
)
REASON_CORE_WRITE = (
    "Blocked: this guard blocks every write to the core section (any core.* key, not "
    "only core.hooksPath), every include / includeIf write, `git config --edit` and "
    "`--unset-regexp`, because any of them can change core.hooksPath, which re-routes or "
    "disables this repo's git hooks, the local gate for every commit and push. If this "
    "change is intended, ask the maintainer to run the command themselves outside Claude "
    "Code. Reads stay allowed (`git config --get core.<key>`)."
)
REASON_NESTED = (
    "Blocked: this command runs nested shell scripts (`bash -c`, `eval`, `find -exec`) "
    f"deeper than {MAX_SCRIPT_DEPTH} levels or more than {MAX_SCRIPT_CHECKS} times, so "
    "this guard cannot tell whether they skip or rewire this repo's git hooks, the local "
    "gate for every commit and push. Run the inner command directly."
)
REASON_ALIAS_ENV = (
    "Blocked: this git command sets an alias from an environment variable "
    "(`--config-env alias.<name>=<VAR>`) whose value is not on this command line, so "
    "this guard cannot tell whether the alias skips this repo's git hooks, the local "
    "gate for every commit and push. Spell the alias out (`git -c alias.<name>=...`)."
)
# Subcommands whose --no-verify (or an abbreviation) skips hooks. For push,
# merge and pull a -n is --dry-run / --no-stat, never a hook skip.
NO_VERIFY_SUBCOMMANDS = {"push", "merge", "pull"}


def skip_redirect(cmd: list[str], i: int) -> int:
    """Index after a redirection at CMD[i] (with its fd and target), else I."""
    if REDIRECT.fullmatch(cmd[i]):
        return i + 2
    if FD.fullmatch(cmd[i]) and i + 1 < len(cmd) and REDIRECT.fullmatch(cmd[i + 1]):
        return i + 3
    return i


def skip_prefix(cmd: list[str], i: int = 0) -> int:
    """Index of the command word from I: skips reserved words, NAME=VALUE and redirections."""
    while i < len(cmd):
        if cmd[i] in RESERVED or ("=" in cmd[i] and not cmd[i].startswith("-")):
            i += 1
            continue
        j = skip_redirect(cmd, i)
        if j == i:
            break
        i = j
    return i


def long_option(opts: Opts, name: str) -> tuple[str, bool] | None:
    """(full name, takes a value) of long option NAME, else None (unknown).

    getopt_long accepts any unambiguous prefix (`--us` is `--user`); an
    ambiguous or unknown one is None.
    """
    if name in opts.long:
        return name, opts.long[name]
    matches = [full for full in opts.long if full.startswith(name)]
    return (matches[0], opts.long[matches[0]]) if name and len(matches) == 1 else None


def skip_long_option(cmd: list[str], i: int, opts: Opts, split: list[str]) -> int | None:
    """Index after the long option CMD[i] (and a separate value), None if unknown.

    The value of env's `--split-string` is added to SPLIT.
    """
    name, eq, attached = cmd[i][2:].partition("=")
    found = long_option(opts, name)
    if found is None:
        return None
    full, takes_value = found
    separate = takes_value and not eq
    if full in SPLIT_STRING:
        split.append((cmd[i + 1] if i + 1 < len(cmd) else "") if separate else attached)
    return i + 2 if separate else i + 1


def skip_short_cluster(cmd: list[str], i: int, opts: Opts, split: list[str]) -> int | None:
    """Index after the short-option cluster CMD[i] (and a separate value), None if unknown.

    The value of env's `-S` (a command line env splits and runs) is added to SPLIT.
    """
    body = cmd[i][1:]
    for pos, ch in enumerate(body):
        if ch in opts.value:
            rest = body[pos + 1 :]
            value = rest or (cmd[i + 1] if i + 1 < len(cmd) else "")
            if ch in SPLIT_STRING:
                split.append(value)
            return i + 1 if rest else i + 2
        if ch in opts.attached:
            return i + 1
        if ch not in opts.flags:
            return None
    return i + 1


def skip_wrapper_options(cmd: list[str], i: int, opts: Opts, split: list[str]) -> int | None:
    """Index of the command a wrapper runs, given its arguments from CMD[i].

    Steps over the wrapper's options (with their values), `--`, redirections
    and its operands. None when an option is not in OPTS: the caller then
    falls back to checking every later word.
    """
    while i < len(cmd):
        j = skip_redirect(cmd, i)
        tok = cmd[i]
        if j != i:
            i = j
        elif tok == "--":
            i += 1
            break
        elif opts.digits and re.fullmatch(r"--?\d+", tok):
            i += 1  # nice -5 / nice --5 (obsolete adjustment form)
        elif tok.startswith("--"):
            k = skip_long_option(cmd, i, opts, split)
            if k is None:
                return None
            i = k
        elif tok.startswith("-") and len(tok) > 1:
            k = skip_short_cluster(cmd, i, opts, split)
            if k is None:
                return None
            i = k
        elif tok.startswith("-"):
            return None  # a bare `-` (env: -i); read conservatively
        else:
            break
    for _ in range(opts.operands):
        i = skip_prefix(cmd, i) + 1
    return i


def command_starts(cmd: list[str], names: list[str]) -> tuple[list[int], list[str]]:
    """(indexes where the command CMD runs may start, env -S command lines).

    Normally one index: the command word after the prefix and any chain of
    wrappers (`sudo -u git env -u x git ...`), each wrapper's own options and
    their values stepped over (so `sudo -u git` runs the git AFTER the user
    name). NAMES are the program names of CMD. When a wrapper has an option
    its table does not know, or no table, every word after that wrapper is
    returned: the conservative scan, a superset of checking the first git
    word (fails toward deny).
    """
    split: list[str] = []
    i = skip_prefix(cmd)
    while i < len(cmd) and names[i] in WRAPPERS:
        opts = WRAPPER_OPTIONS[names[i]]
        j = skip_wrapper_options(cmd, i + 1, opts, split) if opts is not None else None
        if j is None:
            return list(range(i + 1, len(cmd))), split
        i = skip_prefix(cmd, j)
    return [i], split


def join_continuations(line: str) -> str:
    """LINE with backslash-newline continuations joined, as the shell does."""
    return line.replace("\\\r\n", "").replace("\\\n", "")


def split_commands(line: str) -> list[list[str]] | None:
    """Split a shell line into simple commands (token lists); None if unparsable.

    Backslash-newline continuations are joined first, as the shell does. `#` is
    NOT a comment here (shlex would also cut a word such as `fix#1`), so a
    trailing comment is scanned like any other text.
    """
    tokens = shell_tokens(join_continuations(line))
    return None if tokens is None else group_commands(tokens)


def shell_tokens(text: str) -> list[Token] | None:  # noqa: PLR0912 - one state machine
    """The words and operator runs of TEXT, each marked when it is an operator; None if unparsable.

    The words are exactly those of `shlex.shlex(text, posix=True,
    punctuation_chars=PUNCTUATION)` with whitespace " \\t\\r", whitespace_split
    and no commenters (the same state machine), but each token also says
    whether it is an UNQUOTED run of operator characters. A quoted or escaped
    `;` (`-m ';'`, `\\;`) is a word, so only a real operator ends a command.
    None for an unclosed quote or a trailing backslash, as shlex raises.
    """
    tokens: list[Token] = []
    word: list[str] = []
    state = " "  # " " between tokens, "a" in a word, "c" in an operator run, or a quote
    quoted = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        i += 1
        if state in "'\"":
            if ch == state:
                state = "a"
            elif ch == "\\" and state == '"':
                if i >= n:
                    return None
                nxt = text[i]
                i += 1
                word.append(nxt if nxt in '\\"' else "\\" + nxt)
            else:
                word.append(ch)
            continue
        if state == "c":
            if ch in PUNCTUATION:
                word.append(ch)
                continue
            tokens.append(("".join(word), True))
            word, state = [], " "
        if ch in BLANKS:
            if state == "a":
                tokens.append(("".join(word), False))
                word, quoted, state = [], False, " "
        elif ch in PUNCTUATION:
            if state == "a":
                tokens.append(("".join(word), False))
                word, quoted = [], False
            word, state = [ch], "c"
        elif ch in "'\"":
            state, quoted = ch, True
        elif ch == "\\":
            if i >= n:
                return None
            word.append(text[i])
            i += 1
            state = "a"
        else:
            word.append(ch)
            state = "a"
    if state in "'\"":
        return None
    if state == "c" or (state == "a" and (word or quoted)):
        tokens.append(("".join(word), state == "c"))
    return tokens


def rough_tokens(line: str, pattern: re.Pattern[str]) -> list[Token]:
    """The fallback words and operators of LINE by PATTERN (ROUGH_TOKEN or ROUGH_TOKEN_SPAN)."""
    tokens: list[Token] = []
    for m in pattern.finditer(join_continuations(line)):
        if m.group("op"):
            tokens.append((m.group(), True))
        else:
            word = m.group().translate(QUOTES)
            if word:
                tokens.append((word, False))
    return tokens


def rough_commands(line: str) -> list[list[str]]:
    """Fallback split for a line shlex cannot parse (an apostrophe in a comment or heredoc).

    Words are runs of non-space, non-operator characters in which a quoted
    run stays together and a backslash keeps the next character (so a quoted
    `-m` / `--` / `-n` / `;` is one word, as the shell reads it); quote
    characters and backslashes are then removed. An unbalanced quote is a
    word of its own and is dropped. Two splits are returned together: one in
    which a quote never spans a newline (a heredoc apostrophe cannot swallow
    a later command line) and one in which it may (a quoted newline in a
    message is not a command boundary), plus the split in which a backslash
    escapes nothing (fails toward deny). Only an unquoted operator splits.
    Heredoc body lines are not git commands, so a heredoc commit without a
    hook-skip flag stays allowed.
    """
    commands = group_commands(rough_tokens(line, ROUGH_TOKEN))
    for pattern in (ROUGH_TOKEN_SPAN, ROUGH_TOKEN_PLAIN):
        more = group_commands(rough_tokens(line, pattern))
        commands.extend(c for c in more if c not in commands)
    return commands


def group_commands(tokens: list[Token]) -> list[list[str]]:
    """Group shell TOKENS into simple commands at their unquoted separators."""
    commands: list[list[str]] = [[]]
    for tok, is_operator in tokens:
        # An operator run is split into operators; a separator (`;`, `&&`,
        # `(`, ...) ends the command, a redirection stays in it. A quoted or
        # escaped word made of operator characters is just a word.
        pieces = OPERATOR.findall(tok) if is_operator else [tok]
        for piece in pieces:
            if is_operator and (piece in SEPARATORS or piece == ";;"):
                commands.append([])
            else:
                commands[-1].append(piece)
    return [c for c in commands if c]


def program_name(word: str) -> str:
    """The program name WORD runs, for matching: basename, lowercased, no .exe.

    Both `/` and `\\` separate directories (`C:\\Program Files\\Git\\cmd\\git.exe`),
    the name is lowercased (`GIT` runs git on a case-insensitive filesystem, and
    Windows ignores case) and a `.exe` / `.cmd` / `.bat` suffix is dropped.
    """
    name = re.split(r"[/\\]", word)[-1].lower()
    return WINDOWS_SUFFIX.sub("", name)


def is_git_name(name: str) -> bool:
    """True for a `git` or `git-<subcommand>` program name."""
    return name == "git" or (name.startswith("git-") and len(name) > len("git-"))


def candidate_starts(cmd: list[str], names: list[str], wanted: set[str] | None) -> list[int]:
    """Indexes in CMD where a command the guard checks may start, in order.

    The parsed command word (see command_starts; every later word when a
    wrapper option is unknown), plus, after a wrapper, the first word whose
    name is WANTED (None: any git name). That first match is the scan this
    guard used before wrapper options were parsed; keeping it means parsing
    never checks less than that scan did.
    """
    starts, _ = command_starts(cmd, names)
    first = skip_prefix(cmd)
    if first < len(cmd) and names[first] in WRAPPERS:
        later = range(first + 1, len(cmd))
        if wanted is None:
            legacy = next((j for j in later if is_git_name(names[j])), None)
        else:
            legacy = next((j for j in later if names[j] in wanted), None)
        if legacy is not None and legacy not in starts:
            starts = sorted([*starts, legacy])
    return starts


def any_word_starts(names: list[str], wanted: set[str] | None) -> list[int]:
    """Indexes of EVERY word whose name is WANTED (None: any git name), in order.

    The backstop behind the wrapper tables: a program that runs its arguments
    as a command (`setsid`, `flock FILE`, `script -q FILE`, `watch`,
    `parallel`, `run-one`, or one no table will ever list) cannot hide a git
    or shell word, because every such word is checked wherever it stands.
    """
    if wanted is None:
        return [j for j, name in enumerate(names) if is_git_name(name)]
    return [j for j, name in enumerate(names) if name in wanted]


def git_invocations(cmd: list[str]) -> list[tuple[str, list[str], list[Setting]]]:
    """Every git command CMD may run, as (subcommand, its args, the config keys it sets).

    The parsed command word (see candidate_starts), plus every word in CMD
    that is a git program name, wherever it stands (any_word_starts): the
    words after it are checked as a git invocation. A word that only names
    git (`echo git commit -n`) is read the same way, which fails toward deny.
    """
    names = [program_name(t) for t in cmd]
    starts = sorted({*candidate_starts(cmd, names, None), *any_word_starts(names, None)})
    found = (git_at(cmd, names, i) for i in starts)
    return [f for f in found if f is not None]


Setting = tuple[str, str, bool]
# NAME -> every value the line gives the environment variable NAME (see line_env).
Env = dict[str, list[str]]


def git_at(cmd: list[str], names: list[str], i: int) -> tuple[str, list[str], list[Setting]] | None:
    """For a git command word at CMD[i] return (subcommand, its args, the config it sets).

    The config settings come from the global options `-c key[=value]`,
    `-ckey=value` and `--config-env[=]key=ENV`, as (key, value, from_env):
    for --config-env the value is the NAME of the environment variable. None
    for anything but git.
    """
    if i >= len(cmd):
        return None
    if names[i] != "git" and is_git_name(names[i]):
        return names[i][len("git-") :], cmd[i + 1 :], []
    if names[i] != "git":
        return None
    i += 1
    keys: list[Setting] = []
    while i < len(cmd):
        j = skip_redirect(cmd, i)
        if j != i:
            i = j
        elif cmd[i].startswith("-"):
            setting = config_option(cmd[i], cmd[i + 1] if i + 1 < len(cmd) else "")
            if setting is not None:
                keys.append(setting)
            i += 2 if cmd[i] in GIT_OPTS_WITH_VALUE else 1
        else:
            break
    return (cmd[i], cmd[i + 1 :], keys) if i < len(cmd) else ("", [], keys)


def config_option(tok: str, nxt: str) -> Setting | None:
    """(key, value, from_env) git global option TOK (value NXT when separate) sets, else None.

    `-c key` with no `=` sets the key to true (value ""). For --config-env the
    value is the environment variable name and from_env is True.
    """
    from_env = tok == "--config-env" or tok.startswith("--config-env=")
    if tok in {"-c", "--config-env"}:
        value = nxt
    elif tok.startswith("--config-env="):
        value = tok[len("--config-env=") :]
    elif tok.startswith("-c") and not tok.startswith("--"):
        value = tok[len("-c") :]
    else:
        return None
    key, _, val = value.partition("=")
    return key, val, from_env


def is_hooks_key(key: str) -> bool:
    """True for core.hooksPath, include.path or includeIf.<cond>.path (any case)."""
    low = key.translate(SQUASH).lower()
    return low in {"core.hookspath", "include.path"} or (
        low.startswith("includeif.") and low.endswith(".path")
    )


def is_no_verify(tok: str) -> bool:
    """True for --no-verify or any abbreviation git could resolve to it."""
    return len(tok) >= NO_VERIFY_MIN_PREFIX and NO_VERIFY.startswith(tok)


def commit_long_takes_value(tok: str) -> bool:
    """True when long commit option TOK (no `=`) consumes the next token.

    An exact name, or an abbreviation that names exactly one commit option
    (`--mess` is --message). An ambiguous or unknown prefix, and a negation
    (`--no-message`), take no value, so the next token is still checked.
    """
    if "=" in tok or tok.startswith("--no-"):
        return False
    if tok in COMMIT_LONG_WITH_VALUE:
        return True
    hits = [o for o in (*COMMIT_LONG_WITH_VALUE, *COMMIT_LONG_FLAGS) if o.startswith(tok)]
    return len(hits) == 1 and hits[0] in COMMIT_LONG_WITH_VALUE


def commit_skips_hooks(args: list[str]) -> str | None:
    """Return the offending flag when `git commit ARGS` skips hooks, else None.

    Option values are stepped over first, so a `--` that is a value
    (`-m -- -n`, `-F -- -n`) is not the end of options; a bare `--` that is
    not a value ends them (`-m x -- -n`: `-n` is a pathspec there).
    """
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok == "--":
            return None
        if is_no_verify(tok):
            return tok
        if tok.startswith("--"):
            if commit_long_takes_value(tok):
                i += 1
            continue
        if not tok.startswith("-") or tok == "-":
            continue
        for pos, ch in enumerate(tok[1:], start=1):
            if ch == "n":
                return tok
            if ch in COMMIT_SHORT_OPTIONAL_VALUE:
                break
            if ch in COMMIT_SHORT_WITH_VALUE:
                if pos == len(tok) - 1:
                    i += 1
                break
    return None


def config_action(tok: str) -> str | None:
    """The `git config` action long flag TOK selects (exact name, else a 2+ char prefix).

    An exact name wins: `--unset` is the unset action, not a prefix of
    `--unset-regexp` (which git would also reject as ambiguous if it were one).
    """
    body = tok[2:].split("=", 1)[0].lower()
    if body in CONFIG_ACTIONS:
        return body
    if len(body) < MIN_ACTION_PREFIX:
        return None
    return next((a for a in CONFIG_ACTIONS if a.startswith(body)), None)


def is_protected_name(tok: str) -> bool:
    """True when TOK names the core / include / includeIf section or a key in it."""
    low = tok.translate(SQUASH).lower()
    return any(low == s or low.startswith(s + ".") for s in PROTECTED_SECTIONS)


def config_rewires_hooks(args: list[str]) -> bool:
    """Rule 2b: True when `git config ARGS` can change core.hooksPath."""
    sub = args[0].lower() if args and not args[0].startswith("-") else ""
    if sub in CONFIG_READ_SUBCOMMANDS:
        return False
    actions: set[str] = set()
    if sub in CONFIG_WRITE_SUBCOMMANDS:
        actions.add(sub)
        args = args[1:]
    else:
        sub = ""
    positional: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        # Legacy `git config` reads every word after its first operand as an
        # operand (git 2.56.1: `git config core.bare --list` sets core.bare
        # to `--list`); an action flag there still counts (fails toward deny).
        if positional and not sub and tok.startswith("-"):
            positional.append(tok)
        if tok in CONFIG_OPTS_WITH_VALUE:
            i += 1
        elif tok.startswith("--"):
            action = config_action(tok)
            if action:
                actions.add(action)
        elif tok.startswith("-") and len(tok) > 1:
            if "e" in tok[1:]:
                actions.add("edit")
        else:
            positional.append(tok)
    if actions & CONFIG_ALWAYS_DENY:
        return True
    # A bare `git config <key> <value>` (no action flag) is a set, unless an
    # explicit read action makes the second operand a value filter
    # (`git config --get core.bare true`). With a write action as well, git
    # rejects the line (one action at a time), so it stays denied.
    writes = bool(actions) or (not sub and len(positional) > 1 and not is_config_read(args))
    return writes and any(is_protected_name(p) for p in positional)


def is_config_read(args: list[str]) -> bool:
    """True when legacy `git config ARGS` holds an explicit read action BEFORE its operands.

    `--get`, `--get-all`, `--get-regexp`, `--get-urlmatch`, `--get-color`,
    `--get-colorbool` (every `--get*`, as git reads them), `--list` (or a 2+
    character prefix of it) and `-l` (alone or with `-z`; in `-fl` the `l` is
    the value of `-f`, so it is not a read). Legacy `git config` stops reading
    options at its first operand (git 2.56.1: `git config core.bare true
    --get` sets core.bare, and `git config core.bare --list` sets it to
    `--list`), so the scan stops at the first operand, at `--`, and at a word
    that starts with `#` (it may start a shell comment); the value of an
    option that takes one (`-f FILE`) is not an operand.
    """
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok == "--" or tok.startswith("#") or not tok.startswith("-") or tok == "-":
            return False
        if tok in CONFIG_OPTS_WITH_VALUE:
            i += 1
            continue
        body = tok[2:].split("=", 1)[0].lower() if tok.startswith("--") else None
        if body is not None and (
            body.startswith("get") or (len(body) >= MIN_ACTION_PREFIX and "list".startswith(body))
        ):
            return True
        if body is None and "l" in tok and set(tok[1:]) <= {"l", "z"}:
            return True
    return False


def is_plain_read(cmd: list[str]) -> bool:
    """True for `git [-C dir] config [--get|--get-all|get] [read flags] <one key>`."""
    i = 1
    while i + 1 < len(cmd) and cmd[i] == "-C":
        i += 2
    if not cmd or program_name(cmd[0]) != "git" or i >= len(cmd) or cmd[i] != "config":
        return False
    args = cmd[i + 1 :]
    if args and args[0] == "get":
        args = args[1:]
    keys = [a for a in args if not a.startswith("-")]
    flags = [a for a in args if a.startswith("-")]
    return len(keys) == 1 and all(f in READ_FLAGS for f in flags)


def mentions_hookspath(line: str, commands: list[list[str]] | None) -> bool:
    """Rule 2a: True when the line names core.hooksPath (or an include) next to git."""
    text = line.translate(SQUASH).lower()
    if not SENSITIVE.search(text) or not GIT_CONTEXT.search(text):
        return False
    hits = [c for c in commands or [] if SENSITIVE.search(" ".join(c).translate(SQUASH).lower())]
    return not hits or not all(is_plain_read(c) for c in hits)


def unquote_dollar(cmd: list[str]) -> list[str]:
    """CMD with `$` removed from every word, as rule 2a does for its text.

    shlex keeps the `$` of `$'--no-verify'` / `$"-n"` (bash expands both to the
    bare word), so `$--no-verify` would not match. Dropping `$` also turns a
    variable such as `$msg` into `msg`, which only matters where a flag would
    match (`-$n` reads as `-n`: fails toward deny). A bare `$` word (from
    `$(...)`) is dropped.
    """
    return [t.replace("$", "") for t in cmd if t != "$"]


def all_commands(
    line: str, commands: list[list[str]] | None, budget: list[int]
) -> list[list[str]] | None:
    """Every command rules 1 and 3 check in LINE, given its shlex split COMMANDS.

    An unparsable line takes the rough split. A heredoc line takes both: shlex
    can pair an apostrophe in a heredoc body with one on a later command line
    and read that command as quoted text. The text after each `$(` / backtick,
    up to the end of the line, is read as commands too: that covers a
    substitution inside double quotes (`out="$(git commit -n)"`), which shlex
    keeps in one quoted word. Every addition fails toward deny.

    Reading every tail costs work quadratic in the number of markers, so the
    total tail length is charged to BUDGET[1] (characters, shared by the whole
    recursion) BEFORE any tail is parsed; None when it would run out (the
    caller denies, as for the nested-check budget). The result is a new list.
    """
    result = rough_commands(line) if commands is None else list(commands)
    if commands is not None and "\n" in line and HEREDOC.search(line):
        result.extend(rough_commands(line))
    starts = [m.end() for m in SUBST.finditer(line)]
    budget[1] -= sum(len(line) - s for s in starts)
    if budget[1] < 0:
        return None
    for start in starts:
        tail = line[start:]
        result.extend(split_commands(tail) or rough_commands(tail))
    return result


def shell_script(args: list[str]) -> str | None:
    """The script a shell runs for ARGS (its arguments) when they hold `-c`, else None.

    Options are read as bash, zsh, dash and ksh read them: a short-option
    cluster holding `c` (`-c`, `-lc`, `-ec`) selects -c mode, each `o` / `O`
    in a cluster consumes the next token (`-o pipefail`), `--` ends the
    options, and the script is the first operand after them (`bash -c -- 'cmd'`).
    """
    has_c = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            i += 1
            break
        if tok.startswith("--"):
            i += 2 if tok in SHELL_LONG_WITH_VALUE else 1
        elif len(tok) > 1 and tok[0] in "-+":
            body = tok[1:]
            has_c = has_c or (tok[0] == "-" and "c" in body)
            i += 1 + sum(ch in SHELL_SHORT_WITH_VALUE for ch in body)
        else:
            break
    return args[i] if has_c and i < len(args) else None


def loose_shell_scripts(args: list[str]) -> list[str]:
    """Every token that could be the `-c` script of a shell with arguments ARGS.

    The backstop behind shell_script, which stops at the first operand or at
    an option it cannot read (`bash --frob v -c '...'`). Here every later
    short-option cluster holding `c` counts, and the script is the token after
    it (and after the values its `o` / `O` letters take, and a `--`). A wrong
    guess only checks a harmless word as a script.
    """
    scripts: list[str] = []
    for k, tok in enumerate(args):
        if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
            j = k + 1 + sum(ch in SHELL_SHORT_WITH_VALUE for ch in tok[1:])
            if j < len(args) and args[j] == "--":
                j += 1
            if j < len(args):
                scripts.append(args[j])
    return scripts


def find_commands(args: list[str]) -> list[list[str]]:
    """The commands `find ARGS` runs: each -exec / -execdir / -ok / -okdir slice."""
    commands: list[list[str]] = []
    for i, tok in enumerate(args):
        if tok in FIND_EXEC:
            end = i + 1
            while end < len(args) and args[end] not in {";", "\\;"}:
                if args[end] == "+" and args[end - 1] == "{}":
                    break
                end += 1
            commands.append(args[i + 1 : end])
    return commands


def nested_scripts(cmd: list[str]) -> tuple[list[str], list[list[str]]]:
    """(script texts, token commands) that the simple command CMD runs itself.

    A shell (bare name or a path, also `busybox sh`) with `-c` runs its
    script, `eval` runs its arguments joined by spaces, `find` runs each
    -exec / -execdir slice, and `env -S` / `--split-string` runs its value as
    a command line. The runner is the command word, after any wrappers and
    their options (`sudo -u bash bash -c ...` runs the second bash), and, as
    the backstop, EVERY word in CMD that names a runner, wherever it stands
    (`setsid bash -c ...`, `flock f sh -c ...`); for those a shell's script is
    also read loosely (loose_shell_scripts).
    """
    plain = [t.replace("$", "") for t in cmd]
    names = [program_name(t) for t in plain]
    scripts: list[str] = list(command_starts(plain, names)[1])
    runs: list[list[str]] = []
    for i in sorted({*candidate_starts(plain, names, RUNNERS), *any_word_starts(names, RUNNERS)}):
        more_scripts, more_runs = runner_scripts(cmd, names, i)
        scripts.extend(more_scripts)
        runs.extend(more_runs)
        if i < len(names) and names[i] in SHELLS:
            scripts.extend(s for s in loose_shell_scripts(cmd[i + 1 :]) if s not in scripts)
    return scripts, runs


def runner_scripts(cmd: list[str], names: list[str], i: int) -> tuple[list[str], list[list[str]]]:
    """(script texts, token commands) the runner whose name is at CMD[i] runs."""
    if i >= len(cmd):
        return [], []
    if names[i] == "busybox" and i + 1 < len(cmd) and names[i + 1] in SHELLS:
        i += 1
    if names[i] == "eval":
        return [" ".join(cmd[i + 1 :])], []
    if names[i] == "find":
        return [], find_commands(cmd[i + 1 :])
    if names[i] in SHELLS:
        script = shell_script(cmd[i + 1 :])
        return ([script] if script is not None else []), []
    return [], []


class AliasFromEnv(Exception):  # noqa: N818 - a signal, not an error condition
    """An alias is set from an environment variable whose value is not on the line."""


def config_value_script(key: str, value: str) -> str:
    """The shell text a config KEY set to VALUE can run, for checking.

    An alias runs its body: `!cmd` as a shell command, anything else as git
    arguments (`alias.c=commit -n` makes `git c` a `git commit -n`). Any
    other value is checked as a shell command as it stands: the keys whose
    value git runs (core.editor, sequence.editor, core.pager, pager.<cmd>,
    core.sshCommand, core.fsmonitor, core.askPass, diff.external,
    difftool.<tool>.cmd, mergetool.<tool>.cmd, filter.<driver>.*,
    credential.helper, gpg.program, sendemail.*cmd, ...) are covered without
    a list that could miss one, and a value that runs no hook-skipping git
    (`vim`, `less`, a name or an e-mail address) passes.
    """
    if key.lower().startswith("alias."):
        return value[1:] if value.startswith("!") else f"git {value}"
    return value


def config_set_pairs(args: list[str]) -> list[tuple[str, str]]:
    """The (key, value) a `git config ARGS` call sets, else empty (a read or unset)."""
    sub = args[0].lower() if args and not args[0].startswith("-") else ""
    if sub in CONFIG_READ_SUBCOMMANDS or (sub in CONFIG_WRITE_SUBCOMMANDS and sub != "set"):
        return []
    if sub == "set":
        args = args[1:]
    positional: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if positional and sub != "set":
            positional.append(tok)  # legacy: every word after the first operand is one
        elif tok in CONFIG_OPTS_WITH_VALUE:
            i += 1
        elif not positional and is_config_read([tok]):
            return []  # an explicit read before the operands; after them git sets
        elif tok.startswith("--"):
            if config_action(tok) in CONFIG_NO_SET_ACTIONS | CONFIG_ALWAYS_DENY:
                return []
        elif tok.startswith("-") and len(tok) > 1:
            continue
        else:
            positional.append(tok)
    return [(positional[0], positional[1])] if len(positional) > 1 else []


def git_long_value(tok: str, nxt: str | None, names: tuple[str, ...]) -> str | None:
    """The value of long option TOK (next token NXT) when it is one of NAMES, else None.

    `--name=value` or `--name value`; a prefix of MIN_GIT_PREFIX+ characters
    that selects exactly one of NAMES counts as that name.
    """
    body, eq, attached = tok[2:].partition("=")
    if body not in names:
        hits = [n for n in names if n.startswith(body)]
        if len(body) < MIN_GIT_PREFIX or len(hits) != 1:
            return None
    if eq:
        return attached
    full = body if body in names else hits[0]
    return None if full in GIT_LONG_ATTACHED else nxt


def git_short_value(sub: str, tok: str, nxt: str | None, letters: str) -> str | None:
    """The value of a short option in LETTERS inside cluster TOK of `git SUB`, else None."""
    with_value = GIT_SHORT_WITH_VALUE.get(sub, "")
    attached = GIT_SHORT_ATTACHED.get(sub, "")
    body = tok[1:]
    for pos, ch in enumerate(body):
        rest = body[pos + 1 :]
        if ch in letters:
            if ch in attached:
                return rest
            return rest or nxt
        if ch in with_value or ch in attached:
            return None
    return None


def git_option_scripts(sub: str, args: list[str]) -> list[str]:
    """The command strings `git SUB ARGS` runs through GIT_EXEC_OPTIONS options."""
    longs, shorts = GIT_EXEC_OPTIONS.get(sub, ((), ""))
    scripts: list[str] = []
    for k, tok in enumerate(args):
        nxt = args[k + 1] if k + 1 < len(args) else None
        if tok == "--":
            break
        if tok.startswith("--") and longs:
            value = git_long_value(tok, nxt, longs)
        elif tok.startswith("-") and len(tok) > 1 and shorts:
            value = git_short_value(sub, tok, nxt, shorts)
        else:
            value = None
        if value:
            scripts.append(value)
    return scripts


def operands_after(args: list[str], word: str, skip: set[str]) -> list[str] | None:
    """The tokens after WORD in ARGS with leading SKIP options dropped, else None."""
    if word not in args:
        return None
    rest = args[args.index(word) + 1 :]
    while rest and (rest[0] in skip or rest[0].startswith("--reset-when-found")):
        rest = rest[1:]
    return rest


def git_runs(sub: str, args: list[str], settings: list[Setting], env: Env) -> list[str]:
    """Every command string one git invocation runs itself, as shell text to check.

    The value of a command-running option (GIT_EXEC_OPTIONS: rebase --exec,
    difftool --extcmd, filter-branch --*-filter, --upload-pack, ...), the
    command of `submodule foreach` and `bisect run`, the git command
    `for-each-repo` runs, an `ext::` URL's command, and every config value
    the invocation sets (global -c / --config-env, `clone -c`, `git config
    <key> <value>`), read by config_value_script. A --config-env value is
    looked up in ENV (assignments on the same line, every value a name is
    given, or the command's own prefix value; see command_env); an alias
    whose variable has no value there raises AliasFromEnv.
    """
    scripts = git_option_scripts(sub, args)
    foreach = operands_after(args, "foreach", FOREACH_SKIP) if sub == "submodule" else None
    if foreach:
        scripts.append(" ".join(foreach))
    if sub == "bisect" and args[:1] == ["run"]:
        # git quotes each argument before the shell runs them (builtin/bisect.c,
        # sq_quote_argv), so the argument vector is kept: a quoted message
        # stays one word, and `sh -c '...'` still reaches its script.
        scripts.append(shlex.join(operands_after(args, "run", {"--"}) or []))
    if sub == "for-each-repo":
        rest = [a for a in args if not a.startswith("--config")]
        if "--config" in args:
            rest = args[args.index("--config") + 2 :]
        scripts.append("git " + " ".join(a for a in rest if a != "--"))
    # ext::<command> runs the command (with protocol.ext.allow=always).
    scripts.extend(a[len("ext::") :].replace("% ", " ") for a in args if a.startswith("ext::"))
    pairs = invocation_config(sub, args, settings, env)
    scripts.extend(config_value_script(k, v) for k, v in pairs)
    return [s for s in scripts if s.strip()]


def invocation_config(
    sub: str, args: list[str], settings: list[Setting], env: Env
) -> list[tuple[str, str]]:
    """Every (key, value) config pair one git invocation sets (see git_runs).

    A --config-env key is paired with EVERY value ENV holds for its variable.
    """
    pairs: list[tuple[str, str]] = []
    for key, value, from_env in settings:
        if not from_env:
            pairs.append((key, value))
        elif env.get(value):
            pairs.extend((key, v) for v in env[value])
        elif key.lower().startswith("alias."):
            raise AliasFromEnv(key)
    if sub == "config":
        pairs.extend(config_set_pairs([a for a in args if a != "--"]))
    if sub == "clone":  # clone -c / --config sets config in the new repository
        for k, tok in enumerate(args):
            nxt = args[k + 1] if k + 1 < len(args) else ""
            value = nxt if tok in {"-c", "--config"} else None
            if tok.startswith("--config="):
                value = tok[len("--config=") :]
            elif tok.startswith("-c") and len(tok) > len("-c") and not tok.startswith("--"):
                value = tok[len("-c") :]
            if value is not None:
                key, _, val = value.partition("=")
                pairs.append((key, val))
    return pairs


def add_assignments(env: Env, words: list[str]) -> None:
    """Add every NAME=VALUE word in WORDS to the multi-valued ENV (each value once)."""
    for tok in words:
        m = ASSIGNMENT.fullmatch(tok)
        if m:
            values = env.setdefault(m.group(1), [])
            if m.group(2) not in values:
                values.append(m.group(2))


def line_env(commands: list[list[str]]) -> Env:
    """NAME -> EVERY value the line gives it (prefix, bare statement, export, env, ...).

    One last-value-wins value per name would let a later assignment rewrite
    the value an earlier command ran with (`ZZ=bad git ...; ZZ=ok`); which
    value reaches a command can also depend on a loop, a branch or a
    function called later. So every value a name is ever given on the line
    is kept, and each is checked: a superset of any order of evaluation.
    """
    env: Env = {}
    for cmd in commands:
        add_assignments(env, unquote_dollar(cmd))
    return env


def command_env(cmd: list[str], env: Env) -> Env:
    """The environment values the git invocations in the simple command CMD may see.

    A NAME=VALUE word before the command's first git word is a prefix
    assignment: that command runs with exactly that value, whatever the rest
    of the line assigns (`ZZ=ok git ...` after `ZZ=bad true`). Every other
    name takes every value ENV (line_env) holds for it.
    """
    words = unquote_dollar(cmd)
    first_git = next((i for i, w in enumerate(words) if is_git_name(program_name(w))), len(words))
    own: Env = {}
    add_assignments(own, words[:first_git])
    return {**env, **own}


def env_scripts(env: Env) -> list[str]:
    """Shell text the environment assignments ENV make git run, for checking.

    Every value of each EXEC_ENV name (GIT_EDITOR, GIT_SEQUENCE_EDITOR,
    GIT_SSH_COMMAND, ...), each value of GIT_CONFIG_VALUE_<n> read as the
    value of EVERY value of GIT_CONFIG_KEY_<n>, and each `'key'='value'` pair
    in every value of GIT_CONFIG_PARAMETERS.
    """
    scripts = [v for k, values in env.items() if k in EXEC_ENV for v in values]
    for name, values in env.items():
        m = CONFIG_VALUE_ENV.fullmatch(name)
        if m:
            keys = env.get(f"GIT_CONFIG_KEY_{m.group(1)}") or [""]
            scripts.extend(config_value_script(k, v) for k in keys for v in values)
    for params in env.get("GIT_CONFIG_PARAMETERS", []):
        try:
            words = shlex.split(params)
        except ValueError:
            words = params.split()
        for word in words:
            key, _, value = word.partition("=")
            scripts.append(config_value_script(key, value))
    return [s for s in scripts if s.strip()]


def git_scripts(cmd: list[str], env: Env) -> list[str]:
    """Every command string the git invocations in CMD run themselves (see git_runs).

    ENV is the line's environment (line_env); the command's own prefix
    assignments take precedence (command_env).
    """
    env = command_env(cmd, env)
    scripts: list[str] = []
    for sub, args, settings in git_invocations(unquote_dollar(cmd)):
        scripts.extend(git_runs(sub.lower(), args, settings, env))
    return scripts


def check(line: str, depth: int = 0, budget: list[int] | None = None) -> str | None:
    """Return a deny reason for the shell LINE, or None to allow it.

    A script that a command on the line runs (`bash -c '...'`, `eval ...`) is
    checked the same way, recursively, and a `find -exec` slice as a command.
    DEPTH is the nesting level and BUDGET (shared by the whole recursion) the
    number of checks left; past either cap the line is denied.
    """
    budget = [MAX_SCRIPT_CHECKS, MAX_SUBST_CHARS] if budget is None else budget
    budget[0] -= 1
    if depth > MAX_SCRIPT_DEPTH or budget[0] < 0:
        return REASON_NESTED
    # The shell removes a backslash-newline before it splits words, so
    # `core.hooks\<newline>Path` and `gi\<newline>t` must not hide from any rule.
    line = join_continuations(line)
    commands = split_commands(line)
    if mentions_hookspath(line, commands):
        return REASON_HOOKSPATH
    pending = all_commands(line, commands, budget)
    if pending is None:
        return REASON_NESTED
    env = line_env(pending)
    reason = check_scripts(env_scripts(env), depth, budget)
    return reason or check_pending(pending, env, depth, budget)


def check_pending(pending: list[list[str]], env: Env, depth: int, budget: list[int]) -> str | None:
    """Rules 1 and 3, and the scripts they run, for each simple command in PENDING.

    `pending` grows while iterating: find -exec slices are appended. The
    `$(` tails repeat the same commands many times over; each distinct
    command is checked once, and a repeat is charged the budget its first
    check used (its find -exec slices and every nested check), so the budget
    runs out exactly where checking each repeat again would run it out.
    """
    seen: dict[tuple[str, ...], tuple[list[list[str]], int]] = {}
    for cmd in pending:
        key = tuple(cmd)
        if key in seen:
            runs, cost = seen[key]
            budget[0] -= len(runs)
            if budget[0] < 0:
                return REASON_NESTED
            pending.extend(runs)
            budget[0] -= cost
            if budget[0] < 0:
                return REASON_NESTED
            continue
        scripts, runs = nested_scripts(cmd)
        try:
            scripts = [*scripts, *git_scripts(cmd, env)]
        except AliasFromEnv:
            return REASON_ALIAS_ENV
        # Each find -exec slice is a nested check too: a chain of them
        # (`find -exec find -exec ...`) would otherwise grow without bound.
        budget[0] -= len(runs)
        if budget[0] < 0:
            return REASON_NESTED
        pending.extend(runs)
        before = budget[0]
        reason = check_scripts(scripts, depth, budget) or check_git(cmd)
        if reason:
            return reason
        seen[key] = (runs, before - budget[0])
    return None


def check_scripts(scripts: list[str], depth: int, budget: list[int]) -> str | None:
    """The first deny reason among SCRIPTS, each checked one level deeper, else None."""
    for script in scripts:
        reason = check(script, depth + 1, budget)
        if reason:
            return reason
    return None


def check_git(cmd: list[str]) -> str | None:
    """Rules 1 and 3 for the simple command CMD: a deny reason, or None."""
    for found in git_invocations(unquote_dollar(cmd)):
        reason = check_invocation(*found)
        if reason:
            return reason
    return None


def check_invocation(sub: str, args: list[str], settings: list[Setting]) -> str | None:
    """Rules 1 and 3 for one git invocation: subcommand SUB, ARGS, config SETTINGS it sets."""
    # Defense in depth for rule 2a: a `-c` / `--config-env` that sets
    # core.hooksPath or an include is denied from the tokens too.
    if any(is_hooks_key(k) for k, _, _ in settings):
        return REASON_HOOKSPATH
    if sub == "config":
        # git config accepts `--` before its positionals (`--remove-section -- core`):
        # drop it rather than cutting the arguments there.
        args = [a for a in args if a != "--"]
    # A `--` is not cut here: it may be an option's value (`commit -m -- -n`,
    # `merge -m -- --no-verify`). commit_skips_hooks steps over values and
    # stops at a real end of options; push / merge / pull are scanned whole
    # (a `--no-verify` refspec or branch name is an accepted over-block).
    if sub == "commit":
        flag = commit_skips_hooks(args)
        if flag:
            return REASON_VERIFY.format(cmd="git commit", flag=flag)
    elif sub in NO_VERIFY_SUBCOMMANDS:
        flag = next((a for a in args if is_no_verify(a)), None)
        if flag:
            return REASON_VERIFY.format(cmd=f"git {sub}", flag=flag)
    elif sub == "config" and config_rewires_hooks(args):
        return REASON_CORE_WRITE
    return None


def main() -> int:
    """Deny the Bash call when its command line bypasses the repo hooks."""
    data = read_input()
    if data is None:
        return 0
    command = tool_input(data).get("command")
    if isinstance(command, str):
        reason = check(command)
        if reason:
            deny(reason)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
