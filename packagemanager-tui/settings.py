"""The settings file: the package sources and the theme, as TOML in the user's configuration folder."""

import contextlib
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from package_manager import PackageSource

# The name of each source in the file.
KEYS = {PackageSource.WINGET: "winget", PackageSource.PSGALLERY: "powershell_gallery"}
BOM = "\ufeff"  # Windows editors can put it in front, which TOML does not allow
# A value on one line whose end is certain: a string without quotes or escapes in it, a list
# of plain values, or one plain value such as true or 12.
VALUE = r"""(?:"[^"\\]*"|'[^']*'|\[[^][{}"'#]*\]|[^][{}"'#\s]+)"""
# The themes by their name in the file, with Textual's own names.
THEMES = {"dark": "textual-dark", "light": "textual-light"}


class SettingsError(Exception):
    """The settings file cannot be used; the message says why."""


def settings_path() -> Path:
    """Return where the settings file belongs; it need not exist."""
    if sys.platform == "win32":
        folder = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    else:
        folder = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(folder) / "packagemanager-tui" / "settings.toml"


def _read_table(path: Path, table: str) -> dict[str, Any]:
    """Return a table of the file; an empty one when the file or the table is missing.

    Raises:
        SettingsError: If the file is there but cannot be read or understood
    """
    try:
        # Windows editors can put a byte order mark in front, which TOML does not allow.
        values = tomllib.loads(path.read_text(encoding="utf-8-sig")).get(table, {})
    except FileNotFoundError:
        return {}
    except (OSError, RecursionError, ValueError) as e:  # RecursionError: nested too deeply
        raise SettingsError(f"cannot read {path}: {e}") from e
    if not isinstance(values, dict):
        raise SettingsError(f"cannot use {path}: {table} must be a table")
    return values


def load_sources(path: Path) -> set[PackageSource]:
    """Read which sources are on.

    Args:
        path: The settings file

    Returns:
        The sources that are on; one that the file does not mention is on

    Raises:
        SettingsError: If the file is there but cannot be read or understood
    """
    sources = _read_table(path, "sources")
    for key in KEYS.values():
        if not isinstance(sources.get(key, True), bool):
            raise SettingsError(f"cannot use {path}: {key} must be true or false")
    return {source for source, key in KEYS.items() if sources.get(key, True)}


def save_sources(path: Path, changes: Mapping[PackageSource, bool]) -> None:
    """Save which sources were turned on or off.

    Args:
        path: The settings file; it and its folder are created when needed
        changes: The new state of each source that was changed. The others stay as they are
            in the file, where another running application can have changed them.

    Raises:
        SettingsError: If the file cannot be changed
    """
    _change(path, "sources", {KEYS[source]: on for source, on in changes.items()})


def load_theme(path: Path) -> str:
    """Read the theme.

    Args:
        path: The settings file

    Returns:
        "dark" or "light"; dark when the file does not mention it

    Raises:
        SettingsError: If the file is there but cannot be read or understood
    """
    theme = _read_table(path, "display").get("theme", "dark")
    if theme not in ("dark", "light"):
        raise SettingsError(f'cannot use {path}: theme must be "dark" or "light"')
    return str(theme)


def save_theme(path: Path, theme: str) -> None:
    """Save the theme.

    Args:
        path: The settings file; it and its folder are created when needed
        theme: "dark" or "light"

    Raises:
        SettingsError: If the file cannot be changed
    """
    _change(path, "display", {"theme": theme})


def _change(path: Path, table: str, values: dict[str, bool | str]) -> None:
    """Change values in the file in one step, and leave everything else in it as it is.

    Raises:
        SettingsError: If the file cannot be read or written, somebody else changed it
            meanwhile, or it is laid out in a way that this does not know; then it stays
            as it is
    """
    try:
        target = path.resolve()  # a link stays a link to the file with the new values
        before = None
        text = "# Settings of packagemanager-tui.\n"
        with contextlib.suppress(FileNotFoundError):
            before = target.read_bytes()
            text = before.decode()
        mark = BOM if text.startswith(BOM) else ""
        text = text.removeprefix(BOM)
        wanted = tomllib.loads(text)
        if not isinstance(wanted.setdefault(table, {}), dict):
            raise ValueError(f"{table} is not a table")
        wanted[table].update(values)
        for key, value in values.items():
            text = _set_line(text, table, key, json.dumps(value))  # TOML writes these the same
        result = tomllib.loads(text)
        # The types too, because 1 == True
        types = {key: type(value) for key, value in result.get(table, {}).items() if key in values}
        if result != wanted or types != {key: type(value) for key, value in values.items()}:
            raise ValueError("unknown layout")
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, prefix="settings-", delete=False) as file:
            new = Path(file.name)
        try:
            new.write_bytes((mark + text).encode())
            if before is not None:
                if hasattr(os, "chown"):
                    os.chown(new, target.stat().st_uid, target.stat().st_gid)
                shutil.copymode(target, new)
            if (target.read_bytes() if target.exists() else None) != before:
                raise ValueError("it was changed meanwhile")
            new.replace(target)
        finally:
            with contextlib.suppress(OSError):
                new.unlink()
    except (OSError, RuntimeError, ValueError) as e:  # RuntimeError: a link to itself
        raise SettingsError(f"cannot change {path}: {e}") from e


def _set_line(text: str, table: str, key: str, value: str) -> str:
    """Set a key of a table in TOML text, by its line. Everything else stays as it is."""
    # Only at \n: splitlines() would also split at characters that can be in a comment.
    lines = text.split("\n")
    end_of_line = "\r" if lines[0].endswith("\r") else ""
    entry = f"{key} = {value}{end_of_line}"
    headers = [i for i, line in enumerate(lines) if line.lstrip().startswith("[")]
    start = next((i for i in headers if re.match(rf"\s*\[\s*{table}\s*\]", lines[i])), None)
    if start is None:
        new = [end_of_line, f"[{table}]{end_of_line}"]
        if lines[-1]:  # no line feed at the end, and none is added there
            return "\n".join([*lines[:-1], lines[-1] + end_of_line, *new, f"{key} = {value}"])
        return "\n".join([*lines[:-1], *new, entry, ""])
    end = next((i for i in headers if i > start), len(lines))
    for i in range(start + 1, end):
        if re.match(rf"\s*{key}\s*=", lines[i]):
            parts = re.fullmatch(rf"(\s*{key}\s*=\s*){VALUE}(\s*(?:#.*)?)", lines[i])
            if parts is None:
                raise ValueError(f"unknown layout of {key}")
            lines[i] = f"{parts[1]}{value}{parts[2]}"
            break
    else:
        lines.insert(start + 1, entry)
    return "\n".join(lines)
