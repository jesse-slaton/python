"""The settings file: which package sources are on, as TOML in the user's configuration folder."""

import contextlib
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Collection
from pathlib import Path
from tempfile import NamedTemporaryFile

from package_manager import PackageSource

# The name of each source in the file.
KEYS = {PackageSource.WINGET: "winget", PackageSource.PSGALLERY: "powershell_gallery"}


class SettingsError(Exception):
    """The settings file cannot be used; the message says why."""


def settings_path() -> Path:
    """Return where the settings file belongs; it need not exist."""
    if sys.platform == "win32":
        folder = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    else:
        folder = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(folder) / "packagemanager-tui" / "settings.toml"


def load_sources(path: Path) -> set[PackageSource]:
    """Read which sources are on.

    Args:
        path: The settings file

    Returns:
        The sources that are on; one that the file does not mention is on

    Raises:
        SettingsError: If the file is there but cannot be read or understood
    """
    try:
        # Windows editors can put a byte order mark in front, which TOML does not allow.
        sources = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("sources", {})
    except FileNotFoundError:
        return set(PackageSource)
    except (OSError, ValueError) as e:
        raise SettingsError(f"cannot read {path}: {e}") from e
    if not isinstance(sources, dict):
        raise SettingsError(f"cannot use {path}: sources must be a table")
    for key in KEYS.values():
        if not isinstance(sources.get(key, True), bool):
            raise SettingsError(f"cannot use {path}: {key} must be true or false")
    return {source for source, key in KEYS.items() if sources.get(key, True)}


def save_sources(path: Path, sources: Collection[PackageSource]) -> None:
    """Save which sources are on.

    Args:
        path: The settings file; it and its folder are created when needed
        sources: The sources that are on

    Raises:
        SettingsError: If the file cannot be changed
    """
    _change(path, "sources", {key: source in sources for source, key in KEYS.items()})


def _change(path: Path, table: str, values: dict[str, bool | str]) -> None:
    """Change values in the file in one step, and leave everything else in it as it is.

    Raises:
        SettingsError: If the file cannot be read or written, or is laid out in a way that
            this does not know; then it stays as it is
    """
    try:
        target = path.resolve()  # a link stays a link to the file with the new values
        try:
            text = target.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            text = "# Settings of packagemanager-tui.\n"
        wanted = tomllib.loads(text)
        if not isinstance(wanted.setdefault(table, {}), dict):
            raise ValueError(f"{table} is not a table")
        wanted[table].update(values)
        for key, value in values.items():
            text = _set_line(text, table, key, json.dumps(value))  # TOML writes these the same
        if tomllib.loads(text) != wanted:
            raise ValueError("unknown layout")
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent, prefix="settings-", delete=False
        ) as file:
            new = Path(file.name)
        try:
            new.write_text(text, encoding="utf-8")
            if target.exists():
                shutil.copymode(target, new)
            new.replace(target)
        finally:
            with contextlib.suppress(OSError):
                new.unlink()
    except (OSError, RuntimeError, ValueError) as e:  # RuntimeError: a link to itself
        raise SettingsError(f"cannot change {path}: {e}") from e


def _set_line(text: str, table: str, key: str, value: str) -> str:
    """Set a key of a table in TOML text, by its line; a comment behind it stays."""
    lines = text.splitlines()
    headers = [i for i, line in enumerate(lines) if line.lstrip().startswith("[")]
    start = next((i for i in headers if re.match(rf"\s*\[\s*{table}\s*\]", lines[i])), None)
    if start is None:
        return "\n".join([*lines, "", f"[{table}]", f"{key} = {value}", ""])
    end = next((i for i in headers if i > start), len(lines))
    for i in range(start + 1, end):
        if re.match(rf"\s*{key}\s*=", lines[i]):
            # A value that this does not know, a list for example, goes with its line.
            known = r"=\s*(true|false|\"[^\"]*\")"
            line, found = re.subn(known, f"= {value}", lines[i], count=1)
            lines[i] = line if found else f"{key} = {value}"
            break
    else:
        lines.insert(start + 1, f"{key} = {value}")
    return "\n".join([*lines, ""])
