"""The commands the TUI gives winget for the rows a user selects."""

import asyncio
import contextlib
import gc
import sys
import warnings
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, TabbedContent

from package_manager import Package, WingetManager
from packagemanager_tui import PackageManagerTUI
from widgets import ChoiceScreen, PackageTable, SearchBox, StatusBar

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


# The button that runs each action or listing.
BUTTONS = {
    "install_selected": "#install_button",
    "update_selected": "#update_selected_button",
    "update_all": "#update_all_button",
    "load_updates": "#scan_updates_button",
    "uninstall_selected": "#uninstall_button",
    "load_installed": "#refresh_installed_button",
}


async def settle(pilot: Pilot[None]) -> None:
    """Wait until every worker is done and its result is on the screen."""
    await pilot.pause()
    # An action starts a refresh when it is done.
    while len(pilot.app.workers):
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()


async def press(pilot: Pilot[None], action: str) -> None:
    """Press an action's button and wait until the work is done."""
    pilot.app.query_one(BUTTONS[action], Button).press()
    await pilot.pause()
    if isinstance(pilot.app.screen, ChoiceScreen):
        await pilot.click("#uninstall")
    await settle(pilot)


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
        async with app.run_test() as pilot:
            await settle(pilot)
            await press(pilot, "load_installed")
            table = app.query_one("#installed_table", PackageTable)
            assert table.row_count == 5
            table.move_cursor(row=1)
            table.action_toggle_selection()
            assert [p.version for p in table.get_selected_packages()] == ["1.0"]

            table.action_select_all()
            assert [p.id for p in table.get_selected_packages()] == ["A.Tool", "A.Tool", "Git.Git"]
            table.move_cursor(row=0)
            table.action_toggle_selection()
            await press(pilot, "uninstall_selected")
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
            await settle(pilot)
            app.query_one(TabbedContent).active = f"{tab}_tab"
            table = app.query_one(f"#{tab}_table", PackageTable)
            table.load_packages(packages or await WingetManager.get_installed())
            for row in rows:
                table.move_cursor(row=row)
                table.action_toggle_selection()
            await press(pilot, action)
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
        (
            [0, 1],
            [COPY, GIT],
            ([], "7zip.7zip 23.01 is no longer listed as you confirmed it: refresh"),
        ),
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
    assert shown.endswith(f"{prefix}: winget: 0x8a150042 : Error reading input in prompt")


