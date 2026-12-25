"""winget and the PowerShell Gallery together in the TUI."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from test_tui_actions import BUTTONS, GIT, press, run_action, settle, shown
from textual.widgets import Button

from package_manager import Package, PackageSource, WingetManager
from packagemanager_tui import ACTIONS, PackageManagerTUI
from powershell_gallery import GalleryError, PowerShellGallery
from widgets import PackageTable, SearchBox, StatusBar


def tool(version: str, scope: str = "", available: str | None = None) -> Package:
    return Package(
        "Tool",
        "Tool",
        version,
        available,
        "PSGallery",
        manager=PackageSource.PSGALLERY,
        scope=scope,
    )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record what each source is told to change; both list Git, Tool 1.0 and Tool 2.0."""
    seen: list[Any] = []

    def record(manager: Any, name: str) -> None:
        async def change(*args: Any) -> bool:
            seen.append((manager.__name__, name, *args))
            return True

        monkeypatch.setattr(manager, name, staticmethod(change))

    async def winget(*_: str) -> list[Package]:
        return [GIT]

    async def gallery(*_: str) -> list[Package]:
        return [tool("1.0", "CurrentUser"), tool("1.0", "AllUsers"), tool("2.0", "CurrentUser")]

    for name in ("search", "get_installed", "get_updates"):
        monkeypatch.setattr(WingetManager, name, staticmethod(winget))
        monkeypatch.setattr(PowerShellGallery, name, staticmethod(gallery))
    for manager in (WingetManager, PowerShellGallery):
        record(manager, "install")
        record(manager, "uninstall")
    record(WingetManager, "upgrade")
    return seen


@pytest.mark.parametrize(
    ("tab", "action", "packages", "expected"),
    [
        (
            "discover",
            "install_selected",
            [GIT, tool("2.0")],
            [
                ("WingetManager", "install", "Git.Git", "winget"),
                ("PowerShellGallery", "install", "Tool", "2.0"),
            ],
        ),
        (
            "updates",
            "update_selected",
            [GIT, tool("1.0", available="2.0")],
            [
                ("WingetManager", "upgrade", "Git.Git", "winget"),
                ("PowerShellGallery", "install", "Tool", "2.0"),
            ],
        ),
        (
            # The same version for one user and for all of them are two different modules.
            "installed",
            "uninstall_selected",
            [GIT, tool("1.0", "AllUsers")],
            [
                ("WingetManager", "uninstall", "Git.Git", None),
                ("PowerShellGallery", "uninstall", "Tool", "1.0", "AllUsers"),
            ],
        ),
        ("installed", "uninstall_selected", [tool("3.0", "CurrentUser")], None),
    ],
)
def test_each_source_changes_its_own_packages(
    calls: list[Any], tab: str, action: str, packages: list[Package], expected: list[Any] | None
) -> None:
    result = run_action(tab, action, list(range(len(packages))), packages)
    assert calls == (expected or [])
    assert ("2 package(s)" if expected else "Tool 3.0 is no longer listed") in result


def test_a_list_shows_both_sources(calls: list[Any]) -> None:
    async def scenario() -> list[str]:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await press(pilot, "load_installed")
            app.action_show_tab(2)
            await pilot.pause()
            assert shown(app, "installed") == "| 4 packages"
            top = app.query_one("#installed_table").region.y + 1
            return [line.text for line in app.screen._compositor.render_strips()[top : top + 4]]

    rows = asyncio.run(scenario())
    assert [row.split()[3] for row in rows] == ["Git.Git", "Tool", "Tool", "Tool"]
    assert [row.count("PSGallery (all users)") for row in rows] == [0, 0, 1, 0]


def test_a_source_that_fails_does_not_hide_the_other(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: str) -> list[Package]:
        raise GalleryError("no connection")

    monkeypatch.setattr(PowerShellGallery, "search", staticmethod(fail))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            app.query_one(SearchBox).post_message(SearchBox.SearchSubmitted("git"))
            await settle(pilot)
            assert app.query_one("#discover_table", PackageTable).packages == [GIT]
            assert shown(app, "discover") == (
                "Search failed: PowerShell Gallery: no connection (1 package(s) listed)"
            )

    asyncio.run(scenario())


