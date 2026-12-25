"""The settings file: reading it, and changing it without harm."""

from pathlib import Path

import pytest

import settings
from package_manager import PackageSource

BOTH = set(PackageSource)
SETTINGS_PATH = settings.settings_path  # conftest.py replaces it for every test


@pytest.mark.parametrize("sources", [BOTH, {PackageSource.WINGET}, set()])
def test_what_is_saved_is_loaded(settings_file: Path, sources: set[PackageSource]) -> None:
    assert settings.load_sources(settings_file) == BOTH  # no file yet
    settings.save_sources(settings_file, sources)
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
    ],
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
    settings.save_sources(settings_file, {PackageSource.WINGET})
    assert settings_file.read_text(encoding="utf-8") == OWN.replace(
        "[sources]\nwinget = false", "[sources]\npowershell_gallery = false\nwinget = true"
    )


@pytest.mark.parametrize(
    "text",
    ["[sources\n", "sources = 1\n", "sources = {winget = true}\n", "sources.winget = true\n"],
)
def test_a_file_that_cannot_be_changed_safely_stays(settings_file: Path, text: str) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    with pytest.raises(settings.SettingsError, match="cannot change"):
        settings.save_sources(settings_file, set())
    assert settings_file.read_text(encoding="utf-8") == text


def test_saving_the_same_value_keeps_its_comment(settings_file: Path) -> None:
    text = "[sources]\nwinget = true  # needed\npowershell_gallery = true  # slow\n"
    settings_file.parent.mkdir()
    settings_file.write_text(text, encoding="utf-8")
    settings.save_sources(settings_file, {PackageSource.WINGET})
    assert settings_file.read_text(encoding="utf-8") == text.replace(
        "true  # slow", "false  # slow"
    )


def test_saving_replaces_a_wrong_value(settings_file: Path) -> None:
    settings_file.parent.mkdir()
    settings_file.write_text("[sources]\nwinget = [1]\nother = [2]\n", encoding="utf-8")
    settings.save_sources(settings_file, {PackageSource.WINGET})
    assert settings.load_sources(settings_file) == {PackageSource.WINGET}
    assert "other = [2]" in settings_file.read_text(encoding="utf-8")


def test_saving_leaves_other_files_and_the_permissions_alone(settings_file: Path) -> None:
    settings.save_sources(settings_file, BOTH)
    settings_file.chmod(0o640)
    own = settings_file.with_name("settings.new")
    own.write_text("mine", encoding="utf-8")
    settings.save_sources(settings_file, set())
    assert settings_file.stat().st_mode & 0o777 == 0o640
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
        settings.save_sources(settings_file, BOTH)


def test_a_link_stays_a_link(settings_file: Path, tmp_path: Path) -> None:
    real = tmp_path / "real.toml"
    real.write_text("[sources]\n", encoding="utf-8")
    settings_file.parent.mkdir()
    settings_file.symlink_to(real)
    settings.save_sources(settings_file, set())
    assert settings_file.is_symlink()
    assert settings.load_sources(real) == set()


def test_a_failed_save_leaves_the_old_file_alone(
    monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    settings.save_sources(settings_file, BOTH)
    before = settings_file.read_text(encoding="utf-8")

    def fail(self: Path, target: Path) -> Path:
        # The new content is complete before it takes the place of the old one.
        assert "winget = false" in self.read_text(encoding="utf-8")
        raise OSError("disk is full")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(settings.SettingsError, match="disk is full"):
        settings.save_sources(settings_file, set())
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
