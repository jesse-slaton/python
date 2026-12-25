"""The width of the package table's columns, and what a resized terminal shows."""

import asyncio

import pytest
from textual.app import App, ComposeResult

from package_manager import Package
from widgets import PackageTable, fit_widths

WANTED = {"Name": 40, "ID": 30, "Version": 7, "Source": 6}


@pytest.mark.parametrize(
    ("available", "expected"),
    [
        # Room for everything: the name and the ID share the rest.
        (90, [43, 34, 7, 6]),
        (83, [40, 30, 7, 6]),
        # The widest column is cut first, then both, and the short ones stay whole.
        (75, [32, 30, 7, 6]),
        (54, [21, 20, 7, 6]),
        (28, [8, 7, 7, 6]),
        # Too narrow for any cut to help: the table scrolls.
        (10, [6, 6, 6, 6]),
    ],
)
def test_fit_widths(available: int, expected: list[int]) -> None:
    assert list(fit_widths(WANTED, available).values()) == expected


class _Harness(App):
    def compose(self) -> ComposeResult:
        yield PackageTable(show_updates=True, id="t")


def _lines(app: App) -> list[str]:
    return [line.text for line in app.screen._compositor.render_strips()]


PACKAGES = [
    Package("Example.LongIdentifier.Community", "Example Studio [beta]", "17.14.36", "17.14.40"),
    Package("Tencent.WeChat", "微信", "3.9.12", "4.1.5"),
    *(Package(f"Filler.{n}", f"Filler {n}", "1", "2") for n in range(30)),
]


def test_a_resized_terminal() -> None:
    async def scenario() -> None:
        app = _Harness()
        async with app.run_test(size=(120, 12)) as pilot:
            table = app.query_one(PackageTable)
            table.load_packages(PACKAGES)
            table.move_cursor(row=1)
            table.action_toggle_selection()
            await pilot.pause()
            # The vertical scroll bar takes its place without pushing a column out.
            assert table.show_vertical_scrollbar and not table.show_horizontal_scrollbar
            wide = _lines(app)
            assert "Example Studio [beta]" in wide[1]
            assert "Example.LongIdentifier.Community" in wide[1]

            await pilot.resize_terminal(70, 12)
            await pilot.pause()
            narrow = _lines(app)
            assert narrow[0].split() == ["Sel", "Name", "ID", "Version", "Available", "Source"]
            # The long name and ID are cut, and show it; the rest of the row is whole.
            assert narrow[1].split("  ")[1:3] == ["Example Studio…", "Example.LongId…"]
            assert narrow[1].split()[-3:] == ["17.14.36", "17.14.40", "winget"]
            assert "[x]" in narrow[2] and "微信" in narrow[2]
            assert table.cursor_row == 1
            assert [p.id for p in table.get_selected_packages()] == ["Tencent.WeChat"]

            await pilot.resize_terminal(120, 12)
            await pilot.pause()
            assert _lines(app) == wide

            # Resizing keeps the place in the list too, away from the cursor.
            table.scroll_to(y=15, animate=False)
            await pilot.pause()
            row = table.get_row_at(15)[1]
            for width in (70, 120):
                await pilot.resize_terminal(width, 12)
                await pilot.pause()
                assert (table.scroll_y, table.cursor_row) == (15, 1)
            # The rows are not built again: a held window border sends many of these.
            assert table.get_row_at(15)[1] is row
            table.scroll_to(y=0, animate=False)

            for width in (120, 70, 50):
                await pilot.resize_terminal(width, 12)
                await pilot.pause()
                assert not table.show_horizontal_scrollbar

    asyncio.run(scenario())


def test_a_shortened_id_is_marked() -> None:
    async def scenario() -> list[str]:
        app = _Harness()
        async with app.run_test(size=(100, 12)) as pilot:
            table = app.query_one(PackageTable)
            table.load_packages([Package("ARP\\Long…", "Long", "1.0"), *PACKAGES[:1]])
            table.action_select_all()
            await pilot.pause()
            await pilot.resize_terminal(80, 12)
            await pilot.pause()
            return _lines(app)

    lines = asyncio.run(scenario())
    assert [line.split()[0] for line in lines[1:3]] == ["[-]", "[x]"]
