"""Packages and where they come from, and the winget integration."""

import asyncio
import contextlib
import os
import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

import regex

# winget's translations of its column headers (Localization/Resources in
# microsoft/winget-cli). Name, Id and Version always come first, so only the
# optional columns are looked up; an unknown one, such as Match, is ignored.
AVAILABLE_HEADERS = frozenset(
    [
        "Available",
        "Verfügbar",
        "Disponible",
        "Disponibile",
        "Disponível",
        "利用可能",
        "사용 가능",
        "Доступно",
        "可用",
    ]
)
SOURCE_HEADERS = frozenset(
    ["Source", "Quelle", "Origen", "Origine", "Origem", "ソース", "원본", "Источник", "源", "來源"]
)
# One header each; the Korean ones are the only ones with a space in them.
HEADER = re.compile(r"장치 ID|사용 가능|\S+")


def _characters(text: str) -> list[tuple[str, int]]:
    """Split text into visible characters, each with the columns winget gives it.

    winget looks only at the first code point: two columns when it is East Asian
    wide, else one, even for an invisible one. rich.cells differs for flags, emoji
    variants and some Thai and Hindi text, so it cannot be used here.
    """
    wide = "FW"
    return [
        (character, 2 if unicodedata.east_asian_width(character[0]) in wide else 1)
        for character in regex.findall(r"\X", text)
    ]


def _split_row(line: str, starts: list[int]) -> list[str] | None:
    """Cut a line at the given terminal columns.

    Returns:
        The stripped cells, or None when text runs across a column start, which
        means the line is a message and not a row
    """
    cells = [""] * len(starts)
    column = index = 0
    previous = " "
    for text, width in _characters(line):
        if index + 1 < len(starts) and column >= starts[index + 1]:
            if not previous.isspace():
                return None
            index += 1
        cells[index] += text
        column += width
        previous = text
    return [cell.strip() for cell in cells]


def parse_table(output: str) -> list[dict[str, str]]:
    """Read the first table winget printed, one dictionary per row.

    winget pads every column to a fixed width, so the header's positions are the
    column positions.
    """
    # winget redraws its progress spinner with carriage returns.
    lines = [line.rstrip().rsplit("\r", 1)[-1] for line in output.split("\n")]
    rule = next((i for i, line in enumerate(lines) if i and re.fullmatch(r"-{3,}", line)), None)
    if rule is None:
        return []

    header = lines[rule - 1]
    headers = list(HEADER.finditer(header))
    names = ["name", "id", "version"]
    if len(headers) < len(names):
        return []
    for match in headers[len(names) :]:
        text = match.group()
        is_available = text in AVAILABLE_HEADERS
        names.append("available" if is_available else "source" if text in SOURCE_HEADERS else "")

    starts = [sum(w for _, w in _characters(header[: match.start()])) for match in headers]
    rows = []
    for line in lines[rule + 1 :]:
        # Counts and notices can follow the rows directly. The first line that does
        # not fit the columns ends the table: a later one could fit by chance.
        cells = _split_row(line, starts)
        if cells is None or not cells[1] or not cells[2]:
            break
        rows.append(dict(zip(names, cells, strict=True)))
    return rows


def _to_package(row: dict[str, str]) -> "Package":
    """Build a package from a table row; absent fields keep their defaults."""
    return Package(
        id=row["id"],
        name=row["name"] or row["id"],
        version=row.get("version") or "Unknown",
        available_version=row.get("available") or None,
        source=row.get("source", ""),
    )


class PackageSource(Enum):
    """The tools that packages come from; the value is the name shown to the user."""

    WINGET = "winget"
    PSGALLERY = "PowerShell Gallery"


@dataclass
class Package:
    """Package information."""

    id: str
    name: str
    version: str
    available_version: str | None = None
    source: str = "winget"  # the tool's own source, "msstore" or "PSGallery" for example
    description: str = ""
    manager: PackageSource = PackageSource.WINGET
    scope: str = ""  # of a PowerShell module: CurrentUser, AllUsers or unknown

    @property
    def shown_source(self) -> str:
        """The source, and whether the package is there for all users, if that is known."""
        return f"{self.source} (all users)" if self.scope == "AllUsers" else self.source

    @property
    def id_is_shortened(self) -> bool:
        """Check if winget cut the ID to fit its table, so it names no package."""
        return self.id.endswith("…")

    @property
    def has_update(self) -> bool:
        """Check if package has an update available."""
        return self.available_version is not None and self.available_version != self.version