def test_nothing_is_uninstalled_when_its_source_cannot_be_asked(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail() -> list[Package]:
        raise GalleryError("broken")

    monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(fail))
    packages = [GIT, tool("1.0", "CurrentUser")]
    result = run_action("installed", "uninstall_selected", [0, 1], packages)
    assert "Nothing uninstalled, could not list the packages: PowerShell Gallery: broken" in result
    assert calls == []
    # A source that is not concerned does not matter.
    run_action("installed", "uninstall_selected", [0], [GIT])
    assert calls == [("WingetManager", "uninstall", "Git.Git", None)]


SAME = Package(
    "Tool", "Tool", "1.0", "2.0", source="PSGallery"
)  # a winget source can have any name


@pytest.mark.parametrize(
    ("action", "rows", "expected"),
    [
        ("update_selected", [0], [("WingetManager", "upgrade", "Tool", "PSGallery")]),
        ("uninstall_selected", [0], [("WingetManager", "uninstall", "Tool", None)]),
        (
            "uninstall_selected",
            [0, 1],
            [
                ("WingetManager", "uninstall", "Tool", None),
                ("PowerShellGallery", "uninstall", "Tool", "1.0", "CurrentUser"),
            ],
        ),
    ],
)
def test_the_same_id_in_both_sources_is_two_packages(
    calls: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    rows: list[int],
    expected: list[Any],
) -> None:
    async def winget() -> list[Package]:
        return [SAME]

    monkeypatch.setattr(WingetManager, "get_installed", staticmethod(winget))
    tab = "updates" if action == "update_selected" else "installed"
    result = run_action(tab, action, rows, [SAME, tool("1.0", "CurrentUser", "2.0")])
    assert f"{len(rows)} package(s)" in result
    assert calls == expected


class SlowGallery:
    """A gallery that answers when the test says so."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answer = asyncio.Event()
        self.error = ""

        async def listing(*_: str) -> list[Package]:
            await self.answer.wait()
            if self.error:
                raise GalleryError(self.error, [tool("9.0")])
            return [tool("2.0", available="3.0")]

        for name in ("search", "get_updates"):
            monkeypatch.setattr(PowerShellGallery, name, staticmethod(listing))


async def search(pilot: Any, text: str) -> None:
    pilot.app.query_one(SearchBox).post_message(SearchBox.SearchSubmitted(text))
    await pilot.pause()


def test_a_slow_source_does_not_hold_back_the_other(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await search(pilot, "git")
            table = app.query_one("#discover_table", PackageTable)
            assert table.packages == [GIT]
            assert shown(app, "discover") == "1 package(s), waiting for PowerShell Gallery..."

            # The rows of a source that has answered can be used at once.
            await pilot.press("space", "enter")
            await pilot.pause()
            assert calls == [("WingetManager", "install", "Git.Git", "winget")]
            result = "Successfully installed 1 package(s)"
            assert shown(app, "discover") == result

            # The late rows go below, the cursor and a selection stay, and so does the result.
            await pilot.press("space")
            gallery.answer.set()
            await settle(pilot)
            assert table.packages == [GIT, tool("2.0", available="3.0")]
            assert table.get_selected_packages() == [GIT]
            assert shown(app, "discover") == result

    asyncio.run(scenario())


def test_update_all_needs_the_whole_list(calls: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    gallery = SlowGallery(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#update_all_button", Button).press()
            await pilot.pause()
            assert [n.message for n in app._notifications] == ["Wait until the list is loaded."]
            assert calls == []
            # The reload after an action replaces the scan that is still running.
            app.action_show_tab(1)
            await pilot.press("space", "enter")
            await pilot.pause()
            gallery.answer.set()
            await settle(pilot)
            table = app.query_one("#updates_table", PackageTable)
            assert table.packages == [GIT, tool("2.0", available="3.0")]

    asyncio.run(scenario())
    assert calls == [("WingetManager", "upgrade", "Git.Git", "winget")]


def test_no_action_between_a_refresh_and_its_first_step(calls: list[Any]) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            app.action_show_tab(1)
            await pilot.press("space")
            # Both at once: the old rows are still there, and selected.
            app.action_refresh()
            app.action_apply()
            await settle(pilot)
            assert [n.message for n in app._notifications] == ["Wait until the list is loaded."]

    asyncio.run(scenario())
    assert calls == []


def test_a_late_failure_does_not_replace_the_result(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)
    gallery.error = "timeout [/x]"

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await search(pilot, "git")
            await pilot.press("space", "enter")
            await pilot.pause()
            gallery.answer.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert shown(app, "discover") == "Successfully installed 1 package(s)"
            assert "PowerShell Gallery: timeout [/x]" in [n.message for n in app._notifications]
            # What it listed all the same is there.
            assert app.query_one("#discover_table", PackageTable).packages == [GIT, tool("9.0")]

    asyncio.run(scenario())


@pytest.mark.parametrize(("text", "asked"), [("az", False), (" az ", False), ("azs", True)])
def test_the_gallery_is_not_asked_for_two_letters(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch, text: str, asked: bool
) -> None:
    SlowGallery(monkeypatch).answer.set()

    async def scenario() -> tuple[int, str]:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await search(pilot, text)
            await settle(pilot)
            return app.query_one("#discover_table", PackageTable).row_count, shown(app, "discover")

    rows, status = asyncio.run(scenario())
    assert rows == 1 + asked
    note = "(the PowerShell Gallery needs 3 letters or more) | 1 packages"
    assert status == ("| 2 packages" if asked else note)


async def start(pilot: Any, action: str) -> None:
    """Press an action's button without waiting for the refresh that follows it."""
    pilot.app.query_one(BUTTONS[action], Button).press()
    await pilot.pause()


