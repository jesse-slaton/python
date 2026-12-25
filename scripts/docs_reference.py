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

The check builds the site again from the current sources, in a temporary folder, and
fails when a reference page in site/ differs. It also fails when a page lacks a public
module, class or function, or when the docstring parser drops text it cannot read.
Exits 1 on any problem and 0 when clean. Importing the parsers needs the packages the
two tools depend on, and the check needs the docs lock.
"""

import ast
import functools
import importlib
import re
import shutil
import subprocess  # nosec B404  # fixed argv, no shell
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

# Top-level directories with a reference page; each is an import root.
PROJECTS = {
    "packagemanager-tui": "Package Manager TUI",
    "update-catalog-fetcher": "Update Catalog Fetcher",
    "m365-apps-packager": "Microsoft 365 Apps Packager",
    "winget-packager": "Winget Packager",
    "tanium-common": "Shared Tanium code",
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
    "m365_apps_packager.cli": "m365-apps-packager",
    "winget_packager.cli": "winget-packager",
}
HELP_WIDTH = 90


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
    # The Tanium tools import the shared code, which is not installed here.
    paths = [str(root / project), str(root / "tanium-common")]
    sys.path[:0] = paths
    try:
        build_parser = getattr(importlib.import_module(module), "build_parser", None)
    finally:
        for path in paths:
            sys.path.remove(path)
    if build_parser is None:
        raise ValueError(f"{module}: move its ArgumentParser into a build_parser() function")
    parser = build_parser()
    parser.prog = COMMANDS[module]
    parser.formatter_class = functools.partial(parser.formatter_class, width=HELP_WIDTH)
    return f"{parser.format_help().rstrip()}\n"


def uses_argparse(source: str) -> bool:
    """Tell whether a module creates an ArgumentParser, whatever name it imports it as."""
    nodes = list(ast.walk(ast.parse(source)))
    names = {"ArgumentParser"} | {
        alias.asname or alias.name
        for node in nodes
        if isinstance(node, ast.ImportFrom) and node.module == "argparse"
        for alias in node.names
        if alias.name == "ArgumentParser"
    }
    calls = (node.func for node in nodes if isinstance(node, ast.Call))
    return any(getattr(func, "attr", getattr(func, "id", None)) in names for func in calls)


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


def module_markdown(module: str, source: str) -> str:
    """Return the Markdown that documents one module.

    Raises:
        ValueError: If the module or a public class or function has no docstring.
    """
    objects = dict(public_objects(module, source))
    if bare := [name for name, docstring in objects.items() if not docstring]:
        raise ValueError(f"add a docstring to {', '.join(bare)}")
    docstring = objects.pop(module)
    if "\nUsage:\n" not in docstring:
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


def write_pages(root: Path, markdown: dict[str, str]) -> None:
    """Replace the reference pages under docs/reference/."""
    target = root / "docs" / "reference"
    shutil.rmtree(target, ignore_errors=True)
    for name, text in markdown.items():
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(text, encoding="utf-8")


def built_page(site: Path, name: str) -> Path:
    """Return where the site has the page written from docs/reference/<name>."""
    return (site / "reference" / name).with_suffix("") / "index.html"


def build(root: Path) -> list[str]:
    """Build the site in root/site and return the docstring parser's warnings.

    Raises:
        ValueError: If the build fails.
    """
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        [sys.executable, "-m", "zensical", "build", "--clean", "--strict"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode:
        raise ValueError(f"the site does not build:\n{result.stdout}{result.stderr}")
    return [line for line in result.stderr.splitlines() if "griffe: " in line]


def problems(root: Path, site: Path) -> list[str]:
    """Return a message for everything wrong with the reference pages in a built site."""
    markdown = pages(root)
    sources = modules(root)
    files = [root / "zensical.toml", *(p for paths in sources.values() for p in paths.values())]
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder)
        shutil.copytree(root / "docs", copy / "docs")
        for path in files:
            target = copy / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        write_pages(copy, markdown)
        found = build(copy)
        html = {
            name: built_page(copy / "site", name).read_text(encoding="utf-8") for name in markdown
        }
    for name, expected in html.items():
        page = built_page(site, name)
        if not page.is_file():
            found.append(f"{page}: not built")
        elif page.read_text(encoding="utf-8") != expected:
            found.append(f"{page}: not what the current sources give; run `nox -s docs`")
    for project, paths in sources.items():
        for module, path in paths.items():
            for name, _ in public_objects(module, path.read_text(encoding="utf-8")):
                if f'id="{name}"' not in html[f"{project}.md"]:
                    found.append(f"{project}.md: {name} is missing")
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
            write_pages(root, pages(root))
    except ValueError as error:
        found = [str(error)]
    for problem in found:
        print(problem, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
