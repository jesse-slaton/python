"""Tests for the shared console glyph helper (packagemanager-tui/glyphs.py)."""

import io
import sys

import pytest

import glyphs


class FakeStdout(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_interactive_returns_glyphs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", FakeStdout(tty=True))
    monkeypatch.delenv("NO_GLYPHS", raising=False)
    assert glyphs.status_mark("ok") == "\u2713"
    assert glyphs.status_mark("fail") == "\u2717"


def test_redirected_output_is_pure_ascii(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", FakeStdout(tty=False))
    monkeypatch.delenv("NO_GLYPHS", raising=False)
    for kind in ("ok", "fail", "warn", "wait"):
        assert glyphs.status_mark(kind).isascii()
    assert glyphs.status_mark("ok") == "[OK]"


def test_no_glyphs_env_overrides_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", FakeStdout(tty=True))
    monkeypatch.setenv("NO_GLYPHS", "1")
    assert glyphs.status_mark("ok") == "[OK]"


def test_stdout_without_isatty_is_not_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    class Bare:
        pass

    monkeypatch.setattr(sys, "stdout", Bare())
    monkeypatch.delenv("NO_GLYPHS", raising=False)
    assert glyphs.status_mark("fail") == "[FAIL]"


def test_unknown_kind_raises() -> None:
    with pytest.raises(KeyError):
        glyphs.status_mark("nope")