def test_a_slow_refresh_does_not_hold_back_the_next_action(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)
    gallery.answer.set()

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#updates_table", PackageTable)
            status = app.query_one("#updates_status", StatusBar)
            gallery.answer.clear()
            for number in (1, 2):
                # Only winget's rows are new. That is enough for its next action.
                table.move_cursor(row=0)
                table.action_toggle_selection()
                await start(pilot, "update_selected")
                await pilot.pause()
                assert len(calls) == number
                assert shown(app, "updates") == "Successfully updated 1 package(s)"
                assert (table.packages, status.spinner.display) == ([GIT], True)

            # Quitting needs no question: nothing is being changed.
            assert app._unfinished(ACTIONS) is None
            gallery.answer.set()
            await settle(pilot)
            assert table.packages == [GIT, tool("2.0", available="3.0")]
            assert shown(app, "updates") == "Successfully updated 1 package(s)"
            assert not status.spinner.display

    asyncio.run(scenario())


def test_a_refresh_that_ends_during_an_action_leaves_its_progress(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)
    going = asyncio.Event()

    async def upgrade(*_: str) -> bool:
        await going.wait()
        return True

    monkeypatch.setattr(WingetManager, "upgrade", staticmethod(upgrade))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#updates_table", PackageTable).action_select_all()
            await start(pilot, "update_selected")
            gallery.answer.set()
            await pilot.pause()
            await pilot.pause()
            assert not app.loading["updates"]
            assert shown(app, "updates") == "Updating package 1 of 1: Git.Git"
            assert app.query_one("#updates_status", StatusBar).spinner.display
            going.set()
            await settle(pilot)

    asyncio.run(scenario())


def test_no_action_on_rows_that_are_older_than_a_change(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)
    gallery.answer.set()

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#updates_table", PackageTable)
            old = table.packages[1]
            assert old.manager is PackageSource.PSGALLERY
            gallery.answer.clear()
            table.move_cursor(row=1)
            table.action_toggle_selection()
            refresh = app._run_listing

            def at_the_end(tab: str, listing: Any) -> None:
                # Right after the change and before the first step of the refresh.
                refresh(tab, listing)
                app.call_next(app.start_action, "updates", [old], app.update_selected)

            monkeypatch.setattr(app, "_run_listing", at_the_end)
            await start(pilot, "update_selected")
            await pilot.pause()
            # The gallery has not answered yet: its rows are gone, and cannot be used.
            app.start_action("updates", [old], app.update_selected)
            await pilot.pause()
            assert table.packages == [GIT]
            assert [n.message for n in app._notifications][-1] == "Wait until the list is loaded."
            gallery.answer.set()
            await settle(pilot)

    asyncio.run(scenario())
    assert calls == [("PowerShellGallery", "install", "Tool", "3.0")]


@pytest.mark.parametrize("choice", ["finish", "now"])
def test_no_refresh_when_the_user_quits(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    going = asyncio.Event()
    listed: list[str] = []

    async def upgrade(*_: str) -> bool:
        await going.wait()
        return True

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)

            async def listing() -> list[Package]:
                listed.append("updates")
                return []

            monkeypatch.setattr(WingetManager, "get_updates", staticmethod(listing))
            monkeypatch.setattr(WingetManager, "upgrade", staticmethod(upgrade))
            await start(pilot, "update_all")
            # The package is done at the moment of the answer.
            going.set()
            app._leave(choice)
            await settle(pilot)
            assert app._exit
            assert app.loading["updates"] == set()

    asyncio.run(scenario())
    assert listed == []


