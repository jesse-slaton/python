#!/usr/bin/env python3
"""Reject emoji, invisible and look-alike characters in tracked files.

The test: anything that makes it harder for a person to find text with Ctrl+F,
grep or findstr is not acceptable in a file, a log or a generated artifact.

Usage:
    python3 scripts/check_chars.py              # scan every file from `git ls-files`
    python3 scripts/check_chars.py FILE...      # scan the named files (pre-commit)
    python3 scripts/check_chars.py --message F  # scan a commit message file (commit-msg)

Prints `path:line:col U+XXXX <NAME>  <rule>` per hit, then a fix hint; exits 1 on
any hit, 0 when clean, 2 on a usage or configuration error. Stdlib only (Python 3.12+).

Classes:
    always   rejected in every file, no allowlist: emoji (Unicode Emoji_Presentation,
             Extended_Pictographic, Emoji_Modifier; ranges vendored from emoji-data.txt
             in scripts/emoji_ranges.py), U+FE0F, regional indicators, tag characters,
             zero-width characters, a byte-order mark anywhere but the start of a file,
             the no-break space, bidirectional controls (U+202A-202E, U+2066-2069,
             plus U+200E, U+200F and U+061C: beyond #57's listed ranges, but the same
             class of invisible direction control), and literal check marks, ballot
             boxes and ballot X marks (U+2610-2612, U+2713-2718), which reach a console
             only through the shared glyph helper.
    strict   rejected in code, config and generated output, allowed in Markdown prose
             (extensions in PROSE_EXTENSIONS): typographic quotes and dashes.

The only escape hatch is `exclude = [<path globs>]` in `.emoji-allow.toml` at the
repo root (vendored or third-party files and test fixtures only). Changing it is a
reviewed change.
"""

from __future__ import annotations

import bisect
import re
import subprocess  # nosec B404  # fixed argv, no shell
import sys
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emoji_ranges import EMOJI_DATA_VERSION, EMOJI_RANGES

ASCII_LIMIT = 0x80
MESSAGE_ARGC = 2
ALLOW_FILE = ".emoji-allow.toml"

# Files whose prose may carry typographic quotes and dashes (the `strict` class
# does not apply). Everything else is code, config or generated output.
PROSE_EXTENSIONS = frozenset({".md", ".markdown"})

# Single characters rejected in every file (invisible, look-alike or status glyph).
INVISIBLE: dict[int, str] = {
    0x200B: "zero-width space",
    0x200C: "zero-width non-joiner",
    0x200D: "zero-width joiner",
    0x2060: "word joiner",
    0x00A0: "no-break space",
    0xFE0F: "emoji variation selector",
    0xFEFF: "byte-order mark not at start of file",
    # Direction marks: not in #57's listed ranges, but the same class of invisible
    # direction control as the embeddings/isolates below, so rejected alike.
    0x200E: "bidirectional control",
    0x200F: "bidirectional control",
    0x061C: "bidirectional control",
}
for _cp in range(0x202A, 0x202F):
    INVISIBLE[_cp] = "bidirectional control"
for _cp in range(0x2066, 0x206A):
    INVISIBLE[_cp] = "bidirectional control"

# Plain check marks, ballot boxes and ballot X: not emoji by Unicode's properties,
# but status marks all the same. They may reach a console only through the shared
# glyph helper (which builds them from escapes), never as literals in source.
for _cp in (0x2610, 0x2611, 0x2612, 0x2713, 0x2714, 0x2715, 0x2716, 0x2717, 0x2718):
    INVISIBLE[_cp] = "status glyph literal (use the shared glyph helper)"

TAG_RANGE = (0xE0000, 0xE007F)  # emoji tag sequences

TYPOGRAPHIC: dict[int, str] = {
    0x2018: "typographic quote",
    0x2019: "typographic quote",
    0x201C: "typographic quote",
    0x201D: "typographic quote",
    0x2013: "typographic dash",
    0x2014: "typographic dash",
}

_RANGE_STARTS = [lo for lo, _ in EMOJI_RANGES]

