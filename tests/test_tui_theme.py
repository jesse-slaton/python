"""The theme in the Settings tab and in the settings file."""

import asyncio
import tomllib
from pathlib import Path

import pytest
from test_tui_actions import settle, shown
from textual.widgets import Switch

import settings
from packagemanager_tui import PackageManagerTUI


def test_the_theme_changes_at_once_and_is_used_at_the_next_start(settings_file: Path) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text("[sources]\nwinget = false\n", encoding="utf-8")

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(pilot)
            assert app.theme == "textual-dark"
            app.action_show_tab(-1)
            await pilot.press("down", "down", "space")
            await pilot.pause()
            assert app.focused and app.focused.id == "light_theme"
            assert app.theme == "textual-light"
            assert app.screen.styles.background.brightness > 0.8
            assert shown(app, "settings") == "Saved, the theme is light"

        assert tomllib.loads(settings_file.read_text(encoding="utf-8")) == {
            "sources": {"winget": False},
            "display": {"theme": "light"},
        }
        app = PackageManagerTUI()
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(pilot)
            assert app.theme == "textual-light"
            app.query_one("#light_theme", Switch).toggle()
            await pilot.pause()
            assert app.theme == "textual-dark"
        assert settings.load_theme(settings_file) == "dark"

    asyncio.run(scenario())


@pytest.mark.parametrize("text", ['[display]\ntheme = "pink"\n', "[display]\ntheme = 1\n"])
def test_an_unknown_theme_is_reported(settings_file: Path, text: str) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(f"[sources]\npowershell_gallery = false\n{text}", encoding="utf-8")

    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(pilot)
            assert app.theme == "textual-dark"
            assert shown(app, "settings").startswith("The theme is dark: cannot use ")
            # The sources in the same file still count.
            assert len(app.enabled) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("text", "start", "parts"),
    [
        ("[sources", "Every source is on and the theme is dark: cannot read ", 1),
        ("sources = 1\n[display]\ntheme = 1\n", "Every source is on: cannot use ", 2),
    ],
)
def test_both_effects_of_an_unusable_file_are_reported(
    settings_file: Path, text: str, start: str, parts: int
) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    error = PackageManagerTUI().settings_error
    assert error.startswith(start)
    assert error.count("; the theme is dark: cannot use ") == parts - 1
    assert error.count(str(settings_file)) == parts


def test_only_the_switch_changes_the_theme(settings_file: Path) -> None:
    async def scenario() -> None:
        app = PackageManagerTUI()
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(pilot)
            offered = [command.title for command in app.get_system_commands(app.screen)]
            assert "Quit" in offered
            assert "Theme" not in offered

    asyncio.run(scenario())


def test_two_applications_do_not_undo_each_other(settings_file: Path) -> None:
    async def scenario() -> None:
        # Both have the settings from the time before the other one changed something.
        first, second = PackageManagerTUI(), PackageManagerTUI()
        for app, name in ((first, "light_theme"), (second, "source_psgallery")):
            async with app.run_test(size=(100, 40)) as pilot:
                await settle(pilot)
                app.query_one(f"#{name}", Switch).toggle()
                await pilot.pause()

    asyncio.run(scenario())
    assert tomllib.loads(settings_file.read_text(encoding="utf-8")) == {
        "sources": {"powershell_gallery": False},
        "display": {"theme": "light"},
    }
