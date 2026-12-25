"""Render tests for packagemanager-tui/widgets.py (headless Textual app).

Textual parses a str as markup, so a bare "[x]" or "[WAIT]" renders as nothing.
These tests read the rendered screen, not the cell values, to prove the marks show.
"""

import asyncio

import pytest
from textual.app import App, ComposeResult

from package_manager import Package
from widgets import PackageTable, StatusBar


class _Harness(App):
    def compose(self) -> ComposeResult:
        yield PackageTable(id="t")
        yield StatusBar(id="s")


def _screen_text(app: App) -> str:
    return "\n".join(line.text for line in app.screen._compositor.render_strips())


PKGS = [Package(id="p1", name="One", version="1.0"), Package(id="p2", name="Two", version="2.0")]


def test_checkbox_marks_are_visible() -> None:
    async def scenario() -> tuple[str, str]:
        app = _Harness()
        async with app.run_test(size=(100, 12)) as pilot:
            table = app.query_one(PackageTable)
            table.load_packages(PKGS)
            await pilot.pause()
            before = _screen_text(app)
            table.move_cursor(row=0)
            table.action_toggle_selection()
            await pilot.pause()
            return before, _screen_text(app)

    before, after = asyncio.run(scenario())
    assert "[ ]" in before
    assert "[x]" in after


def test_names_are_shown_literally() -> None:
    async def scenario() -> str:
        app = _Harness()
        async with app.run_test(size=(100, 12)) as pilot:
            name = "Tool [beta] [/x]"
            app.query_one(PackageTable).load_packages([Package("A[1]", name, "[2]", source="[s]")])
            await pilot.pause()
            return _screen_text(app)

    shown = asyncio.run(scenario())
    for text in ("Tool [beta] [/x]", "A[1]", "[2]", "[s]"):
        assert text in shown


def test_status_bar_marks_are_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_GLYPHS", "1")

    async def scenario() -> dict[str, str]:
        app = _Harness()
        seen = {}
        async with app.run_test(size=(100, 12)) as pilot:
            bar = app.query_one(StatusBar)
            for name in ("show_loading", "set_error", "set_success"):
                getattr(bar, name)("msg [bracketed]")
                await pilot.pause()
                seen[name] = _screen_text(app)
        return seen

    seen = asyncio.run(scenario())
    assert "[WAIT] msg [bracketed]" in seen["show_loading"]
    assert "[FAIL] msg [bracketed]" in seen["set_error"]
    assert "[OK] msg [bracketed]" in seen["set_success"]
