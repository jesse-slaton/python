"""The commands the TUI gives winget for the rows a user selects."""

import asyncio

import pytest
from textual.widgets import TabbedContent

from package_manager import Package, WingetManager
from packagemanager_tui import PackageManagerTUI
from widgets import PackageTable, SearchBox, StatusBar

INSTALLED = """\
Name  Id        Version Available Source
----------------------------------------
Tool  A.Tool    2.0               winget
Tool  A.Tool    1.0               winget
Git   Git.Git   2.47.1  2.52.0    winget
Long  ARP\\Long… 1.0
Long  ARP\\Long… 1.0
"""

ACCEPT = ["--accept-source-agreements"]


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record every winget command except the listings."""
    seen: list[list[str]] = []

    async def fake(args: list[str]) -> tuple[str, str, int]:
        if args[1:] != ["--accept-source-agreements"]:
            seen.append(args)
        return INSTALLED, "", 0

    monkeypatch.setattr(WingetManager, "run_command", staticmethod(fake))
    return seen


def test_uninstall_names_the_version_only_when_needed(commands: list[list[str]]) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test():
            await app.load_installed()
            table = app.query_one("#installed_table", PackageTable)
            assert table.row_count == 5
            table.move_cursor(row=1)
            table.action_toggle_selection()
            assert [p.version for p in table.get_selected_packages()] == ["1.0"]

            table.action_select_all()
            assert [p.id for p in table.get_selected_packages()] == ["A.Tool", "A.Tool", "Git.Git"]
            table.move_cursor(row=0)
            table.action_toggle_selection()
            await app.uninstall_selected()
            table.action_select_all()
            table.action_deselect_all()
            assert table.get_selected_packages() == []

    asyncio.run(scenario())
    assert commands == [
        ["uninstall", "--id", "A.Tool", "--exact", *ACCEPT, "--version", "1.0"],
        ["uninstall", "--id", "Git.Git", "--exact", *ACCEPT],
    ]


def run_action(tab: str, action: str, rows: list[int], packages: list[Package] | None) -> str:
    """Select rows on a tab, run an action, and return the status the user is left with."""

    async def scenario() -> str:
        app = PackageManagerTUI()
        async with app.run_test(size=(160, 40)) as pilot:
            app.query_one(TabbedContent).active = f"{tab}_tab"
            table = app.query_one(f"#{tab}_table", PackageTable)
            table.load_packages(packages or await WingetManager.get_installed())
            for row in rows:
                table.move_cursor(row=row)
                table.action_toggle_selection()
            await getattr(app, action)()
            await pilot.pause()
            status = app.query_one(f"#{tab}_status", StatusBar)
            lines = app.screen._compositor.render_strips()
            return lines[status.region.y].text.strip()

    return asyncio.run(scenario())


def test_update_all_skips_shortened_ids_and_says_so(commands: list[list[str]]) -> None:
    shown = run_action("updates", "update_all", [], None)
    assert shown.endswith("Successfully updated 3 package(s) (2 skipped: winget shortened the ID)")
    options = ["--exact", "--silent", "--accept-source-agreements", "--source", "winget"]
    assert commands == [
        ["upgrade", "--id", package_id, *options] for package_id in ("A.Tool", "A.Tool", "Git.Git")
    ]


def test_update_all_with_only_shortened_ids(commands: list[list[str]]) -> None:
    shown = run_action("updates", "update_all", [], [Package("ARP\\Long…", "Long", "1.0", "2.0")])
    assert shown.endswith("Nothing updated (1 skipped: winget shortened the ID)")
    assert commands == []


@pytest.mark.parametrize(
    ("rows", "count", "message"),
    [
        ([0], 0, "A.Tool is listed more than once: select every copy or none"),
        ([0, 1], 2, "Successfully updated 2 package(s)"),
        ([2], 1, "Successfully updated 1 package(s)"),
    ],
)
def test_update_selected(
    commands: list[list[str]], rows: list[int], count: int, message: str
) -> None:
    assert run_action("updates", "update_selected", rows, None).endswith(message)
    assert len(commands) == count


COPY = Package("7zip.7zip", "7-Zip 23.01", "23.01")
GIT = Package("Git.Git", "Git", "2.0")
UNINSTALL_COPY = ["uninstall", "--id", "7zip.7zip", "--exact", *ACCEPT, "--version", "23.01"]
UNINSTALL_GIT = ["uninstall", "--id", "Git.Git", "--exact", *ACCEPT]


@pytest.mark.parametrize(
    ("rows", "current", "outcome"),
    [
        ([0], [COPY, COPY, GIT], ([], "is installed more than once: select every copy or none")),
        ([0, 1], [COPY, COPY, GIT], ([UNINSTALL_COPY] * 2, "uninstalled 2 package(s)")),
        ([2], [COPY, COPY, GIT], ([UNINSTALL_GIT], "uninstalled 1 package(s)")),
        # The list on screen is older than winget's.
        ([0, 1], [COPY, GIT], ([], "7zip.7zip 23.01 is no longer listed: refresh the list")),
        ([2], [COPY, COPY, GIT, GIT], ([], "Git.Git 2.0 is installed more than once")),
    ],
)
def test_uninstall_checks_the_current_list(
    commands: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[int],
    current: list[Package],
    outcome: tuple[list[list[str]], str],
) -> None:
    async def installed() -> list[Package]:
        return current

    monkeypatch.setattr(WingetManager, "get_installed", staticmethod(installed))
    expected, message = outcome
    assert message in run_action("installed", "uninstall_selected", rows, [COPY, COPY, GIT])
    assert commands == expected


@pytest.mark.parametrize(("source", "extra"), [("private", ["--source", "private"]), ("", [])])
def test_install_uses_the_listed_source(
    commands: list[list[str]], source: str, extra: list[str]
) -> None:
    asyncio.run(WingetManager.install("A.Tool", source))
    common = ["install", "--id", "A.Tool", "--exact", "--silent", "--accept-source-agreements"]
    assert commands == [common + extra]


@pytest.mark.parametrize(
    ("tab", "action", "prefix"),
    [
        ("updates", "load_updates", "Failed to load updates"),
        ("installed", "load_installed", "Failed to load installed packages"),
        ("installed", "uninstall_selected", "Nothing uninstalled, could not list the packages"),
    ],
)
def test_a_winget_failure_is_shown(
    monkeypatch: pytest.MonkeyPatch, tab: str, action: str, prefix: str
) -> None:
    async def fail(args: list[str]) -> tuple[str, str, int]:
        return "0x8a150042 : Error reading input in prompt\n", "", 0x8A150042

    monkeypatch.setattr(WingetManager, "run_command", staticmethod(fail))
    shown = run_action(tab, action, [0], [GIT])
    assert shown.endswith(f"{prefix}: 0x8a150042 : Error reading input in prompt")


@pytest.mark.parametrize(
    ("tab", "action", "result"),
    [
        ("updates", "update_selected", "Updated 1 package(s); the list could not be refreshed"),
        ("updates", "update_all", "Updated 1 package(s); the list could not be refreshed"),
        ("installed", "uninstall_selected", "Uninstalled 1 package(s); the list could not be"),
    ],
)
def test_a_failed_refresh_shows_with_the_result(
    monkeypatch: pytest.MonkeyPatch, tab: str, action: str, result: str
) -> None:
    changed = False

    async def fake(args: list[str]) -> tuple[str, str, int]:
        nonlocal changed
        if args[1:] != ACCEPT:
            changed = True
            return "", "", 0
        if changed:
            return "source is broken\n", "", 1
        return "Name Id      Version Source\n-----\nGit  Git.Git 2.0     winget\n", "", 0

    monkeypatch.setattr(WingetManager, "run_command", staticmethod(fake))
    shown = run_action(tab, action, [0], [GIT])
    assert result in shown
    assert "source is broken" in shown


@pytest.mark.parametrize(
    ("table_id", "action"), [("discover", "search"), ("updates", "load"), ("installed", "load")]
)
def test_a_failed_listing_leaves_nothing_to_act_on(
    monkeypatch: pytest.MonkeyPatch, table_id: str, action: str
) -> None:
    async def fail(args: list[str]) -> tuple[str, str, int]:
        return "", "", 1

    monkeypatch.setattr(WingetManager, "run_command", staticmethod(fail))

    async def scenario() -> tuple[int, int]:
        app = PackageManagerTUI()
        async with app.run_test():
            table = app.query_one(f"#{table_id}_table", PackageTable)
            table.load_packages([GIT])
            table.action_select_all()
            if action == "search":
                await app.on_search_box_search_submitted(SearchBox.SearchSubmitted("git"))
            else:
                await getattr(app, f"load_{table_id}")()
            return table.row_count, len(table.get_selected_packages())

    assert asyncio.run(scenario()) == (0, 0)
