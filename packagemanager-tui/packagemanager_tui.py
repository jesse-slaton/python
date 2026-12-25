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
from textual.app import App, ComposeResult, SystemCommand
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
    Switch,
    TabbedContent,
    TabPane,
    Tabs,
)
from textual.worker import Worker

import settings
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
    "settings": "#source_winget",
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
    }

    .setting_row Label {
        padding: 1;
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
        # The same, as what can be cancelled
        self.requests: dict[str, dict[PackageSource, asyncio.Task[None]]] = {t: {} for t in TABS}
        # The sources that have answered or failed since each tab's list was emptied
        self.asked: dict[str, set[PackageSource]] = {tab: set() for tab in TABS}
        # What kept each tab's list from being complete
        self.problems: dict[str, dict[PackageSource, str]] = {tab: {} for tab in TABS}
        # For each tab that was listed: how a failure is introduced, and what to add for a source
        self.listings: dict[str, tuple[str, dict[PackageSource, str]]] = {}
        # The sources turned off since the last action began. It leaves them alone, also when
        # they are on again
        self.turned_off: set[PackageSource] = set()
        self.checks: dict[PackageSource, asyncio.Task[list[Package]]] = {}  # of an uninstallation
        # Tabs whose status shows an action or its result: a listing does not replace it
        self.quiet: set[str] = set()
        self.settings_file = settings.settings_path()
        problems: dict[str, list[str]] = {}  # what cannot be read or used, and the effects
        try:
            self.enabled = settings.load_sources(self.settings_file)
        except settings.SettingsError as e:
            self.enabled = set(PackageSource)
            problems.setdefault(str(e), []).append("every source is on")
        self.light = False
        try:
            self.light = settings.load_theme(self.settings_file) == "light"
        except settings.SettingsError as e:
            problems.setdefault(str(e), []).append("the theme is dark")
        text = "; ".join(f"{' and '.join(effects)}: {e}" for e, effects in problems.items())
        self.settings_error = text[:1].upper() + text[1:]

    def get_default_screen(self) -> Screen[None]:
        """Create the main screen, with the shortcuts that dialogs must not have."""
        return MainScreen(id="_default")

    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        """List what the command palette offers.

        Not Textual's own choice of a theme: it would leave the switch for the theme wrong,
        and save nothing.
        """
        for command in super().get_system_commands(screen):
            if command.callback != self.action_change_theme:
                yield command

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
            yield Label("Package sources (Space turns one on or off):")
            for source in MANAGERS:
                with Horizontal(classes="setting_row"):
                    yield Switch(source in self.enabled, id=f"source_{source.name.lower()}")
                    yield Label(source.value)
            yield Label("Display:")
            with Horizontal(classes="setting_row"):
                yield Switch(self.light, id="light_theme")
                yield Label("Light theme")
            yield StatusBar(id="settings_status")
            info = (
                f"Version: {VERSION}\n"
                f"Settings file: {self.settings_file}\n"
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
                "  -v, -V, --version - Show version information"
            )
            # Text, not str: a path can have brackets, which Textual reads as markup.
            yield Static(Text(info), classes="info_panel")

    def on_mount(self) -> None:
        """Handle application mount - load initial data."""
        # The keys that switch tabs work everywhere, so the tab bar does not need the
        # focus, and a click on it leaves the list ready for the next key.
        self.query_one(Tabs).can_focus = False
        self.action_focus_list()
        self._show_theme()
        if self.settings_error:
            self.query_one("#settings_status", StatusBar).set_error(self.settings_error)
            self.notify(self.settings_error, severity="error", timeout=15, markup=False)
        self.start_listing("updates", self.load_updates)

    def on_switch_changed(self, event: Switch.Changed) -> None:
        """Change a setting and save it.

        Args:
            event: Switch changed event
        """
        if event.switch.id == "light_theme":
            if event.value != self.light:
                self.light = event.value
                self._show_theme()
                theme = "light" if self.light else "dark"
                self._save(
                    lambda: settings.save_theme(self.settings_file, theme), f"the theme is {theme}"
                )
            return
        source = next(s for s in MANAGERS if f"source_{s.name.lower()}" == event.switch.id)
        if event.value == (source in self.enabled):
            return  # the switch shows its first value
        self.enabled ^= {source}
        if not event.value:
            self._drop(source)
        for tab in self.listings:
            self._show_listing(tab)
        effect = "on: refresh a list to see its packages" if event.value else "off"
        self._save(
            lambda: settings.save_sources(self.settings_file, {source: event.value}),
            f"{source.value} is {effect}",
        )

    def _show_theme(self) -> None:
        """Use the colors of the chosen theme."""
        self.theme = settings.THEMES["light" if self.light else "dark"]

    def _save(self, save: Callable[[], None], what: str) -> None:
        """Save a setting that is already in use, and show how that went."""
        status_bar = self.query_one("#settings_status", StatusBar)
        try:
            save()
        except settings.SettingsError as e:
            status_bar.set_error(f"Only changed until you quit: {e!s}")
        else:
            status_bar.set_success(f"Saved, {what}")

    def _drop(self, source: PackageSource) -> None:
        """Take a source out of every list and out of the running action.

        A list that still waits for the source is complete without it.
        """
        self.turned_off.add(source)
        if check := self.checks.get(source):
            check.cancel()
        for tab, waiting in self.loading.items():
            waiting.discard(source)
            self.asked[tab].discard(source)
            self.problems[tab].pop(source, None)
            if request := self.requests[tab].pop(source, None):
                request.cancel()
            for table in self.query(TABS[tab]).results(PackageTable):
                table.remove_source(source)

    def _is_left_out(self, source: PackageSource) -> bool:
        """Check whether the running action must leave a source alone."""
        return source in self.turned_off or source not in self.enabled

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
            self.turned_off.clear()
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
        late = {
            source: f"{source.value}: turned on after the last scan"
            for source in MANAGERS
            if source in self.enabled and source not in self.asked[tab]
        }
        problems = "; ".join((self.problems[tab] | late).values())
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
        sources, notes = list(MANAGERS), {}
        if len(query.strip()) < GALLERY_LETTERS:
            gallery = PackageSource.PSGALLERY
            sources.remove(gallery)
            notes[gallery] = f"the {gallery.value} needs {GALLERY_LETTERS} letters or more"
        await self._load(
            "discover",
            (f"Searching for '{query}'...", "Search failed"),
            lambda manager: manager.search(query),
            sources,
            notes,
        )

    async def _check_installed(
        self, sources: Collection[PackageSource]
    ) -> tuple[list[Package], str]:
        """Ask sources what is installed, and wait for all that are not turned off meanwhile.

        Returns:
            The packages of the sources that answered, and what the others reported
        """
        self.checks = {
            source: asyncio.create_task(MANAGERS[source].get_installed())
            for source in sources
            if not self._is_left_out(source)  # it can be turned off before this starts
        }
        results = await asyncio.gather(*self.checks.values(), return_exceptions=True)
        packages: list[Package] = []
        errors = []
        for source, result in zip(self.checks, results, strict=True):
            if self._is_left_out(source):
                continue
            if isinstance(result, BaseException):
                errors.append(f"{source.value}: {result!s}")
            else:
                packages += result
        return packages, "; ".join(errors)

    def _show_listing(self, tab: str) -> None:
        """Show how a tab's list stands: what it waits for, what failed, or how much it has.

        The progress or the result of an action says more than that, so it stays.
        """
        if tab in self.quiet:
            return
        failed, notes = self.listings[tab]
        status_bar = self.query_one(f"#{tab}_status", StatusBar)
        count = len(self.query_one(TABS[tab], PackageTable).packages)
        problems = "; ".join(self.problems[tab].values())
        if waiting := [source.value for source in MANAGERS if source in self.loading[tab]]:
            status_bar.show_loading(f"{count} package(s), waiting for {' and '.join(waiting)}...")
        elif not self.enabled:
            status_bar.set_error(f"{failed}: every source is off, turn one on in the Settings tab")
        elif problems:
            listed = f" ({count} package(s) listed)" if count else ""
            status_bar.set_error(f"{failed}: {problems}{listed}")
        else:
            shown = (text for source, text in notes.items() if source in self.enabled)
            status_bar.set_ready(count, "; ".join(shown))

    async def _load(
        self,
        tab: str,
        texts: tuple[str, str],
        listing: Callable[[Manager], Awaitable[list[Package]]],
        sources: Collection[PackageSource] = tuple(MANAGERS),
        notes: dict[PackageSource, str] | None = None,
    ) -> None:
        """Fill a tab's table with what the sources list, each as soon as it answers.

        The table is emptied first: actions must not use rows from an older list.

        Args:
            tab: The tab whose table and status bar are used
            texts: The status while loading, and what a failure is introduced with
            listing: Gets the packages of one source
            sources: The sources to ask
            notes: What to add for a source when all is done
        """
        table = self.query_one(TABS[tab], PackageTable)
        status_bar = self.query_one(f"#{tab}_status", StatusBar)
        sources = [source for source in sources if source in self.enabled]
        waiting = self.loading[tab] = set(sources)
        table.load_packages([])
        self.asked[tab] = set()
        # The same dictionary: a source that is turned off is taken out of it.
        errors: dict[PackageSource, str] = {}
        self.problems[tab] = errors
        self.listings[tab] = texts[1], notes or {}
        if not self.enabled:
            self._show_listing(tab)
            return
        if tab in self.quiet:
            status_bar.spinner.display = True  # next to the result of the action
        else:
            status_bar.show_loading(texts[0])

        async def ask(source: PackageSource) -> None:
            try:
                packages = await listing(MANAGERS[source])
            except Exception as e:
                packages = getattr(e, "packages", [])
                errors[source] = f"{source.value}: {e!s}"
            requests.pop(source)
            waiting.discard(source)
            self.asked[tab].add(source)
            table.add_packages(packages)
            self._show_listing(tab)

        requests = {source: asyncio.create_task(ask(source)) for source in sources}
        self.requests[tab] = requests
        # A source that is turned off meanwhile has its request cancelled. The others go on.
        for result in await asyncio.gather(*requests.values(), return_exceptions=True):
            if isinstance(result, Exception):
                raise result
        if tab in self.quiet:
            status_bar.spinner.display = self._is_changing(tab)
            for error in errors.values():
                self.notify(error, title=texts[1], severity="error", timeout=15, markup=False)
        self._show_listing(tab)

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
        """Change packages one after the other, show the result, and refresh the lists.

        The refresh is not part of the action: a source that is slow to list its packages
        does not hold back the next action on another one.

        Args:
            tab: The tab whose status bar shows the progress
            words: What is done, during and after: ("Updating", "updated")
            packages: The packages to change
            change: Changes one package and tells whether that worked
            note: More to tell with the result
        """
        status_bar = self.query_one(f"#{tab}_status", StatusBar)
        total = len(packages)
        tried = done = skipped = 0
        failures: list[str] = []
        copies: list[str] = []
        self.details = []
        for package in packages:
            if self.leaving:
                break
            if self._is_left_out(package.manager):
                skipped += 1
                continue
            position = tried + skipped
            status_bar.show_loading(
                f"{words[0]} package {position + 1} of {total}: {package.id}", position, total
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

        if copies:
            note += f". {self._shorten(copies, 'Installed for the current user', 'warning')}"
        error = f": {self._shorten(failures, f'Not {words[1]}', 'error')}" if failures else ""
        if skipped:
            note = f", {skipped} skipped because the source was turned off{note}"
        worked, text = self._describe(words[1], (done, tried, total - skipped), error, note)
        if worked:
            status_bar.set_success(f"Successfully {text}")
        else:
            status_bar.set_error(text[0].upper() + text[1:])
        if not self.leaving:
            self._refresh_after(tab, tried > 0)

    def _refresh_after(self, tab: str, tried: bool) -> None:
        """List again what an action can have changed: its own tab and the other listed ones.

        Search results stay: they do not tell what is installed.

        Args:
            tab: The tab of the action, whose status keeps showing the result
            tried: Whether the action tried to change a package, so the other tabs can be wrong
        """
        listings = {"updates": self.load_updates, "installed": self.load_installed}
        if own := listings.pop(tab, None):
            self._run_listing(tab, own)
        for name, listing in listings.items():
            if tried and name in self.listings:  # a tab that was never filled waits for the user
                self.quiet.discard(name)
                self._run_listing(name, listing)

    @staticmethod
    def _describe(
        action: str, counts: tuple[int, int, int], error: str, note: str
    ) -> tuple[bool, str]:
        """Say how an action ended.

        Args:
            action: What was done, as in "updated"
            counts: How many packages it worked for, was tried for and was meant for
            error: What failed
            note: More to tell

        Returns:
            Whether it worked for all of them, and the text
        """
        done, tried, total = counts
        if not total:
            return False, f"Nothing {action}{note}"
        if not tried:
            return False, f"Nothing {action}, stopped before the {total} package(s){note}"
        if tried < total:
            stopped = f", stopped before the other {total - tried}"
            return False, f"{action} {done}/{tried} package(s){stopped}{error}{note}"
        if done < total:
            return (
                False,
                f"{action} {done}/{total} package(s), some failed{error}{note}",
            )
        return True, f"{action} {done} package(s){note}"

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
        current, error = await self._check_installed({pkg.manager for pkg in selected})
        if error:
            status_bar.set_error(f"Nothing uninstalled, could not list the packages: {error}")
            return

        def identify(pkg: Package) -> tuple[str, str, str, str, PackageSource]:
            repository = pkg.source if pkg.manager is PackageSource.PSGALLERY else ""
            return pkg.id, pkg.version, pkg.scope, repository, pkg.manager

        installed = [identify(pkg) for pkg in current]
        chosen = [identify(pkg) for pkg in selected if not self._is_left_out(pkg.manager)]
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
