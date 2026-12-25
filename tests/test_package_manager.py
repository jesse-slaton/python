"""Reading winget's tables (run_command replaced, no winget needed)."""

import asyncio
import signal
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from rich.cells import cell_len

from package_manager import Package, WingetError, WingetManager, _stop

# Laid out as winget prints them: each column padded to its widest value.
INSTALLED = """\
   - \r   \\ \r                         \rName              Id                Version  Available Source
------------------------------------------------------------------
Git               Git.Git           2.47.1   2.52.0    winget
Visual Studio Co… Microsoft.Visual… 1.107.0            winget
微信              Tencent.WeChat    3.9.12   4.1.5     winget
Local Tool 2.0    ARP\\Machine\\X64\\… 1.0
Store App         9NBLGGH4NNS1      Unknown            msstore
2 upgrades available.
"""
SEARCH = """\
Name    Id          Version Match     Source
--------------------------------------------
Git     Git.Git     2.52.0  Tag: vcs  winget
Git GUI Example.Gui 1.0               winget
"""
NO_UPDATES = """\
Name       Id      Version Source
---------------------------------
Git        Git.Git 2.52.0  winget
"""
UPDATES = """\
Name Id      Version Available Source
-------------------------------------
Git  Git.Git 2.47.1  2.52.0    winget
1 upgrades available.

The following packages have an upgrade available, but require explicit targeting for upgrade:
Name    Id              Version Available Source
------------------------------------------------
Discord Discord.Discord 1.0.1   1.0.2     winget
"""


