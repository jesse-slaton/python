#!/usr/bin/env python3
"""PreToolUse (Bash): deny git command lines that skip or rewire the repo hooks.

Denied:
  * `git commit` with --no-verify, or -n alone or inside a short-flag cluster;
  * `git push` with --no-verify (for push, -n is --dry-run and is allowed);
  * both commands also deny any abbreviation of --no-verify of 6+ chars (`--no-v`...);
  * any write of core.hooksPath: `git config [--scope] core.hooksPath VALUE`,
    `--unset`, `--add`, `--replace-all`, `--remove-section core`,
    `--rename-section core X`, `--edit`, the `git config set|unset|
    remove-section|rename-section|edit` subcommands, and a command-scope
    `git -c core.hooksPath=...`. Keys and section names compare case-insensitively.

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
CONFIG_WRITE_FLAGS = {"--unset", "--unset-all", "--add", "--replace-all"}
CONFIG_SECTION_FLAGS = {"--remove-section", "--rename-section"}
CONFIG_SUBCOMMANDS = {"set", "unset", "get", "list", "edit", "remove-section", "rename-section"}
CONFIG_MIN_PREFIX = len("--unset")
CONFIG_READ_FLAGS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"}
HOOKS_KEY = "core.hookspath"
ENV_KEY_PREFIX = "GIT_CONFIG_KEY_"
ENV_PARAMETERS = "GIT_CONFIG_PARAMETERS"
CORE_SECTION = "core"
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


def env_assignments(cmd: list[str]) -> list[str]:
    """NAME=VALUE tokens that set environment for CMD.

    Leading assignment prefixes (also after `env`, `command`, ...) apply to the
    command itself; the arguments of `export` persist for the rest of the line.
    """
    found: list[str] = []
    if cmd and cmd[0] == "export":
        return [t for t in cmd[1:] if "=" in t and not t.startswith("-")]
    for tok in cmd:
        if "=" in tok and not tok.startswith("-"):
            found.append(tok)
        elif tok not in PREFIX_WORDS:
            break
    return found


def env_sets_hookspath(assignments: list[str]) -> bool:
    """True when env assignments make git see a core.hooksPath override.

    GIT_CONFIG_KEY_<n>=core.hooksPath (with GIT_CONFIG_COUNT/VALUE_<n>) and
    GIT_CONFIG_PARAMETERS (git's own serialized -c list) are command-scoped
    config. GIT_CONFIG_GLOBAL/GIT_CONFIG_SYSTEM redirecting to another file is
    NOT inspected here (see README: accepted gap).
    """
    for item in assignments:
        name, value = item.split("=", 1)
        name = name.upper()
        lowered = value.lower()
        if name.startswith(ENV_KEY_PREFIX) and name[len(ENV_KEY_PREFIX) :].isdigit():
            if lowered.strip() == HOOKS_KEY:
                return True
        elif name == ENV_PARAMETERS and HOOKS_KEY in lowered:
            return True
    return False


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


def _config_flag(tok: str, flags: set[str]) -> bool:
    """True when TOK is one of FLAGS or a 6+ char abbreviation of a long one."""
    if tok in flags:
        return True
    return (
        tok.startswith("--")
        and len(tok) >= CONFIG_MIN_PREFIX
        and any(f.startswith(tok) for f in flags)
    )


def _scan_config(args: list[str]) -> tuple[list[str], set[str]]:
    """Split `git config` args (after any subcommand) into positionals and flag kinds."""
    positional: list[str] = []
    kinds: set[str] = set()
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok in CONFIG_OPTS_WITH_VALUE:
            i += 1
        elif tok == "-e" or _config_flag(tok, {"--edit"}):
            kinds.add("edit")
        elif _config_flag(tok, CONFIG_SECTION_FLAGS):
            kinds.add("section")
        elif _config_flag(tok, CONFIG_WRITE_FLAGS):
            kinds.add("write")
        elif _config_flag(tok, CONFIG_READ_FLAGS):
            kinds.add("read")
        elif not tok.startswith("-"):
            positional.append(tok)
    return positional, kinds


def config_writes_hookspath(args: list[str]) -> bool:
    """True when `git config ARGS` can set, unset or rewrite core.hooksPath.

    Covers the key itself (set, add, replace-all, unset), whole-section changes
    (`--remove-section core`, `--rename-section core X`) and `--edit`, which
    opens an editor on a config file that may hold the key. Both the classic
    flag syntax and the git >= 2.46 subcommand syntax (`set`, `unset`,
    `remove-section`, `rename-section`, `edit`) are handled. Section and
    variable names are case-insensitive in git, so every compare lowercases.
    """
    sub = args[0] if args and args[0] in CONFIG_SUBCOMMANDS else None
    positional, kinds = _scan_config(args[1:] if sub else args)
    if sub in {"get", "list"}:
        return False
    if sub == "edit" or "edit" in kinds:
        return True
    first = positional[0].lower() if positional else ""
    if sub in {"remove-section", "rename-section"} or "section" in kinds:
        return first == CORE_SECTION
    if first != HOOKS_KEY:
        return False
    if sub in {"set", "unset"} or "write" in kinds:
        return True
    return "read" not in kinds and len(positional) >= 2  # noqa: PLR2004 - key + value


def command_scope_hookspath(opts: list[str]) -> bool:
    """True when git's global options set core.hooksPath.

    Covers `-c core.hooksPath=X`, the attached `-ccore.hooksPath=X`, `--config-env core.hooksPath=ENV` and the
    single-token `--config-env=core.hooksPath=ENV`, any key case.
    """
    for j, opt in enumerate(opts):
        if opt.startswith("--config-env="):
            spec = opt.split("=", 1)[1]
        elif opt.startswith("-c") and not opt.startswith("--") and len(opt) > 2:  # noqa: PLR2004
            spec = opt[2:]
        elif opt in {"-c", "--config-env"} and j + 1 < len(opts):
            spec = opts[j + 1]
        else:
            continue
        if spec.split("=", 1)[0].strip().lower() == HOOKS_KEY:
            return True
    return False


def check(line: str) -> str | None:
    """Return a deny reason for the shell LINE, or None to allow it."""
    commands = split_commands(line)
    exported = [a for cmd in commands for a in env_assignments(cmd) if cmd[0] == "export"]
    for cmd in commands:
        found = git_invocation(cmd)
        if found is None:
            continue
        opts, rest = found
        if command_scope_hookspath(opts) or env_sets_hookspath(exported + env_assignments(cmd)):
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
