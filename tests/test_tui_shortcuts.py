"""The TUI's keyboard shortcuts, pressed in the real application."""

import asyncio

import pytest
from test_tui_actions import GIT, Winget, settle
from textual.pilot import Pilot
from textual.widgets import Input, TabbedContent

from package_manager import Package
from packagemanager_tui import PackageManagerTUI
from widgets import ChoiceScreen, PackageTable

TABS = ["discover", "updates", "installed", "settings"]


@pytest.fixture
def winget(monkeypatch: pytest.MonkeyPatch) -> Winget:
    return Winget(monkeypatch)


def active(app: PackageManagerTUI) -> str:
    return app.query_one(TabbedContent).active.removesuffix("_tab")


def focused(app: PackageManagerTUI) -> str | None:
    return app.focused.id if app.focused else None


async def show(pilot: Pilot[None], tab: str, packages: list[Package]) -> PackageTable:
    """Go to a tab with some packages, as the keyboard does it, and select them all."""
    app = pilot.app
    assert isinstance(app, PackageManagerTUI)
    table = app.query_one(f"#{tab}_table", PackageTable)
    table.load_packages(packages)
    app.action_show_tab(TABS.index(tab))
    await pilot.press("ctrl+a")
    return table


@pytest.mark.parametrize(("forward", "back"), [("tab", "shift+tab"), ("right", "left")])
def test_switching_tabs(winget: Winget, forward: str, back: str) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await pilot.press("down")
            assert focused(app) == "discover_table"
            seen = []
            for key in (forward,) * 4 + (back,) * 4:
                await pilot.press(key)
                seen.append((active(app), focused(app)))
            order = ["updates", "installed", "settings", "discover"]
            order += ["settings", "installed", "updates", "discover"]
            lists = {tab: f"{tab}_table" for tab in TABS} | {"settings": "settings_pane"}
            assert seen == [(tab, lists[tab]) for tab in order]

    asyncio.run(scenario())


def test_typing_in_the_search_box(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await pilot.press("tab", "ctrl+f")
            assert (active(app), focused(app)) == ("discover", "search_input")
            # Letters, spaces and arrows belong to the text; nothing quits or switches tabs.
            await pilot.press("q", "space", "b", "left", "a", "right")
            box = app.query_one("#search_input", Input)
            assert (box.value, active(app)) == ("q ab", "discover")
            screen = [line.text for line in app.screen._compositor.render_strips()]
            assert any("Search:" in line and "q ab" in line for line in screen)
            # Ctrl+F does not delete a word, it selects the text for a new search.
            await pilot.press("home", "ctrl+f", "g", "i", "t", "enter")
            await settle(pilot)
            assert box.value == "git"
            assert app.query_one("#discover_table", PackageTable).row_count == 1

            await pilot.press("escape")
            assert (focused(app), app._exit) == ("discover_table", False)
            await pilot.press("escape")
            assert app._exit

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "git"]


def test_f6_reaches_the_buttons(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await show(pilot, "updates", [GIT])
            await pilot.press("f6")
            assert focused(app) == "update_selected_button"
            await pilot.press("shift+f6")
            assert focused(app) == "updates_table"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("tab", "command"), [("discover", "Git.Git"), ("updates", "Git.Git"), ("installed", None)]
)
def test_enter_applies_the_action_of_the_tab(winget: Winget, tab: str, command: str | None) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await show(pilot, tab, [GIT])
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ChoiceScreen) == (command is None)
            assert winget.started[1:2] == ([command] if command else [])
            if command is None:
                await pilot.press("escape")
            await settle(pilot)

    asyncio.run(scenario())


def test_enter_without_a_selection_changes_nothing(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await show(pilot, "installed", [GIT])
            await pilot.press("ctrl+d", "enter")
            await settle(pilot)
            assert [n.message for n in app._notifications] == [
                "Nothing selected: press Space on a package first."
            ]

    asyncio.run(scenario())
    assert winget.started == ["upgrade"]


@pytest.mark.parametrize(
    ("keys", "uninstalled"),
    [
        (["enter", "enter"], False),
        (["enter", "escape"], False),
        (["enter", "ctrl+q"], False),
        (["enter", "tab", "enter"], True),
        # The button is no way around the question.
        (["f6", "enter", "enter"], False),
    ],
)
def test_uninstalling_needs_an_explicit_yes(
    winget: Winget, keys: list[str], uninstalled: bool
) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await show(pilot, "installed", [Package("li", "Tool", "1.0")])
            for key in keys:
                await pilot.press(key)
                await pilot.pause()
            await settle(pilot)
            assert not isinstance(app.screen, ChoiceScreen)
            assert not app._exit

    asyncio.run(scenario())
    assert winget.started == ["upgrade", *(["list", "li", "list"] if uninstalled else [])]


def test_a_click_on_a_row_applies_nothing(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await show(pilot, "updates", [GIT])
            for _ in range(2):
                await pilot.click("#updates_table", offset=(10, 1))
            await settle(pilot)

    asyncio.run(scenario())
    assert winget.started == ["upgrade"]


def test_the_question_names_the_packages(winget: Winget) -> None:
    async def scenario() -> str:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            packages = [Package(f"Id.{n}", f"Tool [{n}]", "1.0") for n in range(12)]
            await show(pilot, "installed", packages)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ChoiceScreen)
            return app.screen.question

    lines = asyncio.run(scenario()).splitlines()
    assert lines[:2] == ["Uninstall 12 package(s)?", "  Tool [0] 1.0 (Id.0)"]
    assert (len(lines), lines[-1]) == (12, "  and 2 more")
