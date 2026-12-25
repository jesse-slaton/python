"""Tests for the m365-apps-packager command line."""

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from m365_apps_packager import cli
from m365_apps_packager.filelist_client import FileList, OfficeFile

VERSION = "16.0.20625.20206"
CDN = "https://officecdn.microsoft.com/pr/492350f6-3a01-4f97-b9c0-c7c6ddf67d60"


def make_file_list(languages: tuple[str, ...] = ("en-us",)) -> FileList:
    files = (
        OfficeFile("office/data/s640.cab", f"{CDN}/s640.cab", 1000),
        OfficeFile("office/data/a.dat", f"{CDN}/a.dat", 2000000, "s640.cab", "a.hash"),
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

        def download_setup(self, path: Path) -> str:
            path.write_bytes(b"MZ")
            return "abc123"

    def run_cli(
        *args: str, error: BaseException | None = None, versions_error: Exception | None = None
    ) -> int:
        FakeClient.error = error
        FakeClient.versions_error = versions_error
        monkeypatch.setattr(cli, "FileListClient", FakeClient)
        monkeypatch.setattr(sys, "argv", ["m365-apps-packager", *args])
        return cli.main()

    return run_cli


def test_the_files_are_listed(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    languages = ("--language", "fr-FR", "--language", "en-us", "--language", "fr-fr")
    assert run("--list-only", "--output", str(tmp_path), *languages) == 0
    assert list(tmp_path.iterdir()) == []
    output = capsys.readouterr().out
    assert "Languages:    fr-fr, en-us\n" in output
    assert "1,000  office/data/s640.cab  (Microsoft signature)" in output
    assert "2,000,000  office/data/a.dat  (SHA-256 in s640.cab)" in output
    assert "2,001,000  bytes in 2 files" in output
    assert f"{VERSION}, 16.0.20625.20174" in output


@pytest.mark.parametrize("error", [OSError("no network"), ValueError("no such channel")])
def test_the_package_is_built_without_the_versions(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path, error: Exception
) -> None:
    assert run("--output", str(tmp_path), versions_error=error) == 0
    assert len(list(tmp_path.glob("M365Apps-*/setup.exe"))) == 1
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
        ("--exclude-app", "Notepad"),
        ("--product", "ProPlus2024Volume"),
    ],
)
def test_bad_values_are_refused(args: tuple[str, str]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(list(args))


def test_a_package_is_built(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    options = ("--exclude-app", "Access", "--product", "O365BusinessRetail", "--disable-updates")
    more = ("--force-app-shutdown", "--allow-cdn-fallback", "--switch-channel")
    assert run(*options, *more, "-o", str(tmp_path / "new")) == 0
    package = tmp_path / "new" / f"M365Apps-Current-{VERSION}-x64"
    assert (package / "setup.exe").read_bytes() == b"MZ"
    configuration = (package / "configuration.xml").read_text()
    for part in (
        'AllowCdnFallback="TRUE"',
        'Product ID="O365BusinessRetail"',
        'ExcludeApp ID="Access"',
        'Enabled="FALSE"',
        'Name="FORCEAPPSHUTDOWN" Value="TRUE"',
    ):
        assert part in configuration
    assert "abc123" in (package / "README.md").read_text()
    assert "$SwitchChannel = $true" in (package / "Update-M365Apps.ps1").read_text()
    output = capsys.readouterr().out
    assert f"Package created: {package}" in output
    assert "Install-M365Apps.ps1" in output


def test_an_existing_package_is_never_changed(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run("--output", str(tmp_path)) == 0
    (package,) = tmp_path.iterdir()
    before = {path.name: path.read_bytes() for path in package.iterdir()}
    assert run("--output", str(tmp_path), "--product", "O365BusinessRetail") == 1
    assert "already exists" in capsys.readouterr().err
    assert {path.name: path.read_bytes() for path in package.iterdir()} == before
    assert list(tmp_path.iterdir()) == [package]


def test_a_failed_build_leaves_nothing(
    run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail(folder: Path, *_: object) -> None:
        (folder / "configuration.xml").write_text("half")
        raise OSError("disk full")

    monkeypatch.setattr(cli, "write_package", fail)
    assert run("--output", str(tmp_path)) == 1
    assert list(tmp_path.iterdir()) == []
