"""Tests for the winget-packager command line."""

import sys
from collections.abc import Callable

import pytest

from winget_packager import cli
from winget_packager.manifest import Installer, Package

PACKAGE = Package(
    "Vendor.App",
    "1.10",
    "App",
    "Vendor",
    "MIT",
    "https://example.com",
    (
        Installer(
            *("msi", "x64", "machine", "en-US", "https://example.com/a.msi", "ab" * 32),
            dependencies=(("Vendor.Runtime", "14.0"),),
        ),
        Installer(
            *("inno", "x86", "", "", "https://example.com/a.zip", "ab" * 32), nested_file="a.exe"
        ),
        Installer("portable", "arm64", "", "", "https://example.com/a", "", problem="no installer"),
    ),
)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    """Run the command line against a source that needs no network."""

    class FakeSource:
        error: BaseException | None = None

        def get_package(self, package_id: str, version: str | None) -> Package:
            if self.error:
                raise self.error
            assert (package_id, version) == ("Vendor.App", None)
            return PACKAGE

        def get_versions(self, package_id: str) -> list[str]:
            return [f"1.{n}" for n in range(12, 0, -1)]

    def run_cli(*args: str, error: BaseException | None = None) -> int:
        FakeSource.error = error
        monkeypatch.setattr(cli, "WingetSource", FakeSource)
        monkeypatch.setattr(sys, "argv", ["winget-packager", "Vendor.App", *args])
        return cli.main()

    return run_cli


def test_the_package_is_shown(run: Callable[..., int], capsys: pytest.CaptureFixture[str]) -> None:
    assert run() == 0
    output = capsys.readouterr().out
    assert "Package:   App (Vendor.App)\n" in output
    assert "  x86, inno in a ZIP\n" in output
    assert "  arm64, portable (not usable: no installer)\n" in output
    assert "1.12, 1.11, 1.10, 1.9, 1.8, 1.7, 1.6, 1.5, 1.4, 1.3 and 2 more\n" in output
    assert "Selected: x64, msi, machine, en-US\n  https://example.com/a.msi\n" in output
    assert "  Needs Vendor.Runtime 14.0\n" in output


def test_the_options_choose_the_installer(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--arch", "x86", "--scope", "user", "--installer-type", "inno") == 0
    assert "Selected: x86, inno in a ZIP\n" in capsys.readouterr().out
    assert run("--locale", "fr-FR") == 1
    assert "no installer for the locale fr-FR" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "code", "traceback"),
    [
        (ValueError("no such package"), 1, False),
        (RuntimeError("no network"), 1, True),
        (KeyboardInterrupt(), 130, False),
    ],
)
def test_errors_set_the_exit_code(
    run: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
    code: int,
    traceback: bool,
) -> None:
    assert run(error=error) == code
    captured = capsys.readouterr()
    assert str(error) in captured.err
    assert ("Traceback" in captured.err) is traceback


@pytest.mark.parametrize(("value", "version"), [("latest", None), ("1.0 (R2)", "1.0 (R2)")])
def test_version_forms(value: str, version: str | None) -> None:
    assert cli.build_parser().parse_args(["A.B", "--version", value]).version == version


@pytest.mark.parametrize(
    "args",
    [
        ("7zip",),
        ("../../x",),
        ("A.B", "--version", "../1"),
        ("A.B", "--arch", "arm"),
        ("A.B", "--scope", "all"),
        ("A.B", "--installer-type", "portable"),
    ],
)
def test_bad_values_are_refused(args: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(list(args))
