"""Custom widgets for the Package Manager TUI."""

from typing import Any, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Input,
    Label,
    LoadingIndicator,
    ProgressBar,
    Static,
    TabbedContent,
    TabPane,
)

from glyphs import status_mark
from package_manager import Package

# Cell marks are rich Text, not str: Textual parses a str cell as markup, and a
# bracketed word such as "[x]" would be swallowed as a (nonexistent) style tag.
CHECKED = Text("[x]")
UNCHECKED = Text("[ ]")
UNAVAILABLE = Text("[-]")  # shortened ID: winget could not find the package by it


class PackageTable(DataTable):
    """Data table for displaying packages with checkbox selection."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("space", "toggle_selection", "Toggle Selection"),
        ("ctrl+a", "select_all", "Select All"),
        ("ctrl+d", "deselect_all", "Deselect All"),
        # Not DataTable's RowSelected message: a mouse click sends that too.
        ("enter", "app.apply", "Apply"),
        # A row cursor has no use for these, so they switch tabs as they do elsewhere.
        Binding("left", "app.show_tab(-1)", "Previous tab", show=False),
        Binding("right", "app.show_tab(1)", "Next tab", show=False),
    ]

    def __init__(self, show_updates: bool = False, *args: Any, **kwargs: Any) -> None:
        """Initialize the package table.

        Args:
            show_updates: Whether to show the Available column for updates
        """
        super().__init__(*args, **kwargs)
        self.show_updates = show_updates
        self.selected_rows: set[int] = set()  # indexes in packages; an ID can repeat
        self.packages: list[Package] = []
        self.cursor_type = "row"

    def on_mount(self) -> None:
        """Set up the table when mounted."""
        self.add_column("Sel", width=3, key="checkbox")
        self.add_column("Name", width=30, key="name")
        self.add_column("ID", width=25, key="id")
        self.add_column("Version", width=12, key="version")

        if self.show_updates:
            self.add_column("Available", width=12, key="available")

        self.add_column("Source", width=10, key="source")

    def load_packages(self, packages: list[Package]) -> None:
        """Load packages into the table.

        Args:
            packages: List of packages to display
        """
        self.packages = packages
        self.clear()
        self.selected_rows.clear()

        for index, pkg in enumerate(packages):
            checkbox = UNAVAILABLE if pkg.id_is_shortened else UNCHECKED
            texts = [pkg.name, pkg.id, pkg.version]

            if self.show_updates:
                texts.append(pkg.available_version or "")

            texts.append(pkg.source)

            # Text, not str: as markup, "[beta]" in a name disappears and "[/x]" is an error.
            self.add_row(checkbox, *map(Text, texts), key=str(index))

    def _select(self, index: int, selected: bool) -> None:
        """Select or deselect a row; a package with a shortened ID stays unselected."""
        if self.packages[index].id_is_shortened:
            return
        (self.selected_rows.add if selected else self.selected_rows.discard)(index)
        self.update_cell(str(index), "checkbox", CHECKED if selected else UNCHECKED)

    def action_toggle_selection(self) -> None:
        """Toggle selection of the current row."""
        if self.cursor_row is None or self.cursor_row >= len(self.packages):
            return

        self._select(self.cursor_row, self.cursor_row not in self.selected_rows)

    def action_select_all(self) -> None:
        """Select all packages."""
        for index in range(len(self.packages)):
            self._select(index, True)

    def action_deselect_all(self) -> None:
        """Deselect all packages."""
        for index in range(len(self.packages)):
            self._select(index, False)

    def deselect(self, package: Package) -> None:
        """Deselect one package, if it is still in the table.

        Args:
            package: A package this table was given
        """
        for index, listed in enumerate(self.packages):
            if listed is package:
                self._select(index, False)

    def get_selected_packages(self) -> list[Package]:
        """Get list of selected packages.

        Returns:
            List of selected Package objects
        """
        return [self.packages[index] for index in sorted(self.selected_rows)]


class PackageTabs(TabbedContent):
    """The tabs of the application, which only change when something sets the active one."""

    def on_tab_pane_focused(self, event: TabPane.Focused) -> None:
        """Do not go back to the tab of a widget that had the focus.

        Textual activates it, but the message comes late: with quick keys the user has
        left that tab, and the next key would act on the wrong list.

        Args:
            event: Tells that a widget in a tab got the focus
        """
        event.prevent_default()
        event.stop()


class SettingsPane(VerticalScroll):
    """The scrolling content of the Settings tab; left and right switch tabs here too."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("left", "app.show_tab(-1)", "Previous tab", show=False),
        Binding("right", "app.show_tab(1)", "Next tab", show=False),
    ]


