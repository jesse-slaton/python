#!/usr/bin/env python3
"""Generate the reference pages of the documentation site, and check the built ones.

For every directory in PROJECTS this writes a page that lists its modules for
mkdocstrings, which renders their docstrings during the site build, and a page with
the help text of each argument parser. The pages are never committed. New modules
appear on their own. A Python file outside PROJECTS, a parser without an entry in
COMMANDS and a public object without a docstring are errors, so nothing is left out in
silence.

Usage:
    python scripts/docs_reference.py            # write docs/reference/
    python scripts/docs_reference.py --check    # compare site/ with the sources

The check fails when the built site lacks a page, a public module, class or function, a
line of a docstring, or the current help text. Exits 1 on any problem and 0
when clean. Importing the parsers needs the packages the two tools depend on.
"""

import ast
import functools
import importlib
import re
import shutil
import subprocess  # nosec B404  # fixed argv, no shell
import sys
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

# Top-level directories with a reference page; each is an import root.
PROJECTS = {
    "packagemanager-tui": "Package Manager TUI",
    "update-catalog-fetcher": "Update Catalog Fetcher",
    "scripts": "Repository scripts",
}
# Python files that get no reference page.
NOT_DOCUMENTED = re.compile(
    r"noxfile\.py|\.claude/.*|(.*/)?tests/.*"
    # Sends a request when imported; a scratch tool, not part of the package.
    r"|update-catalog-fetcher/debug_search\.py"
)
# Module with a build_parser() function -> the command a user types.
COMMANDS = {
    "packagemanager_tui": "packagemanager-tui",
    "update_catalog_fetcher.cli": "update-catalog-fetcher",
}
HELP_WIDTH = 90