def test_quitting_during_a_refresh_asks_nothing(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)
    gallery.answer.set()

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            gallery.answer.clear()
            await start(pilot, "update_all")
            await pilot.pause()
            assert app.loading["updates"] == {PackageSource.PSGALLERY}
            await pilot.press("ctrl+q")
            assert app._exit

    asyncio.run(scenario())


def test_the_copy_for_all_users_is_mentioned(calls: list[Any]) -> None:
    async def scenario(*packages: Package) -> tuple[str, list[str]]:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#updates_table", PackageTable)
            table.load_packages(list(packages))
            table.action_select_all()
            await press(pilot, "update_selected")
            return shown(app, "updates"), [n.message for n in app._notifications]

    everybody = tool("2.0", "AllUsers", "3.0")
    copy = "installed 3.0 for the current user; the copy for all users, 2.0, is unchanged"
    result = asyncio.run(
        scenario(GIT, everybody, replace(everybody, id="Other", scope="CurrentUser"))
    )
    assert result == (f"Successfully updated 3 package(s). Tool: {copy}", [])
    text, told = asyncio.run(scenario(*(replace(everybody, id=name) for name in "ABCDE")))
    assert text == f"Successfully updated 5 package(s). A: {copy}; B: {copy}; C: {copy}; and 2 more"
    assert told == ["\n".join(f"{name}: {copy}" for name in "ABCDE")]


def test_update_all_tells_which_source_is_missing(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SlowGallery(monkeypatch)
    gallery.answer.set()
    gallery.error = "timeout"

    async def nothing() -> list[Package]:
        return []

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            missing = "could not list every update: PowerShell Gallery: timeout"
            await press(pilot, "update_all")
            # The gallery told what it had, and that this was not all.
            assert len(calls) == 2
            assert shown(app, "updates") == f"Successfully updated 2 package(s); {missing}"
            # The scan after it is complete.
            gallery.error = ""
            await press(pilot, "load_updates")
            assert shown(app, "updates") == "| 2 packages"
            await press(pilot, "update_all")
            assert shown(app, "updates") == "Successfully updated 2 package(s)"

            monkeypatch.setattr(WingetManager, "get_updates", staticmethod(nothing))
            gallery.error = "timeout"
            await press(pilot, "load_updates")
            app.query_one("#updates_table", PackageTable).load_packages([])
            await press(pilot, "update_all")
            assert app._notifications and f"Nothing to update; {missing}" in [
                n.message for n in app._notifications
            ]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "now",
    [
        replace(tool("1.0", "CurrentUser"), source="Private"),
        tool("1.0", "AllUsers"),
        tool("1.1", "CurrentUser"),
    ],
)
def test_only_the_module_that_was_confirmed_is_uninstalled(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch, now: Package
) -> None:
    async def installed() -> list[Package]:
        return [now]

    monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(installed))
    result = run_action("installed", "uninstall_selected", [0], [tool("1.0", "CurrentUser")])
    assert result.endswith("Tool 1.0 is no longer listed as you confirmed it: refresh the list")
    assert calls == []


def test_copies_from_different_winget_sources_are_still_ambiguous(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """winget is told no source when it uninstalls, so it cannot tell these apart."""
    copies = [GIT, replace(GIT, source="")]

    async def installed() -> list[Package]:
        return copies

    monkeypatch.setattr(WingetManager, "get_installed", staticmethod(installed))
    result = run_action("installed", "uninstall_selected", [0], copies)
    assert result.endswith("Git.Git 2.0 is installed more than once: select every copy or none")
    assert calls == []


def test_columns_fit_rows_that_come_later(calls: list[Any]) -> None:
    async def scenario() -> list[str]:
        app = PackageManagerTUI()
        async with app.run_test(size=(70, 24)) as pilot:
            await settle(pilot)
            table = app.query_one("#discover_table", PackageTable)
            table.load_packages([GIT])
            await pilot.pause()
            name = "A name that needs all the room there is"
            table.add_packages([Package("Example.Identifier.Long", name, "1.0")])
            await pilot.pause()
            top = table.region.y + 1
            return [line.text for line in app.screen._compositor.render_strips()[top : top + 2]]

    first, second = asyncio.run(scenario())
    # The older row moved with the columns.
    assert first.index("winget") == second.index("winget")
