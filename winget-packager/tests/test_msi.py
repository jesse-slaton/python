"""Tests for reading Windows Installer files, with the compound document replaced."""

import io
import re
import struct
from typing import Any

import olefile
import pytest

from winget_packager import msi
from winget_packager.msi import MsiProduct, read_msi

VALUES = {
    "ProductName": "App \u00e9",
    "ProductVersion": "1.10.0",
    "Manufacturer": "Vendor",
    "ProductCode": f"{{{'A' * 8}-0000-0000-0000-{'0' * 12}}}",
    "UpgradeCode": f"{{{'b' * 8}-0000-0000-0000-{'0' * 12}}}",
}


CODECS = {0: "ascii", 1252: "cp1252", 28591: "latin-1", 65001: "utf-8"}


def pack(name: str) -> str:
    """Pack a stream's name as Windows Installer does: ! first, then pairs of characters."""
    codes = [msi._CHARACTERS.index(character) for character in name]
    pairs = zip(codes[::2], codes[1::2], strict=False)
    packed = "\u4840" + "".join(chr(0x3800 + low + (high << 6)) for low, high in pairs)
    return packed + (chr(0x4800 + codes[-1]) if len(codes) % 2 else "")


def make_streams(
    values: dict[str, str], code_page: int = 1252, wide: bool = False, extra: bytes = b""
) -> dict[str, bytes]:
    """The three streams of the database that are read."""
    strings = ["x" * 200000, *(text for item in values.items() for text in item)]
    pool = struct.pack("<I", code_page | (0x80000000 if wide else 0))
    data = b""
    for text in strings:
        content = text.encode(CODECS[code_page])
        # As in the MSI file of Node.js 26: a long string has its length in a second entry
        long = len(content) > 0xFFFF
        pool += struct.pack("<HH", 0, 1) + struct.pack("<I", len(content)) if long else b""
        pool += b"" if long else struct.pack("<HH", len(content), 1)
        data += content
    width = 3 if wide else 2
    names, texts = range(2, len(strings) + 1, 2), range(3, len(strings) + 1, 2)
    table = b"".join(number.to_bytes(width, "little") for number in (*names, *texts))
    return {
        pack("_StringPool"): pool,
        pack("_StringData"): data + extra,
        pack("Property"): table,
        "\x05SummaryInformation": b"",
    }


def fake_document(monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes]) -> None:
    class FakeDocument:
        def __init__(self, file: Any) -> None:
            pass

        def __enter__(self) -> "FakeDocument":
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def listdir(self) -> list[list[str]]:
            return [*([name] for name in streams), [pack("Property"), "in a folder"]]

        def get_size(self, path: list[str]) -> int:
            return len(streams[path[0]])

        def openstream(self, path: list[str]) -> io.BytesIO:
            assert len(path) == 1
            return io.BytesIO(streams[path[0]])

    monkeypatch.setattr(olefile, "OleFileIO", FakeDocument)


@pytest.mark.parametrize("code_page", [1252, 28591, 65001])
@pytest.mark.parametrize("wide", [False, True])
def test_the_product_is_read(monkeypatch: pytest.MonkeyPatch, code_page: int, wide: bool) -> None:
    fake_document(monkeypatch, make_streams(VALUES, code_page, wide))
    assert read_msi(io.BytesIO()) == MsiProduct(*VALUES.values())


def test_only_the_text_that_is_used_must_be_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "App \u00e9".encode("cp1252")
    streams = make_streams({"Other": "App \u00e9", **VALUES, "ProductName": "App"})
    # Another code page than that of the texts: only "Other" has a byte that it does not know
    pool = pack("_StringPool")
    streams[pool] = struct.pack("<I", 65001) + streams[pool][4:]
    assert name in streams[pack("_StringData")]
    fake_document(monkeypatch, streams)
    assert read_msi(io.BytesIO()).name == "App"
    streams = make_streams(VALUES)
    streams[pool] = struct.pack("<I", 65001) + streams[pool][4:]
    fake_document(monkeypatch, streams)
    with pytest.raises(ValueError, match="Windows Installer file: UnicodeDecodeError"):
        read_msi(io.BytesIO())


def test_an_upgrade_code_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_document(monkeypatch, make_streams({k: v for k, v in VALUES.items() if k[0] != "U"}))
    assert read_msi(io.BytesIO()).upgrade_code == ""


@pytest.mark.parametrize(
    ("streams", "message"),
    [
        ({}, "KeyError"),
        (make_streams({"ProductName": "App"}), "ProductVersion"),
        (make_streams(VALUES, extra=b"x"), "do not have the size"),
        (make_streams(VALUES) | {pack("Property"): b"\xff\xff\xff\xff"}, "KeyError"),
        (make_streams(VALUES) | {pack("Property"): b"\1\0\1\0\1"}, "half a row"),
        (make_streams(VALUES) | {pack("Property"): b"\1\0"}, "half a row"),
        (make_streams(VALUES) | {pack("_StringPool"): b"\0"}, "IndexError"),
        (make_streams(VALUES) | {pack("_StringPool"): b"\x01\0\0\0\0\0\1\0"}, "StopIteration"),
    ],
)
def test_a_broken_database_is_reported(
    monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes], message: str
) -> None:
    fake_document(monkeypatch, streams)
    with pytest.raises(ValueError, match=f"not a Windows Installer file: .*{message}"):
        read_msi(io.BytesIO())


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("ProductName", "App\x1b[0m", "control characters"),
        ("ProductName", " ", "unexpected name or version: ''"),
        ("Manufacturer", "Vendor\u202e", "control characters"),
        ("ProductVersion", '1.0" OR "', "unexpected name or version"),
        ("ProductVersion", " ", "unexpected name or version"),
        ("ProductCode", "App_is1", "no GUID: 'App_is1'"),
        ("ProductCode", " ", "no GUID: ' '"),
        ("UpgradeCode", "{B}", "no GUID: '{B}'"),
    ],
)
def test_text_is_checked_as_in_a_manifest(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    fake_document(monkeypatch, make_streams({**VALUES, name: value}, code_page=65001))
    with pytest.raises(ValueError, match=re.escape(message)):
        read_msi(io.BytesIO())


def test_text_becomes_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_document(monkeypatch, make_streams({**VALUES, "ProductName": " My \r\n App "}))
    assert read_msi(io.BytesIO()).name == "My App"


def test_a_table_has_a_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_document(monkeypatch, make_streams(VALUES))
    for name, limit in (("!_StringData", 200000), ("!Property", 10)):
        with monkeypatch.context() as context:
            context.setitem(msi._LIMITS, name, limit)
            with pytest.raises(ValueError, match=f"{name[1:]} has more than {limit:,} bytes"):
                read_msi(io.BytesIO())


def test_a_folder_that_is_nested_too_deeply_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: object) -> None:
        raise RecursionError

    monkeypatch.setattr(olefile, "OleFileIO", fail)
    with pytest.raises(ValueError, match="not a Windows Installer file: RecursionError"):
        read_msi(io.BytesIO())


def test_another_file_is_reported() -> None:
    with pytest.raises(ValueError, match="not a Windows Installer file: NotOleFileError"):
        read_msi(io.BytesIO(b"MZ" * 2000))
