"""Tests for scripts/docs_reference.py, on a small repository and on this one."""

import importlib.util
import re
import shutil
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
        """Open the box when count > limit.

        Args:
            hard: Pull harder

        Returns:
            The box
        """

    def shut(self) -> None:
        """Shut the box.

        Returns:
            The box
        """


def _private() -> None:
    """Hidden."""
'''
MARKDOWN = '''"""Do it in steps.

1. Read the [style
   guide](https://example.com/style)
2. Run `go <NAME>`, *then* stop

```python
go("x") >= 1
```
"""


def go(mode: str) -> str:
    """Go.

    Args:
        mode: One of these:

            1. fast
            2. slow
    """
'''
COMMAND = '"""Do a thing.\n\nUsage:\n    cmd <FILE>\n"""\n\n\ndef run() -> None:\n    """Run."""\n'
PARSER = '''"""A command."""

import argparse


def {name}():
    """Build the parser."""
    return argparse.ArgumentParser()
'''


CONFIG = """
[project]
site_name = "Test"
[project.plugins.mkdocstrings.handlers.python]
paths = ["packagemanager-tui", "scripts"]
[project.plugins.mkdocstrings.handlers.python.options]
show_root_heading = true
"""

# Only the docs session installs the site generator, and it runs this file too.
needs_generator = pytest.mark.skipif(
    importlib.util.find_spec("zensical") is None, reason="needs the docs lock"
)


def repository(root: Path) -> Path:
    """Write a small repository with two library modules and one command."""
    subprocess.run(["git", "init", "-q", str(root)], check=True)  # noqa: S603, S607
    write(root, "packagemanager-tui/box.py", MODULE)
    write(root, "packagemanager-tui/steps.py", MARKDOWN)
    write(root, "scripts/cmd.py", COMMAND)
    write(root, "tests/test_box.py", "")
    write(root, "docs/index.md", "# Home\n")
    write(root, "zensical.toml", CONFIG)
    return root


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return repository(tmp_path)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The small repository with its site, built once because a build takes a second."""
    root = repository(tmp_path_factory.mktemp("template"))
    docs_reference.write_pages(root, docs_reference.pages(root))
    docs_reference.build(root)
    return root


@pytest.fixture
def built(template: Path, tmp_path: Path) -> Path:
    """A copy of the small repository with its current site."""
    return shutil.copytree(template, tmp_path / "built")


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def edit(path: Path, old: str, new: str) -> None:
    """Replace the last occurrence of `old` in a file."""
    head, found, tail = path.read_text(encoding="utf-8").rpartition(old)
    assert found
    path.write_text(head + new + tail, encoding="utf-8")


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


@pytest.mark.parametrize(
    "source",
    [
        "import argparse\nargparse.ArgumentParser()",
        "import argparse as a\na.ArgumentParser()",
        "from argparse import ArgumentParser\nArgumentParser()",
        "from argparse import ArgumentParser as Parser\nParser()",
        "def f():\n    from argparse import Action, ArgumentParser as P\n    return P()",
    ],
)
def test_parser_is_found_under_any_name(source: str) -> None:
    assert docs_reference.uses_argparse(source)


def test_other_calls_are_not_parsers() -> None:
    source = "from argparse import Namespace as Parser\nfrom x import ArgumentParser as P\n"
    assert not docs_reference.uses_argparse(source + "Parser()\nP()\n")
    # A call without a name, in a module that imports the class without an alias.
    source = "from argparse import ArgumentParser\n(lambda: None)()\n"
    assert not docs_reference.uses_argparse(source)


def check(root: Path) -> list[str]:
    return docs_reference.problems(root, root / "site")


@needs_generator
def test_current_site_has_no_problems(built: Path) -> None:
    assert check(built) == []


@needs_generator
def test_missing_page_is_reported(built: Path) -> None:
    page = built / "site/reference/scripts/index.html"
    page.unlink()
    assert check(built) == [f"{page}: not built"]


@needs_generator
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Pull harder", "Pull softly"),
        ("count > limit", "count >= limit"),
        ("def _private", "def public"),
    ],
)
def test_changed_source_makes_the_site_stale(built: Path, old: str, new: str) -> None:
    edit(built / "packagemanager-tui/box.py", old, new)
    (problem,) = check(built)
    assert "packagemanager-tui/index.html: not what the current sources give" in problem


@needs_generator
def test_text_lost_from_one_section_is_reported(built: Path) -> None:
    page = built / "site/reference/packagemanager-tui/index.html"
    edit(page, "The box", "")
    assert "The box" in page.read_text(encoding="utf-8")
    assert len(check(built)) == 1


@needs_generator
def test_check_rejects_a_removed_docstring(built: Path) -> None:
    edit(built / "scripts/cmd.py", '"""Run."""', "...")
    with pytest.raises(ValueError, match=r"add a docstring to cmd\.run$"):
        check(built)


@needs_generator
def test_text_the_docstring_parser_drops_is_reported(built: Path) -> None:
    dropped = "Tools for tests.\n\nClasses:\n    always  kept: one\n    strict  dropped\n"
    edit(built / "packagemanager-tui/box.py", "Tools for tests.", dropped)
    assert "strict  dropped" in check(built)[0]


@needs_generator
def test_the_site_settings_show_every_part_of_a_docstring(root: Path) -> None:
    """Build with this repository's settings: --check cannot see what they always leave out."""
    settings = (REPO_ROOT / "zensical.toml").read_text(encoding="utf-8")
    settings = re.sub(r"(?ms)^nav = \[.*?^\]\n", "", settings)
    raises = "Returns:\n            The box\n\n        Raises:\n            ValueError: Too heavy\n"
    write(root, "zensical.toml", settings)
    write(
        root, "packagemanager-tui/box.py", MODULE.replace("Returns:\n            The box\n", raises)
    )
    docs_reference.write_pages(root, docs_reference.pages(root))
    docs_reference.build(root)
    page = docs_reference.built_page(root / "site", "packagemanager-tui.md")
    html = page.read_text(encoding="utf-8")
    for text in ("Tools for tests.", "A box.", "Shut the box.", "Pull harder"):
        assert text in html
    assert (html.count("The box"), html.count("Too heavy")) == (2, 2)


@needs_generator
def test_object_hidden_by_the_settings_is_reported(built: Path) -> None:
    write(built, "zensical.toml", CONFIG + 'filters = ["!^shut$"]\n')
    assert "packagemanager-tui.md: box.Box.shut is missing" in check(built)


def test_help_of_both_tools() -> None:
    pages = docs_reference.pages(REPO_ROOT)
    assert "--os-edition-id" in pages["cli/update-catalog-fetcher.md"]
    assert "usage: packagemanager-tui " in pages["cli/packagemanager-tui.md"]
