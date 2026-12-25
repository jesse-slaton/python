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
# Windows' numbers of code pages that Python knows by another name. 0 is for plain ASCII, and
# UTF-8 reads that too
_ENCODINGS = {
    **dict.fromkeys((0, 65001), "utf-8"),
    **{28590 + part: f"iso8859-{part}" for part in (*range(1, 10), 13, 15)},
    **{20127: "ascii", 20866: "koi8-r", 21866: "koi8-u", 51949: "euc-kr", 54936: "gb18030"},
}
_PROPERTIES = ("ProductName", "ProductVersion", "Manufacturer", "ProductCode", "UpgradeCode")
# Bytes of the streams that are read. The largest seen are a few megabytes, and a few
# kilobytes for the properties. A damaged file can say more
_LIMITS = {
    "!_StringPool": 64 * 1024**2,
    "!_StringData": 64 * 1024**2,
    "!Property": 1024**2,
}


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


def _read_strings(pool: bytes, data: bytes, wanted: set[int]) -> dict[int, bytes]:
    """Return some strings of the database by their number, as the tables refer to them.

    There can be very many others, and some have bytes that their code page does not know.
    """
    strings, position, entries = {0: b""}, 0, struct.iter_unpack("<HH", pool[4:])
    for number, (size, references) in enumerate(entries, start=1):
        length = size
        if length == 0 and references:
            # A string of 64 KB or more: the next entry is its length, in 32 bits
            low, high = next(entries)
            length = high << 16 | low
        if number in wanted:
            strings[number] = data[position : position + length]
        position += length
    if position != len(data):
        raise ValueError("its strings do not have the size that it says")
    return strings


def _read_properties(pool: bytes, data: bytes, table: bytes) -> dict[str, str]:
    """Return the values of the properties in _PROPERTIES that the database has."""
    # Each column is stored as a whole. A number has 3 bytes when there are many strings
    width = 3 if pool[3] & 0x80 else 2
    if len(table) % (2 * width):
        raise ValueError("its table of properties has half a row")
    numbers = [
        int.from_bytes(table[start : start + width], "little")
        for start in range(0, len(table), width)
    ]
    strings = _read_strings(pool, data, set(numbers))
    rows = len(numbers) // 2
    found = {strings[numbers[row]]: strings[numbers[rows + row]] for row in range(rows)}
    (code_page,) = struct.unpack_from("<I", pool)
    code_page &= 0x7FFFFFFF
    encoding = _ENCODINGS.get(code_page, f"cp{code_page}")
    names = [name for name in _PROPERTIES if name.encode() in found]
    return {name: found[name.encode()].decode(encoding) for name in names}


def read_msi(file: IO[bytes]) -> MsiProduct:
    """Read the product's properties.

    Raises:
        ValueError: If this is not a Windows Installer file, or it has no product
    """
    try:
        with olefile.OleFileIO(file) as document:
            paths = {_stream_name(path[0]): path for path in document.listdir() if len(path) == 1}
            for name, limit in _LIMITS.items():
                if document.get_size(paths[name]) > limit:
                    raise ValueError(f"{name[1:]} has more than {limit:,} bytes")
            pool, data, table = (document.openstream(paths[name]).read() for name in _LIMITS)
        properties = _read_properties(pool, data, table)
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
    except (
        *(LookupError, OSError, RecursionError, StopIteration, ValueError),
        struct.error,
    ) as error:
        raise ValueError(f"This is not a Windows Installer file: {error!r}") from error