HINTS = (
    "Fix: replace each hit with plain ASCII. Status marks become words ([OK], [FAIL],\n"
    "[WARN]) or `- [x]` / `- [ ]` in Markdown; delete decorative emoji; use ' and \"\n"
    "and - in code and config; use a normal space instead of U+00A0. Console-only\n"
    "check/cross glyphs go through the shared glyph helper, never as literals.\n"
    f"Only vendored files and test fixtures may be listed in {ALLOW_FILE} (reviewed change)."
)


@dataclass(frozen=True)
class Hit:
    """One offending character."""

    path: str
    line: int
    col: int
    codepoint: int
    rule: str

    def format(self) -> str:
        """Return the hit as `path:line:col U+XXXX <NAME>  [<rule>]`."""
        name = unicodedata.name(chr(self.codepoint), "<unnamed>")
        return f"{self.path}:{self.line}:{self.col} U+{self.codepoint:04X} {name}  [{self.rule}]"


def is_emoji(cp: int) -> bool:
    """True when cp falls inside a vendored emoji-data range."""
    i = bisect.bisect_right(_RANGE_STARTS, cp) - 1
    return i >= 0 and EMOJI_RANGES[i][0] <= cp <= EMOJI_RANGES[i][1]


def classify(cp: int, *, prose: bool) -> str | None:
    """Return the rule name violated by cp, or None when it is acceptable."""
    if cp < ASCII_LIMIT:
        return None
    if cp in INVISIBLE:
        return INVISIBLE[cp]
    if TAG_RANGE[0] <= cp <= TAG_RANGE[1]:
        return "emoji tag character"
    if is_emoji(cp):
        return "emoji"
    if not prose and cp in TYPOGRAPHIC:
        return TYPOGRAPHIC[cp] + " (code/config/generated output)"
    return None


def _guess_bomless_utf16(data: bytes) -> str | None:
    """Return "utf-16-le"/"utf-16-be" for BOM-less UTF-16 text, else None.

    Heuristic: mostly-ASCII UTF-16 has a NUL in every other byte. The high-byte
    position (odd for LE, even for BE) must be NUL in at least half the code units
    and the other position in under a quarter (a few characters above U+00FF are
    fine). Used only to break a tie when both byte orders decode to plausible text.
    """
    sample = data[:8192]
    units = len(sample) // 2
    if units < 2:  # noqa: PLR2004  # too short to judge
        return None
    even_nul = sample[0 : units * 2 : 2].count(0)
    odd_nul = sample[1 : units * 2 : 2].count(0)
    if odd_nul * 2 >= units and even_nul * 4 < units:
        return "utf-16-le"
    if even_nul * 2 >= units and odd_nul * 4 < units:
        return "utf-16-be"
    return None


_ALLOWED_CONTROLS = frozenset("\t\n\r")
_UTF16_CODECS = ("utf-16-le", "utf-16-be")
_MIN_UTF16_BYTES = 4
BMP_MAX = 0xFFFF


def _plausible_text(text: str) -> bool:
    """True when text looks like deliberately written text rather than decoded noise.

    Rejects U+FFFD, controls other than tab/newline/carriage return, surrogates,
    private-use and unassigned code points. Unassigned code points inside a vendored
    emoji range are accepted so emoji newer than this Python's Unicode tables still
    count as text (and are then reported).
    """
    for ch in text:
        if ch in _ALLOWED_CONTROLS:
            continue
        if ch == "\ufffd":
            return False
        if unicodedata.category(ch) in {"Cc", "Cs", "Co", "Cn"} and not is_emoji(ord(ch)):
            return False
    return True


