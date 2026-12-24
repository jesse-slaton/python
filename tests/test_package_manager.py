"""Parsing of winget's column output (run_command replaced, no winget needed)."""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from package_manager import Package, WingetManager

RULE = "-" * 40


@pytest.fixture
def winget(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Make every winget command return the given rows under a header."""

    def install(*rows: str, returncode: int = 0) -> None:
        async def fake(args: list[str]) -> tuple[str, str, int]:
            return "\n".join(["Header columns ignored here", RULE, *rows]), "", returncode

        monkeypatch.setattr(WingetManager, "run_command", staticmethod(fake))

    return install


def run(call: Awaitable[list[Package]]) -> list[Package]:
    async def scenario() -> list[Package]:
        return await call

    return asyncio.run(scenario())


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("Git Tool  Git.Git  2.1  winget", Package("Git.Git", "Git Tool", "2.1")),
        ("Edge  Ms.Edge  1.0  msstore", Package("Ms.Edge", "Edge", "1.0", source="msstore")),
        # Known misread (#101), pinned as is: without a source the ID is read as the version.
        ("Git  Git.Git  2.1", Package("Git", "Git", "Git.Git")),
    ],
)
def test_search_rows(winget: Callable[..., None], row: str, expected: Package) -> None:
    winget(row, "too short")
    assert run(WingetManager.search("q")) == [expected]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("Tool", None),
        ("Tool  1.0", Package("Tool", "Tool", "Unknown")),
        # Known misreads (#101), pinned as is: the ID is read as the version (no
        # source) or as an available version (no update).
        ("Git  Git.Git  2.1", Package("Git", "Git", "Git.Git")),
        ("Git  Git.Git  2.1  winget", Package("Git", "Git", "2.1", "Git.Git")),
        # Third from the right differs from the version: read as an available version.
        ("Git  Git.Git  2.2  2.1  x", Package("Git.Git", "Git", "2.1", "2.2", source="x")),
        ("Git Tool  2.1  2.1  winget", Package("2.1", "Git Tool", "2.1")),
    ],
)
def test_installed_rows(winget: Callable[..., None], row: str, expected: Package | None) -> None:
    winget(row)
    assert run(WingetManager.get_installed()) == ([expected] if expected else [])


def test_update_rows_stop_at_the_summary(winget: Callable[..., None]) -> None:
    winget(
        "Git Tool  Git.Git  2.1  2.2  winget",
        "Git.Git  2.1  2.2  msstore",
        "too short row",
        "1 upgrades available.",
        "After  The.Summary  1.0  2.0  winget",
    )
    assert run(WingetManager.get_updates()) == [
        Package("Git.Git", "Git Tool", "2.1", "2.2"),
        Package("Git.Git", "Git.Git", "2.1", "2.2", source="msstore"),
    ]


@pytest.mark.parametrize(
    "call",
    [lambda: WingetManager.search("q"), WingetManager.get_installed, WingetManager.get_updates],
)
def test_a_failed_command_lists_nothing(
    winget: Callable[..., None], call: Callable[[], Awaitable[list[Package]]]
) -> None:
    winget("Git  Git.Git  2.1  2.2  winget", returncode=1)
    assert run(call()) == []
