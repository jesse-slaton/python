"""Tests for scripts/check_chars.py. Offending fixtures are built in tmp_path only."""

import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import check_chars
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_chars.py"

# Built from escapes so this file itself stays clean under the checker.
OFFENDERS = {
    "emoji": "\U0001f600",
    "fe0f_sequence": "\u2764\ufe0f",
    "zwj_sequence": "\U0001f469\u200d\U0001f4bb",
    "check_mark": "\u2713",
    "heavy_check": "\u2714",
    "ballot_x": "\u2717",
    "zero_width_space": "\u200b",
    "no_break_space": "\u00a0",
    "bidi_control": "\u202e",
    "bidi_isolate": "\u2066",
    "word_joiner": "\u2060",
    "skin_tone": "\U0001f3fd",
    "flag": "\U0001f1fa\U0001f1f8",
    "tag_char": "\U000e0067",
    # Standalone: exercise only the FE0F rule / only the ZWJ rule (no emoji around).
    "fe0f_alone": "x\ufe0fy",
    "zwj_alone": "a\u200db",
    "lrm": "\u200e",
    "rlm": "\u200f",
    "alm": "\u061c",
}


def make_repo(tmp_path: Path, files: Mapping[str, bytes | str], allow: str | None = None) -> Path:
    for rel, content in files.items():
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    if allow is not None:
        (tmp_path / ".emoji-allow.toml").write_text(allow, encoding="utf-8")
    return tmp_path


def run_check(root: Path, rels: list[str]) -> list[check_chars.Hit]:
    return check_chars.check_paths(root, rels)


@pytest.mark.parametrize("char", OFFENDERS.values(), ids=OFFENDERS.keys())
def test_rejected_in_every_file_type(tmp_path: Path, char: str) -> None:
    root = make_repo(tmp_path, {"a.py": f"x = 1  # note {char}\n", "b.md": f"prose {char}\n"})
    hits = run_check(root, ["a.py", "b.md"])
    assert {h.path for h in hits} == {"a.py", "b.md"}


def test_hit_reports_line_col_and_codepoint(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"a.py": "ok\nab\u200bc\n"})
    (hit,) = run_check(root, ["a.py"])
    assert (hit.path, hit.line, hit.col, hit.codepoint) == ("a.py", 2, 3, 0x200B)
    assert hit.format().startswith("a.py:2:3 U+200B ZERO WIDTH SPACE")


def test_bom_only_allowed_at_start(tmp_path: Path) -> None:
    root = make_repo(
        tmp_path,
        {"start.txt": b"\xef\xbb\xbfhello\n", "mid.txt": "hello \ufeff there\n"},
    )
    assert run_check(root, ["start.txt"]) == []
    assert [h.codepoint for h in run_check(root, ["mid.txt"])] == [0xFEFF]


def test_typographic_quote_fails_in_code_passes_in_markdown(tmp_path: Path) -> None:
    text = "don\u2019t use \u201cquotes\u201d \u2013 or \u2014 here\n"
    root = make_repo(tmp_path, {"code.py": text, "doc.md": text, "cfg.toml": text})
    assert run_check(root, ["doc.md"]) == []
    assert len(run_check(root, ["code.py"])) == 5
    assert len(run_check(root, ["cfg.toml"])) == 5


def test_utf16_file_is_decoded_not_skipped(tmp_path: Path) -> None:
    data = "hello \U0001f600\n".encode("utf-16")  # includes BOM
    root = make_repo(tmp_path, {"u16.txt": data})
    (hit,) = run_check(root, ["u16.txt"])
    assert hit.codepoint == 0x1F600


def test_binary_file_skipped(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"blob.bin": b"\x00\x01\xf0\x9f\x98\x80\x00"})
    assert run_check(root, ["blob.bin"]) == []


def test_excluded_path_passes(tmp_path: Path) -> None:
    files = {"vendor/x.py": "\U0001f600\n", "src/y.py": "\U0001f600\n"}
    root = make_repo(tmp_path, files, allow='exclude = ["vendor/**"]\n')
    hits = run_check(root, ["vendor/x.py", "src/y.py"])
    assert [h.path for h in hits] == ["src/y.py"]


def test_exclude_glob_single_star_stays_in_segment(tmp_path: Path) -> None:
    root = make_repo(
        tmp_path,
        {"fx/a.py": "\u00a0\n", "fx/deep/b.py": "\u00a0\n"},
        allow='exclude = ["fx/*.py"]\n',
    )
    assert [h.path for h in run_check(root, ["fx/a.py", "fx/deep/b.py"])] == ["fx/deep/b.py"]


def test_unknown_allow_key_is_an_error(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"a.py": "x\n"}, allow='allow = ["a.py"]\n')
    with pytest.raises(ValueError, match="only `exclude"):
        run_check(root, ["a.py"])


