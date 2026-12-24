"""Tests for scripts/docs_reference.py, on a small repository and on this one."""

import html
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import docs_reference

REPO_ROOT = Path(__file__).resolve().parent.parent

MODULE = '''"""Tools for tests."""


class Box:
    """A box."""

    def open(self, hard: bool) -> None:
        """Open the box.

        Args:
            hard: Pull harder
        """



def _private() -> None:
    """Hidden."""
'''
COMMAND = '"""Do a thing.\n\nUsage:\n    cmd <FILE>\n"""\n\n\ndef run() -> None:\n    """Run."""\n'
PARSER = '''"""A command."""

import argparse


def {name}():
    """Build the parser."""
    return argparse.ArgumentParser()
'''


# Only the docs session installs the Markdown renderer, and it runs this file too.
needs_renderer = pytest.mark.skipif(
    importlib.util.find_spec("zensical") is None, reason="needs the docs lock"
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A repository with one library module and one command."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    write(tmp_path, "packagemanager-tui/box.py", MODULE)
    write(tmp_path, "scripts/cmd.py", COMMAND)
    write(tmp_path, "tests/test_box.py", "")
    return tmp_path


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(root: Path, page: str, ids: list[str], text: str) -> None:
    """Write a page the way the site generator would."""
    anchors = "".join(f'<h2 id="{name}"></h2>' for name in ids)
    write(root, f"site/reference/{page}/index.html", anchors + html.escape(text))


def build_all(root: Path) -> None:
    text = "Tools for tests. A box. Open the box. Parameters: hard bool Pull harder"
    build(root, "packagemanager-tui", ["box", "box.Box", "box.Box.open"], text)
    build(root, "scripts", ["cmd", "cmd.run"], "Do a thing. Usage: cmd <FILE> Run.")


def test_pages_list_every_module(root: Path) -> None:
    pages = docs_reference.pages(root)
    assert "::: box\n" in pages["packagemanager-tui.md"]
    assert set(pages) == {f"{project}.md" for project in docs_reference.PROJECTS}


def test_usage_docstring_is_shown_verbatim(root: Path) -> None:
    page = docs_reference.pages(root)["scripts.md"]
    assert "```text\nDo a thing.\n\nUsage:\n    cmd <FILE>\n```" in page
    assert "::: cmd.run\n" in page


def test_file_outside_every_project_is_an_error(root: Path) -> None:
    write(root, "new-tool/main.py", "")
    with pytest.raises(ValueError, match=r"new-tool/main\.py: add its directory"):
        docs_reference.pages(root)


def test_parser_without_a_command_name_is_an_error(root: Path) -> None:
    write(root, "scripts/extra_cli.py", PARSER.format(name="build_parser"))
    with pytest.raises(ValueError, match="extra_cli: add the command"):
        docs_reference.pages(root)


def test_parser_outside_build_parser_is_an_error(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "scripts/hidden_cli.py", PARSER.format(name="other"))
    monkeypatch.setitem(docs_reference.COMMANDS, "hidden_cli", "hidden")
    with pytest.raises(ValueError, match=r"hidden_cli: move its ArgumentParser"):
        docs_reference.pages(root)


def test_public_object_without_a_docstring_is_an_error(root: Path) -> None:
    bare = (
        '"""M."""\n\n\nclass Lid:\n    """L."""\n\n    def shut(self): ...\n\n\ndef lift(): ...\n'
    )
    write(root, "packagemanager-tui/lid.py", bare)
    with pytest.raises(ValueError, match=r"add a docstring to lid\.Lid\.shut, lid\.lift$"):
        docs_reference.pages(root)


def test_module_without_a_docstring_is_an_error(root: Path) -> None:
    write(root, "packagemanager-tui/lid.py", "")
    with pytest.raises(ValueError, match=r"add a docstring to lid$"):
        docs_reference.pages(root)


@needs_renderer
def test_current_site_has_no_problems(root: Path) -> None:
    build_all(root)
    assert docs_reference.problems(root, root / "site") == []


@needs_renderer
def test_missing_page_is_reported(root: Path) -> None:
    build_all(root)
    (root / "site/reference/scripts/index.html").unlink()
    found = docs_reference.problems(root, root / "site")
    assert [problem.partition(": ")[2] for problem in found] == [
        "cmd is missing",
        "cmd.run is missing",
    ]


@needs_renderer
@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("Pull harder", "Pull softly", "box.Box.open lacks this docstring line: Pull softly"),
        ("def _private() -> None:", "def public() -> None:", "box.public is missing"),
    ],
)
def test_changed_source_makes_the_site_stale(root: Path, old: str, new: str, problem: str) -> None:
    build_all(root)
    write(root, "packagemanager-tui/box.py", MODULE.replace(old, new))
    found = docs_reference.problems(root, root / "site")
    assert len(found) == 1
    assert problem in found[0]


MARKDOWN = """Do it in steps.

1. Read the [style
   guide](https://example.com/style)
2. Run `go <NAME>`, *then* stop

- [ ] An open item

```python
go("x")
```

Args:
    mode: One of these:

        1. fast
        2. slow
    name (str): See [the list][names]

Returns:
    The result, as in https://example.com/result

[names]: https://example.com/names
"""
SHOWN = (
    'Do it in steps. Read the style guide Run go <NAME>, then stop An open item go("x") '
    "Parameters: mode One of these: fast slow name str See the list "
    "Returns: The result, as in https://example.com/result"
)


@needs_renderer
def test_valid_markdown_in_a_docstring_passes() -> None:
    shown = docs_reference._letters(SHOWN)
    assert docs_reference.lost_lines(MARKDOWN, shown) == []
    assert docs_reference.lost_lines(MARKDOWN, shown.replace("slow", "")) == ["slow"]
    assert docs_reference.lost_lines(MARKDOWN, shown.replace("thelist", "")) == ["See the list"]


def test_help_of_both_tools_is_checked(tmp_path: Path) -> None:
    pages = docs_reference.pages(REPO_ROOT)
    assert "--os-edition-id" in pages["cli/update-catalog-fetcher.md"]
    assert "usage: packagemanager-tui " in pages["cli/packagemanager-tui.md"]

    def missing() -> list[str]:
        found = docs_reference.problems(REPO_ROOT, tmp_path / "site")
        return [problem for problem in found if "the current help of" in problem]

    assert len(missing()) == 2
    for project in ("packagemanager-tui", "update-catalog-fetcher"):
        build(tmp_path, f"cli/{project}", [], pages[f"cli/{project}.md"])
    assert missing() == []
