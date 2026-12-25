#!/usr/bin/env python3
"""
Package Manager TUI - Modern terminal interface for managing packages.

Built with Textual framework for async operations and rich UI.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    Static,
    TabbedContent,
    TabPane,
    Tabs,
)
from textual.worker import Worker

from package_manager import Package, WingetManager
from updater import Updater
from version import VERSION
from widgets import ChoiceScreen, PackageTable, PackageTabs, SearchBox, SettingsPane, StatusBar

NOTHING_SELECTED = "Nothing selected: press Space on a package first."
SHOWN_FAILURES = 3  # how many failed packages the status names; a notification has them all
STOP_LIMIT = 10.0  # seconds that "Quit now" waits for winget to stop
REFRESH_FAILED = "; the list could not be refreshed: "

# Worker groups. Everything winget does runs in a worker, so the screen stays usable.
ACTIONS = "actions"
QUITTING = "quitting"
LISTINGS = "listings:"  # followed by the tab, "discover" for example

# Each tab, in order, and the widget that gets the focus there.
TABS = {
    "discover": "#discover_table",
    "updates": "#updates_table",
    "installed": "#installed_table",
    "settings": "#settings_pane",
}


def _refresh_note(error: str) -> str:
    """Turn an error from refreshing a list into an addition to an action's result."""
    return f"{REFRESH_FAILED}{error}" if error else ""