@pytest.mark.parametrize(
    ("tab", "action", "result"),
    [
        ("updates", "update_selected", "Successfully updated 1 package(s)"),
        ("updates", "update_all", "Successfully updated 1 package(s)"),
        ("installed", "uninstall_selected", "Successfully uninstalled 1 package(s)"),
    ],
)
def test_a_failed_refresh_does_not_change_the_result(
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

    told: list[str] = []
    monkeypatch.setattr(WingetManager, "run_command", staticmethod(fake))
    monkeypatch.setattr(PackageManagerTUI, "notify", lambda _, text, **__: told.append(text))
    monkeypatch.setenv("NO_GLYPHS", "1")
    assert run_action(tab, action, [0], [GIT]) == f"[OK] {result}"
    assert told == ["winget: source is broken"]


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
        async with app.run_test() as pilot:
            await settle(pilot)
            table = app.query_one(f"#{table_id}_table", PackageTable)
            table.load_packages([GIT])
            table.action_select_all()
            if action == "search":
                app.query_one(SearchBox).post_message(SearchBox.SearchSubmitted("git"))
                await settle(pilot)
            else:
                await press(pilot, f"load_{table_id}")
            return table.row_count, len(table.get_selected_packages())

    assert asyncio.run(scenario()) == (0, 0)


class Winget:
    """winget with commands that end only when a test says so."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started: list[str] = []  # the package, search or listing of each command
        self.gates: dict[str, asyncio.Event] = {}
        monkeypatch.setattr(WingetManager, "run_command", staticmethod(self.run))

    async def run(self, args: list[str]) -> tuple[str, str, int]:
        name = args[2] if args[1] == "--id" else args[1] if args[0] == "search" else args[0]
        self.started.append(name)
        if name in self.gates:
            await self.gates[name].wait()
        return f"Name Id Version Source\n-----\nTool {name[:2]} 1.0     winget\n", "", 0

    def hold(self, *names: str) -> None:
        """Make these commands wait for release()."""
        self.gates.update({name: asyncio.Event() for name in names})

    def release(self, name: str) -> None:
        self.gates[name].set()


def shown(app: PackageManagerTUI, tab: str) -> str:
    """Return the text a tab's status bar shows, without the mark in front."""
    return app.query_one(f"#{tab}_status", StatusBar).status_text.split(" ", 1)[-1]


async def start_updating(pilot: Pilot[None], *ids: str) -> None:
    """Show packages on the Updates tab and start updating all of them."""
    await settle(pilot)
    app = pilot.app
    app.query_one(TabbedContent).active = "updates_tab"
    app.query_one("#updates_table", PackageTable).load_packages(
        [Package(name, name, "1.0", "2.0") for name in ids]
    )
    app.query_one("#update_all_button", Button).press()
    await pilot.pause()


def test_the_screen_works_while_winget_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One", "Two")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            bar = app.query_one("#updates_status", StatusBar)
            assert shown(app, "updates") == "Updating package 1 of 2: One"
            assert bar.spinner.display and bar.spinner.auto_refresh
            assert (bar.progress.display, bar.progress.progress, bar.progress.total) == (True, 0, 2)

            # Another tab reacts, and lists packages, while the update runs.
            app.query_one(SearchBox).post_message(SearchBox.SearchSubmitted("git"))
            await pilot.pause()
            assert app.query_one("#discover_table", PackageTable).row_count == 1

            winget.release("One")
            await pilot.pause()
            assert shown(app, "updates") == "Updating package 2 of 2: Two"
            assert bar.progress.progress == 1
            winget.release("Two")
            await settle(pilot)
            assert shown(app, "updates") == "Successfully updated 2 package(s)"
            assert not bar.spinner.display and not bar.progress.display

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "One", "git", "Two", "upgrade"]


def test_only_one_action_runs_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One")
            installed = app.query_one("#installed_table", PackageTable)
            installed.load_packages([GIT])
            installed.action_select_all()
            for button in ("#update_all_button", "#uninstall_button", "#scan_updates_button"):
                app.query_one(button, Button).press()
                await pilot.pause()
            assert [n.message for n in app._notifications] == [
                "Wait until the running action is done."
            ] * 3
            assert shown(app, "updates") == "Updating package 1 of 1: One"
            winget.release("One")
            await settle(pilot)

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "One", "upgrade"]


def test_no_action_on_rows_that_are_being_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            table = app.query_one("#discover_table", PackageTable)
            table.load_packages([GIT])
            table.action_select_all()
            winget.hold("old", "new")
            for query in ("old", "new"):
                app.query_one(SearchBox).post_message(SearchBox.SearchSubmitted(query))
                await pilot.pause()
            app.query_one("#install_button", Button).press()
            await pilot.pause()
            assert [n.message for n in app._notifications] == ["Wait until the list is loaded."]

            # The older search was given up: its answer cannot replace the newer one.
            winget.release("new")
            await settle(pilot)
            winget.release("old")
            await settle(pilot)
            assert [p.id for p in table.packages] == ["ne"]

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "old", "new"]


@pytest.mark.parametrize(
    ("answer", "started", "message"),
    [
        ("#stay", ["One", "Two", "upgrade"], None),
        ("#finish", ["One"], "Updated 1/1 package(s), stopped before the other 1"),
        ("#now", ["One"], None),
    ],
)
def test_quitting_during_an_action_asks_first(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    started: list[str],
    message: str | None,
) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            await pilot.press("ctrl+q")
            assert isinstance(app.screen, ChoiceScreen)
            assert app.focused and app.focused.id == "stay"
            # Escape, or asking to quit again, means staying.
            for key in ("escape", "ctrl+q"):
                await pilot.press(key)
                assert not isinstance(app.screen, ChoiceScreen)
                await pilot.press("ctrl+q")
            await pilot.click(answer)
            await pilot.pause()
            if answer == "#now":
                await settle(pilot)
            assert app._exit == (answer == "#now")
            if answer != "#now":
                winget.release("One")
                await settle(pilot)
            assert app._exit == (answer != "#stay")

    asyncio.run(scenario())
    assert winget.started == ["upgrade", *started]
    assert (message or "") in capsys.readouterr().err


