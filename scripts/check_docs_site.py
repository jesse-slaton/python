#!/usr/bin/env python3
"""Check the built documentation site for what `zensical build --strict` misses.

Zensical 0.1.6 takes a navigation entry it cannot find for a URL and exits 0, and
it does not look at links that start with https. Run this after the build; it fails on:

- a navigation entry without a page, or a page without a navigation entry
- a page that the build did not write
- a link to a file, folder, heading or line of this repository that is not in git, or
  that is written in another form than `<repo_url>/blob/main/<path>`
- a link to a page or heading of the published site that the build did not write, on the
  site itself or in a Markdown file elsewhere in the repository, such as a README
- a relative link to a page that is not in git: it works on the site, but not for
  someone who reads the source on GitHub
- a root document (README.md, DEVELOPMENT.md, SECURITY.md) that no page links to

Usage:
    python scripts/check_docs_site.py

Exits 1 on any problem and 0 when clean. Reads Markdown with markdown-it-py, which
follows the same rules as GitHub; the test lock has it, as a requirement of Textual.
"""

import posixpath
import re
import subprocess  # nosec B404  # fixed argv, no shell
import sys
import tomllib
from collections import Counter
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT_DOCUMENTS = ("README.md", "DEVELOPMENT.md", "SECURITY.md")
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
GITHUB_HOSTS = {"github.com", "www.github.com", "raw.githubusercontent.com"}
# Pages of a repository that show a file or folder of one branch.
FILE_VIEWS = {"blob", "tree", "edit", "raw", "blame"}
LINES = re.compile(r"L(\d+)(?:C\d+)?(?:-L(\d+)(?:C\d+)?)?")