def _decode_bomless_utf16(data: bytes) -> tuple[str, str] | None:
    """Return (codec, text) for BOM-less UTF-16 text, or None when data is not.

    Every non-ASCII UTF-16 byte stream is "valid" in some byte order, so a strict
    decode alone cannot decide. Each of LE and BE must decode strictly (even length,
    no unpaired surrogates) AND yield plausible text (see _plausible_text). Exactly
    one plausible order wins. When both are plausible (mostly-ASCII text reads as
    CJK in the wrong order) the NUL-position heuristic of _guess_bomless_utf16
    breaks the tie, then the order that yields more valid surrogate pairs; with no
    clear answer the file is treated as binary.
    """
    if len(data) < _MIN_UTF16_BYTES or len(data) % 2:
        return None
    found: dict[str, str] = {}
    for codec in _UTF16_CODECS:
        try:
            text = data.decode(codec)
        except UnicodeDecodeError:
            continue
        if _plausible_text(text):
            found[codec] = text
    if len(found) == 1:
        return next(iter(found.items()))
    if len(found) < len(_UTF16_CODECS):
        return None
    guess = _guess_bomless_utf16(data)
    if guess in found:
        return guess, found[guess]
    # Surrogate pairs (astral characters, e.g. emoji) are a strong byte-order signal:
    # a valid pair in one order is almost never a valid pair in the other.
    astral = {c: sum(ord(ch) > BMP_MAX for ch in t) for c, t in found.items()}
    best = max(astral.values())
    winners = [c for c, n in astral.items() if n == best]
    if best > 0 and len(winners) == 1:
        return winners[0], found[winners[0]]
    return None


def _strict_utf8(data: bytes) -> str | None:
    """Decode data as UTF-8 (a leading BOM is consumed), or None when invalid."""
    try:
        return data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        return None


def _decode_nonbom(data: bytes, *, allow_utf16: bool = True) -> tuple[str | None, bool]:
    """Decode BOM-less data; return (text or None for binary, was_utf16).

    NUL-free valid UTF-8 is text. Data with a NUL in the first 8 KiB is tried as
    BOM-less UTF-16 (see _decode_bomless_utf16) when allow_utf16, else it is binary.
    BOM-less UTF-16 is attempted ONLY when a NUL byte is present: real UTF-16 text
    nearly always has one (every ASCII char, space and newline encodes with 00), while
    a NUL-free non-UTF-8 byte string (short Latin-1/CP1252 text) can decode as
    plausible CJK and would otherwise slip past the invalid-utf8 check. NUL-free
    invalid UTF-8 decodes with U+FFFD substitution (reported separately by
    invalid_utf8_hits, never silent). Accepted limitation: NUL-free BOM-less UTF-16
    (e.g. a CJK-only file with no newline whose code units contain no 00 byte) is
    treated as invalid UTF-8, which is still reported, never silently passed.
    """
    has_nul = b"\x00" in data[:8192]
    if not has_nul:
        text = _strict_utf8(data)
        if text is not None:
            return text, False
        return data.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="replace"), False
    if allow_utf16:
        utf16 = _decode_bomless_utf16(data)
        if utf16 is not None:
            return utf16[1], True
    return None, False


def decode(data: bytes, *, allow_utf16: bool = True) -> str | None:
    """Decode file bytes to text, or None for a binary file.

    UTF-16 (BOM-detected, or BOM-less detected by _decode_bomless_utf16) is decoded
    rather than skipped; a leading UTF-8 or UTF-16 BOM is consumed (a BOM at the
    start of a file is allowed). allow_utf16=False (commit messages, which git
    stores as UTF-8 or a legacy i18n.commitEncoding, never UTF-16) disables BOM-less
    UTF-16 detection; an explicit BOM is still honored. Invalid UTF-8 decodes with
    U+FFFD substitution; invalid_utf8_hits reports where, so it is never silent.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")  # consumes the BOM
        except UnicodeDecodeError:
            return None
    return _decode_nonbom(data, allow_utf16=allow_utf16)[0]


def invalid_utf8_hits(data: bytes, path: str) -> list[Hit]:
    """Report the first invalid UTF-8 byte of a non-UTF-16 text file, if any."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:8192]:
        return []
    body = data.removeprefix(b"\xef\xbb\xbf")
    try:
        body.decode("utf-8")
    except UnicodeDecodeError as exc:
        prefix = body[: exc.start].decode("utf-8", errors="replace")
        line = prefix.count("\n") + 1
        col = len(prefix) - (prefix.rfind("\n") + 1) + 1
        return [Hit(path, line, col, 0xFFFD, "invalid-utf8")]
    return []


