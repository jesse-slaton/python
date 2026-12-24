"""Both spellings of the install verbosity option parse to the same dest."""

import pytest

from update_catalog_fetcher.cli import build_parser


@pytest.mark.parametrize("flag", ["--verbose-install", "--verbose"])
def test_verbose_spellings(flag: str) -> None:
    args = build_parser().parse_args(["--kb", "KB1", flag])
    assert args.verbose is True


def test_verbose_default_off() -> None:
    assert build_parser().parse_args(["--kb", "KB1"]).verbose is False


@pytest.mark.parametrize("kb", ["KB5034441$(calc)", "../KB1", "", "KB"])
def test_kb_must_be_a_kb_number(kb: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--kb", kb])
    assert exc.value.code == 2
    assert "invalid KB identifier" in capsys.readouterr().err
