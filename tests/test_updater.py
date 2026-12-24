"""The self-updater against a fake GitHub and a fake frozen executable."""

import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

import packagemanager_tui
from updater import Updater

NEW = b"new executable"
GOOD_DIGEST = f"sha256:{hashlib.sha256(NEW).hexdigest()}"


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., None]:
    """Serve one release, v9.9.9, whose asset has the given fields."""
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    client = httpx.AsyncClient

    def install(**fields: Any) -> None:
        url = "https://example.test/download"
        asset = {"name": Updater.RELEASE_ASSET_NAME, "browser_download_url": url, **fields}

        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.host == "example.test":
                return httpx.Response(200, content=NEW)
            return httpx.Response(200, json={"tag_name": "v9.9.9", "assets": [asset]})

        transport = httpx.MockTransport(handle)
        monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=transport))

    return install


@pytest.fixture
def executable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    exe = tmp_path / "packagemanager-tui.exe"
    exe.write_bytes(b"old executable")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    return exe


def test_update_replaces_the_executable(
    github: Callable[..., None],
    executable: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github(digest=GOOD_DIGEST)
    assert asyncio.run(Updater.perform_update())
    assert executable.read_bytes() == NEW
    assert "use version 9.9.9" in capsys.readouterr().out
    assert list((tmp_path / "temp").iterdir()) == []

    old = tmp_path / "packagemanager-tui.exe.old"
    assert old.read_bytes() == b"old executable"
    Updater.remove_old_executable()
    assert not old.exists()


@pytest.mark.parametrize("fields", [{"digest": "sha256:00"}, {"digest": None}, {}])
def test_an_unverified_download_is_not_installed(
    github: Callable[..., None], executable: Path, tmp_path: Path, fields: dict[str, Any]
) -> None:
    github(**fields)
    assert not asyncio.run(Updater.perform_update())
    assert executable.read_bytes() == b"old executable"
    assert list((tmp_path / "temp").iterdir()) == []


def test_a_release_without_the_executable(github: Callable[..., None], executable: Path) -> None:
    github(name="something-else.zip")
    assert not asyncio.run(Updater.perform_update())
    assert executable.read_bytes() == b"old executable"


def test_a_failed_check_is_not_up_to_date(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(403))
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=transport))
    monkeypatch.setattr(sys, "argv", ["packagemanager-tui", "-U"])
    with pytest.raises(SystemExit) as exc:
        packagemanager_tui.main()
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "Could not check for updates" in out
    assert "latest version" not in out


@pytest.mark.parametrize("interrupted_rename", [1, 2])
@pytest.mark.parametrize("completed", [True, False], ids=["after it", "before it"])
def test_an_interrupted_swap_leaves_an_executable(
    executable: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupted_rename: int,
    completed: bool,
) -> None:
    replace = Path.replace
    calls = []

    def interrupt(source: Path, target: Path) -> Path:
        calls.append(source)
        if len(calls) != interrupted_rename:
            return replace(source, target)
        if completed:
            replace(source, target)
        raise KeyboardInterrupt

    (tmp_path / "new.exe").write_bytes(NEW)
    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        Updater.apply_update(tmp_path / "new.exe")
    swapped = interrupted_rename == 2 and completed
    assert executable.read_bytes() == (NEW if swapped else b"old executable")


def test_cleanup_by_another_copy_never_takes_the_backup(
    executable: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replace = Path.replace

    def with_cleanup(source: Path, target: Path) -> Path:
        if source.suffix == ".new":
            raise PermissionError("in use")
        result = replace(source, target)
        Updater.remove_old_executable()  # another copy starts right here
        return result

    (tmp_path / "new.exe").write_bytes(NEW)
    monkeypatch.setattr(Path, "replace", with_cleanup)
    assert not Updater.apply_update(tmp_path / "new.exe")
    assert executable.read_bytes() == b"old executable"


@pytest.mark.parametrize("restorable", [True, False])
def test_a_failed_swap_keeps_a_working_executable(
    executable: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    restorable: bool,
) -> None:
    replace = Path.replace

    def fail(source: Path, target: Path) -> Path:
        if source.suffix == ".new" or (source.suffix == ".old" and not restorable):
            raise PermissionError("in use")
        return replace(source, target)

    (tmp_path / "new.exe").write_bytes(NEW)
    monkeypatch.setattr(Path, "replace", fail)
    assert not Updater.apply_update(tmp_path / "new.exe")
    old = tmp_path / f"packagemanager-tui.exe.{os.getpid()}.old"
    assert (executable if restorable else old).read_bytes() == b"old executable"
    assert (f"previous version is at {old}" in capsys.readouterr().out) is not restorable
    assert list(tmp_path.glob("*.new")) == []


def test_an_interrupted_copy_changes_nothing(
    github: Callable[..., None],
    executable: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupt(source: Path, target: Path) -> None:
        target.write_bytes(b"partial")
        raise KeyboardInterrupt

    github(digest=GOOD_DIGEST)
    monkeypatch.setattr(shutil, "copy2", interrupt)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(Updater.perform_update())
    assert executable.read_bytes() == b"old executable"
    assert list(tmp_path.glob("*.new")) == []
    assert list((tmp_path / "temp").iterdir()) == []


def test_running_from_source_changes_nothing(tmp_path: Path) -> None:
    assert not Updater.apply_update(tmp_path / "new.exe")
    Updater.remove_old_executable()