def test_plain_ascii_and_box_drawing_pass(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"a.md": "tree \u251c\u2500\u2500 file\n- [x] done\n"})
    assert run_check(root, ["a.md"]) == []


def test_vendored_ranges_carry_a_version() -> None:
    assert check_chars.EMOJI_DATA_VERSION[0].isdigit()
    assert check_chars.is_emoji(0x1F600)
    assert not check_chars.is_emoji(ord("a"))
    assert not check_chars.is_emoji(
        ord("#")
    )  # Emoji but not Emoji_Presentation/Extended_Pictographic


def _git_repo(tmp_path: Path, files: Mapping[str, str]) -> Path:
    root = make_repo(tmp_path, files)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # noqa: S607 - git from PATH, as a user runs it
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)  # noqa: S607 - git from PATH, as a user runs it
    return root


def test_cli_exit_codes_and_output(tmp_path: Path) -> None:
    root = _git_repo(tmp_path, {"bad.py": "x = 1 \U0001f600\n", "good.py": "x = 1\n"})
    proc = subprocess.run(  # noqa: S603 - test-controlled argv
        [sys.executable, str(SCRIPT)], cwd=root, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 1
    assert "bad.py:1:7 U+1F600 GRINNING FACE" in proc.stdout
    assert "good.py" not in proc.stdout
    assert "Fix:" in proc.stdout
    (root / "bad.py").write_text("x = 1\n", encoding="utf-8")
    proc = subprocess.run(  # noqa: S603 - test-controlled argv
        [sys.executable, str(SCRIPT)], cwd=root, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stdout


def test_cli_message_mode(tmp_path: Path) -> None:
    bad = tmp_path / "msg-bad"
    bad.write_text("feat: add thing \U0001f680\n", encoding="utf-8")
    good = tmp_path / "msg-good"
    good.write_text("feat: add thing\n", encoding="utf-8")
    run = lambda p: subprocess.run(  # noqa: E731, S603 - a one-line helper; test-controlled argv
        [sys.executable, str(SCRIPT), "--message", str(p)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run(bad).returncode == 1
    assert "U+1F680" in run(bad).stdout
    assert run(good).returncode == 0


def test_repo_tree_is_clean() -> None:
    """The real tracked tree must pass (the acceptance criterion)."""
    proc = subprocess.run(  # noqa: S603 - test-controlled argv
        [sys.executable, str(SCRIPT)], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stdout


SCISSORS_MSG = (
    "fix: drop the status glyph\n"
    "\n"
    "Body text.\n"
    "\n"
    "# Please enter the commit message. Lines starting with '#' are ignored.\n"
    "# removed \u2713 from the file\n"
    "# ------------------------ >8 ------------------------\n"
    "# Do not modify or remove the line above.\n"
    "diff --git a/f b/f\n"
    "-    print('\u2713 ok')\n"
    "+    print('[OK]')\n"
)


def _run_message(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - test-controlled argv
        [sys.executable, str(SCRIPT), "--message", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_message_ignores_comments_and_verbose_diff(tmp_path: Path) -> None:
    msg = tmp_path / "COMMIT_EDITMSG"
    msg.write_text(SCISSORS_MSG, encoding="utf-8")
    proc = _run_message(msg)
    assert proc.returncode == 0, proc.stdout


def test_message_still_rejects_real_message_text(tmp_path: Path) -> None:
    msg = tmp_path / "COMMIT_EDITMSG"
    msg.write_text(SCISSORS_MSG.replace("Body text.", "Body \U0001f680 text."), encoding="utf-8")
    proc = _run_message(msg)
    assert proc.returncode == 1
    assert "COMMIT_EDITMSG:3:6 U+1F680" in proc.stdout  # original line number kept


def test_message_missing_file_is_a_clean_error(tmp_path: Path) -> None:
    proc = _run_message(tmp_path / "nope")
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr
    assert "cannot read commit message file" in proc.stderr


def test_strip_message_honours_custom_comment_char() -> None:
    text, dropped = check_chars.strip_message("keep\n; drop \u2713\n# kept\n", ";")
    assert text == "keep\n\n# kept\n"
    assert dropped == {2}


def test_invalid_utf8_is_reported_not_replaced_silently(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"bad.txt": b"ok\nab\xffcd\n", "good.txt": b"ok\n"})
    (hit,) = run_check(root, ["bad.txt"])
    assert (hit.line, hit.col, hit.codepoint, hit.rule) == (2, 3, 0xFFFD, "invalid-utf8")
    assert run_check(root, ["good.txt"]) == []


def test_bomless_utf16_is_decoded(tmp_path: Path) -> None:
    text = "hello \U0001f600 world\n"
    root = make_repo(
        tmp_path,
        {"le.txt": text.encode("utf-16-le"), "be.txt": text.encode("utf-16-be")},
    )
    for name in ("le.txt", "be.txt"):
        (hit,) = run_check(root, [name])
        assert (hit.codepoint, hit.line, hit.col) == (0x1F600, 1, 7)


def test_bomless_utf16_clean_text_passes(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"le.txt": "plain ascii\n".encode("utf-16-le")})
    assert run_check(root, ["le.txt"]) == []


CJK_PARAGRAPH = (
    "\u4f60\u597d\uff0c\u4e16\u754c\u3002\u8fd9\u662f\u4e00\u6bb5\u4e2d\u6587\u6587\u672c\n"
)


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize(
    "text",
    ["\u4f60\u597d\U0001f600", CJK_PARAGRAPH + "\u5b8c\u6210 \U0001f600\n" + CJK_PARAGRAPH],
    ids=["short_cjk", "cjk_paragraph"],
)
def test_bomless_non_ascii_utf16_is_decoded(tmp_path: Path, codec: str, text: str) -> None:
    root = make_repo(tmp_path, {"f.txt": text.encode(codec)})
    hits = run_check(root, ["f.txt"])
    assert [h.codepoint for h in hits] == [0x1F600]


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_bomless_non_ascii_utf16_clean_text_passes(tmp_path: Path, codec: str) -> None:
    root = make_repo(tmp_path, {"f.txt": CJK_PARAGRAPH.encode(codec)})
    assert run_check(root, ["f.txt"]) == []


# NUL-free, non-UTF-8 byte strings that happen to decode as "plausible" CJK UTF-16.
# They must stay invalid-utf8 hits, never be accepted as UTF-16 (regression CC-CP3).
LEGACY_NUL_FREE = [
    "d\xe9j\xe0".encode("latin-1"),
    "\xb0C d\xe9j\xe0\n".encode("latin-1"),
    "bug r\xe9sum\xe9 na\xefve".encode("latin-1"),
    "na\xefve d\xe9j\xe0".encode("cp1252"),
    "d\xe9j\xe0 \u20ac".encode("cp1252"),
    "stra\xdfe \xa9".encode("latin-1"),
]


@pytest.mark.parametrize("data", LEGACY_NUL_FREE, ids=[d.hex() for d in LEGACY_NUL_FREE])
def test_nul_free_legacy_bytes_in_file_are_invalid_utf8(tmp_path: Path, data: bytes) -> None:
    root = make_repo(tmp_path, {"f.txt": data})
    assert [h.rule for h in run_check(root, ["f.txt"])] == ["invalid-utf8"]


@pytest.mark.parametrize("data", LEGACY_NUL_FREE, ids=[d.hex() for d in LEGACY_NUL_FREE])
def test_nul_free_legacy_bytes_in_message_are_invalid_utf8(tmp_path: Path, data: bytes) -> None:
    msg = tmp_path / "msg"
    msg.write_bytes(data)
    proc = subprocess.run(  # noqa: S603 - test-controlled argv
        [sys.executable, str(SCRIPT), "--message", str(msg)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stdout
    assert "invalid-utf8" in proc.stdout


def test_message_mode_never_decodes_bomless_utf16() -> None:
    data = "feat: x \U0001f600\n".encode("utf-16-le")
    assert check_chars.decode(data, allow_utf16=False) is None
    assert check_chars.decode(data) is not None


def test_nul_binaries_stay_skipped(tmp_path: Path) -> None:
    blob = bytes(range(256)) * 8
    root = make_repo(tmp_path, {"a.bin": blob, "zeros.bin": b"\x00" * 64})
    assert run_check(root, ["a.bin", "zeros.bin"]) == []


@pytest.mark.parametrize(
    "pattern",
    [
        "**",
        "*",
        "**/*",
        "./**",
        "/abs/path.py",
        "**/**",
        "**/**/**",
        "*/**",
        "**/./**",
        ".//**",
        "./*",
        "**/../x",
    ],
)
def test_exclude_rejects_match_all_and_absolute(tmp_path: Path, pattern: str) -> None:
    root = make_repo(tmp_path, {"a.py": "x\n"}, allow=f'exclude = ["{pattern}"]\n')
    with pytest.raises(ValueError, match="exclude pattern"):
        run_check(root, ["a.py"])


def test_exclude_leading_dot_slash_is_normalized(tmp_path: Path) -> None:
    root = make_repo(tmp_path, {"vendor/x.py": "\u00a0\n"}, allow='exclude = ["./vendor/**"]\n')
    assert run_check(root, ["vendor/x.py"]) == []


@pytest.mark.parametrize(
    "pattern", ["vendor/**", "tests/fixtures/**", "scripts/emoji_ranges.py", "**/*.py", "*.md"]
)
def test_exclude_accepts_legitimate_patterns(tmp_path: Path, pattern: str) -> None:
    root = make_repo(tmp_path, {"a.py": "x\n"}, allow=f'exclude = ["{pattern}"]\n')
    assert run_check(root, ["a.py"]) is not None
