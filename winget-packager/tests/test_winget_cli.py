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
from winget_packager.dependencies import Choice
from winget_packager.installer_files import MsixPackage
from winget_packager.manifest import Installer, Package
from winget_packager.package_builder import Target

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
    agreements=("Terms: https://example.com/terms",),
    icon_url="https://example.com/a.ICO",
    icon_sha256="cd" * 32,
)

RUNTIME = Package(
    "Vendor.Runtime",
    "15.0",
    "Runtime",
    "Vendor",
    "MIT",
    "https://example.com",
    (
        Installer(
            *("burn", "x64", "machine", "", "https://example.com/r.exe", "ef" * 32),
            other_dependencies=("Paper",),
        ),
    ),
    agreements=("Terms of the runtime",),
)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    """Run the command line against a source that needs no network."""

    class FakeSource:
        error: BaseException | None = None
        missing: tuple[str, ...] = ()

        def get_package(self, package_id: str, version: str | None = None) -> Package:
            if self.error:
                raise self.error
            if package_id in ("Vendor.Runtime", "Vendor.Extra"):
                return replace(RUNTIME, id=package_id)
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
        monkeypatch.setattr(cli, "StoreSource" if "msstore" in args else "WingetSource", FakeSource)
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
    assert "Agreement: Terms: https://example.com/terms\n" in output
    assert "  x86, inno in a ZIP\n" in output
    assert "  arm64, portable (not usable: no installer)\n" in output
    assert "1.12, 1.11, 1.10, 1.9, 1.8, 1.7, 1.6, 1.5, 1.4, 1.3 and 2 more\n" in output
    assert "Selected: x64, msi, machine, en-US\n  https://example.com/a.msi\n" in output
    assert "Needs: Vendor.Runtime 15.0, x64, burn, machine\n  Agreement: Terms of the r" in output
    assert "Warning: Vendor.Runtime needs Paper, which winget does not provide\n" in output
    assert "Warning: Vendor.App needs Java, which winget does not provide\n" in output
    assert "not in the package" not in output


def read_script(folder: Path) -> str:
    return (folder / "Install-Vendor.App.ps1").read_text(encoding="utf-8-sig")


def test_dependencies_as_separate_packages(run: Callable[..., int], tmp_path: Path) -> None:
    assert run("-o", str(tmp_path)) == 0
    folder = tmp_path / "Vendor.App-1.10-x64"
    needed = folder / "dependencies" / "1-Vendor.Runtime-15.0-x64"
    assert (needed / "Install-Vendor.Runtime.ps1").exists()
    assert (needed / "Vendor.Runtime-15.0.exe").exists()
    assert "- `1-Vendor.Runtime-15.0-x64`" in (folder / "README.md").read_text(encoding="utf-8")
    assert "$Dependencies = @()\n" in read_script(folder)


def test_dependencies_in_the_same_script(run: Callable[..., int], tmp_path: Path) -> None:
    assert run("-o", str(tmp_path), "--dependencies", "integrated") == 0
    folder = tmp_path / "Vendor.App-1.10-x64"
    assert (folder / "Vendor.Runtime-15.0.exe").exists()
    assert not (folder / "dependencies").exists()
    dependency = read_script(folder).split("$Dependencies = ")[1]
    # Any version from the one the manifest asks for is good enough
    assert "Name = 'Runtime'\n    Version = '15.0'\n    Needed = '14.0'\n" in dependency