async def run_process(
    program: str, args: list[str], variables: dict[str, str] | None = None
) -> tuple[str, str, int]:
    """Run a program without input and wait for it.

    Cancelling the call stops the program: nobody would read its answer.

    Args:
        program: The program to run
        args: Its arguments
        variables: Environment variables to add for the program

    Returns:
        Tuple of (stdout, stderr, return_code)
    """
    process = await asyncio.create_subprocess_exec(
        program,
        *args,
        env=os.environ | (variables or {}),
        # Never the TUI's own input: a question would wait there forever.
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        await _stop(process)
        raise
    return (
        stdout.decode("utf-8", errors="ignore"),
        stderr.decode("utf-8", errors="ignore"),
        process.returncode or 0,
    )


# winget's exit code for "no installed package found matching input criteria"
NO_PACKAGES_FOUND = 0x8A150014


# Seconds to wait for a program that was stopped: for the rest of its output, and for its end
DRAIN_LIMIT = 1.0
END_LIMIT = 30.0


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Kill a program and wait until it has ended, whatever happens to its output.

    Not with process.wait(): in Python 3.12 that also waits for the end of the output,
    which never comes when nobody reads on, or when a program that this one started, an
    installer for example, keeps the output open.
    """
    with contextlib.suppress(ProcessLookupError):
        process.kill()
    try:
        async with asyncio.timeout(DRAIN_LIMIT):
            await process.communicate()
    except TimeoutError:
        # Give up the output. asyncio has no public way, and without this it complains
        # in the terminal when the application has ended.
        if transport := getattr(process, "_transport", None):
            transport.close()
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(END_LIMIT):
            while process.returncode is None:
                await asyncio.sleep(0.05)


class WingetError(Exception):
    """winget failed; the message is what it printed."""


class WingetManager:
    """Winget package manager integration."""

    @staticmethod
    async def run_command(args: list[str]) -> tuple[str, str, int]:
        """Run a winget command asynchronously.

        Args:
            args: Command arguments to pass to winget

        Returns:
            Tuple of (stdout, stderr, return_code)
        """
        return await run_process("winget", args)

    @staticmethod
    async def _list(args: list[str]) -> list[Package]:
        """Run a winget command that prints a table and read its packages.

        Raises:
            WingetError: If winget fails for another reason than finding nothing
        """
        stdout, stderr, returncode = await WingetManager.run_command(
            [*args, "--accept-source-agreements"]
        )
        # Windows reports the code unsigned, other tools may report it signed.
        if returncode % 2**32 == NO_PACKAGES_FOUND:
            return []
        if returncode != 0:
            lines = [line.strip() for line in f"{stdout}\n{stderr}".splitlines() if line.strip()]
            raise WingetError(lines[-1] if lines else f"winget exit code {returncode % 2**32:#x}")
        return [_to_package(row) for row in parse_table(stdout)]

    @staticmethod
    async def search(query: str) -> list[Package]:
        """Search for packages.

        Args:
            query: Search query string

        Returns:
            List of matching packages
        """
        return await WingetManager._list(["search", query])

    @staticmethod
    async def get_installed() -> list[Package]:
        """Get list of installed packages.

        Returns:
            List of installed packages
        """
        return await WingetManager._list(["list"])

    @staticmethod
    async def get_updates() -> list[Package]:
        """Get list of packages with updates available.

        Returns:
            List of packages that can be updated
        """
        return [p for p in await WingetManager._list(["upgrade"]) if p.available_version]

    @staticmethod
    async def install(package_id: str, source: str = "") -> bool:
        """Install a package.

        Args:
            package_id: Package identifier to install
            source: The source to install from; empty lets winget choose

        Returns:
            True if installation succeeded
        """
        args = ["install", "--id", package_id, "--exact", "--silent", "--accept-source-agreements"]
        if source:
            args += ["--source", source]
        _, _, returncode = await WingetManager.run_command(args)
        return returncode == 0

    @staticmethod
    async def uninstall(package_id: str, version: str | None = None) -> bool:
        """Uninstall a package.

        Args:
            package_id: Package identifier to uninstall
            version: The version to uninstall, needed when several are installed

        Returns:
            True if uninstallation succeeded
        """
        args = ["uninstall", "--id", package_id, "--exact", "--accept-source-agreements"]
        if version:
            args += ["--version", version]
        _, _, returncode = await WingetManager.run_command(args)
        return returncode == 0

    @staticmethod
    async def upgrade(package_id: str, source: str = "") -> bool:
        """Upgrade a package.

        Args:
            package_id: Package identifier to upgrade
            source: The source to upgrade from; empty lets winget choose

        Returns:
            True if upgrade succeeded
        """
        args = ["upgrade", "--id", package_id, "--exact", "--silent", "--accept-source-agreements"]
        if source:
            args += ["--source", source]
        _, _, returncode = await WingetManager.run_command(args)
        return returncode == 0

    @staticmethod
    async def upgrade_all(package_ids: list[str]) -> dict[str, bool]:
        """Upgrade multiple packages.

        Args:
            package_ids: List of package identifiers to upgrade

        Returns:
            Dictionary mapping package_id to success status
        """
        results = {}
        for pkg_id in package_ids:
            results[pkg_id] = await WingetManager.upgrade(pkg_id)
        return results
