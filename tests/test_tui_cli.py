"""Both -v and -V print the version."""

import pytest

from packagemanager_tui import VERSION, build_parser


@pytest.mark.parametrize("flag", ["-v", "-V", "--version"])
def test_version_spellings(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args([flag])
    assert exc.value.code == 0
    assert VERSION in capsys.readouterr().out