def scan_text(text: str, path: str, *, prose: bool) -> list[Hit]:
    """Scan decoded text; line splitting is on LF only so U+2028 cannot shift lines."""
    hits: list[Hit] = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        for col, ch in enumerate(line, start=1):
            rule = classify(ord(ch), prose=prose)
            if rule:
                hits.append(Hit(path, lineno, col, ord(ch), rule))
    return hits


def scan_file(path: Path, display: str, *, prose: bool | None = None) -> list[Hit]:
    """Scan one file on disk. Binary, missing and non-regular files yield no hits."""
    if not path.is_file() or path.is_symlink():
        return []
    data = path.read_bytes()
    text = decode(data)
    if text is None:
        return []
    if prose is None:
        prose = path.suffix.lower() in PROSE_EXTENSIONS
    return invalid_utf8_hits(data, display) + scan_text(text, display, prose=prose)


def _glob_to_regex(glob: str) -> re.Pattern[str]:
    """Translate a path glob (`*` within a segment, `**` across segments) to a regex."""
    out: list[str] = []
    i = 0
    while i < len(glob):
        c = glob[i]
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


# Probe paths for the semantic match-all test. No legitimate exclude covers every
# one of a set: a pattern that does disables the checker for the whole tree
# (top level or nested), however it is spelled (`**/**`, `*/**`, `./**`, ...).
# Patterns that merely cover every `*.py` (e.g. `**/*.py`) are NOT rejected: they
# can be a legitimate vendored-file allowlist, and are left to code review.
_ROOT_PROBES = ("a", "a.py", ".hidden", "README.md", "LICENSE")
_NESTED_PROBES = (
    "x/a.py",
    "x/y/z.txt",
    "scripts/check_chars.py",
    ".github/workflows/ci.yml",
    "docs/guide.md",
)


def _is_match_all(rx: re.Pattern[str]) -> bool:
    """True if the pattern matches every probe at top level or every nested probe."""
    return all(rx.match(p) for p in _ROOT_PROBES) or all(rx.match(p) for p in _NESTED_PROBES)


def _normalize_glob(glob: str) -> str:
    """Drop `.` and empty segments; reject absolute, `..` and match-everything patterns."""
    if glob.startswith("/"):
        msg = f"{ALLOW_FILE}: exclude pattern {glob!r} must be repo-relative, not absolute"
        raise ValueError(msg)
    parts = [seg for seg in glob.split("/") if seg not in ("", ".")]
    if ".." in parts:
        msg = f"{ALLOW_FILE}: exclude pattern {glob!r} must not contain '..'"
        raise ValueError(msg)
    norm = "/".join(parts)
    if not norm or _is_match_all(_glob_to_regex(norm)):
        msg = f"{ALLOW_FILE}: exclude pattern {glob!r} would disable the check for every file"
        raise ValueError(msg)
    return norm


def load_excludes(root: Path) -> list[re.Pattern[str]]:
    """Read `exclude` globs from .emoji-allow.toml (absent file = nothing excluded)."""
    cfg = root / ALLOW_FILE
    if not cfg.is_file():
        return []
    with cfg.open("rb") as fh:
        data = tomllib.load(fh)
    unknown = set(data) - {"exclude"}
    globs = data.get("exclude", [])
    if unknown or not isinstance(globs, list) or not all(isinstance(g, str) for g in globs):
        msg = f"{ALLOW_FILE}: only `exclude = [<path globs>]` is supported"
        raise ValueError(msg)
    return [_glob_to_regex(_normalize_glob(g)) for g in globs]


def tracked_files(root: Path) -> list[str]:
    """Paths from `git ls-files`, relative to root, POSIX separators."""
    proc = subprocess.run(  # fixed argv, no shell
        ["git", "ls-files", "-z"],  # noqa: S607  # git on PATH is the contract
        cwd=root,
        capture_output=True,
        check=True,
    )
    return [p for p in proc.stdout.decode("utf-8").split("\0") if p]


