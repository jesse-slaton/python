"""The commands the TUI gives winget for the rows a user selects."""

import asyncio

import pytest

from package_manager import Package, WingetManager
from packagemanager_tui import PackageManagerTUI
from widgets import PackageTable, StatusBar

INSTALLED = """\
Name  Id        Version Available Source
----------------------------------------
Tool  A.Tool    2.0               winget
Tool  A.Tool    1.0               winget
Git   Git.Git   2.47.1  2.52.0    winget
Long  ARP\\Long… 1.0
Long  ARP\\Long… 1.0
"""


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record every winget command except the listings."""
    seen: list[list[str]] = []

    async def fake(args: list[str]) -> tuple[str, str, int]:
        if args not in (["list"], ["upgrade"]):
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
        ["uninstall", "--id", "A.Tool", "--exact", "--version", "1.0"],
        ["uninstall", "--id", "Git.Git", "--exact"],
    ]


def test_update_all_skips_shortened_ids(commands: list[list[str]]) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test():
            table = app.query_one("#updates_table", PackageTable)
            table.load_packages(await WingetManager.get_installed())
            await app.update_all()

    asyncio.run(scenario())
    assert [args[2] for args in commands] == ["A.Tool", "A.Tool", "Git.Git"]
    assert all("--exact" in args for args in commands)


def test_update_all_reports_what_it_skipped(
    commands: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> list[str]:
        app = PackageManagerTUI()
        messages: list[str] = []
        async with app.run_test():
            table = app.query_one("#updates_table", PackageTable)
            status = app.query_one("#updates_status", StatusBar)
            for method in ("set_success", "set_error"):
                monkeypatch.setattr(status, method, messages.append)
            packages = await WingetManager.get_installed()
            for listed in (packages, packages[3:]):
                table.load_packages(listed)
                await app.update_all()
        return messages

    assert asyncio.run(scenario()) == [
        "Successfully updated 3 package(s) (2 skipped: winget shortened the ID)",
        "Nothing updated (2 skipped: winget shortened the ID)",
    ]


@pytest.mark.parametrize(("rows", "count"), [([0], 0), ([0, 1], 2), ([2], 1)])
def test_identical_copies_are_uninstalled_together_or_not(
    commands: list[list[str]], monkeypatch: pytest.MonkeyPatch, rows: list[int], count: int
) -> None:
    async def installed() -> list[Package]:
        copy = Package("7zip.7zip", "7-Zip 23.01", "23.01")
        return [copy, copy, Package("Git.Git", "Git", "2.0")]

    monkeypatch.setattr(WingetManager, "get_installed", staticmethod(installed))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test():
            await app.load_installed()
            table = app.query_one("#installed_table", PackageTable)
            for row in rows:
                table.move_cursor(row=row)
                table.action_toggle_selection()
            await app.uninstall_selected()

    asyncio.run(scenario())
    assert len(commands) == count


@pytest.mark.parametrize(("source", "extra"), [("private", ["--source", "private"]), ("", [])])
def test_install_uses_the_listed_source(
    commands: list[list[str]], source: str, extra: list[str]
) -> None:
    asyncio.run(WingetManager.install("A.Tool", source))
    common = ["install", "--id", "A.Tool", "--exact", "--silent", "--accept-source-agreements"]
    assert commands == [common + extra]