def test_dependencies_can_be_skipped(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run("-o", str(tmp_path), "--dependencies", "skip") == 0
    warning = "Warning: Vendor.App needs Vendor.Runtime 14.0, which is not in the package\n"
    assert warning in capsys.readouterr().out
    assert not list(tmp_path.rglob("*Runtime*"))


def test_frameworks_belong_to_the_app(
    run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def with_type(package: Package) -> Package:
        return replace(package, installers=(replace(package.installers[0], type="msix"),))

    monkeypatch.setitem(globals(), "PACKAGE", with_type(PACKAGE))
    monkeypatch.setitem(globals(), "RUNTIME", with_type(RUNTIME))
    app = MsixPackage("Vendor.App", "1.10.0.0", "1.10.0.0", "app", False)
    monkeypatch.setattr(package_builder, "inspect", lambda *_: app)
    assert run("-o", str(tmp_path)) == 0
    folder = tmp_path / "Vendor.App-1.10-x64"
    assert not (folder / "dependencies").exists()
    assert "'File' = 'Vendor.Runtime-15.0.msix'" in read_script(folder)


def test_a_file_that_two_parts_need_is_there_once(
    run: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    app = MsixPackage("Vendor.App", "1.10.0.0", "1.10.0.0", "app", False)
    monkeypatch.setattr(package_builder, "inspect", lambda *_: app)
    installer = replace(RUNTIME.installers[0], type="msix")
    part = Choice(RUNTIME, installer, Target())
    one, main = (
        Choice(replace(PACKAGE, id=name), installer, Target(), frameworks=(part,))
        for name in ("Vendor.One", "Vendor.App")
    )
    cli._build(main, tmp_path, [one])
    assert capsys.readouterr().out.count("Downloading Runtime 15.0") == 1
    assert read_script(tmp_path).count("'File' = 'Vendor.Runtime-15.0.msix'") == 2
    # Another installer of the same version would take the place of the first
    other = replace(part, installer=replace(installer, architecture="x86"))
    with pytest.raises(ValueError, match=r"would need two installers of Vendor\.Runtime"):
        cli._build(replace(main, frameworks=(other,)), tmp_path, [one])


def test_a_package_can_be_a_framework_and_stand_on_its_own(
    run: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """An app has it as a framework, and a program needs it too."""
    app = replace(
        PACKAGE.installers[0],
        type="msix",
        dependencies=(("Vendor.Extra", ""), ("Vendor.Runtime", "14.0")),
    )
    extra = replace(RUNTIME.installers[0], dependencies=(("Vendor.Runtime", ""),))
    runtime = replace(RUNTIME.installers[0], type="msix")
    packages = {
        "Vendor.App": replace(PACKAGE, installers=(app,)),
        "Vendor.Extra": replace(RUNTIME, id="Vendor.Extra", name="Extra", installers=(extra,)),
        "Vendor.Runtime": replace(RUNTIME, installers=(runtime,)),
    }
    msix = MsixPackage("Vendor.App", "1.10.0.0", "1.10.0.0", "app", False)
    monkeypatch.setattr(
        package_builder, "inspect", lambda path, *_: msix if path.suffix == ".msix" else None
    )
    source = type(
        "Source",
        (),
        {
            "get_package": lambda _, name, version=None: packages[name],
            "get_versions": lambda _, name: ["1.10"],
        },
    )
    assert run("--list-only") == 0
    monkeypatch.setattr(cli, "WingetSource", source)
    capsys.readouterr()
    arguments = ["winget-packager", "Vendor.App", "--dependencies", "integrated"]
    monkeypatch.setattr(sys, "argv", [*arguments, "-o", str(tmp_path)])
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert output.count("Needs: Vendor.Runtime 15.0") == 1
    assert output.count("Downloading Runtime 15.0") == 1
    folder = tmp_path / "Vendor.App-1.10-x64"
    assert len(list(folder.glob("Vendor.Runtime*"))) == 1
    # Before the program that needs it, and again together with the app
    assert read_script(folder).count("'Vendor.Runtime-15.0.msix'") == 2


@pytest.mark.parametrize(
    "case",
    [
        *(("separate", "install"), ("integrated", "install")),
        *(("separate", "uninstallPrevious"), ("integrated", "uninstallPrevious")),
    ],
)
def test_a_dependency_whose_older_version_goes_first(
    run: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    case: tuple[str, str],
) -> None:
    mode, behavior = case
    installer = replace(RUNTIME.installers[0], upgrade_behavior=behavior)
    monkeypatch.setitem(globals(), "RUNTIME", replace(RUNTIME, installers=(installer,)))
    assert run("-o", str(tmp_path), "--dependencies", mode) == 0
    warned = behavior == "uninstallPrevious"
    text = "To replace an older version of Runtime, it is removed first"
    assert (f"Warning: Vendor.Runtime: {text}" in capsys.readouterr().out) is warned
    folder = tmp_path / "Vendor.App-1.10-x64"
    where = "Check this for Runtime"
    if mode == "separate":
        folder, where = folder / "dependencies" / "1-Vendor.Runtime-15.0-x64", "Check this"
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert (f"**{where}:** {text}" in readme) is warned


def test_separate_packages_are_numbered_and_keep_their_scope(
    run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    needs = (("Vendor.Runtime", "14.0"), ("Vendor.Extra", ""))
    app = replace(PACKAGE.installers[0], scope="user", dependencies=needs)
    monkeypatch.setitem(globals(), "PACKAGE", replace(PACKAGE, installers=(app,)))
    assert run("-o", str(tmp_path), "--scope", "user") == 0
    folder = tmp_path / "Vendor.App-1.10-x64-user"
    parts = [f"{n}-Vendor.{name}-15.0-x64" for n, name in ((1, "Runtime"), (2, "Extra"))]
    assert sorted(path.name for path in (folder / "dependencies").iterdir()) == parts
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert f"- `{parts[0]}`\n- `{parts[1]}`\n" in readme
    assert "Its update operation replaces every older version" in readme
    assert "$UserScope = $true" in read_script(folder)
    assert "ALLUSERS=1" not in read_script(folder)
    script = folder / "dependencies" / parts[0] / "Install-Vendor.Runtime.ps1"
    assert "$UserScope = $false" in script.read_text(encoding="utf-8-sig")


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

    def fail(*_: Any) -> Any:
        raise PermissionError("no access")

    def build_and_lock(*args: Any, **options: Any) -> None:
        build(*args, **options)
        monkeypatch.setattr(Path, "rglob", fail)

    monkeypatch.setattr(cli, "_build", build_and_lock)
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
    warning = "Warning: Vendor.App: The manifest does not say that this installer works for the whole computer"
    assert warning in capsys.readouterr().out


def test_a_failed_download_builds_nothing(
    run: Callable[..., int], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    options = ("-o", str(tmp_path), "--dependencies", "integrated")
    assert run(*options, missing=("https://example.com/a.msi",)) == 1
    assert "no such file" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_the_store_is_another_source(run: Callable[..., int]) -> None:
    # Without the option, or with another source, there is no fake and so a real request
    assert run("--source", "msstore", "--list-only") == 0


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


def test_a_change_in_an_older_dependency_is_not_lost(
    run: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    for _ in range(2):
        assert run("-o", str(tmp_path)) == 0
    (folder,) = tmp_path.iterdir()
    (readme,) = folder.glob("dependencies/*/README.md")
    write = cli.write_package

    def change(*args: Any) -> Any:
        readme.write_text("mine")
        return write(*args)

    monkeypatch.setattr(cli, "write_package", change)
    capsys.readouterr()
    assert run("-o", str(tmp_path)) == 1
    error = capsys.readouterr().err
    assert error == (
        f"\nError: This has changed during the build, so it is not replaced: {folder}\n"
    )
    assert list(tmp_path.iterdir()) == [folder]
    assert readme.read_text() == "mine"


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
