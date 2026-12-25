"""The settings file: reading it, and changing it without harm."""

import os
from pathlib import Path

import pytest

import settings
from package_manager import PackageSource

BOTH = set(PackageSource)
SETTINGS_PATH = settings.settings_path  # conftest.py replaces it for every test


def only(sources: set[PackageSource]) -> dict[PackageSource, bool]:
    """Return the changes that turn these sources on and the others off."""
    return {source: source in sources for source in PackageSource}


@pytest.mark.parametrize("sources", [BOTH, {PackageSource.WINGET}, set()])
def test_what_is_saved_is_loaded(settings_file: Path, sources: set[PackageSource]) -> None:
    assert settings.load_sources(settings_file) == BOTH  # no file yet
    settings.save_sources(settings_file, only(sources))
    assert settings.load_sources(settings_file) == sources
    assert [p.name for p in settings_file.parent.iterdir()] == ["settings.toml"]


@pytest.mark.parametrize(
    ("text", "sources"),
    [
        ("", BOTH),
        ("[sources]\nwinget = false\nother = 1\n", {PackageSource.PSGALLERY}),
        ("\ufeff[sources]\npowershell_gallery = false\n", {PackageSource.WINGET}),
        ("[sources\n", None),
        ("sources = 1\n", None),
        ('[sources]\nwinget = "no"\n', None),
        ("deep = " + "[" * 5000 + "]" * 5000 + "\n", None),
    ],
    ids=lambda value: value[:20] if isinstance(value, str) else None,
)
def test_a_file_edited_by_hand(
    settings_file: Path, text: str, sources: set[PackageSource] | None
) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    if sources is None:
        with pytest.raises(settings.SettingsError, match=r"settings\.toml: "):
            settings.load_sources(settings_file)
    else:
        assert settings.load_sources(settings_file) == sources


OWN = """\
# mine
theme = "x"

[sources]
winget = false  # broken here
other = [1, 2]

[display]
powershell_gallery = "not this one"
"""


def test_saving_keeps_what_the_file_has_besides(settings_file: Path) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(OWN, encoding="utf-8")
    settings.save_sources(settings_file, only({PackageSource.WINGET}))
    assert settings_file.read_text(encoding="utf-8") == OWN.replace(
        "[sources]\nwinget = false", "[sources]\npowershell_gallery = false\nwinget = true"
    )


@pytest.mark.parametrize(
    "text",
    [
        "[sources\n",
        "sources = 1\n",
        "sources = {winget = true}\n",
        "sources.winget = true\n",
        # Where the value ends is not certain, so the comment could be lost.
        '[sources]\nwinget = ["#", 1]  # mine\n',
        "[sources]\nwinget = [\n  1,\n]\n",
        '[sources]\nwinget = """x"""  # mine\n',
        # The first table is only text, and 1 is not true although Python says 1 == True.
        'text = """\n[sources]\nwinget = false\npowershell_gallery = false\n"""\n'
        "[sources]\nwinget = 0\npowershell_gallery = 0\n",
    ],
)
def test_a_file_that_cannot_be_changed_safely_stays(settings_file: Path, text: str) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    with pytest.raises(settings.SettingsError, match="cannot change"):
        settings.save_sources(settings_file, only(set()))
    assert settings_file.read_text(encoding="utf-8") == text


def test_only_the_changed_source_is_saved(settings_file: Path) -> None:
    settings.save_sources(settings_file, {PackageSource.PSGALLERY: False})
    assert "winget" not in settings_file.read_text(encoding="utf-8").replace("tui", "")
    settings.save_sources(settings_file, {PackageSource.WINGET: False})
    settings.save_sources(settings_file, {PackageSource.WINGET: True})
    assert settings.load_sources(settings_file) == {PackageSource.WINGET}


def test_saving_the_same_value_keeps_its_comment(settings_file: Path) -> None:
    text = "[sources]\nwinget = true  # needed\npowershell_gallery = true  # slow\n"
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    settings.save_sources(settings_file, only({PackageSource.WINGET}))
    assert settings_file.read_text(encoding="utf-8") == text.replace(
        "true  # slow", "false  # slow"
    )


@pytest.mark.parametrize("wrong", ["[1]", "[1, 2]", "1", "0", '"no"', "'no'", "1979-05-27"])
def test_saving_replaces_only_a_wrong_value(settings_file: Path, wrong: str) -> None:
    text = f"[sources]\nwinget = {wrong} # old = false\nother = [2]\n"
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    settings.save_sources(settings_file, only(BOTH))
    assert settings.load_sources(settings_file) == BOTH
    assert settings_file.read_text(encoding="utf-8") == text.replace(
        f"[sources]\nwinget = {wrong}", "[sources]\npowershell_gallery = true\nwinget = true"
    )


