#!/usr/bin/env python3
"""
Package Manager TUI - Modern terminal interface for managing packages.

Built with Textual framework for async operations and rich UI.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable, Collection, Iterable
from typing import Any, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.notifications import SeverityLevel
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

from package_manager import Package, PackageSource, WingetManager
from powershell_gallery import PowerShellGallery
from updater import Updater
from version import VERSION
from widgets import ChoiceScreen, PackageTable, PackageTabs, SearchBox, SettingsPane, StatusBar

NOTHING_SELECTED = "Nothing selected: press Space on a package first."
SHOWN_DETAILS = 3  # how many failed packages the status names; a notification has them all
STOP_LIMIT = 10.0  # seconds that "Quit now" waits for the running command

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
# The tools behind the package sources.
Manager = type[WingetManager] | type[PowerShellGallery]
MANAGERS: dict[PackageSource, Manager] = {
    PackageSource.WINGET: WingetManager,
    PackageSource.PSGALLERY: PowerShellGallery,
}
GALLERY_LETTERS = 3  # a shorter search text finds thousands of modules, page by page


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
        self.discover_table: PackageTable | None = None
        self.updates_table: PackageTable | None = None
        self.installed_table: PackageTable | None = None
        self.leaving = False  # quit as soon as the package being changed is done
        self.details: list[str] = []  # of the last action, what its status had to shorten
        self.last_search = ""
        # The sources that each tab's list still waits for
        self.loading: dict[str, set[PackageSource]] = {tab: set() for tab in TABS}
        # What kept each tab's list from being complete
        self.problems: dict[str, list[str]] = {tab: [] for tab in TABS}
        # Tabs whose status shows an action or its result: a listing does not replace it
        self.quiet: set[str] = set()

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
                f"Package Sources: {', '.join(source.value for source in MANAGERS)}\n"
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
        if self._is_changing(tab):
            self.notify("Wait until the running action is done.", severity="warning")
            return
        self.quiet.discard(tab)
        self._run_listing(tab, listing)

    def _is_changing(self, tab: str) -> bool:
        """Check whether an action runs that was started on a tab."""
        action = self._unfinished(ACTIONS)
        return action is not None and action.name == tab

    def _run_listing(self, tab: str, listing: Callable[[], Awaitable[Any]]) -> None:
        """Start a listing in the background. From here on, no action can use the old rows."""

        async def work() -> None:
            await listing()

        self.loading[tab] = set(MANAGERS)
        # The function, not a coroutine: one that is replaced at once is never awaited.
        # The type is for mypy, which cannot tell what run_worker returns.
        _: Worker[None] = self.run_worker(work, name=tab, group=LISTINGS + tab, exclusive=True)

    def _is_ready(self, tab: str, packages: list[Package]) -> bool:
        """Check that packages of a tab can be changed now, or say why not.

        A source that has answered can be used while the tab still waits for another one.
        """
        waiting = self.loading[tab]
        if self._unfinished(ACTIONS):
            self.notify("Wait until the running action is done.", severity="warning")
        elif waiting and (not packages or waiting & {pkg.manager for pkg in packages}):
            self.notify("Wait until the list is loaded.", severity="warning")
        elif not packages:
            self.notify("Nothing selected: press Space on a package first.")
        else:
            return True
        return False

    def start_action(
        self, tab: str, packages: list[Package], action: Callable[[list[Package]], Awaitable[Any]]
    ) -> None:
        """Change packages in the background, unless something else is in the way.

        Only one action runs at a time, and none starts on a list that is not complete.

        Args:
            tab: The tab that shows the packages
            packages: The packages to change
            action: Changes the packages
        """

        async def work() -> None:
            await action(packages)
            if self.leaving:
                result = [self.query_one(f"#{tab}_status", StatusBar).status_text]
                self.exit(message=Text("\n".join(result + self.details)))

        if self._is_ready(tab, packages):
            self.quiet.add(tab)
            self.run_worker(work(), name=tab, group=ACTIONS)

    async def action_quit(self) -> None:
        """Quit, but not in the middle of changing a package without asking."""
        if isinstance(self.screen, ChoiceScreen):
            self.screen.action_decline()
        elif self._unfinished(QUITTING):
            self.notify("Quitting as soon as the running command has stopped.")
        elif self._unfinished(ACTIONS):
            question = (
                "Packages are being installed, updated or removed. Quitting now stops that, "
                "which can leave the current package half done."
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
            self.start_action(tab, self._selected(tab), self.install)
        elif tab == "updates":
            self.start_action(tab, self._selected(tab), self.update_selected)
        elif tab == "installed":
            self.ask_uninstall()

    def _selected(self, tab: str) -> list[Package]:
        """Return the packages selected on a tab."""
        return self.query_one(TABS[tab], PackageTable).get_selected_packages()

    def _update_all(self) -> None:
        """Update every package on the list, once every source has answered or failed."""
        listed = list(self.query_one(TABS["updates"], PackageTable).packages)
        if self.loading["updates"]:
            self.notify("Wait until the list is loaded.", severity="warning")
        elif listed:
            self.start_action("updates", listed, self.update_all)
        else:
            missing = self._describe_problems("updates")
            self.notify(f"Nothing to update{missing}", markup=False)

    def _describe_problems(self, tab: str) -> str:
        """Return which sources a list lacks, or only has in part, as an addition to a text."""
        problems = "; ".join(self.problems[tab])
        return f"; could not list every update: {problems}" if problems else ""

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
        """Stop the running action, wait until its command has ended, then quit.

        The application would otherwise be gone while that still changes something.
        """
        message = None
        if action := self._unfinished(ACTIONS):
            self.notify("Stopping the running command...")
            action.cancel()
            try:
                async with asyncio.timeout(STOP_LIMIT):
                    # Not action.wait(), which would hide that the time is up.
                    while self._unfinished(ACTIONS):
                        await asyncio.sleep(0.05)
            except TimeoutError:
                message = Text("winget or PowerShell did not stop in time and may still run.")
        self.exit(message=message)

    async def search(self, query: str) -> None:
        """Search for packages.

        Args:
            query: What to search for
        """
        sources, note = list(MANAGERS), ""
        if len(query.strip()) < GALLERY_LETTERS:
            sources.remove(PackageSource.PSGALLERY)
            note = f"the PowerShell Gallery needs {GALLERY_LETTERS} letters or more"
        await self._load(
            "discover",
            (f"Searching for '{query}'...", "Search failed"),
            lambda manager: manager.search(query),
            sources,
            note,
        )

    @staticmethod
    async def _list(
        sources: Iterable[PackageSource], listing: Callable[[Manager], Awaitable[list[Package]]]
    ) -> tuple[list[Package], str]:
        """Ask several sources and wait for all of them.

        Returns:
            The packages of the sources that answered, and what the others reported
        """
        sources = list(sources)
        results = await asyncio.gather(
            *(listing(MANAGERS[source]) for source in sources), return_exceptions=True
        )
        packages: list[Package] = []
        errors = []
        for source, result in zip(sources, results, strict=True):
            if isinstance(result, BaseException):
                errors.append(f"{source.value}: {result!s}")
            else:
                packages += result
        return packages, "; ".join(errors)

    async def _load(
        self,
        tab: str,
        texts: tuple[str, str],
        listing: Callable[[Manager], Awaitable[list[Package]]],
        sources: Collection[PackageSource] = tuple(MANAGERS),
        note: str = "",
    ) -> None:
        """Fill a tab's table with what the sources list, each as soon as it answers.

        The table is emptied first: actions must not use rows from an older list.

        Args:
            tab: The tab whose table and status bar are used
            texts: The status while loading, and what a failure is introduced with
            listing: Gets the packages of one source
            sources: The sources to ask
            note: More to tell when all is done
        """
        table = self.query_one(TABS[tab], PackageTable)
        status_bar = self.query_one(f"#{tab}_status", StatusBar)
        waiting = self.loading[tab] = set(sources)
        table.load_packages([])
        if tab in self.quiet:
            status_bar.spinner.display = True  # next to the result of the action
        else:
            status_bar.show_loading(texts[0])
        errors: dict[PackageSource, str] = {}

        async def ask(source: PackageSource) -> None:
            try:
                packages = await listing(MANAGERS[source])
            except Exception as e:
                packages = getattr(e, "packages", [])
                errors[source] = f"{source.value}: {e!s}"
            waiting.discard(source)
            table.add_packages(packages)
            if waiting and tab not in self.quiet:
                names = " and ".join(source.value for source in waiting)
                status_bar.show_loading(f"{len(table.packages)} package(s), waiting for {names}...")

        await asyncio.gather(*(ask(source) for source in sources))
        self.problems[tab] = list(errors.values())
        if tab in self.quiet:
            status_bar.spinner.display = self._is_changing(tab)
            for error in errors.values():
                self.notify(error, title=texts[1], severity="error", timeout=15, markup=False)
        elif errors:
            listed = f" ({len(table.packages)} package(s) listed)" if table.packages else ""
            status_bar.set_error(f"{texts[1]}: {'; '.join(errors.values())}{listed}")
        else:
            status_bar.set_ready(len(table.packages), note)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle button press events.

        Args:
            event: Button pressed event
        """
        button_id = event.button.id

        if button_id == "install_button":
            self.start_action("discover", self._selected("discover"), self.install)
        elif button_id == "update_selected_button":
            self.start_action("updates", self._selected("updates"), self.update_selected)
        elif button_id == "update_all_button":
            self._update_all()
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
        """Change packages one after the other, show the result, and refresh the list.

        The refresh is not part of the action: a source that is slow to list its packages
        does not hold back the next action on another one.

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
        failures: list[str] = []
        copies: list[str] = []
        self.details = []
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
                failures.append(failure)
            elif package.scope == "AllUsers" and package.available_version:
                copies.append(
                    f"{package.id}: installed {package.available_version} for the current user; "
                    f"the copy for all users, {package.version}, is unchanged"
                )
            if changed and self.discover_table:
                # The search results stay, and Enter must not install a package twice.
                self.discover_table.deselect(package)

        action = words[1]
        if copies:
            note += f". {self._shorten(copies, 'Installed for the current user', 'warning')}"
        error = f": {self._shorten(failures, f'Not {action}', 'error')}" if failures else ""
        if not tried:
            status_bar.set_error(f"Nothing {action}, stopped before the {total} package(s)")
        elif tried < total:
            stopped = f", stopped before the other {total - tried}"
            status_bar.set_error(
                f"{action.capitalize()} {done}/{tried} package(s){stopped}{error}{note}"
            )
        elif done < total:
            status_bar.set_error(
                f"{action.capitalize()} {done}/{total} package(s), some failed{error}{note}"
            )
        else:
            status_bar.set_success(f"Successfully {action} {done} package(s){note}")
        if reload and not self.leaving:
            self._run_listing(tab, reload)

    def _shorten(self, texts: list[str], title: str, severity: SeverityLevel) -> str:
        """Return the first texts for the status; if there are more, a notification has all."""
        shown = texts[:SHOWN_DETAILS]
        if more := len(texts) - len(shown):
            shown.append(f"and {more} more")
            self.details += texts
            everything = "\n".join(texts)
            self.notify(everything, title=title, severity=severity, timeout=60, markup=False)
        return "; ".join(shown)

    async def install(self, packages: list[Package]) -> None:
        """Install packages from the discover tab.

        Args:
            packages: The packages to install
        """
        await self._apply("discover", ("Installing", "installed"), packages, self._install)

    @staticmethod
    async def _install(package: Package) -> bool:
        """Install a package from the source that listed it."""
        if package.manager is PackageSource.PSGALLERY:
            return await PowerShellGallery.install(package.id, package.version)
        return await WingetManager.install(package.id, package.source)

    @staticmethod
    async def _upgrade(package: Package) -> bool:
        """Update a package from the source that listed it."""
        if package.manager is PackageSource.PSGALLERY:
            version = package.available_version or ""
            return await PowerShellGallery.install(package.id, version)
        return await WingetManager.upgrade(package.id, package.source)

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
            self._upgrade,
            note,
        )

    async def update_selected(self, selected: list[Package]) -> None:
        """Update packages from the updates tab.

        Args:
            selected: The packages to update
        """
        table = self.query_one(TABS["updates"], PackageTable)
        status_bar = self.query_one("#updates_status", StatusBar)
        # winget updates by ID, so it cannot be told which copy of a package is meant.
        listed = [(pkg.id, pkg.source, pkg.manager) for pkg in table.packages]
        chosen = [(pkg.id, pkg.source, pkg.manager) for pkg in selected]
        for key in chosen:
            if chosen.count(key) < listed.count(key):
                status_bar.set_error(
                    f"{key[0]} is listed more than once: select every copy or none"
                )
                return

        await self._update(selected)

    async def update_all(self, listed: list[Package]) -> None:
        """Update all packages with available updates.

        Args:
            listed: Every package on the updates tab
        """
        status_bar = self.query_one("#updates_status", StatusBar)
        all_packages = [pkg for pkg in listed if not pkg.id_is_shortened]
        skipped = len(listed) - len(all_packages)
        note = f" ({skipped} skipped: winget shortened the ID)" if skipped else ""
        note += self._describe_problems("updates")
        if not all_packages:
            status_bar.set_error(f"Nothing updated{note}")
            return

        await self._update(all_packages, note)

    def ask_uninstall(self) -> None:
        """Ask before uninstalling the selected packages; the action starts with the answer.

        Every way to uninstall goes through this question. It names all the packages.
        """
        selected = self._selected("installed")
        # The second condition: the button was pressed twice.
        if not self._is_ready("installed", selected) or isinstance(self.screen, ChoiceScreen):
            return

        def answered(choice: str | None) -> None:
            if choice == "uninstall":
                self.start_action("installed", selected, self.uninstall)

        question = f"Uninstall {len(selected)} package(s)?"
        choices = {"cancel": "Cancel", "uninstall": "Uninstall"}
        names = "\n".join(
            f"{pkg.name} {pkg.version} ({', '.join(filter(None, [pkg.id, pkg.shown_source]))})"
            for pkg in selected
        )
        self.push_screen(ChoiceScreen(question, choices, names), answered)

    async def uninstall(self, selected: list[Package]) -> None:
        """Uninstall packages, if they are still installed as the list showed them.

        Args:
            selected: The packages to uninstall
        """
        status_bar = self.query_one("#installed_status", StatusBar)
        status_bar.show_loading("Checking the installed packages...")

        # Ask the sources again: the list on screen can be old. winget can only be told
        # an ID and a version, so copies that share both (an x86 and an x64 one, say) can
        # be removed together but not one of them. A PowerShell module has a scope too, and
        # another one of the same name can have taken its place from another repository.
        sources = dict.fromkeys(pkg.manager for pkg in selected)
        current, error = await self._list(sources, lambda manager: manager.get_installed())
        if error:
            status_bar.set_error(f"Nothing uninstalled, could not list the packages: {error}")
            return

        def identify(pkg: Package) -> tuple[str, str, str, str, PackageSource]:
            repository = pkg.source if pkg.manager is PackageSource.PSGALLERY else ""
            return pkg.id, pkg.version, pkg.scope, repository, pkg.manager

        installed = [identify(pkg) for pkg in current]
        chosen = [identify(pkg) for pkg in selected]
        for key in chosen:
            if chosen.count(key) > installed.count(key):
                changed = "is no longer listed as you confirmed it: refresh the list"
                status_bar.set_error(f"{key[0]} {key[1]} {changed}")
                return
            if chosen.count(key) < installed.count(key):
                status_bar.set_error(
                    f"{key[0]} {key[1]} is installed more than once: select every copy or none"
                )
                return

        ids = [pkg.id for pkg in current if pkg.manager is PackageSource.WINGET]

        async def uninstall(package: Package) -> bool:
            if package.manager is PackageSource.PSGALLERY:
                return await PowerShellGallery.uninstall(package.id, package.version, package.scope)
            version = package.version if ids.count(package.id) > 1 else None
            return await WingetManager.uninstall(package.id, version)

        await self._apply(
            "installed",
            ("Uninstalling", "uninstalled"),
            selected,
            uninstall,
        )

    async def load_updates(self) -> None:
        """Load packages with available updates."""
        await self._load(
            "updates",
            ("Scanning for updates...", "Failed to load updates"),
            lambda manager: manager.get_updates(),
        )

    async def load_installed(self) -> None:
        """Load installed packages."""
        await self._load(
            "installed",
            ("Loading installed packages...", "Failed to load installed packages"),
            lambda manager: manager.get_installed(),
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
