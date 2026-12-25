"""winget and the PowerShell Gallery together in the TUI."""

import asyncio
from typing import Any

import pytest
from test_tui_actions import GIT, press, run_action, settle, shown
from textual.widgets import Button

from package_manager import Package, PackageSource, WingetManager
from packagemanager_tui import PackageManagerTUI
from powershell_gallery import GalleryError, PowerShellGallery
from widgets import PackageTable, SearchBox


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


def test_a_failed_reload_of_another_source_is_only_a_note(
    calls: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_GLYPHS", "1")
    gallery = SlowGallery(monkeypatch)
    gallery.answer.set()
    gallery.error = "timeout"
    note = "the list could not be refreshed: PowerShell Gallery: timeout"
    result = run_action("updates", "update_selected", [0], [GIT])
    assert result == f"[OK] Successfully updated 1 package(s); {note}"
    result = run_action("updates", "update_selected", [0], [tool("1.0", available="2.0")])
    assert result == f"[FAIL] Updated 1 package(s); {note}"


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