class SearchBox(Container):
    """Search box widget with input and button."""

    class SearchSubmitted(Message):
        """Message sent when search is submitted."""

        def __init__(self, query: str) -> None:
            """Initialize search submitted message.

            Args:
                query: The search query string
            """
            super().__init__()
            self.query = query

    def compose(self) -> ComposeResult:
        """Compose the search box widgets."""
        yield Label("Search:")
        yield Input(placeholder="Enter package name...", id="search_input")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Handle search input submission.

        Args:
            event: Input submission event
        """
        self.post_message(self.SearchSubmitted(event.value))


class StatusBar(Horizontal):
    """Status bar showing operation status and counts, animated while something runs."""

    DEFAULT_CSS = """
    StatusBar {
        height: auto;
        max-height: 3;
    }

    StatusBar LoadingIndicator {
        width: 10;
        height: 1;
        color: $text;
    }

    StatusBar ProgressBar, StatusBar Bar {
        width: 20;
    }

    StatusBar ProgressBar {
        margin-right: 1;
    }

    StatusBar Static {
        width: 1fr;
        height: auto;
    }
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the status bar."""
        super().__init__(*args, **kwargs)
        self.status_text = "Ready"
        self.count = 0
        self.spinner = LoadingIndicator()
        self.progress = ProgressBar(show_percentage=False, show_eta=False)
        self.label = Static(self.status_text)
        self._show(self.status_text)

    def compose(self) -> ComposeResult:
        """Compose the parts of the status bar."""
        yield self.spinner
        yield self.progress
        yield self.label

    def _show(self, status: str, busy: bool = False, total: int | None = None) -> None:
        """Show a text, with the spinner when busy and the progress bar when there is a total."""
        self.status_text = status
        self.spinner.display = busy
        self.progress.display = busy and total is not None
        # Text, not str: Textual parses a str as markup and would drop "[OK]".
        self.label.update(Text(status))

    def update_status(self, status: str, count: int = 0) -> None:
        """Update the status bar.

        Args:
            status: Status message to display
            count: Count to display (e.g., number of packages)
        """
        self.count = count
        self._show(f"{status} | {count} packages" if count > 0 else status)

    def show_loading(
        self, message: str = "Loading...", done: int = 0, total: int | None = None
    ) -> None:
        """Set status to loading state.

        Args:
            message: Loading message to display
            done: How many steps are finished
            total: How many steps there are; None shows no progress bar
        """
        self._show(f"{status_mark('wait')} {message}", busy=True, total=total)
        if total is not None:
            self.progress.update(total=total, progress=done)

    def set_ready(self, count: int = 0) -> None:
        """Set status to ready state.

        Args:
            count: Number of packages
        """
        self.update_status("Ready", count)

    def set_error(self, message: str) -> None:
        """Set status to error state.

        Args:
            message: Error message to display
        """
        self._show(f"{status_mark('fail')} {message}")

    def set_success(self, message: str) -> None:
        """Set status to success state.

        Args:
            message: Success message to display
        """
        self._show(f"{status_mark('ok')} {message}")


class ChoiceScreen(ModalScreen[str]):
    """A question over the application, answered with a button.

    The first choice is the harmless one: it has the focus, so pressing a key twice
    or holding it down cannot pick another one.
    """

    # The buttons stand side by side only where three of them fit.
    HORIZONTAL_BREAKPOINTS = [(0, "-stacked"), (80, "-side-by-side")]  # noqa: RUF012

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "decline", "Cancel"),
        Binding("up", "scroll_details(-1)", "Scroll up", show=False),
        Binding("down", "scroll_details(1)", "Scroll down", show=False),
        Binding("pageup", "scroll_details(-8)", "Scroll up", show=False),
        Binding("pagedown", "scroll_details(8)", "Scroll down", show=False),
    ]

    DEFAULT_CSS = """
    ChoiceScreen {
        align: center middle;
    }

    ChoiceScreen > Vertical {
        width: 76;
        max-width: 95%;
        height: auto;
        max-height: 95%;
        overflow-y: auto;
        padding: 1 2;
        background: $panel;
        border: solid $primary;
    }

    ChoiceScreen .details {
        height: auto;
        max-height: 40vh;
    }

    ChoiceScreen Horizontal {
        height: auto;
        margin-top: 1;
        align: center middle;
    }

    ChoiceScreen.-stacked Horizontal {
        layout: vertical;
    }

    ChoiceScreen.-stacked Button {
        width: 100%;
    }
    """

    def __init__(self, question: str, choices: dict[str, str], details: str = "") -> None:
        """Initialize the question.

        Args:
            question: What to ask, as plain text
            choices: The answers as {value: button label}, the harmless one first
            details: A longer text, which scrolls between the question and the answers
        """
        super().__init__()
        self.question = question
        self.choices = choices
        self.details = details
        self.answered = False

    def compose(self) -> ComposeResult:
        """Compose the question and its buttons."""
        with Vertical():
            yield Static(Text(self.question))
            if self.details:
                # No focus, which belongs to the harmless answer: the keys below scroll it.
                with VerticalScroll(classes="details", can_focus=False):
                    yield Static(Text(self.details))
            with Horizontal():
                for value, label in self.choices.items():
                    yield Button(label, id=value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Answer with the pressed button.

        Args:
            event: Button pressed event
        """
        event.stop()
        self._answer(event.button.id)

    def action_decline(self) -> None:
        """Answer with the first, harmless choice."""
        self._answer(next(iter(self.choices)))

    def action_scroll_details(self, lines: int) -> None:
        """Scroll the longer text.

        Args:
            lines: How far to go down; negative goes up
        """
        for details in self.query(".details"):
            details.scroll_relative(y=lines, animate=False)

    def _answer(self, choice: str | None) -> None:
        """Close with an answer; a second one, from a key pressed twice, is too late."""
        if not self.answered:
            self.answered = True
            self.dismiss(choice)
