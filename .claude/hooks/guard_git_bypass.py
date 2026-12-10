#!/usr/bin/env python3
"""PreToolUse (Bash): deny git command lines that skip or rewire the repo hooks.

Denied:
  * `git commit` with --no-verify, or -n alone or inside a short-flag cluster;
  * `git push` with --no-verify (for push, -n is --dry-run and is allowed);
  * both commands also deny any abbreviation of --no-verify of 6+ chars (`--no-v`...);
  * any write of core.hooksPath: `git config [--scope] core.hooksPath VALUE`,
    `--unset`, `--add`, `--replace-all`, `git config set|unset ...`, and a
    command-scope `git -c core.hooksPath=...`.

Matching is token-based (shlex) and deliberately conservative: text inside a
quoted argument (a commit message) is one token and never matches, and an
unparsable line is allowed. False negatives are acceptable; this is a guard
against honest mistakes, not a sandbox. Fails open on any internal error.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import PurePath

sys.path.insert(0, str(PurePath(__file__).parent))

from _hookio import deny, read_input, tool_input

SEPARATORS = {";", "&", "&&", "|", "||", "|&", "\n", "(", ")"}
PREFIX_WORDS = {"command", "env", "exec", "time", "nohup", "builtin"}
# git global options that consume the next token.
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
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
# Short commit options whose value is the rest of the cluster or the next token.
COMMIT_SHORT_WITH_VALUE = set("mFCct")
# Short commit options whose value may only be attached (-S<key>, -u<mode>).
COMMIT_SHORT_OPTIONAL_VALUE = set("Su")
CONFIG_OPTS_WITH_VALUE = {"-f", "--file", "--blob", "--type", "--default", "--comment"}
CONFIG_WRITE_FLAGS = {"--unset", "--unset-all", "--add", "--replace-all", "--rename-section"}
CONFIG_READ_FLAGS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"}
HOOKS_KEY = "core.hookspath"
NO_VERIFY = "--no-verify"
# git's parse-options accepts any unambiguous prefix of a long option. For
# commit and push, `--no-v` also prefixes --no-verbose, so git itself rejects
# the shortest forms as ambiguous; they are still denied here (conservative: a
# bypass attempt either way, and the denial costs nothing). `--no-` alone and
# `--no-verbose` are not prefixes of --no-verify with length >= 6 and stay allowed.
NO_VERIFY_MIN_PREFIX = len("--no-v")

REASON_VERIFY = (
    "Blocked: `{cmd}` with {flag} skips this repo's git hooks. The hooks in .githooks/ "
    "(pre-commit, commit-msg, pre-push with the full local gate) are the local gate for "
    "every commit and push; fix what they report instead of bypassing them."
)
REASON_HOOKSPATH = (
    "Blocked: changing core.hooksPath re-routes or disables this repo's git hooks, which "
    "are the local gate for every commit and push. scripts/install-hooks.sh owns the hook "
    "wiring and scripts/check-hooks.sh verifies it; leave core.hooksPath to the maintainer."
)


def split_commands(line: str) -> list[list[str]]:
    """Split a shell line into simple commands (token lists); [] if unparsable.

    Backslash-newline continuations are joined first, as the shell does, so a
    flag on a continuation line is still seen as an argument of the same command.
    """
    line = line.replace("\\\r\n", "").replace("\\\n", "")
    lex = shlex.shlex(line, posix=True, punctuation_chars=";&|()<>\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        return []
    commands: list[list[str]] = [[]]
    for tok in tokens:
        if tok in SEPARATORS or (tok and set(tok) <= set(";&|\n")):
            commands.append([])
        else:
            commands[-1].append(tok)
    return [c for c in commands if c]


def git_invocation(cmd: list[str]) -> tuple[list[str], list[str]] | None:
    """For a git command return (global option tokens, args from the subcommand on)."""
    i = 0
    while i < len(cmd) and (
        ("=" in cmd[i] and not cmd[i].startswith("-")) or cmd[i] in PREFIX_WORDS
    ):
        i += 1
    if i >= len(cmd) or PurePath(cmd[i]).name != "git":
        return None
    i += 1
    start = i
    while i < len(cmd) and cmd[i].startswith("-"):
        i += 2 if cmd[i] in GIT_OPTS_WITH_VALUE else 1
    return cmd[start:i], cmd[i:]


def is_no_verify(tok: str) -> bool:
    """True for --no-verify or any abbreviation git could resolve to it."""
    return len(tok) >= NO_VERIFY_MIN_PREFIX and NO_VERIFY.startswith(tok)


def commit_skips_hooks(args: list[str]) -> str | None:
    """Return the offending flag when `git commit ARGS` skips hooks, else None."""
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok == "--":
            return None
        if is_no_verify(tok):
            return tok
        if tok.startswith("--"):
            if tok in COMMIT_LONG_WITH_VALUE:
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


def config_writes_hookspath(args: list[str]) -> bool:
    """True when `git config ARGS` writes (sets, adds or unsets) core.hooksPath."""
    if args and args[0] in {"set", "unset"}:
        return any(a.lower() == HOOKS_KEY for a in args[1:])
    if args and args[0] in {"get", "list"}:
        return False
    positional: list[str] = []
    write_flag = False
    read_flag = False
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok in CONFIG_OPTS_WITH_VALUE:
            i += 1
        elif tok in CONFIG_WRITE_FLAGS:
            write_flag = True
        elif tok in CONFIG_READ_FLAGS:
            read_flag = True
        elif not tok.startswith("-"):
            positional.append(tok)
    if not positional or positional[0].lower() != HOOKS_KEY:
        return False
    if write_flag:
        return True
    return not read_flag and len(positional) >= 2  # noqa: PLR2004 - key + value


def command_scope_hookspath(opts: list[str]) -> bool:
    """True when git's global options set core.hooksPath.

    Covers `-c core.hooksPath=X`, `--config-env core.hooksPath=ENV` and the
    single-token `--config-env=core.hooksPath=ENV`, any key case.
    """
    for j, opt in enumerate(opts):
        if opt.startswith("--config-env="):
            spec = opt.split("=", 1)[1]
        elif opt in {"-c", "--config-env"} and j + 1 < len(opts):
            spec = opts[j + 1]
        else:
            continue
        if spec.split("=", 1)[0].strip().lower() == HOOKS_KEY:
            return True
    return False


def check(line: str) -> str | None:
    """Return a deny reason for the shell LINE, or None to allow it."""
    for cmd in split_commands(line):
        found = git_invocation(cmd)
        if found is None:
            continue
        opts, rest = found
        if command_scope_hookspath(opts):
            return REASON_HOOKSPATH
        if not rest:
            continue
        sub, args = rest[0], rest[1:]
        if "--" in args:
            args = args[: args.index("--") + 1]
        if sub == "commit":
            flag = commit_skips_hooks(args)
            if flag:
                return REASON_VERIFY.format(cmd="git commit", flag=flag)
        elif sub == "push":
            flag = next((a for a in args if is_no_verify(a)), None)
            if flag:
                return REASON_VERIFY.format(cmd="git push", flag=flag)
        elif sub == "config" and config_writes_hookspath(args):
            return REASON_HOOKSPATH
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