def repo_root() -> Path:
    """Return the top folder of the repository that holds the current directory."""
    proc = subprocess.run(  # fixed argv, no shell
        ["git", "rev-parse", "--show-toplevel"],  # noqa: S607  # git on PATH is the contract
        capture_output=True,
        check=True,
        text=True,
    )
    return Path(proc.stdout.strip())


def check_paths(root: Path, rel_paths: list[str]) -> list[Hit]:
    """Scan root-relative paths, honouring the exclude globs."""
    excludes = load_excludes(root)
    hits: list[Hit] = []
    for rel in rel_paths:
        posix = PurePosixPath(rel).as_posix()
        if any(rx.match(posix) for rx in excludes):
            continue
        hits.extend(scan_file(root / rel, posix))
    return hits


SCISSORS = "------------------------ >8 ------------------------"
DEFAULT_COMMENT_CHAR = "#"


def comment_char() -> str:
    """git's comment character: core.commentChar when a single char, else `#`."""
    try:
        proc = subprocess.run(  # fixed argv, no shell
            ["git", "config", "core.commentChar"],  # noqa: S607  # git on PATH is the contract
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return DEFAULT_COMMENT_CHAR
    value = proc.stdout.strip() if proc.returncode == 0 else ""
    return value if len(value) == 1 else DEFAULT_COMMENT_CHAR  # "auto" -> `#`


def strip_message(text: str, cchar: str) -> tuple[str, set[int]]:
    """Blank what git discards from a commit message; return (text, dropped line numbers).

    Everything from the scissors line onward (the `git commit -v` diff) and every
    comment line is replaced with an empty line, so reported line numbers stay the
    original ones.
    """
    out: list[str] = []
    dropped: set[int] = set()
    scissors = f"{cchar} {SCISSORS}"
    cut = False
    for lineno, line in enumerate(text.split("\n"), start=1):
        cut = cut or line.rstrip("\r") == scissors
        if cut or line.startswith(cchar):
            out.append("")
            dropped.add(lineno)
        else:
            out.append(line)
    return "\n".join(out), dropped


def scan_message(msg: Path) -> list[Hit]:
    """Scan the text git will keep from a commit message file."""
    data = msg.read_bytes()
    text = decode(data, allow_utf16=False)
    if text is None:
        return []
    text, dropped = strip_message(text, comment_char())
    bad = [h for h in invalid_utf8_hits(data, str(msg)) if h.line not in dropped]
    return bad + scan_text(text, str(msg), prose=False)


def report(hits: list[Hit]) -> int:
    """Print every hit and a fix hint; return the exit code, 1 with hits and 0 without."""
    if not hits:
        return 0
    for hit in hits:
        print(hit.format())
    print(f"\n{len(hits)} disallowed character(s) found (emoji-data {EMOJI_DATA_VERSION}).")
    print(HINTS)
    return 1


def main(argv: list[str]) -> int:
    """Scan what the arguments name, print the hits and return the exit code."""
    if argv and argv[0] == "--message":
        if len(argv) != MESSAGE_ARGC:
            print("usage: check_chars.py --message FILE", file=sys.stderr)
            return 2
        msg = Path(argv[1])
        try:
            return report(scan_message(msg))
        except OSError as exc:
            print(f"check_chars: cannot read commit message file {msg}: {exc}", file=sys.stderr)
            return 2
    try:
        root = repo_root()
        rels = [_relativize(root, a) for a in argv] if argv else tracked_files(root)
        hits = check_paths(root, rels)
    except (
        subprocess.CalledProcessError,
        FileNotFoundError,
        ValueError,
        tomllib.TOMLDecodeError,
    ) as exc:
        print(f"check_chars: {exc}", file=sys.stderr)
        return 2
    return report(hits)


def _relativize(root: Path, arg: str) -> str:
    p = Path(arg)
    if p.is_absolute():
        return p.resolve().relative_to(root.resolve()).as_posix()
    return p.as_posix()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
