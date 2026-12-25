"""The Settings tab."""

import asyncio
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
from test_settings import only
from test_tui_actions import GIT, Winget, press, settle, shown, start_updating
from test_tui_shortcuts import burst
from textual.widgets import Button, Switch
from textual.worker import WorkerFailed

import settings
from package_manager import Package, PackageSource, WingetManager
from packagemanager_tui import PackageManagerTUI
from powershell_gallery import GalleryError, PowerShellGallery
from widgets import PackageTable, StatusBar

BOTH = set(PackageSource)
PESTER = Package(
    "Pester", "Pester", "5.0", "6.0", source="PSGallery", manager=PackageSource.PSGALLERY
)


@pytest.fixture
def gallery(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the gallery list Pester, and count how often it is asked."""
    asked: list[str] = []

    async def listing() -> list[Package]:
        asked.append("gallery")
        return [PESTER]

    monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(listing))
    monkeypatch.setattr(PowerShellGallery, "get_updates", staticmethod(listing))
    return asked


def test_turning_a_source_off_and_on(
    monkeypatch: pytest.MonkeyPatch, gallery: list[str], settings_file: Path
) -> None:
    Winget(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await press(pilot, "load_installed")
            table = app.query_one("#installed_table", PackageTable)
            table.action_select_all()
            assert [p.id for p in table.packages] == ["li", "Pester"]
            assert not settings_file.exists()

            app.action_show_tab(-1)
            await pilot.press("down", "space")
            await pilot.pause()
            assert app.focused and app.focused.id == "source_psgallery"
            assert tomllib.loads(settings_file.read_text()) == {
                "sources": {"powershell_gallery": False}
            }
            assert shown(app, "settings") == "Saved, PowerShell Gallery is off"
            # Its packages are gone at once, and the others stay selected.
            assert [p.id for p in table.packages] == ["li"]
            assert [p.id for p in table.get_selected_packages()] == ["li"]
            assert shown(app, "installed") == "| 1 packages"

            gallery.clear()
            await press(pilot, "load_installed")
            assert gallery == []
            await pilot.press("space")
            await press(pilot, "load_installed")
            assert [p.id for p in table.packages] == ["li", "Pester"]

        # The next start uses the file.
        settings.save_sources(settings_file, only({PackageSource.WINGET}))
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            assert not app.query_one("#source_psgallery", Switch).value
            assert app.query_one("#source_winget", Switch).value

    asyncio.run(scenario())


@pytest.mark.parametrize("on_again", [False, True])
def test_a_source_turned_off_while_it_answers(
    monkeypatch: pytest.MonkeyPatch, on_again: bool
) -> None:
    winget = Winget(monkeypatch)
    cancelled: list[bool] = []
    answer = asyncio.Event()

    async def slow() -> list[Package]:
        try:
            await answer.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return [PESTER]

    async def one() -> list[Package]:
        return [Package("up", "Tool", "1.0", "2.0")]

    monkeypatch.setattr(PowerShellGallery, "get_updates", staticmethod(slow))
    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(one))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            table = app.query_one("#updates_table", PackageTable)
            assert shown(app, "updates") == "1 package(s), waiting for PowerShell Gallery..."
            switch(app, "psgallery")
            await pilot.pause()
            if on_again:
                switch(app, "psgallery")
                await pilot.pause()
            # The list is complete without it, now and later, so everything on it can be updated.
            assert shown(app, "updates") == "| 1 packages"
            assert cancelled == [True]
            answer.set()
            await settle(pilot)
            assert [p.id for p in table.packages] == ["up"]
            monkeypatch.setattr(PowerShellGallery, "get_updates", staticmethod(nothing))
            app.query_one("#update_all_button", Button).press()
            await settle(pilot)
            missing = (
                "could not list every update: PowerShell Gallery: turned on after the last scan"
            )
            result = "Successfully updated 1 package(s)"
            assert shown(app, "updates") == (f"{result}; {missing}" if on_again else result)

    asyncio.run(scenario())
    assert winget.started == ["up"]


async def nothing() -> list[Package]:
    return []


def test_a_mistake_in_the_code_is_not_hidden(
    monkeypatch: pytest.MonkeyPatch, gallery: list[str]
) -> None:
    Winget(monkeypatch)

    def add(self: PackageTable, packages: list[Package]) -> None:
        if packages:
            raise KeyError("mistake")

    monkeypatch.setattr(PackageTable, "add_packages", add)

    async def scenario() -> None:
        async with PackageManagerTUI().run_test() as pilot:
            await pilot.pause()

    with pytest.raises(WorkerFailed, match="mistake"):
        asyncio.run(scenario())


@pytest.mark.parametrize("while_loading", [True, False])
def test_a_source_that_failed_is_not_missing_when_it_is_off(
    monkeypatch: pytest.MonkeyPatch, while_loading: bool
) -> None:
    answer = asyncio.Event()

    async def slow() -> list[Package]:
        await answer.wait()
        return [Package("up", "Tool", "1.0", "2.0")]

    async def fail() -> list[Package]:
        raise GalleryError("timeout")

    async def upgrade(*_: str) -> bool:
        return True

    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(slow))
    monkeypatch.setattr(WingetManager, "upgrade", staticmethod(upgrade))
    monkeypatch.setattr(PowerShellGallery, "get_updates", staticmethod(fail))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            if not while_loading:
                answer.set()
                await settle(pilot)
            switch(app, "psgallery")
            await pilot.pause()
            answer.set()
            await settle(pilot)
            if while_loading:
                assert shown(app, "updates") == "| 1 packages"
            await press(pilot, "update_all")
            assert shown(app, "updates") == "Successfully updated 1 package(s)"

    asyncio.run(scenario())


def test_a_source_turned_off_and_on_is_missing_until_the_next_scan(
    monkeypatch: pytest.MonkeyPatch, gallery: list[str]
) -> None:
    async def one() -> list[Package]:
        return [GIT]

    async def upgrade(*_: str) -> bool:
        return True

    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(one))
    monkeypatch.setattr(WingetManager, "upgrade", staticmethod(upgrade))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            # Its rows are gone and do not come back without a scan.
            for _ in range(2):
                switch(app, "psgallery")
                await pilot.pause()
            await press(pilot, "update_all")
            assert shown(app, "updates").endswith(
                "PowerShell Gallery: turned on after the last scan"
            )

    asyncio.run(scenario())


def test_turning_every_source_off_during_an_action_keeps_its_result(
    monkeypatch: pytest.MonkeyPatch, gallery: list[str]
) -> None:
    winget = Winget(monkeypatch)

    async def scenario() -> None:
        winget.hold("up")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "up")
            for source in ("winget", "psgallery"):
                switch(app, source)
            await pilot.pause()
            winget.release("up")
            await settle(pilot)
            assert shown(app, "updates") == "Successfully updated 1 package(s)"
            assert not app.query_one("#updates_status", StatusBar).spinner.display

    asyncio.run(scenario())


def test_the_gallery_is_not_asked_when_it_is_off(
    settings_file: Path, gallery: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan would send it the names of the installed modules."""
    Winget(monkeypatch)
    settings.save_sources(settings_file, only({PackageSource.WINGET}))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            for action in ("load_updates", "load_installed"):
                await press(pilot, action)

    asyncio.run(scenario())
    assert gallery == []


def test_turning_off_one_of_two_slow_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = asyncio.Event()

    async def slow() -> list[Package]:
        await answer.wait()
        return [GIT]

    for manager in (WingetManager, PowerShellGallery):
        monkeypatch.setattr(manager, "get_updates", staticmethod(slow))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            switch(app, "psgallery")
            await pilot.pause()
            assert shown(app, "updates") == "0 package(s), waiting for winget..."
            answer.set()
            await settle(pilot)
            assert shown(app, "updates") == "| 1 packages"

    asyncio.run(scenario())


def test_a_key_right_after_down_changes_the_new_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    Winget(monkeypatch)

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            app.action_show_tab(-1)
            await pilot.pause()
            burst(app, "down", "space")
            await asyncio.sleep(0.05)
            await pilot.pause()
            assert app.enabled == {PackageSource.WINGET}

    asyncio.run(scenario())


def switch(app: PackageManagerTUI, source: str) -> None:
    app.query_one(f"#source_{source}", Switch).toggle()


def test_turning_a_source_off_stops_its_part_of_an_action(
    monkeypatch: pytest.MonkeyPatch, gallery: list[str]
) -> None:
    winget = Winget(monkeypatch)
    installed: list[str] = []
    going = asyncio.Event()

    async def install(name: str, version: str) -> bool:
        installed.append(name)
        await going.wait()
        return True

    monkeypatch.setattr(PowerShellGallery, "install", staticmethod(install))
    modules = [replace(PESTER, id=name, name=name) for name in "ABC"]

    async def scenario(packages: list[Package]) -> str:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#discover_table", PackageTable)
            table.load_packages(packages)
            table.action_select_all()
            app.query_one("#install_button", Button).press()
            await pilot.pause()
            switch(app, "psgallery")
            await pilot.pause()
            assert shown(app, "discover") == f"Installing package 1 of {len(packages)}: A"
            going.set()
            await settle(pilot)
            return shown(app, "discover")

    result = asyncio.run(scenario([*modules, GIT]))
    skipped = "2 skipped because the source was turned off"
    assert result == f"Successfully installed 2 package(s), {skipped}"
    assert (installed, winget.started) == (["A"], ["upgrade", "Git.Git", "upgrade"])


def test_turning_a_source_off_before_its_first_package(
    monkeypatch: pytest.MonkeyPatch, gallery: list[str]
) -> None:
    Winget(monkeypatch)
    answer = asyncio.Event()

    async def installed() -> list[Package]:
        await answer.wait()
        return [PESTER]

    async def scenario() -> str:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#installed_table", PackageTable)
            table.load_packages([PESTER])
            table.action_select_all()
            monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(installed))
            app.query_one("#uninstall_button", Button).press()
            await pilot.pause()
            await pilot.click("#uninstall")
            await pilot.pause()
            switch(app, "psgallery")
            await pilot.pause()
            answer.set()
            await settle(pilot)
            return shown(app, "installed")

    result = asyncio.run(scenario())
    assert result == "Nothing uninstalled, 1 skipped because the source was turned off"


