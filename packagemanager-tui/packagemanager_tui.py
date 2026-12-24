#!/usr/bin/env python3
"""
Package Manager TUI - Modern terminal interface for managing packages.

Built with Textual framework for async operations and rich UI.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable
from typing import Any, ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Footer, Header, Label, Static, TabbedContent, TabPane

from package_manager import Package, WingetManager
from updater import Updater
from version import VERSION
from widgets import PackageTable, SearchBox, StatusBar

REFRESH_FAILED = "; the list could not be refreshed: "


def _refresh_note(error: str) -> str:
    """Turn an error from refreshing a list into an addition to an action's result."""
    return f"{REFRESH_FAILED}{error}" if error else ""


class PackageManagerTUI(App):
    """Main TUI application for package management."""

    CSS = """
    Screen {
        background: $surface;
    }

    #search_box {
        height: 3;
        padding: 1;
        background: $panel;
        border: solid $primary;
    }

    #search_input {
        width: 100%;
    }

    PackageTable {
        height: 1fr;
        margin: 1 0;
    }

    .button_bar {
        height: 3;
        padding: 0 1;
        background: $panel;
        align: center middle;
    }

    Button {
        margin: 0 1;
    }

    StatusBar {
        height: 1;
        background: $primary;
        color: $text;
        padding: 0 1;
    }

    .info_panel {
        height: auto;
        padding: 1;
        background: $panel;
        border: solid $accent;
        margin: 1;
    }

    .settings_container {
        padding: 2;
    }

    .setting_row {
        height: 3;
        margin: 1 0;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Quit"),
        Binding("ctrl+r", "refresh", "Refresh"),
    ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the application."""
        super().__init__(*args, **kwargs)
        self.winget = WingetManager()
        self.discover_table: PackageTable | None = None
        self.updates_table: PackageTable | None = None
        self.installed_table: PackageTable | None = None

    def compose(self) -> ComposeResult:
        """Create child widgets."""
        yield Header()
        with TabbedContent():
            with TabPane("Discover", id="discover_tab"):
                yield from self.compose_discover()
            with TabPane("Updates", id="updates_tab"):
                yield from self.compose_updates()
            with TabPane("Installed", id="installed_tab"):
                yield from self.compose_installed()
            with TabPane("Settings", id="settings_tab"):
                yield from self.compose_settings()
        yield Footer()

    def compose_discover(self) -> ComposeResult:
        """Compose the Discover tab."""
        with Vertical():
            yield SearchBox(id="search_box")
            self.discover_table = PackageTable(show_updates=False, id="discover_table")
            yield self.discover_table
            with Horizontal(classes="button_bar"):
                yield Button("Install Selected", id="install_button", variant="primary")
            yield StatusBar(id="discover_status")

    def compose_updates(self) -> ComposeResult:
        """Compose the Updates tab."""
        with Vertical():
            yield Static(
                "Packages with available updates. Use Space to select, Ctrl+A to select all.",
                classes="info_panel",
            )
            self.updates_table = PackageTable(show_updates=True, id="updates_table")
            yield self.updates_table
            with Horizontal(classes="button_bar"):
                yield Button("Update Selected", id="update_selected_button", variant="primary")
                yield Button("Update All", id="update_all_button", variant="success")
                yield Button("Scan for Updates", id="scan_updates_button", variant="default")
            yield StatusBar(id="updates_status")

    def compose_installed(self) -> ComposeResult:
        """Compose the Installed tab."""
        with Vertical():
            yield Static(
                "Installed packages. Use Space to select packages for removal.",
                classes="info_panel",
            )
            self.installed_table = PackageTable(show_updates=False, id="installed_table")
            yield self.installed_table
            with Horizontal(classes="button_bar"):
                yield Button("Uninstall Selected", id="uninstall_button", variant="error")
                yield Button("Refresh List", id="refresh_installed_button", variant="default")
            yield StatusBar(id="installed_status")

    def compose_settings(self) -> ComposeResult:
        """Compose the Settings tab."""
        with VerticalScroll(classes="settings_container"):
            yield Label("Package Manager TUI Settings", classes="setting_row")
            yield Static(
                f"Version: {VERSION}\n"
                "Package Sources: winget\n"
                "Author: Jesse Slaton\n\n"
                "Keyboard Shortcuts:\n"
                "  Space - Toggle package selection ([-]: winget shortened the ID, not selectable)\n"
                "  Ctrl+A - Select all packages\n"
                "  Ctrl+D - Deselect all packages\n"
                "  Ctrl+R - Refresh current tab\n"
                "  Q - Quit application\n\n"
                "Command Line Options:\n"
                "  -U, --update - Check for and install updates\n"
                "  -v, -V, --version - Show version information",
                classes="info_panel",
            )

    async def on_mount(self) -> None:
        """Handle application mount - load initial data."""
        # Load updates on startup
        await self.load_updates()

    async def on_search_box_search_submitted(self, message: SearchBox.SearchSubmitted) -> None:
        """Handle search submission.

        Args:
            message: Search submitted message containing the query
        """
        if not message.query:
            return

        await self._load(
            self.discover_table,
            "#discover_status",
            f"Searching for '{message.query}'...",
            self.winget.search(message.query),
            "Search failed",
        )

    async def _load(
        self,
        table: PackageTable | None,
        status_id: str,
        loading: str,
        listing: Awaitable[list[Package]],
        failed: str,
    ) -> str:
        """Fill a table with the packages winget lists and show how that went.

        A failure empties the table: actions must not use rows from an older list.

        Returns:
            The error shown to the user, or an empty string
        """
        status_bar = self.query_one(status_id, StatusBar)
        status_bar.show_loading(loading)
        error = ""
        try:
            packages = await listing
        except Exception as e:
            packages = []
            error = f"{failed}: {e!s}"
        if table:
            table.load_packages(packages)
        if error:
            status_bar.set_error(error)
        else:
            status_bar.set_ready(len(packages))
        return error

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle button press events.

        Args:
            event: Button pressed event
        """
        button_id = event.button.id

        if button_id == "install_button":
            await self.install_selected()
        elif button_id == "update_selected_button":
            await self.update_selected()
        elif button_id == "update_all_button":
            await self.update_all()
        elif button_id == "scan_updates_button":
            await self.load_updates()
        elif button_id == "uninstall_button":
            await self.uninstall_selected()
        elif button_id == "refresh_installed_button":
            await self.load_installed()

    async def install_selected(self) -> None:
        """Install selected packages from discover tab."""
        if not self.discover_table:
            return

        selected = self.discover_table.get_selected_packages()
        if not selected:
            return

        status_bar = self.query_one("#discover_status", StatusBar)
        status_bar.show_loading(f"Installing {len(selected)} package(s)...")

        success_count = 0
        for pkg in selected:
            if await self.winget.install(pkg.id, pkg.source):
                success_count += 1

        if success_count == len(selected):
            status_bar.set_success(f"Successfully installed {success_count} package(s)")
        else:
            status_bar.set_error(
                f"Installed {success_count}/{len(selected)} package(s), some failed"
            )

    @staticmethod
    def _show_result(status_bar: StatusBar, action: str, done: int, total: int, note: str) -> None:
        """Show how an action ended. Call it after refreshing the list, which has its own status.

        Args:
            status_bar: The status bar of the action's tab
            action: What was done, as in "updated"
            done: How many packages it worked for
            total: How many packages it was tried for
            note: More to tell; an error from the refresh makes the whole result an error
        """
        if done < total:
            status_bar.set_error(
                f"{action.capitalize()} {done}/{total} package(s), some failed{note}"
            )
        elif REFRESH_FAILED in note:
            status_bar.set_error(f"{action.capitalize()} {done} package(s){note}")
        else:
            status_bar.set_success(f"Successfully {action} {done} package(s){note}")

    async def update_selected(self) -> None:
        """Update selected packages from updates tab."""
        if not self.updates_table:
            return

        selected = self.updates_table.get_selected_packages()
        if not selected:
            return

        status_bar = self.query_one("#updates_status", StatusBar)
        # winget updates by ID, so it cannot be told which copy of a package is meant.
        listed = [(pkg.id, pkg.source) for pkg in self.updates_table.packages]
        chosen = [(pkg.id, pkg.source) for pkg in selected]
        for key in chosen:
            if chosen.count(key) < listed.count(key):
                status_bar.set_error(
                    f"{key[0]} is listed more than once: select every copy or none"
                )
                return

        status_bar.show_loading(f"Updating {len(selected)} package(s)...")
        done = 0
        for pkg in selected:
            done += await self.winget.upgrade(pkg.id, pkg.source)

        note = _refresh_note(await self.load_updates())
        self._show_result(status_bar, "updated", done, len(selected), note)

    async def update_all(self) -> None:
        """Update all packages with available updates."""
        if not self.updates_table:
            return

        listed = self.updates_table.packages
        if not listed:
            return

        status_bar = self.query_one("#updates_status", StatusBar)
        all_packages = [pkg for pkg in listed if not pkg.id_is_shortened]
        skipped = len(listed) - len(all_packages)
        note = f" ({skipped} skipped: winget shortened the ID)" if skipped else ""
        if not all_packages:
            status_bar.set_error(f"Nothing updated{note}")
            return

        status_bar.show_loading(f"Updating all {len(all_packages)} package(s)...")
        done = 0
        for pkg in all_packages:
            done += await self.winget.upgrade(pkg.id, pkg.source)

        note += _refresh_note(await self.load_updates())
        self._show_result(status_bar, "updated", done, len(all_packages), note)

    async def uninstall_selected(self) -> None:
        """Uninstall selected packages from installed tab."""
        if not self.installed_table:
            return

        selected = self.installed_table.get_selected_packages()
        if not selected:
            return

        status_bar = self.query_one("#installed_status", StatusBar)
        status_bar.show_loading(f"Uninstalling {len(selected)} package(s)...")

        # Ask winget again: the list on screen can be old. winget can only be told an
        # ID and a version, so copies that share both (an x86 and an x64 one, say) can
        # be removed together but not one of them.
        try:
            current = await self.winget.get_installed()
        except Exception as e:
            status_bar.set_error(f"Nothing uninstalled, could not list the packages: {e!s}")
            return
        installed = [(pkg.id, pkg.version) for pkg in current]
        chosen = [(pkg.id, pkg.version) for pkg in selected]
        for key in chosen:
            if chosen.count(key) > installed.count(key):
                status_bar.set_error(f"{key[0]} {key[1]} is no longer listed: refresh the list")
                return
            if chosen.count(key) < installed.count(key):
                status_bar.set_error(
                    f"{key[0]} {key[1]} is installed more than once: select every copy or none"
                )
                return

        ids = [pkg.id for pkg in current]
        done = 0
        for pkg in selected:
            version = pkg.version if ids.count(pkg.id) > 1 else None
            done += await self.winget.uninstall(pkg.id, version)

        note = _refresh_note(await self.load_installed())
        self._show_result(status_bar, "uninstalled", done, len(selected), note)

    async def load_updates(self) -> str:
        """Load packages with available updates; return the error shown, if any."""
        return await self._load(
            self.updates_table,
            "#updates_status",
            "Scanning for updates...",
            self.winget.get_updates(),
            "Failed to load updates",
        )

    async def load_installed(self) -> str:
        """Load installed packages; return the error shown, if any."""
        return await self._load(
            self.installed_table,
            "#installed_status",
            "Loading installed packages...",
            self.winget.get_installed(),
            "Failed to load installed packages",
        )

    async def action_refresh(self) -> None:
        """Refresh the current tab."""
        # Get the active tab
        tabbed_content = self.query_one(TabbedContent)
        active_tab = tabbed_content.active

        if active_tab == "updates_tab":
            await self.load_updates()
        elif active_tab == "installed_tab":
            await self.load_installed()


def build_parser() -> argparse.ArgumentParser:
    """Build the command line argument parser."""
    parser = argparse.ArgumentParser(
        description="Package Manager TUI - Modern terminal interface for managing packages"
    )
    parser.add_argument("-U", "--update", action="store_true", help="Check for and install updates")
    parser.add_argument(
        "-v", "-V", "--version", action="version", version=f"Package Manager TUI v{VERSION}"
    )
    return parser


def main() -> None:
    """Main entry point with argument parsing."""
    args = build_parser().parse_args()
    Updater.remove_old_executable()

    if args.update:
        # Run updater
        sys.exit(0 if asyncio.run(Updater.perform_update()) else 1)

    # Run the TUI application
    app = PackageManagerTUI()
    app.run()


if __name__ == "__main__":
    main()
