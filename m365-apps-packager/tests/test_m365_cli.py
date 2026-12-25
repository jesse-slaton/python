"""Tests for the m365-apps-packager command line."""

import sys
from collections.abc import Callable

import pytest

from m365_apps_packager import cli
from m365_apps_packager.filelist_client import FileList, OfficeFile

VERSION = "16.0.20625.20206"


def make_file_list(languages: tuple[str, ...] = ("en-us",)) -> FileList:
    files = (
        OfficeFile("office/data/s640.cab", "https://x/s640.cab", 1000),
        OfficeFile("office/data/a.dat", "https://x/a.dat", 2000000, "s640.cab", "a.hash"),
    )
    return FileList("Current", VERSION, "x64", languages, files)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    """Run the command line against a client that needs no network."""

    class FakeClient:
        error: BaseException | None = None
        versions_error: Exception | None = None

        def get_file_list(
            self, channel: str, architecture: str, languages: list[str], version: str | None
        ) -> FileList:
            if self.error:
                raise self.error
            assert (channel, architecture, version) == ("Current", "x64", None)
            return make_file_list(tuple(languages))

        def get_versions(self, channel: str) -> list[str]:
            if self.versions_error:
                raise self.versions_error
            return [VERSION, "16.0.20625.20174"]

    def run_cli(
        *args: str, error: BaseException | None = None, versions_error: Exception | None = None
    ) -> int:
        FakeClient.error = error
        FakeClient.versions_error = versions_error
        monkeypatch.setattr(cli, "FileListClient", FakeClient)
        monkeypatch.setattr(sys, "argv", ["m365-apps-packager", *args])
        return cli.main()

    return run_cli


def test_the_files_are_listed(run: Callable[..., int], capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--language", "fr-FR", "--language", "en-us", "--language", "fr-fr") == 0
    output = capsys.readouterr().out
    assert "Languages:    fr-fr, en-us\n" in output
    assert "1,000  office/data/s640.cab  (Microsoft signature)" in output
    assert "2,000,000  office/data/a.dat  (SHA-256 in s640.cab)" in output
    assert "2,001,000  bytes in 2 files" in output
    assert f"{VERSION}, 16.0.20625.20174" in output


@pytest.mark.parametrize("error", [OSError("no network"), ValueError("no such channel")])
def test_the_files_are_shown_without_the_versions(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    assert run(versions_error=error) == 0
    captured = capsys.readouterr()
    assert "bytes in 2 files" in captured.out
    assert f"could not list the versions of this channel: {error}" in captured.err


@pytest.mark.parametrize(
    ("error", "code", "traceback"),
    [
        (ValueError("not on the CDN"), 1, False),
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


@pytest.mark.parametrize(
    ("value", "version"),
    [("latest", None), ("20625.20206", VERSION), (VERSION, VERSION)],
)
def test_version_forms(value: str, version: str | None) -> None:
    assert cli.build_parser().parse_args(["--version", value]).version == version


def test_the_latest_version_is_the_default() -> None:
    assert cli.build_parser().parse_args([]).version is None


@pytest.mark.parametrize(
    "args",
    [
        ("--version", "2611"),
        ("--version", "16.0.20625.20206'; x"),
        ("--language", "english"),
        ("--language", "en-us/../x"),
        ("--channel", "BetaChannel"),
        ("--arch", "arm64"),
    ],
)
def test_bad_values_are_refused(args: tuple[str, str]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(list(args))