async def failing() -> list[Package]:
    raise GalleryError("timeout")


async def git() -> list[Package]:
    return [GIT]


async def worked(*_: str) -> bool:
    return True


def test_turning_a_source_off_and_on_updates_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(git))
    monkeypatch.setattr(PowerShellGallery, "get_updates", staticmethod(failing))
    monkeypatch.setattr(WingetManager, "search", staticmethod(lambda _: git()))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await app.search("go")
            failed = "Failed to load updates"
            error = f"{failed}: PowerShell Gallery: timeout (1 package(s) listed)"
            assert shown(app, "updates") == error
            letters = "(the PowerShell Gallery needs 3 letters or more) | 1 packages"
            assert shown(app, "discover") == letters

            # Its error and its note go with it.
            switch(app, "psgallery")
            await pilot.pause()
            assert shown(app, "updates") == shown(app, "discover") == "| 1 packages"
            switch(app, "winget")
            await pilot.pause()
            off = "every source is off, turn one on in the Settings tab"
            assert shown(app, "updates") == f"{failed}: {off}"
            switch(app, "winget")
            await pilot.pause()
            assert shown(app, "updates") == "Ready"
            # A list that nobody asked for has nothing to tell.
            assert shown(app, "installed") == "Ready"

    asyncio.run(scenario())