async def answer(pilot: Pilot[None], choice: str) -> None:
    """Ask to quit and pick an answer."""
    await pilot.press("ctrl+q")
    await pilot.click(f"#{choice}")
    await pilot.pause()


def test_no_package_starts_after_quit_now(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            # The first package is done at the very moment of the answer.
            winget.release("One")
            app._leave("now")
            await settle(pilot)
            assert app._exit

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "One"]


def test_quit_now_ends_winget_first(monkeypatch: pytest.MonkeyPatch) -> None:
    start = asyncio.create_subprocess_exec
    updates: list[asyncio.subprocess.Process] = []
    at_exit: list[int | None] = []

    async def stand_in(program: str, *args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        # It writes all the time, as winget does with its progress bar.
        code = "while True: print('x' * 9999)" if "--id" in args else ""
        process = await start(sys.executable, "-c", code, **kwargs)
        if "--id" in args:
            updates.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", stand_in)

    async def scenario() -> None:
        app = PackageManagerTUI()
        leave = app.exit

        def exit_app(*args: Any, **kwargs: Any) -> None:
            at_exit.extend(process.returncode for process in updates)
            leave(*args, **kwargs)

        monkeypatch.setattr(app, "exit", exit_app)
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            while not updates:
                await pilot.pause(0.05)
            await pilot.pause(0.2)
            await answer(pilot, "now")
            await settle(pilot)

    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert len(updates) == 1
    assert len(at_exit) == 1 and at_exit[0] not in (None, 0)


@pytest.fixture
def unstoppable(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make winget go on after it was stopped; return the packages it was started for."""
    started: list[str] = []

    async def run(args: list[str]) -> tuple[str, str, int]:
        if "--id" in args:
            started.append(args[2])
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(60)
            await asyncio.sleep(60)
        return "", "", 0

    monkeypatch.setattr(WingetManager, "run_command", staticmethod(run))
    return started


def test_quit_now_waits_for_winget(unstoppable: list[str]) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            await answer(pilot, "now")
            assert not app._exit
            # Asking again meanwhile changes nothing.
            await pilot.press("ctrl+q")
            assert (len(app.screen_stack), app._exit) == (1, False)
            app.exit()

    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert unstoppable == ["One"]


def test_quit_now_does_not_wait_for_ever(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], unstoppable: list[str]
) -> None:
    monkeypatch.setattr("packagemanager_tui.STOP_LIMIT", 0.1)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            app._leave("now")
            while not app._exit:
                await asyncio.sleep(0.05)

    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert unstoppable == ["One"]
    assert "winget or PowerShell did not stop in time and may still run." in capsys.readouterr().err


@pytest.mark.parametrize(
    ("bad", "result"),
    [
        ("AC", "Updated 4/6 package(s), some failed: A: no A; C"),
        ("ABCDE", "Updated 1/6 package(s), some failed: A: no A; B: no B; C; and 2 more"),
    ],
)
def test_every_failed_package_is_named(
    monkeypatch: pytest.MonkeyPatch, bad: str, result: str
) -> None:
    Winget(monkeypatch)
    failing_upgrades(monkeypatch, bad)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, *"ABCDEF")
            await settle(pilot)
            assert shown(app, "updates") == result
            messages = [n.message for n in app._notifications]
            assert messages == (["A: no A\nB: no B\nC\nD\nE"] if "more" in result else [])

    asyncio.run(scenario())


def failing_upgrades(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    """Let some packages fail: A and B with an error, the others without."""

    async def upgrade(package_id: str, source: str) -> bool:
        if package_id in bad and package_id in "AB":
            raise OSError(f"no {package_id}")
        return package_id not in bad

    monkeypatch.setattr(WingetManager, "upgrade", staticmethod(upgrade))


@pytest.mark.parametrize("bad", ["AB", "ABCDE"])
def test_failures_are_named_when_the_action_was_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    Winget(monkeypatch)
    failing_upgrades(monkeypatch, bad)
    upgrade = WingetManager.upgrade

    async def scenario() -> None:
        app = PackageManagerTUI()

        async def last(package_id: str, source: str) -> bool:
            app.leaving = package_id == "E"
            return await upgrade(package_id, source)

        monkeypatch.setattr(WingetManager, "upgrade", staticmethod(last))
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, *"ABCDEF")
            await settle(pilot)

    asyncio.run(scenario())
    error = capsys.readouterr().err
    assert "/5 package(s), stopped before the other 1: A: no A; B: no B" in error
    # The notifications are gone with the application, so the terminal has all the names.
    assert ("C\nD\nE" in error) == (bad == "ABCDE")


def test_keep_running_takes_back_an_earlier_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One", "Two")
            await answer(pilot, "finish")
            await answer(pilot, "stay")
            winget.release("One")
            await settle(pilot)
            assert not app._exit
            assert shown(app, "updates") == "Successfully updated 2 package(s)"

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "One", "Two", "upgrade"]


def test_stopping_before_the_first_package_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#installed_table", PackageTable)
            table.load_packages([Package("li", "Tool", "1.0")])
            table.action_select_all()
            winget.hold("list")
            app.query_one("#uninstall_button", Button).press()
            await pilot.pause()
            await pilot.click("#uninstall")
            await pilot.pause()
            await answer(pilot, "finish")
            winget.release("list")
            await settle(pilot)

    asyncio.run(scenario())
    assert winget.started == ["upgrade", "list"]
    assert "Nothing uninstalled, stopped before the 1 package(s)" in capsys.readouterr().err


@pytest.mark.parametrize("width", [40, 50, 60, 79, 80, 120])
def test_every_answer_is_on_the_screen(monkeypatch: pytest.MonkeyPatch, width: int) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One")
        app = PackageManagerTUI()
        async with app.run_test(size=(width, 24)) as pilot:
            await start_updating(pilot, "One")
            await pilot.press("ctrl+q")
            await pilot.pause()
            text = "\n".join(line.text for line in app.screen._compositor.render_strips())
            for label in ("Keep running", "Finish package, then quit", "Quit now"):
                assert label in text
            app.exit()

    asyncio.run(scenario())


def test_a_listing_replaced_before_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            app.last_search = "git"
            app.action_refresh()
            app.action_refresh()
            await settle(pilot)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        asyncio.run(scenario())
        gc.collect()
    assert [str(w.message) for w in caught if "never awaited" in str(w.message)] == []
    assert winget.started == ["upgrade", "git"]


def test_two_answers_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("One")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "One")
            await pilot.press("ctrl+q")
            question = app.screen
            for choice in ("stay", "now"):
                question.query_one(f"#{choice}", Button).press()
            await pilot.pause()
            assert (len(app.screen_stack), app._exit) == (1, False)
            winget.release("One")
            await settle(pilot)

    asyncio.run(scenario())


def test_an_installed_package_is_no_longer_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    async def install(package_id: str, source: str) -> bool:
        return package_id != "Bad"

    winget = Winget(monkeypatch)
    monkeypatch.setattr(WingetManager, "install", staticmethod(install))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            table = app.query_one("#discover_table", PackageTable)
            table.load_packages([GIT, Package("Bad", "Bad", "1.0")])
            table.action_select_all()
            await press(pilot, "install_selected")
            assert [p.id for p in table.get_selected_packages()] == ["Bad"]

            # Refreshing repeats the last search.
            await pilot.press("ctrl+r")
            assert winget.started == ["upgrade"] * 2  # at the start and after the installation
            app.query_one(SearchBox).post_message(SearchBox.SearchSubmitted("git"))
            await settle(pilot)
            await pilot.press("ctrl+r")
            await settle(pilot)
            assert winget.started[2:] == ["git", "git"]

    asyncio.run(scenario())


def test_a_change_refreshes_the_other_tabs(monkeypatch: pytest.MonkeyPatch) -> None:
    class Updates(Winget):
        async def run(self, args: list[str]) -> tuple[str, str, int]:
            answer = await super().run(args)
            if args[0] != "upgrade" or "li" in self.started:  # the uninstalled package
                return answer
            return (
                "Name Id Version Available Source\n-----\nTool li 1.0     2.0       winget\n",
                "",
                0,
            )

    winget = Updates(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await press(pilot, "load_installed")
            updates = app.query_one("#updates_table", PackageTable)
            installed = app.query_one("#installed_table", PackageTable)
            updates.action_select_all()
            assert [p.id for p in updates.get_selected_packages()] == ["li"]
            installed.action_select_all()
            winget.started.clear()
            winget.hold("upgrade")
            app.query_one("#uninstall_button", Button).press()
            await pilot.pause()
            await pilot.click("#uninstall")
            for _ in range(5):  # the check, the removal, and the start of both listings
                await pilot.pause()

            # The old rows are gone, and nothing can be updated until the new ones are there.
            assert (updates.row_count, updates.get_selected_packages()) == (0, [])
            app.query_one("#update_all_button", Button).press()
            await pilot.pause()
            # The tab of the action does not wait for the other one.
            assert shown(app, "installed") == "Successfully uninstalled 1 package(s)"
            assert installed.row_count == 1
            installed.action_select_all()
            assert app._is_ready("installed", installed.get_selected_packages())
            assert winget.started == ["list", "li", "list", "upgrade"]

            winget.release("upgrade")
            await settle(pilot)
            assert updates.row_count == 0
            assert not app.loading["updates"]

    asyncio.run(scenario())


def test_a_scan_from_before_the_change_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    scans: list[asyncio.Event] = []

    async def scan() -> list[Package]:
        name = "New" if scans else "Old"
        scans.append(asyncio.Event())
        # Even when it is stopped, the old scan answers: that must not count.
        with contextlib.suppress(asyncio.CancelledError):
            await scans[-1].wait()
        return [Package(name, name, "1.0", "2.0")]

    Winget(monkeypatch)
    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(scan))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            assert len(scans) == 1  # the one at the start still runs
            discover = app.query_one("#discover_table", PackageTable)
            discover.load_packages([GIT])
            discover.action_select_all()
            app.query_one("#install_button", Button).press()
            for _ in range(5):
                await pilot.pause()
            assert len(scans) == 2

            table = app.query_one("#updates_table", PackageTable)
            scans[0].set()
            await pilot.pause()
            assert table.packages == []
            assert shown(app, "updates") == "0 package(s), waiting for winget..."
            scans[1].set()
            await settle(pilot)
            assert [p.id for p in table.packages] == ["New"]
            assert shown(app, "updates").endswith("1 packages")

    asyncio.run(scenario())


@pytest.mark.parametrize("filled", [True, False])
def test_an_installation_refreshes_the_tabs_that_were_filled(
    monkeypatch: pytest.MonkeyPatch, filled: bool
) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            if filled:
                await press(pilot, "load_installed")
            table = app.query_one("#discover_table", PackageTable)
            table.load_packages([GIT])
            table.action_select_all()
            winget.started.clear()
            await press(pilot, "install_selected")
            assert table.row_count == 1
            assert app.query_one("#installed_table", PackageTable).row_count == filled

    asyncio.run(scenario())
    assert winget.started == [GIT.id, "upgrade", *(["list"] if filled else [])]


def test_a_package_that_cannot_be_changed_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, commands: list[list[str]]
) -> None:
    async def upgrade(package_id: str, source: str) -> bool:
        if package_id == "A.Tool":
            raise OSError("winget is missing")
        return True

    monkeypatch.setattr(WingetManager, "upgrade", staticmethod(upgrade))
    result = run_action("updates", "update_all", [], None)
    assert "Updated 1/3 package(s), some failed: A.Tool: winget is missing" in result