@pytest.mark.parametrize("mark", ["", "\ufeff"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("last", ["", "[own]{0}x = 1"])
def test_saving_keeps_the_kind_of_text_file(
    settings_file: Path, mark: str, newline: str, last: str
) -> None:
    before = f"{mark}# one\u2028line{newline}[sources]{newline}winget = {{0}}{newline}"
    before += f"powershell_gallery = true{newline}{last.format(newline)}"
    settings_file.parent.mkdir()
    settings_file.write_bytes(before.format("true").encode())
    settings.save_sources(settings_file, only({PackageSource.PSGALLERY}))
    assert settings_file.read_bytes() == before.format("false").encode()
    # A new table goes to the end, with the same line endings.
    settings_file.write_bytes(f"{mark}x = 1".encode())
    settings.save_sources(settings_file, only(BOTH))
    table = "[sources]\npowershell_gallery = true\nwinget = true\n"
    assert settings_file.read_bytes().decode() == f"{mark}x = 1\n\n{table}".rstrip()
    # The mark can be right in front of the table.
    settings_file.write_bytes(f"{mark}{table}".encode())
    settings.save_sources(settings_file, only({PackageSource.WINGET}))
    assert settings_file.read_bytes().decode() == mark + table.replace("y = true", "y = false")


@pytest.mark.parametrize("exists", [True, False])
def test_a_change_by_somebody_else_is_not_lost(
    monkeypatch: pytest.MonkeyPatch, settings_file: Path, exists: bool
) -> None:
    if exists:
        settings.save_sources(settings_file, only(BOTH))
    edited = "[sources]\nwinget = true\nmine = 1\n"
    write = Path.write_bytes

    def edit(self: Path, content: bytes) -> int:
        settings_file.write_text(edited, encoding="utf-8")
        return write(self, content)

    monkeypatch.setattr(Path, "write_bytes", edit)
    with pytest.raises(settings.SettingsError, match="changed meanwhile"):
        settings.save_sources(settings_file, only(set()))
    assert settings_file.read_text(encoding="utf-8") == edited


@pytest.mark.skipif(not hasattr(os, "chown"), reason="needs owners as on Unix")
def test_the_owner_of_the_file_stays(monkeypatch: pytest.MonkeyPatch, settings_file: Path) -> None:
    settings.save_sources(settings_file, only(BOTH))
    info = settings_file.stat()
    calls = []
    monkeypatch.setattr("os.chown", lambda path, uid, gid: calls.append((uid, gid)))
    settings.save_sources(settings_file, only(set()))
    assert calls == [(info.st_uid, info.st_gid)]

    def refuse(*_: object) -> None:
        raise PermissionError("not permitted")

    monkeypatch.setattr("os.chown", refuse)
    with pytest.raises(settings.SettingsError, match="not permitted"):
        settings.save_sources(settings_file, only(BOTH))
    assert settings.load_sources(settings_file) == set()


def test_saving_leaves_other_files_and_the_permissions_alone(settings_file: Path) -> None:
    settings.save_sources(settings_file, only(BOTH))
    settings_file.chmod(0o640)
    mode = settings_file.stat().st_mode  # Windows only knows "read-only"
    own = settings_file.with_name("settings.new")
    own.write_text("mine", encoding="utf-8")
    settings.save_sources(settings_file, only(set()))
    assert settings_file.stat().st_mode == mode
    assert own.read_text(encoding="utf-8") == "mine"
    assert sorted(p.name for p in settings_file.parent.iterdir()) == [
        "settings.new",
        "settings.toml",
    ]


def test_a_link_to_itself_is_an_error_like_any_other(settings_file: Path) -> None:
    settings_file.parent.mkdir()
    settings_file.symlink_to(settings_file)
    with pytest.raises(settings.SettingsError, match="cannot read"):
        settings.load_sources(settings_file)
    with pytest.raises(settings.SettingsError, match="cannot change"):
        settings.save_sources(settings_file, only(BOTH))


def test_a_link_stays_a_link(settings_file: Path, tmp_path: Path) -> None:
    real = tmp_path / "real.toml"
    real.write_text("[sources]\n", encoding="utf-8")
    settings_file.parent.mkdir()
    settings_file.symlink_to(real)
    settings.save_sources(settings_file, only(set()))
    assert settings_file.is_symlink()
    assert settings.load_sources(real) == set()


def test_a_failed_save_leaves_the_old_file_alone(
    monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    settings.save_sources(settings_file, only(BOTH))
    before = settings_file.read_text(encoding="utf-8")

    def fail(self: Path, target: Path) -> Path:
        # The new content is complete before it takes the place of the old one.
        assert "winget = false" in self.read_text(encoding="utf-8")
        raise OSError("disk is full")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(settings.SettingsError, match="disk is full"):
        settings.save_sources(settings_file, only(set()))
    assert settings_file.read_text(encoding="utf-8") == before
    assert [p.name for p in settings_file.parent.iterdir()] == ["settings.toml"]


def test_the_file_is_in_the_configuration_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expected = tmp_path / "packagemanager-tui" / "settings.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("sys.platform", "linux")
    assert SETTINGS_PATH() == expected
    monkeypatch.setenv("XDG_CONFIG_HOME", "/elsewhere")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr("sys.platform", "win32")
    assert SETTINGS_PATH() == expected
