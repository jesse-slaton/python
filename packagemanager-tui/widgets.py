"""Custom widgets for the Package Manager TUI."""

from typing import Any, ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.geometry import Size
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
    Switch,
    TabbedContent,
    TabPane,
)

from glyphs import status_mark
from package_manager import Package, PackageSource

# Cell marks are rich Text, not str: Textual parses a str cell as markup, and a
# bracketed word such as "[x]" would be swallowed as a (nonexistent) style tag.
CHECKED = Text("[x]")
UNCHECKED = Text("[ ]")
UNAVAILABLE = Text("[-]")  # shortened ID: winget could not find the package by it

NARROWEST = 6  # no column with text is cut to less than this
STRETCHED = ("Name", "ID")  # these columns share the space that is left over


def fit_widths(wanted: dict[str, int], available: int) -> dict[str, int]:
    """Choose the column widths for a terminal.

    When the columns do not fit, the widest ones are cut first, to a common width, so
    a long name cannot push the version and the source off the screen.

    Args:
        wanted: The width each column needs to show everything, by its header
        available: The cells there are for all columns together

    Returns:
        The width of each column; more than available when even the narrowest do not fit
    """
    cut = max(wanted.values())
    while cut > NARROWEST and sum(min(width, cut) for width in wanted.values()) > available:
        cut -= 1
    widths = {header: min(width, cut) for header, width in wanted.items()}
    spare = max(0, available - sum(widths.values()))
    if cut < max(wanted.values()):
        # Less than one cell for each column that was cut: the first ones get it.
        cut_columns = [header for header, width in wanted.items() if width > cut]
        for header in cut_columns[:spare]:
            widths[header] += 1
        return widths
    for index, header in enumerate(STRETCHED):
        widths[header] += (spare + index) // len(STRETCHED)
    return widths


class PackageTable(DataTable):
    """Data table for displaying packages with checkbox selection."""

    DEFAULT_CSS = """
    PackageTable {
        scrollbar-gutter: stable;
    }
    """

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
        # The width each column needs to show everything, by its header
        self.wanted = {header: cell_len(header) for header in self._cells(Package("", "", ""))}
        self.cursor_type = "row"

    def on_mount(self) -> None:
        """Set up the table when mounted."""
        for header, width in self._widths().items():
            self.add_column(header, width=width, key="checkbox" if header == "Sel" else header)

    def on_resize(self, _: events.Resize) -> None:
        """Fit the columns to the new width."""
        self._fit()

    def _cells(self, package: Package) -> dict[str, str]:
        """Return the texts of a package's row by column header."""
        cells = {"Name": package.name, "ID": package.id, "Version": package.version}
        if self.show_updates:
            cells["Available"] = package.available_version or ""
        return cells | {"Source": package.shown_source}

    def _widths(self) -> dict[str, int]:
        """Return the column widths that suit the packages and the terminal."""
        # Every column has padding on both sides, the one with the check boxes too.
        padding = 2 * self.cell_padding * (len(self.wanted) + 1)
        available = self.scrollable_content_region.width - padding - CHECKED.cell_len
        return {"Sel": CHECKED.cell_len, **fit_widths(self.wanted, available)}

    def _fit(self) -> None:
        """Change the column widths in place: the rows, the cursor and the scrolling stay."""
        widths = list(self._widths().values())
        columns = self.ordered_columns
        if widths == [column.width for column in columns]:
            return
        for column, width in zip(columns, widths, strict=True):
            column.width = width
        total = sum(column.get_render_width(self) for column in columns)
        self.virtual_size = Size(total, self.virtual_size.height)

    def load_packages(self, packages: list[Package]) -> None:
        """Load packages into the table.

        Args:
            packages: List of packages to display
        """
        self.packages = []
        self.selected_rows.clear()
        self.clear()
        self.wanted = {header: cell_len(header) for header in self._cells(Package("", "", ""))}
        self.add_packages(packages)

    def add_packages(self, packages: list[Package]) -> None:
        """Add packages below the others; the cursor and the selection stay.

        Args:
            packages: More packages to display
        """
        for package in packages:
            cells = self._cells(package)
            for header, text in cells.items():
                self.wanted[header] = max(self.wanted[header], cell_len(text))
            self.add_row(
                UNAVAILABLE if package.id_is_shortened else UNCHECKED,
                # Text, not str: as markup, "[beta]" in a name disappears and "[/x]" is an error.
                *(Text(text, no_wrap=True, overflow="ellipsis") for text in cells.values()),
                key=str(len(self.packages)),
            )
            self.packages.append(package)
        self._fit()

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

    def remove_source(self, source: PackageSource) -> bool:
        """Remove a source's packages; the others stay selected.

        Args:
            source: The source to remove

        Returns:
            True if there were any
        """
        kept = [package for package in self.packages if package.manager is not source]
        if len(kept) == len(self.packages):
            return False
        selected = {id(package) for package in self.get_selected_packages()}
        self.load_packages(kept)
        for index, package in enumerate(kept):
            if id(package) in selected:
                self._select(index, True)
        return True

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
    """The scrolling content of the Settings tab.

    Up and down go from switch to switch and scroll at the ends; left and right switch
    tabs here too.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("up", "move(-1)", "Previous setting", show=False),
        Binding("down", "move(1)", "Next setting", show=False),
        Binding("left", "app.show_tab(-1)", "Previous tab", show=False),
        Binding("right", "app.show_tab(1)", "Next tab", show=False),
    ]

    def action_move(self, step: int) -> None:
        """Focus the switch above or below, or scroll when there is none.

        Args:
            step: 1 to go down, -1 to go up
        """
        switches = list(self.query(Switch))
        focused = self.screen.focused
        index = switches.index(focused) + step if isinstance(focused, Switch) else -1
        if 0 <= index < len(switches):
            # Not focus(), which waits: the next key would still change the old switch.
            self.screen.set_focus(switches[index])
        else:
            self.scroll_relative(y=step)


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
        self.ready = False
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

    def set_ready(self, count: int = 0, note: str = "") -> None:
        """Set status to ready state.

        Args:
            count: Number of packages
            note: More to tell
        """
        self.update_status(f"Ready ({note})" if note else "Ready", count)
        self.ready = True  # nothing better to show than the count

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
