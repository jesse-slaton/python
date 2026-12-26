"""Tests for the winget-packager command line."""

import io
import json
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import requests

from winget_packager import cli, package_builder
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
            other_dependencies=("Java",),
        ),
        Installer(
            *("inno", "x86", "", "", "https://example.com/a.zip", "ab" * 32), nested_file="a.exe"
        ),
        Installer("portable", "arm64", "", "", "https://example.com/a", "", problem="no installer"),
    ),
    icon_url="https://example.com/a.ICO",
    icon_sha256="cd" * 32,
)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    """Run the command line against a source that needs no network."""

    class FakeSource:
        error: BaseException | None = None
        missing: tuple[str, ...] = ()

        def get_package(self, package_id: str, version: str | None) -> Package:
            if self.error:
                raise self.error
            assert (package_id, version) == ("Vendor.App", None)
            return PACKAGE

        def get_versions(self, package_id: str) -> list[str]:
            return [f"1.{n}" for n in range(12, 0, -1)]

    def download(session: Any, url: str, sha256: str, path: Path, progress: Any = None) -> None:
        if url in FakeSource.missing:
            raise ValueError("no such file")
        path.write_bytes(b"content")
        if progress:
            progress(512 * 1024, 1024**2)
            progress(1024**2, 1024**2)

    monkeypatch.setattr(cli, "download_checked", download)
    monkeypatch.setattr(package_builder, "inspect", lambda *_: None)

    def run_cli(
        *args: str, error: BaseException | None = None, missing: tuple[str, ...] = ()
    ) -> int:
        FakeSource.error = error
        FakeSource.missing = missing
        monkeypatch.setattr(cli, "WingetSource", FakeSource)
        monkeypatch.setattr(sys, "argv", ["winget-packager", "Vendor.App", *args])
        return cli.main()

    return run_cli


def test_the_package_is_shown(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run("--list-only", "-o", str(tmp_path)) == 0
    assert list(tmp_path.iterdir()) == []
    output = capsys.readouterr().out
    assert "Package:   App (Vendor.App)\n" in output
    assert "  x86, inno in a ZIP\n" in output
    assert "  arm64, portable (not usable: no installer)\n" in output
    assert "1.12, 1.11, 1.10, 1.9, 1.8, 1.7, 1.6, 1.5, 1.4, 1.3 and 2 more\n" in output
    assert "Selected: x64, msi, machine, en-US\n  https://example.com/a.msi\n" in output
    assert "Warning: it needs Vendor.Runtime 14.0, which is not in the package\n" in output
    assert "Warning: it needs Java, which winget does not provide\n" in output


def test_a_package_is_built(
    run: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    options = ("--os-edition-id", "Enterprise", "--os-build", "22631", "--os-product-name", "W")
    assert run("-o", str(tmp_path / "new"), *options) == 0
    folder = tmp_path / "new" / "Vendor.App-1.10-x64"
    assert (folder / "Vendor.App-1.10.msi").read_bytes() == b"content"
    metadata = json.loads((folder / "tanium-deploy-metadata.json").read_text())
    assert metadata["selfService"]["icon"] == "icon.ico"
    assert metadata["osRequirements"] == {
        "editionId": "Enterprise",
        "productName": "W",
        "build": "22631",
    }
    output = capsys.readouterr().out
    assert "\r  0.5 of 1.0 MB\r  1.0 of 1.0 MB\n" in output
    assert f"Package created: {folder}\n" in output
    assert "Install-Vendor.App.ps1" in output


def test_a_name_that_the_output_cannot_show(
    run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows writes to a file or a pipe in a code page, which stopped the build."""
    output = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys.modules[__name__], "PACKAGE", replace(PACKAGE, name="\u7532"))
    assert run("-o", str(tmp_path)) == 0
    output.seek(0)
    assert "Package:   \\u7532 (Vendor.App)" in output.read()


def test_a_package_for_one_user_has_its_own_folder(run: Callable[..., int], tmp_path: Path) -> None:
    options = ("--scope", "user", "--arch", "x86")
    assert run("-o", str(tmp_path), *options) == 0
    assert [path.name for path in tmp_path.iterdir()] == ["Vendor.App-1.10-x86-user"]


def test_the_address_of_an_icon_can_have_a_query(
    run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    address = "https://example.com/a.PNG?v=1.ico"
    monkeypatch.setitem(globals(), "PACKAGE", replace(PACKAGE, icon_url=address))
    assert run("-o", str(tmp_path)) == 0
    assert (tmp_path / "Vendor.App-1.10-x64" / "icon.png").is_file()


def test_a_package_is_built_when_its_files_cannot_be_listed(
    run: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build = cli._build

    def build_and_lose(*args: Any) -> Path:
        folder = build(*args)
        return folder.rename(folder.with_name("moved")).with_name(folder.name)

    monkeypatch.setattr(cli, "_build", build_and_lose)
    assert run("-o", str(tmp_path)) == 0
    output = capsys.readouterr().out
    assert "Package created: " in output
    assert "Warning: its files cannot be listed: " in output


@pytest.mark.parametrize("icon", ["https://example.com/a.ico", "https://example.com/a.svg", ""])
def test_the_icon_is_optional(
    run: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    icon: str,
) -> None:
    monkeypatch.setitem(globals(), "PACKAGE", replace(PACKAGE, icon_url=icon))
    assert run("-o", str(tmp_path), missing=("https://example.com/a.ico",)) == 0
    [folder] = tmp_path.iterdir()
    assert not list(folder.glob("icon*"))
    metadata = json.loads((folder / "tanium-deploy-metadata.json").read_text())
    assert metadata["selfService"]["icon"] is None
    assert "Warning: the package has no icon: " in capsys.readouterr().out


def test_what_the_operator_must_check_is_shown(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run("-o", str(tmp_path), "--arch", "x86") == 0
    warning = "Warning: The manifest does not say that this installer works for the whole computer"
    assert warning in capsys.readouterr().out


def test_a_failed_download_builds_nothing(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run("-o", str(tmp_path), missing=("https://example.com/a.msi",)) == 1
    assert "no such file" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_only_a_package_is_replaced(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    for _ in range(2):
        assert run("-o", str(tmp_path)) == 0
    (folder,) = tmp_path.iterdir()
    (folder / "README.md").unlink()
    capsys.readouterr()
    assert run("-o", str(tmp_path)) == 1
    error = capsys.readouterr().err
    assert error == f"\nError: This is not a package, so it is not replaced: {folder}\n"


def test_the_options_choose_the_installer(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    options = ("--arch", "x86", "--scope", "user", "--installer-type", "inno")
    assert run("--list-only", *options) == 0
    assert "Selected: x86, inno in a ZIP\n" in capsys.readouterr().out
    assert run("--locale", "fr-FR") == 1
    assert "no installer for the locale fr-FR" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "code", "traceback"),
    [
        (ValueError("no such package"), 1, False),
        (requests.ConnectionError("no route"), 1, False),
        (PermissionError("the folder is in use"), 1, False),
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
        ("A.B", "--os-build", "10.0.22631"),
    ],
)
def test_bad_values_are_refused(args: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(list(args))