@pytest.fixture
def winget(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Make every winget command print the given output."""

    def install(output: str, returncode: int = 0) -> None:
        async def fake(args: list[str]) -> tuple[str, str, int]:
            return output, "", returncode

        monkeypatch.setattr(WingetManager, "run_command", staticmethod(fake))

    return install


def run(call: Awaitable[list[Package]]) -> list[Package]:
    async def scenario() -> list[Package]:
        return await call

    return asyncio.run(scenario())


def test_installed(winget: Callable[..., None]) -> None:
    winget(INSTALLED)
    assert run(WingetManager.get_installed()) == [
        Package("Git.Git", "Git", "2.47.1", "2.52.0"),
        Package("Microsoft.Visual…", "Visual Studio Co…", "1.107.0"),
        Package("Tencent.WeChat", "微信", "3.9.12", "4.1.5"),
        Package("ARP\\Machine\\X64\\…", "Local Tool 2.0", "1.0", source=""),
        Package("9NBLGGH4NNS1", "Store App", "Unknown", source="msstore"),
    ]


def test_installed_without_updates_has_no_available_version(winget: Callable[..., None]) -> None:
    winget(NO_UPDATES)
    [package] = run(WingetManager.get_installed())
    assert package == Package("Git.Git", "Git", "2.52.0")
    assert not package.has_update


def test_search_ignores_the_match_column(winget: Callable[..., None]) -> None:
    winget(SEARCH)
    assert run(WingetManager.search("git")) == [
        Package("Git.Git", "Git", "2.52.0"),
        Package("Example.Gui", "Git GUI", "1.0"),
    ]


def test_updates_stop_at_the_summary(winget: Callable[..., None]) -> None:
    winget(UPDATES)
    assert run(WingetManager.get_updates()) == [Package("Git.Git", "Git", "2.47.1", "2.52.0")]


# Name, Id, Version, Available, Match and Source in each language winget has.
HEADERS = [
    "Name|Id|Version|Available|Match|Source",
    "Name|ID|Version|Verfügbar|Übereinstimmung|Quelle",
    "Nombre|Id|Versión|Disponible|Coincidencia|Origen",
    "Nom|ID|Version|Disponible|Correspondance|Source",
    "Nome|Id|Versione|Disponibile|Corrispondenza|Origine",
    "名前|ID|バージョン|利用可能|一致|ソース",
    "이름|장치 ID|버전|사용 가능|일치|원본",
    "Nome|ID|Versão|Disponível|Correspondência|Origem",
    "Имя|ИД|Версия|Доступно|Совпадение|Источник",
    "名称|ID|版本|可用|匹配|源",
    "名稱|識別碼|版本|可用|相符|來源",
]


def table(*rows: list[str]) -> str:
    """Lay out rows as winget does: padded columns, empty ones left out."""
    columns = [c for c in zip(*rows, strict=True) if any(c[1:])]
    widths = [max(map(cell_len, column)) for column in columns]
    lines = [
        " ".join(c + " " * (w - cell_len(c)) for c, w in zip(row, widths, strict=True)).rstrip()
        for row in zip(*columns, strict=True)
    ]
    return "\n".join([lines[0], "-" * sum(widths), *lines[1:]]) + "\n"


@pytest.mark.parametrize("header", HEADERS)
def test_every_language(winget: Callable[..., None], header: str) -> None:
    name, id_, version, available, match, source = header.split("|")
    columns = [name, id_, version, available, source]
    for listed_source in ("winget", ""):
        winget(table(columns, ["Git", "Git.Git", "2.47.1", "2.52.0", listed_source]))
        git = Package("Git.Git", "Git", "2.47.1", "2.52.0", source=listed_source)
        assert run(WingetManager.get_updates()) == [git]
        assert run(WingetManager.get_installed()) == [git]

    winget(table([name, id_, version, match, source], ["Git", "Git.Git", "1", "Tag: g", "msstore"]))
    assert run(WingetManager.search("g")) == [Package("Git.Git", "Git", "1", source="msstore")]


@pytest.mark.parametrize(
    "notice",
    [
        "<additional entries truncated due to result limit>",
        "1 Aktualisierungen verfügbar.",
        "Mindestens 1 Paket verfügt über Versionsnummern, die nicht ermittelt werden können.",
    ],
)
def test_a_notice_right_after_the_rows_is_not_a_package(
    winget: Callable[..., None], notice: str
) -> None:
    winget(f"{UPDATES.split('1 upgrades', maxsplit=1)[0]}{notice}\n")
    assert run(WingetManager.get_updates()) == [Package("Git.Git", "Git", "2.47.1", "2.52.0")]


@pytest.mark.parametrize(
    ("name", "width"),
    [
        ("a\u200bbc", 4),
        ("\U0001f468\u200d\U0001f469 x", 4),
        ("Cafe\u0301", 4),
        ("\U0001f1fa\U0001f1f8 xy", 4),
        ("\u2764\ufe0f xy", 4),
        ("\u0e17\u0e33\u0e07\u0e32\u0e19", 4),
    ],
    ids=["zero-width", "joined emoji", "accent", "flag", "emoji variant", "Thai"],
)
def test_unusual_characters_keep_the_columns(
    winget: Callable[..., None], name: str, width: int
) -> None:
    # Every cell fills its column, so one column of difference breaks the row.
    header = "Name".ljust(width + 1) + "Id  Version"
    winget(f"{header}\n----------------\n{name} A.B 1.0\n{'x' * width} C.D 2.0\n")
    assert [p.id for p in run(WingetManager.get_installed())] == ["A.B", "C.D"]


@pytest.mark.parametrize(
    "output",
    ["", "No package found matching input criteria.", "---\n", "Name Id\n---\nGit Git.Git"],
)
def test_output_without_a_table(winget: Callable[..., None], output: str) -> None:
    winget(output)
    assert run(WingetManager.get_installed()) == []


LISTINGS = [
    lambda: WingetManager.search("q"),
    WingetManager.get_installed,
    WingetManager.get_updates,
]


@pytest.mark.parametrize("call", LISTINGS)
def test_a_failed_listing_raises_what_winget_said(
    winget: Callable[..., None], call: Callable[[], Awaitable[list[Package]]]
) -> None:
    winget("   - \r \nSome text\n0x8a150042 : Error reading input in prompt\n\n", 0x8A150042)
    with pytest.raises(WingetError, match=r"^0x8a150042 : Error reading input in prompt$"):
        run(call())
    winget("", 5)
    with pytest.raises(WingetError, match=r"^winget exit code 0x5$"):
        run(call())


@pytest.mark.parametrize("call", LISTINGS)
@pytest.mark.parametrize("returncode", [0x8A150014, 0x8A150014 - 2**32])
def test_finding_nothing_is_not_a_failure(
    winget: Callable[..., None], call: Callable[[], Awaitable[list[Package]]], returncode: int
) -> None:
    winget("No installed package found matching input criteria.\n", returncode)
    assert run(call()) == []


def test_winget_cannot_wait_for_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run a real process in winget's place: it must find its input closed."""
    start = asyncio.create_subprocess_exec
    code = "import sys; print(sys.argv[1:], repr(sys.stdin.read()))"

    def stand_in(program: str, *args: str, **kwargs: Any) -> Any:
        assert program == "winget"
        # pytest can close the input itself, so check the argument too.
        assert kwargs["stdin"] is asyncio.subprocess.DEVNULL
        return start(sys.executable, "-c", code, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", stand_in)
    output, _, returncode = asyncio.run(WingetManager.run_command(["list"]))
    assert (output.strip(), returncode) == ("['list'] ''", 0)


def test_giving_up_a_command_stops_winget(monkeypatch: pytest.MonkeyPatch) -> None:
    start = asyncio.create_subprocess_exec
    processes: list[asyncio.subprocess.Process] = []

    async def stand_in(program: str, *args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        code = "import time; time.sleep(60)"
        processes.append(await start(sys.executable, "-c", code, **kwargs))
        return processes[0]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", stand_in)

    async def scenario() -> None:
        task = asyncio.create_task(WingetManager.run_command(["list"]))
        while not processes:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert processes[0].returncode not in (None, 0)


# What the program does until it is stopped. The last one starts a program that outlives it
# and keeps its output open, as an installer that winget started would.
STUBBORN_OUTPUT = {
    "endless": "while True: sys.stdout.write('x' * 65536)",
    "both": "while True: sys.stdout.write('x' * 65536); sys.stderr.write('x' * 65536)",
    "megabytes": "sys.stdout.write('x' * 8_000_000); sys.stdout.flush(); time.sleep(60)",
    "kept open": "subprocess.Popen(['sleep', '8']); print('x', flush=True); time.sleep(60)",
}


@pytest.mark.skipif(sys.platform == "win32", reason="uses sleep and POSIX signals")
@pytest.mark.parametrize("output", STUBBORN_OUTPUT)
def test_stopping_a_program_does_not_wait_for_its_output(
    monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    """In Python 3.12, Process.wait() waits for the end of the output: it never came."""
    start = asyncio.create_subprocess_exec
    processes: list[asyncio.subprocess.Process] = []

    async def stand_in(program: str, *args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        code = f"import subprocess, sys, time\n{STUBBORN_OUTPUT[output]}"
        processes.append(await start(sys.executable, "-c", code, **kwargs))
        return processes[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", stand_in)
    monkeypatch.setattr("package_manager.DRAIN_LIMIT", 0.2)

    async def give_up(delay: float) -> None:
        task = asyncio.create_task(WingetManager.run_command(["list"]))
        while len(processes) < 6:
            await asyncio.sleep(0.01)
        await asyncio.sleep(delay)
        task.cancel()
        # The limit is for a failure: wait() would block here for ever.
        await asyncio.wait({task}, timeout=5)
        assert task.cancelled()

    async def scenario() -> None:
        # At different moments, so that some find the output piled up.
        await asyncio.gather(*(give_up(0.05 + 0.03 * n) for n in range(6)))

    asyncio.run(scenario())
    assert [process.returncode for process in processes] == [-signal.SIGKILL] * 6
    # Nothing is left for Python to clean up, and to complain about, after the event loop.
    transports = [process._transport for process in processes]  # type: ignore[attr-defined]
    assert all(transport.is_closing() for transport in transports)


@pytest.mark.parametrize("ends", [True, False])
def test_stopping_waits_for_the_end_but_not_for_ever(
    monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    class Slow:
        """A program that ends some time after it was killed, or never."""

        returncode: int | None = None

        def kill(self) -> None:
            if ends:
                asyncio.get_running_loop().call_later(0.2, setattr, self, "returncode", 1)

        async def communicate(self) -> None:
            await asyncio.sleep(60)

    monkeypatch.setattr("package_manager.DRAIN_LIMIT", 0.05)
    monkeypatch.setattr("package_manager.END_LIMIT", 5 if ends else 0.1)
    process: Any = Slow()
    asyncio.run(asyncio.wait_for(_stop(process), 3))
    assert process.returncode == (1 if ends else None)
