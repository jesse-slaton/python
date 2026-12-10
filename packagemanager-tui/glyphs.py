"""Shared console glyph helper.

Status marks are ASCII words by default. A check mark or ballot X is returned only
when output is interactive: stdout is a TTY and NO_GLYPHS is unset. Redirection,
piping and transcripts pass characters through unchanged and nothing downstream
can strip them, so the decision is made here, before the string is built.

Inside a running Textual app, sys.stdout is Textual's capture object, whose
isatty() is True, so the TTY test here only tells interactive from redirected
output for plain console use (e.g. updater.py). Within the TUI, NO_GLYPHS is the
reliable switch. Widgets must also render these marks as literal text (rich Text),
never as a markup str: Textual would parse "[OK]" as a style tag and drop it.

The glyphs are spelled as escapes, never literals, so scripts/check_chars.py can
reject every literal status glyph in the tree without an allowlist.
"""

import os
import sys

# kind -> (interactive glyph, ASCII word)
_MARKS: dict[str, tuple[str, str]] = {
    "ok": ("\u2713", "[OK]"),
    "fail": ("\u2717", "[FAIL]"),
}
# Kinds with no glyph form: always the ASCII word.
_WORDS: dict[str, str] = {"warn": "[WARN]", "wait": "[WAIT]"}


def glyphs_enabled() -> bool:
    """True when glyphs may be shown: interactive stdout and NO_GLYPHS unset."""
    if os.environ.get("NO_GLYPHS"):
        return False
    isatty = getattr(sys.stdout, "isatty", None)
    return bool(isatty and isatty())


def status_mark(kind: str) -> str:
    """Return the mark for kind ('ok', 'fail', 'warn', 'wait').

    Raises KeyError for an unknown kind (a programming error, not a fallback).
    """
    if kind in _MARKS:
        glyph, word = _MARKS[kind]
        return glyph if glyphs_enabled() else word
    return _WORDS[kind]
