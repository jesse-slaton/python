"""Reads what a Windows Installer file (.msi) says about its product.

These are the values that Windows puts in the list of installed software, so they are
better than those of a manifest. The file is a compound document with a small database:
https://learn.microsoft.com/en-us/windows/win32/msi/property-table
"""

import struct
from dataclasses import dataclass
from typing import IO

import olefile

from .manifest import VERSION, _text
from .matching import is_guid

# The names of a database's streams are packed: two of these characters in one
_PAIRS, _SINGLES, _TABLE = 0x3800, 0x4800, 0x4840  # where these start in Unicode
_CHARACTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._"
_UTF8 = 65001
# Bytes of one stream. The largest seen are a few megabytes, and a damaged file can say more
_MAX_STREAM = 64 * 1024**2


@dataclass(frozen=True)
class MsiProduct:
    """The product in a Windows Installer file."""

    name: str
    version: str
    publisher: str
    product_code: str
    upgrade_code: str


def _stream_name(packed: str) -> str:
    """Return the name of a stream as the Windows Installer writes it in its functions."""
    name = ""
    for character in packed:
        code = ord(character)
        if _PAIRS <= code < _SINGLES:
            name += _CHARACTERS[code - _PAIRS & 63] + _CHARACTERS[code - _PAIRS >> 6]
        elif _SINGLES <= code < _TABLE:
            name += _CHARACTERS[code - _SINGLES]
        else:
            name += "!" if code == _TABLE else character
    return name


def _read_strings(pool: bytes, data: bytes) -> list[str]:
    """Return all strings of the database; the tables refer to them by number."""
    (code_page,) = struct.unpack_from("<I", pool)
    code_page &= 0x7FFFFFFF
    encoding = f"cp{code_page}" if code_page not in (0, _UTF8) else "utf-8"
    strings, position, entries = [""], 0, struct.iter_unpack("<HH", pool[4:])
    for length, references in entries:
        if length == 0 and references:
            # A string of 64 KB or more: the next entry is its length, in 32 bits
            low, high = next(entries)
            length = high << 16 | low  # noqa: PLW2901
        strings.append(data[position : position + length].decode(encoding, "replace"))
        position += length
    if position != len(data):
        raise ValueError("its strings do not have the size that it says")
    return strings


def read_msi(file: IO[bytes]) -> MsiProduct:
    """Read the product's properties.

    Raises:
        ValueError: If this is not a Windows Installer file, or it has no product
    """
    try:
        with olefile.OleFileIO(file) as document:
            paths = {_stream_name(path[0]): path for path in document.listdir() if len(path) == 1}
            found = [paths[name] for name in ("!_StringPool", "!_StringData", "!Property")]
            if max(map(document.get_size, found)) > _MAX_STREAM:
                raise ValueError(f"it has a table of more than {_MAX_STREAM:,} bytes")
            pool, data, table = (document.openstream(path).read() for path in found)
        strings = _read_strings(pool, data)
        # Each column is stored as a whole. A number has 3 bytes when there are many strings
        width = 3 if pool[3] & 0x80 else 2
        numbers = [
            int.from_bytes(table[start : start + width], "little")
            for start in range(0, len(table), width)
        ]
        rows = len(numbers) // 2
        properties = {strings[numbers[row]]: strings[numbers[rows + row]] for row in range(rows)}
        # The values end up in the same scripts and rules as those of a manifest
        product = MsiProduct(
            name=_text(properties["ProductName"]),
            version=properties["ProductVersion"].strip(),
            publisher=_text(properties["Manufacturer"]),
            product_code=properties["ProductCode"],
            upgrade_code=properties.get("UpgradeCode", ""),
        )
        if not product.name or VERSION.fullmatch(product.version) is None:
            raise ValueError(
                f"an unexpected name or version: {product.name!r}, {product.version!r}"
            )
        for code in (product.product_code, *filter(None, [product.upgrade_code])):
            if not is_guid(code):
                raise ValueError(f"a code that is no GUID: {code!r}")
        return product
    except (OSError, LookupError, StopIteration, struct.error, ValueError) as error:
        raise ValueError(f"This is not a Windows Installer file: {error!r}") from error
