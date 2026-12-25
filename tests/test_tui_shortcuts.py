"""The TUI's keyboard shortcuts, pressed in the real application."""

import asyncio

import pytest
from test_tui_actions import GIT, Winget, settle
from textual import events
from textual.pilot import Pilot
from textual.widgets import Button, Input, TabbedContent
from textual.widgets._tabbed_content import ContentTabs

from package_manager import Package
from packagemanager_tui import PackageManagerTUI
from widgets import ChoiceScreen, PackageTable

TABS = ["discover", "updates", "installed", "settings"]
# What has the focus on each tab.
LISTS = {tab: f"{tab}_table" for tab in TABS} | {"settings": "source_winget"}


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
            seen = []
            for key in (forward,) * 4 + (back,) * 4:
                await pilot.press(key)
                seen.append((active(app), focused(app)))
            order = ["updates", "installed", "settings", "discover"]
            order += ["settings", "installed", "updates", "discover"]
            assert seen == [(tab, LISTS[tab]) for tab in order]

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
    commands = ["list", "li", "list", "upgrade"] if uninstalled else []
    assert winget.started == ["upgrade", *commands]


def test_pressing_the_button_twice_asks_once(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            await show(pilot, "installed", [GIT])
            for _ in range(2):
                app.query_one("#uninstall_button", Button).press()
            await pilot.pause()
            assert len(app.screen_stack) == 2

    asyncio.run(scenario())


def test_quitting_right_after_switching_tabs(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            tabs = app.query_one(TabbedContent)
            tabs.active = "updates_tab"
            tab = tabs.query_one(ContentTabs).get_content_tab("updates_tab")
            late = TabbedContent.TabActivated(tabs, tab)
        # The message about the new tab arrives when the screen is gone.
        assert not late.pane.is_attached
        app.on_tabbed_content_tab_activated(late)

    asyncio.run(scenario())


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


def lines(app: PackageManagerTUI) -> list[str]:
    return [line.text for line in app.screen._compositor.render_strips()]


@pytest.mark.parametrize("size", [(80, 24), (50, 24)])
def test_the_question_names_every_package(winget: Winget, size: tuple[int, int]) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=size) as pilot:
            await settle(pilot)
            name = "Example Redistributable [x64] with a long name - {}"
            packages = [Package(f"Id.{n}", name.format(n), "14.40.33810") for n in range(15)]
            await show(pilot, "installed", packages)
            await pilot.press("enter")
            seen = ""
            for _ in range(9):
                await pilot.pause()
                shown = lines(app)
                # Whatever part of the list is visible, so are the question and the answers.
                for text in ("Uninstall 15 package(s)?", "Cancel", " Uninstall "):
                    assert any(text in line for line in shown)
                seen += "".join(shown)
                await pilot.press("pagedown")
            assert app.focused and app.focused.id == "cancel"
            for package in packages:
                assert f"({package.id}," in seen

    asyncio.run(scenario())


def burst(app: PackageManagerTUI, *keys: str) -> None:
    """Send keys without waiting in between, as a held key or a quick user does."""
    for key in keys:
        app.post_message(events.Key(key, key if len(key) == 1 else None))


@pytest.mark.parametrize("gap", [0, 0.002, 0.01])
def test_quick_tabs_end_on_the_right_tab(winget: Winget, gap: float) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            index = 0
            for count in (2, 3, 5, -3, 6, -5):
                for _ in range(abs(count)):
                    burst(app, "tab" if count > 0 else "shift+tab")
                    await asyncio.sleep(gap)
                await asyncio.sleep(0.05)
                await pilot.pause()
                index = (index + count) % len(TABS)
                assert active(app) == TABS[index]
                assert focused(app) == LISTS[TABS[index]]

    asyncio.run(scenario())


def test_a_key_right_after_another_goes_to_the_new_place(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            tables = [app.query_one(f"#{tab}_table", PackageTable) for tab in TABS[:3]]
            for table in tables:
                table.load_packages([GIT])
            burst(app, "tab", "ctrl+a", "tab", "tab", "tab")
            await asyncio.sleep(0.05)
            await pilot.pause()
            assert [len(table.get_selected_packages()) for table in tables] == [0, 1, 0]
            # The letters are for the search box: "q" quits anywhere else.
            burst(app, "ctrl+f", *"quit")
            await asyncio.sleep(0.05)
            await pilot.pause()
            assert (app.query_one("#search_input", Input).value, app._exit) == ("quit", False)

    asyncio.run(scenario())


def test_only_a_hidden_widget_loses_the_focus(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await pilot.press("ctrl+f")
            # A click on another tab hides the box and Ctrl+F shows it again, and only then
            # is the first of these messages handled.
            app.query_one("#search_input", Input).post_message(events.Hide())
            await pilot.pause()
            assert focused(app) == "search_input"
            app.query_one(TabbedContent).active = "updates_tab"
            await pilot.pause()
            assert focused(app) == "updates_table"

    asyncio.run(scenario())


def test_ctrl_f_right_after_a_click_on_a_tab_wins(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            # The key arrives while the change of the tab is being handled, at any moment
            for steps in range(30):
                app.query_one(TabbedContent).active = "updates_tab"
                for _ in range(steps):
                    await asyncio.sleep(0)
                burst(app, "ctrl+f")
                await pilot.pause()
                assert (active(app), focused(app)) == ("discover", "search_input"), steps

    asyncio.run(scenario())


def test_the_list_has_the_focus_from_the_start(winget: Winget) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            assert focused(app) == "discover_table"
            await settle(pilot)
            app.query_one("#updates_table", PackageTable).load_packages([GIT])
            await pilot.press("right", "ctrl+a", "enter")
            await settle(pilot)
            assert winget.started == ["upgrade", "Git.Git", "upgrade"]

            # A click on a tab, also on the active one, leaves the list ready.
            for _ in range(2):
                await pilot.click("#--content-tab-installed_tab")
                await pilot.pause()
                assert (active(app), focused(app)) == ("installed", "installed_table")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "keys",
    [
        ("enter", "escape"),
        ("enter",) * 6,
        ("enter", "tab"),
        ("enter", "tab", "enter", "escape"),
    ],
)
def test_keys_pressed_before_the_question_opened(winget: Winget, keys: tuple[str, ...]) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await show(pilot, "installed", [Package("li", "Tool", "1.0")])
            burst(app, *keys)
            await asyncio.sleep(0.1)
            await pilot.pause()
            # Never a second question, nor one about an action that has not begun.
            questions = [s.question for s in app.screen_stack if isinstance(s, ChoiceScreen)]
            assert questions in ([], ["Uninstall 1 package(s)?"])
            assert (active(app), app._exit) == ("installed", False)
            if questions:
                await pilot.press("escape")
            await settle(pilot)
            assert len(app.screen_stack) == 1

    asyncio.run(scenario())
    assert winget.started == ["upgrade"]
