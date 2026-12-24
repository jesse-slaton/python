"""Property tests for the code that reads or writes untrusted catalog text."""

import html
import json
import re
from datetime import date, datetime
from typing import Any
from unittest import mock

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from update_catalog_fetcher.catalog_client import UpdateCatalogClient
from update_catalog_fetcher.metadata_generator import MetadataGenerator
from update_catalog_fetcher.models import WindowsUpdate, validate_kb
from update_catalog_fetcher.script_generator import PowerShellScriptGenerator

# No per-example deadline: a cold start can pause one example for over 200 ms,
# and these tests make no claim about speed. Other settings stay (such as CI's).
settings.register_profile("no-deadline", settings.default, deadline=None)
settings.load_profile("no-deadline")

VALID_KB = re.compile(r"([Kk][Bb])?[0-9]+")
kbs = st.from_regex(VALID_KB, fullmatch=True)
# Random text alone almost never holds a comment marker.
catalog_text = st.lists(st.text() | st.sampled_from(["#>", "<#"])).map("".join)
updates = st.builds(
    WindowsUpdate,
    title=catalog_text,
    kb=st.none() | kbs,
    products=catalog_text,
    classification=catalog_text,
    last_updated=st.just(datetime(2024, 1, 9)),
    version=st.none() | st.text(),
    size=st.text(),
    update_id=catalog_text,
    architecture=st.none() | st.sampled_from(["x64", "x86", "ARM64"]),
    download_url=st.none(),
)


def search(body: str) -> list[WindowsUpdate]:
    session = mock.Mock(headers={})
    session.get.return_value = mock.Mock(text=body)
    return list(UpdateCatalogClient(session=session).search(query="q"))


def page(*cells: str) -> str:
    row = "".join(f"<td>{cell}</td>" for cell in cells)
    return f'<table id="ctl00_catalogBody_updateMatches"><tr>{row}</tr></table>'


@given(st.text() | st.from_regex(VALID_KB))
@example("KB\u0663")  # a digit, but not an ASCII one
@example("\u212ab1")  # the Kelvin sign equals K when case is ignored
@example("KB1\n")
def test_validate_kb_accepts_only_ascii_kb_numbers(text: str) -> None:
    if VALID_KB.fullmatch(text):
        assert validate_kb(text) == text
    else:
        with pytest.raises(ValueError, match="invalid KB identifier"):
            validate_kb(text)


@given(st.text(), st.from_regex(r"[Kk][Bb][0-9]+", fullmatch=True), st.text())
@example("KB\u0663 ", "KB1", "")
@example("KB12\u0663", "KB1", "")
def test_a_kb_in_the_title_is_found_and_valid(before: str, kb: str, after: str) -> None:
    title = html.escape(f"{before} {kb} {after}")
    [update] = search(page("", title, "", "", "1/9/2024", "", "1 MB", ""))
    assert update.kb is not None
    assert validate_kb(update.kb) == update.kb
    assert re.search(rf"{update.kb}(?!\d)", title)


@given(st.lists(st.text(), max_size=9), st.booleans())
def test_any_result_row_is_parsed_or_skipped(cells: list[str], dated: bool) -> None:
    if dated:
        cells[4:5] = ["1/9/2024"]
    assert len(search(page(*map(html.escape, cells)))) <= 1


words = st.text(st.characters(categories=["L", "N", "P", "S"]))


@given(words, words, words, st.dates())
def test_a_padded_row_round_trips(products: str, kind: str, version: str, day: date) -> None:
    title = "Update for x64 (KB5034441)"
    values = [title, products, kind, f"{day:%m/%d}/{day.year:04}", version, "1 MB"]
    padded = [f"\r\n   {html.escape(value)}\n  " for value in values]
    [update] = search(page("", *padded, '<input id="u">'))
    assert update == WindowsUpdate(
        title=title,
        kb="KB5034441",
        products=products,
        classification=kind,
        last_updated=datetime(day.year, day.month, day.day),
        version=None if version.lower() == "n/a" else version or None,
        size="1 MB",
        update_id="u",
        architecture="x64",
    )


@given(st.text() | st.from_regex(r"[0-9.,]+ ?[KMGT]?B"))
@example("9" * 400 + " MB")
def test_every_size_gives_a_positive_whole_number(size: str) -> None:
    assert MetadataGenerator._parse_size_to_mb(size) >= 1


@given(updates, st.booleans(), st.booleans())
def test_catalog_text_never_leaves_the_script_header(
    update: WindowsUpdate, quiet: bool, no_restart: bool
) -> None:
    options: dict[str, Any] = {"quiet": quiet, "no_restart": no_restart}
    plain = WindowsUpdate(**{**vars(update), "title": "", "products": ""})
    plain.classification = plain.update_id = ""
    for generate in (
        lambda u: PowerShellScriptGenerator.generate_install_script(u, "u.msu", **options),
        lambda u: PowerShellScriptGenerator.generate_remove_script(u, **options),
    ):
        header, code = generate(update).split("#>", 1)
        assert header.startswith("<#")
        assert code == generate(plain).split("#>", 1)[1]


@given(updates)
def test_metadata_survives_json(update: WindowsUpdate) -> None:
    metadata = MetadataGenerator.generate_metadata(update, "i.ps1", "r.ps1", "u.msu").to_dict()
    assert json.loads(json.dumps(metadata)) == metadata
    assert len(metadata["productName"]) <= 100