class MainScreen(Screen[None]):
    """The screen with the tabs.

    Its keys are bound here and not on the application, so that dialogs keep Textual's
    own: Tab moves between a dialog's buttons and Escape closes it. The focused widget
    comes first, so left and right move the cursor in the search box.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("tab,right", "app.show_tab(1)", "Next tab", show=False),
        Binding("shift+tab,left", "app.show_tab(-1)", "Previous tab", show=False),
        Binding("f6", "app.focus_next", "Focus next", show=False),
        Binding("shift+f6", "app.focus_previous", "Focus previous", show=False),
        Binding("down", "app.focus_list", "Go to the list", show=False),
        Binding("escape", "app.escape", "Quit", show=False),
        # Priority: handled before the next letter is sent to the widget with the focus.
        # It also overtakes keys pressed just before it, which is harmless here: an Enter
        # then starts the search again. With priority for Tab, it would act on another tab.
        Binding("ctrl+f", "app.find", "Search", priority=True),
    ]

    def _reset_focus(self, widget: Widget, avoiding: list[Widget] | None = None) -> None:
        """Take the focus from a widget that was hidden, unless it is back already.

        Textual tells a widget later that it was hidden. When a key has shown its tab again
        by then, the focus would jump to another widget: from the search box to the Install
        button, where Enter installs. There is no public way to prevent that.
        """
        shown = all(node.display for node in widget.ancestors_with_self)
        if avoiding or not (shown and widget.focusable):
            super()._reset_focus(widget, avoiding)


class PackageManagerTUI(App):
    """Main TUI application for package management."""

    CSS = """
    Screen {
        background: $surface;
    }

    #search_box {
        layout: horizontal;
        height: 3;
        background: $panel;
    }

    #search_box Label {
        padding: 1;
    }

    #search_input {
        width: 1fr;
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
        self.leaving = False  # quit as soon as the package being changed is done
        self.failures: list[str] = []  # of the last action, one for each package
        self.last_search = ""

    def get_default_screen(self) -> Screen[None]:
        """Create the main screen, with the shortcuts that dialogs must not have."""
        return MainScreen(id="_default")

    def compose(self) -> ComposeResult:
        """Create child widgets."""
        yield Header()
        with PackageTabs():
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
                "Packages with available updates. Space selects, Ctrl+A selects all, "
                "Enter updates the selected ones.",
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
                "Installed packages. Space selects, Enter uninstalls the selected ones "
                "after a question.",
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
        with SettingsPane(classes="settings_container", id="settings_pane"):
            yield Label("Package Manager TUI Settings", classes="setting_row")
            yield Static(
                f"Version: {VERSION}\n"
                "Package Sources: winget\n"
                "Author: Jesse Slaton\n\n"
                "Keyboard Shortcuts:\n"
                "  Tab, Shift+Tab, Left, Right - Switch tabs\n"
                "  F6, Shift+F6 - Move between the list, the buttons and the search box\n"
                "  Up, Down - Move in the list; Down also goes to the list\n"
                "  Space - Toggle package selection ([-]: winget shortened the ID, not selectable)\n"
                "  Ctrl+A - Select all packages\n"
                "  Ctrl+D - Deselect all packages\n"
                "  Enter - Install, update or uninstall the selected packages\n"
                "  Ctrl+F - Search on the Discover tab\n"
                "  Ctrl+R - Refresh current tab\n"
                "  Q, Esc - Quit application (Esc in the search box: go to the list)\n\n"
                "Command Line Options:\n"
                "  -U, --update - Check for and install updates\n"
                "  -v, -V, --version - Show version information",
                classes="info_panel",
            )

    def on_mount(self) -> None:
        """Handle application mount - load initial data."""
        # The keys that switch tabs work everywhere, so the tab bar does not need the
        # focus, and a click on it leaves the list ready for the next key.
        self.query_one(Tabs).can_focus = False
        self.action_focus_list()
        self.start_listing("updates", self.load_updates)

    def on_search_box_search_submitted(self, message: SearchBox.SearchSubmitted) -> None:
        """Handle search submission.

        Args:
            message: Search submitted message containing the query
        """
        if message.query:
            self.last_search = message.query
            self.start_listing("discover", lambda: self.search(message.query))

    def _unfinished(self, group: str) -> Worker[Any] | None:
        """Return the unfinished worker of a group, if there is one."""
        return next((w for w in self.workers if w.group == group and not w.is_finished), None)

    def start_listing(self, tab: str, listing: Callable[[], Awaitable[Any]]) -> None:
        """Fill a tab's table in the background; it replaces a listing still running there.

        Args:
            tab: The tab whose table is filled
            listing: Fills the table
        """
        action = self._unfinished(ACTIONS)
        if action and action.name == tab:
            self.notify("Wait until the running action is done.", severity="warning")
            return

        async def work() -> None:
            await listing()

        # The function, not a coroutine: one that is replaced at once is never awaited.
        # The type is for mypy, which cannot tell what run_worker returns.
        _: Worker[None] = self.run_worker(work, name=tab, group=LISTINGS + tab, exclusive=True)

    def _is_free(self, tab: str) -> bool:
        """Check that no action runs and that a tab's list is complete, or say what to wait for."""
        if self._unfinished(ACTIONS):
            self.notify("Wait until the running action is done.", severity="warning")
        elif self._unfinished(LISTINGS + tab):
            self.notify("Wait until the list is loaded.", severity="warning")
        else:
            return True
        return False

    def start_action(self, tab: str, action: Callable[[], Awaitable[Any]]) -> None:
        """Change packages in the background, unless something else is in the way.

        Only one action runs at a time, and none starts on rows that are being replaced.

        Args:
            tab: The tab whose selection the action uses
            action: Changes the packages
        """

        async def work() -> None:
            await action()
            if self.leaving:
                result = [self.query_one(f"#{tab}_status", StatusBar).status_text]
                if len(self.failures) > SHOWN_FAILURES:
                    result += self.failures
                self.exit(message=Text("\n".join(result)))

        if self._is_free(tab):
            self.run_worker(work(), name=tab, group=ACTIONS)

    async def action_quit(self) -> None:
        """Quit, but not in the middle of changing a package without asking."""
        if isinstance(self.screen, ChoiceScreen):
            self.screen.action_decline()
        elif self._unfinished(QUITTING):
            self.notify("Quitting as soon as winget has stopped.")
        elif self._unfinished(ACTIONS):
            question = (
                "winget is installing, updating or removing packages. Quitting now stops "
                "it, which can leave the current package half done."
            )
            choices = {
                "stay": "Keep running",
                "finish": "Finish package, then quit",
                "now": "Quit now",
            }
            self.push_screen(ChoiceScreen(question, choices), self._leave)
        else:
            self.exit()

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        """Focus the list of a tab that was clicked.

        Args:
            event: Tells which tab was activated
        """
        # The message can be old: only the tab that is active now matters, and none does
        # when the application is closing. Ctrl+F has already moved the focus into the tab.
        if not event.pane.is_attached:
            return
        focused = event.pane.screen.focused
        if event.pane.id == event.tabbed_content.active and (
            focused is None or event.pane not in focused.ancestors
        ):
            # Not focus(), which waits: it would undo a Ctrl+F that comes in between.
            event.pane.screen.set_focus(
                event.pane.query_one(TABS[event.pane.id.removesuffix("_tab")])
            )

    def action_show_tab(self, step: int) -> None:
        """Switch to another tab and focus its list.

        Args:
            step: How many tabs to go to the right; negative goes to the left
        """
        tabbed_content = self.query_one(TabbedContent)
        tabs = list(TABS)
        index = tabs.index(tabbed_content.active.removesuffix("_tab")) + step
        tabbed_content.active = f"{tabs[index % len(tabs)]}_tab"
        self.action_focus_list()

    def action_focus_list(self) -> None:
        """Focus the list of the current tab."""
        tab = self.query_one(TabbedContent).active.removesuffix("_tab")
        # Not focus(), which waits: the next key would still go to the old list.
        self.screen.set_focus(self.query_one(TABS[tab]))

    def action_find(self) -> None:
        """Go to the search box on the Discover tab."""
        self.query_one(TabbedContent).active = "discover_tab"
        search = self.query_one("#search_input", Input)
        self.screen.set_focus(search)
        search.select_all()

    async def action_escape(self) -> None:
        """Quit, or only leave the search box when typing there."""
        if isinstance(self.focused, Input):
            self.action_focus_list()
        else:
            await self.action_quit()

    def action_apply(self) -> None:
        """Install, update or uninstall the packages selected on the current tab."""
        tab = self.query_one(TabbedContent).active.removesuffix("_tab")
        if tab == "discover":
            self.start_action(tab, self.install_selected)
        elif tab == "updates":
            self.start_action(tab, self.update_selected)
        elif tab == "installed":
            self.ask_uninstall()

    def _leave(self, choice: str | None) -> None:
        """Do what the user chose when quitting during an action; the last answer counts."""
        self.leaving = choice == "now"  # before anything else: no package may start now
        if choice == "now":
            _: Worker[None] = self.run_worker(self._stop_and_exit, group=QUITTING)
        elif choice == "finish" and not self._unfinished(ACTIONS):
            self.exit()
        elif choice == "finish":
            self.leaving = True
            self.notify("Quitting as soon as this package is done.")

    async def _stop_and_exit(self) -> None:
        """Stop the running action, wait until winget has ended, then quit.

        The application would otherwise be gone while winget still changes something.
        """
        message = None
        if action := self._unfinished(ACTIONS):
            self.notify("Stopping winget...")
            action.cancel()
            try:
                async with asyncio.timeout(STOP_LIMIT):
                    # Not action.wait(), which would hide that the time is up.
                    while self._unfinished(ACTIONS):
                        await asyncio.sleep(0.05)
            except TimeoutError:
                message = Text("winget did not stop in time and may still be running.")
        self.exit(message=message)

    async def search(self, query: str) -> str:
        """Search for packages; return the error shown, if any.

        Args:
            query: What to search for
        """
        return await self._load(
            self.discover_table,
            "#discover_status",
            f"Searching for '{query}'...",
            self.winget.search(query),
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

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle button press events.

        Args:
            event: Button pressed event
        """
        button_id = event.button.id

        if button_id == "install_button":
            self.start_action("discover", self.install_selected)
        elif button_id == "update_selected_button":
            self.start_action("updates", self.update_selected)
        elif button_id == "update_all_button":
            self.start_action("updates", self.update_all)
        elif button_id == "scan_updates_button":
            self.start_listing("updates", self.load_updates)
        elif button_id == "uninstall_button":
            self.ask_uninstall()
        elif button_id == "refresh_installed_button":
            self.start_listing("installed", self.load_installed)

    async def _apply(
        self,
        tab: str,
        words: tuple[str, str],
        packages: list[Package],
        change: Callable[[Package], Awaitable[bool]],
        note: str = "",
    ) -> None:
        """Change packages one after the other, then reload the list and show the result.

        Args:
            tab: The tab whose status bar shows the progress
            words: What is done, during and after: ("Updating", "updated")
            packages: The packages to change
            change: Changes one package and tells whether that worked
            note: More to tell with the result
        """
        reload = {"updates": self.load_updates, "installed": self.load_installed}.get(tab)
        status_bar = self.query_one(f"#{tab}_status", StatusBar)
        total = len(packages)
        tried = done = 0
        self.failures = []
        for package in packages:
            if self.leaving:
                break
            status_bar.show_loading(
                f"{words[0]} package {tried + 1} of {total}: {package.id}", tried, total
            )
            tried += 1
            try:
                changed = await change(package)
                failure = package.id
            except Exception as e:
                changed = False
                failure = f"{package.id}: {e!s}"
            done += changed
            if not changed:
                self.failures.append(failure)
            if changed and self.discover_table:
                # The search results stay, and Enter must not install a package twice.
                self.discover_table.deselect(package)

        if reload and not self.leaving:
            note += _refresh_note(await reload())
        # Last, because reloading has its own status.
        action = words[1]
        error = self._describe_failures(action)
        if not tried:
            status_bar.set_error(f"Nothing {action}, stopped before the {total} package(s)")
        elif tried < total:
            stopped = f", stopped before the other {total - tried}"
            status_bar.set_error(f"{action.capitalize()} {done}/{tried} package(s){stopped}{error}")
        elif done < total:
            status_bar.set_error(
                f"{action.capitalize()} {done}/{total} package(s), some failed{error}{note}"
            )
        elif REFRESH_FAILED in note:
            status_bar.set_error(f"{action.capitalize()} {done} package(s){note}")
        else:
            status_bar.set_success(f"Successfully {action} {done} package(s){note}")

    def _describe_failures(self, action: str) -> str:
        """Return the first failures for the status, and show all of them if there are more."""
        shown = self.failures[:SHOWN_FAILURES]
        if more := len(self.failures) - len(shown):
            shown.append(f"and {more} more")
            everything = "\n".join(self.failures)
            self.notify(
                everything, title=f"Not {action}", severity="error", timeout=60, markup=False
            )
        return f": {'; '.join(shown)}" if shown else ""

    async def install_selected(self) -> None:
        """Install selected packages from discover tab."""
        if not self.discover_table:
            return

        selected = self.discover_table.get_selected_packages()
        if not selected:
            self.notify(NOTHING_SELECTED)
            return

        await self._apply(
            "discover",
            ("Installing", "installed"),
            selected,
            lambda pkg: self.winget.install(pkg.id, pkg.source),
        )

    async def _update(self, packages: list[Package], note: str = "") -> None:
        """Update packages and scan again.

        Args:
            packages: The packages to update
            note: More to tell with the result
        """
        await self._apply(
            "updates",
            ("Updating", "updated"),
            packages,
            lambda pkg: self.winget.upgrade(pkg.id, pkg.source),
            note,
        )

    async def update_selected(self) -> None:
        """Update selected packages from updates tab."""
        if not self.updates_table:
            return

        selected = self.updates_table.get_selected_packages()
        if not selected:
            self.notify(NOTHING_SELECTED)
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

        await self._update(selected)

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

        await self._update(all_packages, note)

    def ask_uninstall(self) -> None:
        """Ask before uninstalling the selected packages; the action starts with the answer.

        Every way to uninstall goes through this question. It names all the packages.
        """
        if not self.installed_table or not self._is_free("installed"):
            return
        if isinstance(self.screen, ChoiceScreen):
            return  # the button was pressed twice
        selected = self.installed_table.get_selected_packages()
        if not selected:
            self.notify(NOTHING_SELECTED)
            return

        def answered(choice: str | None) -> None:
            if choice == "uninstall":
                self.start_action("installed", lambda: self.uninstall(selected))

        question = f"Uninstall {len(selected)} package(s)?"
        choices = {"cancel": "Cancel", "uninstall": "Uninstall"}
        names = "\n".join(f"{pkg.name} {pkg.version} ({pkg.id})" for pkg in selected)
        self.push_screen(ChoiceScreen(question, choices, names), answered)

    async def uninstall(self, selected: list[Package]) -> None:
        """Uninstall packages, if they are still installed as the list showed them.

        Args:
            selected: Packages from the installed tab
        """
        status_bar = self.query_one("#installed_status", StatusBar)
        status_bar.show_loading("Checking the installed packages...")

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
        await self._apply(
            "installed",
            ("Uninstalling", "uninstalled"),
            selected,
            lambda pkg: self.winget.uninstall(
                pkg.id, pkg.version if ids.count(pkg.id) > 1 else None
            ),
        )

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

    def action_refresh(self) -> None:
        """Refresh the current tab."""
        # Get the active tab
        tabbed_content = self.query_one(TabbedContent)
        active_tab = tabbed_content.active

        if active_tab == "discover_tab" and self.last_search:
            self.start_listing("discover", lambda: self.search(self.last_search))
        elif active_tab == "updates_tab":
            self.start_listing("updates", self.load_updates)
        elif active_tab == "installed_tab":
            self.start_listing("installed", self.load_installed)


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