class _Page(HTMLParser):
    """Collect the element ids and the text of a built page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.text = ""
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ids.update(value for name, value in attrs if name == "id" and value)

    def handle_data(self, data: str) -> None:
        self.text += data


def modules(root: Path) -> dict[str, dict[str, Path]]:
    """Return the modules of each project as {project: {module name: file}}.

    Raises:
        ValueError: If a Python file belongs to no project and is not excluded.
    """
    listing = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    found: dict[str, dict[str, Path]] = {project: {} for project in PROJECTS}
    for name in sorted(listing.splitlines()):
        if NOT_DOCUMENTED.fullmatch(name) or not (root / name).exists():
            continue
        project, *parts = PurePosixPath(name).with_suffix("").parts
        if project not in PROJECTS:
            raise ValueError(f"{name}: add its directory to PROJECTS or to NOT_DOCUMENTED")
        if parts[-1] == "__init__":
            parts.pop()
        found[project][".".join(parts)] = root / name
    return found


def help_text(root: Path, project: str, module: str) -> str:
    """Return the --help output of a module's argument parser.

    Raises:
        ValueError: If the module has no entry in COMMANDS or no build_parser().
    """
    if module not in COMMANDS:
        raise ValueError(f"{module}: add the command it provides to COMMANDS")
    sys.path.insert(0, str(root / project))
    try:
        build_parser = getattr(importlib.import_module(module), "build_parser", None)
    finally:
        sys.path.remove(str(root / project))
    if build_parser is None:
        raise ValueError(f"{module}: move its ArgumentParser into a build_parser() function")
    parser = build_parser()
    parser.prog = COMMANDS[module]
    parser.formatter_class = functools.partial(parser.formatter_class, width=HELP_WIDTH)
    # The renderer trims trailing spaces, and the check compares with its output.
    lines = [line.rstrip() for line in parser.format_help().splitlines()]
    return "\n".join(lines).strip() + "\n"


def uses_argparse(source: str) -> bool:
    """Tell whether a module creates an ArgumentParser."""
    calls = (node.func for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call))
    return any(
        getattr(func, "attr", getattr(func, "id", None)) == "ArgumentParser" for func in calls
    )


def help_texts(root: Path, project: str, files: dict[str, Path]) -> dict[str, str]:
    """Return {command: help text} for every argument parser of a project."""
    return {
        COMMANDS.get(module, module): help_text(root, project, module)
        for module, path in files.items()
        if uses_argparse(path.read_text(encoding="utf-8"))
    }


def public_objects(module: str, source: str) -> Iterator[tuple[str, str]]:
    """Yield (name, docstring) for a module and its public classes and functions."""

    def walk(prefix: str, body: list[ast.stmt]) -> Iterator[tuple[str, str]]:
        for node in body:
            if not isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.name.startswith("_"):
                continue
            name = f"{prefix}.{node.name}"
            yield name, ast.get_docstring(node) or ""
            if isinstance(node, ast.ClassDef):
                yield from walk(name, node.body)

    tree = ast.parse(source)
    yield module, ast.get_docstring(tree) or ""
    yield from walk(module, tree.body)


def is_command(docstring: str) -> bool:
    """Tell whether a module docstring says how to run the module."""
    return "\nUsage:\n" in docstring


def module_markdown(module: str, source: str) -> str:
    """Return the Markdown that documents one module.

    Raises:
        ValueError: If the module or a public class or function has no docstring.
    """
    objects = dict(public_objects(module, source))
    if bare := [name for name, docstring in objects.items() if not docstring]:
        raise ValueError(f"add a docstring to {', '.join(bare)}")
    docstring = objects.pop(module)
    if not is_command(docstring):
        return f"\n::: {module}\n"
    # A command: its docstring is laid out by hand, so show it as it is.
    text = f"\n## {module} {{ #{module} }}\n\n```text\n{docstring}\n```\n"
    for name in objects:
        if name.count(".") == module.count(".") + 1:
            text += f"\n::: {name}\n    options:\n"
            text += "      heading_level: 3\n      show_root_full_path: false\n"
    return text


def pages(root: Path) -> dict[str, str]:
    """Return the Markdown of every reference page as {path under docs/reference: text}."""
    result = {}
    for project, files in modules(root).items():
        result[f"{project}.md"] = (
            f"# {PROJECTS[project]}: API\n\nGenerated from the docstrings in `{project}/`.\n"
        ) + "".join(
            module_markdown(module, path.read_text(encoding="utf-8"))
            for module, path in files.items()
        )
        if commands := help_texts(root, project, files):
            result[f"cli/{project}.md"] = (
                f"# {PROJECTS[project]}: command line\n\n"
                "Generated from the argument parser; this is what `--help` prints.\n"
                + "".join(f"\n## {name}\n\n```text\n{text}```\n" for name, text in commands.items())
            )
    return result


def _letters(text: str) -> str:
    """Drop everything Markdown rendering may change: markup, punctuation and spaces."""
    return re.sub(r"[\W_]+", "", text)


def _without_sections(docstring: str) -> str:
    """Turn the Google sections of a docstring into plain Markdown paragraphs.

    The reference shows Args and Raises as tables with their own headings, so the
    section names and the leading `name:` of each entry are dropped.
    """
    lines = []
    in_section = False
    for line in docstring.splitlines():
        if re.fullmatch(r"\w[\w ]*:", line):
            in_section = True
            lines.append("")
        elif in_section and line.startswith("    "):
            entry = re.sub(r"^[\w.*]+(?: \(.*?\))?: ", "\n", line[4:])
            lines.append(entry.removeprefix("    "))
        else:
            in_section = in_section and not line
            lines.append(line)
    return "\n".join(lines)


def _rendered(docstring: str) -> str:
    """Return the text of a docstring as the site shows it, without the markup."""
    # Only the docs lock has these two; the rest of this script runs without them.
    from markdown import markdown  # type: ignore[import-untyped]  # noqa: PLC0415
    from zensical.config import (  # type: ignore[import-not-found]  # noqa: PLC0415
        DEFAULT_MARKDOWN_EXTENSIONS,
    )

    html = markdown(
        _without_sections(docstring),
        extensions=["tables", *DEFAULT_MARKDOWN_EXTENSIONS],
        extension_configs=DEFAULT_MARKDOWN_EXTENSIONS,
    )
    return _Page(html).text


def lost_lines(docstring: str, page_text: str) -> list[str]:
    """Return the docstring lines that a page, reduced to its letters, does not show."""
    shown = docstring if is_command(docstring) else _rendered(docstring)
    return [line.strip() for line in shown.splitlines() if _letters(line) not in page_text]


def problems(root: Path, site: Path) -> list[str]:
    """Return a message for everything the built reference pages lack."""
    found = []
    for project, files in modules(root).items():
        html = site / "reference" / project / "index.html"
        page = _Page(html.read_text(encoding="utf-8") if html.is_file() else "")
        text = _letters(page.text)
        for module, path in files.items():
            for name, docstring in public_objects(module, path.read_text(encoding="utf-8")):
                if name not in page.ids:
                    found.append(f"{html}: {name} is missing")
                    continue
                found += [
                    f"{html}: {name} lacks this docstring line: {line}"
                    for line in lost_lines(docstring, text)
                ]
        html = site / "reference" / "cli" / project / "index.html"
        page = _Page(html.read_text(encoding="utf-8") if html.is_file() else "")
        found += [
            f"{html}: the current help of {command} is missing"
            for command, expected in help_texts(root, project, files).items()
            if expected not in page.text
        ]
    return found


def main(argv: list[str]) -> int:
    """Write the pages, or check the built site with --check."""
    if argv not in ([], ["--check"]):
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parent.parent
    try:
        if argv:
            found = problems(root, root / "site")
        else:
            found = []
            markdown = pages(root)
            target = root / "docs" / "reference"
            shutil.rmtree(target, ignore_errors=True)
            for name, text in markdown.items():
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                (target / name).write_text(text, encoding="utf-8")
    except ValueError as error:
        found = [str(error)]
    for problem in found:
        print(problem, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