def test_turning_a_source_off_leaves_an_action_and_its_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    winget = Winget(monkeypatch)
    monkeypatch.setattr(PowerShellGallery, "get_updates", staticmethod(failing))

    async def scenario() -> None:
        winget.hold("up")
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await start_updating(pilot, "up")
            for text in ("Updating package 1 of 1: up", "Successfully updated 1 package(s)"):
                for _ in range(2):
                    switch(app, "psgallery")
                    await pilot.pause()
                    assert shown(app, "updates").startswith(text)
                winget.release("up")
                await settle(pilot)

    asyncio.run(scenario())


def test_a_source_turned_off_and_on_stays_out_of_the_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    going = asyncio.Event()
    installed: list[str] = []

    async def install(name: str, version: str) -> bool:
        installed.append(name)
        await going.wait()
        return True

    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(nothing))
    monkeypatch.setattr(PowerShellGallery, "install", staticmethod(install))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#discover_table", PackageTable)
            modules = [replace(PESTER, id=name, name=name) for name in "ABC"]
            table.load_packages(modules)
            table.action_select_all()
            app.query_one("#install_button", Button).press()
            await pilot.pause()
            for _ in range(2):
                switch(app, "psgallery")
                await pilot.pause()
            going.set()
            await settle(pilot)
            skipped = "2 skipped because the source was turned off"
            assert shown(app, "discover") == f"Successfully installed 1 package(s), {skipped}"
            # The next action is a new one.
            table.load_packages(modules[1:])
            table.action_select_all()
            await press(pilot, "install_selected")
            assert shown(app, "discover") == "Successfully installed 2 package(s)"

    asyncio.run(scenario())
    assert installed == ["A", "B", "C"]


