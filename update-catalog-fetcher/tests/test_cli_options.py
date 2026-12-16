"""Both spellings of the install verbosity option parse to the same dest."""

import pytest

from update_catalog_fetcher.cli import build_parser


@pytest.mark.parametrize("flag", ["--verbose-install", "--verbose"])
def test_verbose_spellings(flag: str) -> None:
    args = build_parser().parse_args(["--kb", "KB1", flag])
    assert args.verbose is True


def test_verbose_default_off() -> None:
    assert build_parser().parse_args(["--kb", "KB1"]).verbose is False