class _Page(HTMLParser):
    """Collect the link and image targets, the element ids and the headings of a page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.targets: list[str] = []
        self.ids: set[str] = set()
        self.headings: list[str] = []
        self._in_heading = False
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if target := values.get({"a": "href", "img": "src"}.get(tag, "")):
            self.targets.append(target)
        if element_id := values.get("id"):
            self.ids.add(element_id)
        if tag in HEADINGS:
            self._in_heading = True
            self.headings.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag in HEADINGS:
            self._in_heading = False

    def handle_data(self, data: str) -> None:
        if self._in_heading:
            self.headings[-1] += data


def read_page(page: Path) -> _Page:
    """Return the links, ids and headings of a built page."""
    return _Page(page.read_text(encoding="utf-8"))


def read_markdown(markdown: str) -> _Page:
    """Return the links and headings of a Markdown file as GitHub shows it."""
    return _Page(MarkdownIt("gfm-like").render(markdown))


def nav_targets(items: list) -> Iterator[str]:
    """Yield the target of every leaf in a navigation list."""
    for item in items:
        for value in item.values() if isinstance(item, dict) else [item]:
            if isinstance(value, list):
                yield from nav_targets(value)
            else:
                yield value


def built_page(site: Path, page: str) -> Path:
    """Return where Zensical writes the page built from a Markdown file."""
    path = Path(page)
    parent = path.parent if path.stem == "index" else path.with_suffix("")
    return site / parent / "index.html"


def heading_anchors(markdown: str) -> set[str]:
    """Return the anchors GitHub gives the headings of a Markdown file."""
    anchors: set[str] = set()
    seen: Counter[str] = Counter()
    for heading in read_markdown(markdown).headings:
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        anchors.add(f"{slug}-{seen[slug]}" if seen[slug] else slug)
        seen[slug] += 1
    return anchors


def tracked_files(root: Path) -> set[str]:
    """Return every file in git and every folder that holds one."""
    listing = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "-z"],  # noqa: S607  # git on PATH is the contract
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    files = [Path(name) for name in listing.split("\0") if name]
    return {path.as_posix() for file in files for path in (file, *file.parents)}


def repository_path(repo_url: str, link: str) -> str | None:
    """Return the path a link names in this repository, or None for any other link.

    A link to the repository's front page, issues or releases is any other link.

    Raises:
        ValueError: If the link names this repository in another form than the canonical one.
    """
    url = urlsplit(link)
    parts = url.path.strip("/").split("/")
    repository = urlsplit(repo_url).path.strip("/")
    if url.hostname not in GITHUB_HOSTS or "/".join(parts[:2]).lower() != repository.lower():
        return None
    view, branch, *path = [*parts[2:], "", ""]
    shows_file = view in FILE_VIEWS
    if not re.match(re.escape(repo_url) + r"(?:[/?#]|$)", link) or (
        shows_file and (view not in {"blob", "tree"} or branch != "main")
    ):
        raise ValueError(f"write it as {repo_url}, and a file as {repo_url}/blob/main/<path>")
    return unquote("/".join(path)).strip("/") if shows_file else None


def anchor_problem(path: Path, link: str) -> str | None:
    """Say what is wrong with the anchor of a link to a file, if anything."""
    url = urlsplit(link)
    if not url.fragment:
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".md" and "plain=1" not in url.query.split("&"):
        return None if unquote(url.fragment) in heading_anchors(text) else "no such heading"
    lines = LINES.fullmatch(url.fragment)
    last = len(text.splitlines())
    if lines and all(1 <= int(number) <= last for number in lines.groups() if number):
        return None
    return "no such line"


def link_problem(root: Path, tracked: set[str], path: str, link: str) -> str | None:
    """Say what is wrong with a link to a path of this repository, if anything."""
    if (path or ".") not in tracked or not (root / path).exists():
        return "not a file or folder in git"
    if (root / path).is_dir():
        return "link to a file to use an anchor" if urlsplit(link).fragment else None
    return anchor_problem(root / path, link)


def site_link_problem(site: Path, site_url: str, link: str) -> str | None:
    """Say what is wrong with a link to the published site, if anything."""
    url, home = urlsplit(link), urlsplit(site_url)
    in_site = f"{url.path}/".lower().startswith(home.path.lower())
    if url.hostname != home.hostname or not in_site:
        return None
    page = site / unquote(url.path[len(home.path) :])
    if page.is_dir():
        page /= "index.html"
    if not page.is_file():
        return "no such page on the site"
    if url.fragment and unquote(url.fragment) not in read_page(page).ids:
        return "no such heading on the page"
    return None


def source_link_problems(docs: str, page: str, markdown: str, tracked: set[str]) -> list[str]:
    """Return a message for every relative link that fails on GitHub."""
    found = []
    for link in read_markdown(markdown).targets:
        url = urlsplit(link)
        if url.scheme or url.netloc or not url.path:
            continue
        target = posixpath.normpath(posixpath.join(docs, posixpath.dirname(page), url.path))
        if unquote(target) not in tracked:
            found.append(f"{docs}/{page}: {link}: not in git, so link to the published page")
    return found


def readme_problems(root: Path, site: Path, site_url: str, names: list[str]) -> list[str]:
    """Return a message for every broken link to the published site in these files."""
    found = []
    for name in names:
        for link in read_markdown((root / name).read_text(encoding="utf-8")).targets:
            if problem := site_link_problem(site, site_url, link):
                found.append(f"{name}: {link}: {problem}")
    return found


def problems(root: Path) -> list[str]:
    """Return a message for every problem in the site built from `root`."""
    project = tomllib.loads((root / "zensical.toml").read_text(encoding="utf-8"))["project"]
    docs, site = root / project["docs_dir"], root / project["site_dir"]
    nav = {target for target in nav_targets(project["nav"]) if "://" not in target}
    pages = {path.relative_to(docs).as_posix() for path in docs.rglob("*.md")}

    found = [f"zensical.toml: nav entry {page}: no such page" for page in sorted(nav - pages)]
    found += [f"docs/{page}: not in the zensical.toml nav" for page in sorted(pages - nav)]
    linked: set[str] = set()
    tracked = tracked_files(root)
    for page in sorted(pages):
        html = built_page(site, page)
        if not html.is_file():
            found.append(f"docs/{page}: not built")
            continue
        markdown = (docs / page).read_text(encoding="utf-8")
        found += source_link_problems(project["docs_dir"], page, markdown, tracked)
        for link in read_page(html).targets:
            if problem := site_link_problem(site, project["site_url"], link):
                found.append(f"docs/{page}: {link}: {problem}")
            try:
                path = repository_path(project["repo_url"], link)
            except ValueError as error:
                found.append(f"docs/{page}: {link}: {error}")
                continue
            if path is not None:
                linked.add(path)
                if problem := link_problem(root, tracked, path, link):
                    found.append(f"docs/{page}: {link}: {problem}")
    readmes = sorted(
        name
        for name in tracked
        if name.endswith(".md") and (root / name).is_file() and docs not in (root / name).parents
    )
    found += readme_problems(root, site, project["site_url"], readmes)
    found += [f"{name}: no page links to it" for name in ROOT_DOCUMENTS if name not in linked]
    return found


def main() -> int:
    """Check the site of this repository."""
    found = problems(Path(__file__).resolve().parent.parent)
    for problem in found:
        print(problem, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