@pytest.mark.parametrize("on_again", [False, True])
@pytest.mark.parametrize("answer", ["none", "error", "another version"])
def test_a_source_turned_off_does_not_stop_the_others_from_uninstalling(
    monkeypatch: pytest.MonkeyPatch, answer: str, on_again: bool
) -> None:
    going = asyncio.Event()
    removed: list[str] = []

    async def installed() -> list[Package]:
        if answer == "none":
            await asyncio.sleep(60)
        if answer == "error":
            raise GalleryError("broken")
        return [replace(PESTER, version="7.0")]

    async def slow() -> list[Package]:
        await going.wait()
        return [GIT]

    async def uninstall(package_id: str, *_: str) -> bool:
        removed.append(package_id)
        return True

    for manager in (WingetManager, PowerShellGallery):
        monkeypatch.setattr(manager, "get_updates", staticmethod(nothing))
        monkeypatch.setattr(manager, "uninstall", staticmethod(uninstall))
    monkeypatch.setattr(WingetManager, "get_installed", staticmethod(slow))
    monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(installed))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            table = app.query_one("#installed_table", PackageTable)
            table.load_packages([PESTER, GIT])
            table.action_select_all()
            app.query_one("#uninstall_button", Button).press()
            await pilot.pause()
            await pilot.click("#uninstall")
            await pilot.pause()
            for _ in range(1 + on_again):
                switch(app, "psgallery")
                await pilot.pause()
            monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(nothing))
            going.set()
            await settle(pilot)
            skipped = "1 skipped because the source was turned off"
            assert shown(app, "installed") == f"Successfully uninstalled 1 package(s), {skipped}"

    asyncio.run(asyncio.wait_for(scenario(), 30))
    assert removed == ["Git.Git"]


def test_a_source_turned_off_before_the_check_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def installed() -> list[Package]:
        asked.append("gallery")
        return [PESTER]

    for manager in (WingetManager, PowerShellGallery):
        monkeypatch.setattr(manager, "get_updates", staticmethod(nothing))
        monkeypatch.setattr(manager, "uninstall", staticmethod(worked))
    monkeypatch.setattr(WingetManager, "get_installed", staticmethod(git))
    monkeypatch.setattr(PowerShellGallery, "get_installed", staticmethod(installed))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            app.start_action("installed", [PESTER, GIT], app.uninstall)
            # The worker of the action has not run yet.
            app.enabled.discard(PackageSource.PSGALLERY)
            app._drop(PackageSource.PSGALLERY)
            await settle(pilot)
            assert shown(app, "installed").startswith("Successfully uninstalled 1 package(s)")

    asyncio.run(scenario())
    assert asked == []


def test_two_applications_do_not_undo_each_other(
    monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    monkeypatch.setattr(WingetManager, "get_updates", staticmethod(nothing))

    async def scenario() -> None:
        first, second = PackageManagerTUI(), PackageManagerTUI()
        for app, source in ((first, "psgallery"), (second, "winget")):
            async with app.run_test() as pilot:
                await settle(pilot)
                switch(app, source)
                await pilot.pause()

    asyncio.run(scenario())
    assert settings.load_sources(settings_file) == set()


@pytest.mark.parametrize("folder", ["[red]x", "a[/foo]b"])
def test_the_path_is_shown_literally(monkeypatch: pytest.MonkeyPatch, folder: str) -> None:
    monkeypatch.setattr(settings, "settings_path", lambda: Path(folder) / "settings.toml")

    async def scenario() -> str:
        app = PackageManagerTUI()
        async with app.run_test(size=(120, 60)) as pilot:
            app.action_show_tab(-1)
            await pilot.pause()
            return "".join(line.text for line in app.screen._compositor.render_strips())

    assert f"Settings file: {Path(folder) / 'settings.toml'}" in asyncio.run(scenario())


def test_every_source_off(settings_file: Path) -> None:
    settings.save_sources(settings_file, only(set()))

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            assert shown(app, "updates") == (
                "Failed to load updates: every source is off, turn one on in the Settings tab"
            )

    asyncio.run(scenario())


def test_problems_with_the_file_are_shown(
    monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    Winget(monkeypatch)
    settings_file.parent.mkdir()
    settings_file.write_text("[sources]\nwinget = [1]\n", encoding="utf-8")

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test() as pilot:
            await settle(pilot)
            assert app.enabled == BOTH
            [notice] = app._notifications
            for text in (notice.message, shown(app, "settings")):
                assert text.startswith("Every source is on: cannot use ")
                assert text.endswith("winget must be true or false")
            # Nothing is overwritten before the user changes a setting.
            assert "winget = [1]" in settings_file.read_text()

            app.settings_file = settings_file / "not" / "possible"
            table = app.query_one("#installed_table", PackageTable)
            table.load_packages([GIT, PESTER])
            app.query_one("#source_winget", Switch).toggle()
            await pilot.pause()
            assert shown(app, "settings").startswith("Only changed until you quit: cannot change ")
            assert table.packages == [PESTER]

    asyncio.run(scenario())
