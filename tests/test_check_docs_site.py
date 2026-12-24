"""Tests for scripts/check_docs_site.py, on a small site written by hand."""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_docs_site

REPO = "https://github.com/o/r"
SITE = "https://o.github.io/r/"
CONFIG = f"""
[project]
site_url = "{SITE}"
repo_url = "{REPO}"
docs_dir = "docs"
site_dir = "site"
nav = [{{ "Home" = "index.md" }}, {{ "Guides" = [{{ "Setup" = "guides/setup.md" }}] }}]
"""


def link(target: str) -> str:
    return f'<a href="{REPO}/blob/main/{target}">x</a>'


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True)  # noqa: S603, S607


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A repository whose site has no problems."""
    files = {
        "zensical.toml": CONFIG,
        "README.md": "# Read me\n",
        "DEVELOPMENT.md": "# Guide\n\n## Task runner (nox)\n\n```bash\n# not a heading\n```\n\n## Twice\n\n## Twice\n",
        "SECURITY.md": "# Security\n",
        "docs/index.md": "# Home\n",
        "docs/guides/setup.md": "# Setup\n",
        "site/index.html": "".join(map(link, check_docs_site.ROOT_DOCUMENTS)),
        "site/guides/setup/index.html": link("DEVELOPMENT.md#task-runner-nox"),
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ":!site")
    return tmp_path


def test_clean_site_has_no_problems(root: Path) -> None:
    assert check_docs_site.problems(root) == []


def test_nav_entry_without_a_page(root: Path) -> None:
    (root / "docs/guides/setup.md").unlink()
    assert check_docs_site.problems(root) == [
        "zensical.toml: nav entry guides/setup.md: no such page"
    ]


def test_page_without_a_nav_entry(root: Path) -> None:
    (root / "docs/index.md").rename(root / "docs/other.md")
    found = check_docs_site.problems(root)
    assert "docs/other.md: not in the zensical.toml nav" in found
    assert "docs/other.md: not built" in found


def test_page_that_was_not_built(root: Path) -> None:
    (root / "site/guides/setup/index.html").unlink()
    assert check_docs_site.problems(root) == ["docs/guides/setup.md: not built"]


@pytest.mark.parametrize(
    ("target", "problem"),
    [
        ("gone.md", "not a file or folder in git"),
        ("site/index.html", "not a file or folder in git"),
        ("site", "not a file or folder in git"),
        ("readme.md", "not a file or folder in git"),
        ("docs/guides", None),
        ("docs/guides#setup", "link to a file to use an anchor"),
        ("DEVELOPMENT.md#gone", "no such heading"),
        ("DEVELOPMENT.md#not-a-heading", "no such heading"),
        ("DEVELOPMENT.md#twice-2", "no such heading"),
        ("DEVELOPMENT.md#twice-1", None),
        ("DEVELOPMENT.md#L5", "no such heading"),
        ("DEVELOPMENT.md?plain=1#L5", None),
        ("DEVELOPMENT.md?plain=1#L99", "no such line"),
        ("zensical.toml#L2", None),
        ("zensical.toml#L2-L6", None),
        ("zensical.toml#L2C1-L6C3", None),
        ("zensical.toml#L0", "no such line"),
        ("zensical.toml#L2-L99", "no such line"),
        ("zensical.toml#project", "no such line"),
    ],
)
def test_links_into_the_repository(root: Path, target: str, problem: str | None) -> None:
    (root / "site/guides/setup/index.html").write_text(link(target), encoding="utf-8")
    expected = [f"docs/guides/setup.md: {REPO}/blob/main/{target}: {problem}"] if problem else []
    assert check_docs_site.problems(root) == expected


def test_link_to_a_file_deleted_but_still_in_the_index(root: Path) -> None:
    (root / "site/guides/setup/index.html").write_text(link("zensical.toml.bak"), encoding="utf-8")
    (root / "zensical.toml.bak").write_text(CONFIG, encoding="utf-8")
    git(root, "add", "zensical.toml.bak")
    assert check_docs_site.problems(root) == []
    (root / "zensical.toml.bak").unlink()
    assert len(check_docs_site.problems(root)) == 1


@pytest.mark.parametrize(
    "url",
    [
        f"{REPO}/blob/master/README.md",
        f"{REPO}/edit/main/README.md",
        f"{REPO}/raw/main/README.md",
        "https://raw.githubusercontent.com/o/r/main/README.md",
        "https://www.github.com/o/r/blob/main/README.md",
        "http://github.com/o/r/blob/main/README.md",
        "https://github.com/O/R/blob/main/README.md",
        "https://GitHub.com/o/r",
    ],
)
def test_other_names_for_this_repository_are_rejected(url: str) -> None:
    with pytest.raises(ValueError, match="write it as"):
        check_docs_site.repository_path(REPO, url)


@pytest.mark.parametrize(
    "url",
    [
        REPO,
        f"{REPO}/",
        f"{REPO}/releases",
        f"{REPO}/issues/1",
        f"{REPO}2/blob/master/README.md",
        "https://github.com/other/r/blob/master/README.md",
        "https://example.com/o/r/blob/master/README.md",
        "../setup/",
    ],
)
def test_links_that_name_no_file_of_this_repository(url: str) -> None:
    assert check_docs_site.repository_path(REPO, url) is None


@pytest.mark.parametrize(
    ("target", "problem"),
    [
        ("", None),
        ("guides/setup/", None),
        ("guides/setup", None),
        ("guides/setup/#install", None),
        ("guides/setup/#gone", "no such heading on the page"),
        ("guides/gone/", "no such page on the site"),
        ("guides/", "no such page on the site"),
    ],
)
def test_links_to_the_published_site(root: Path, target: str, problem: str | None) -> None:
    (root / "site/guides/setup/index.html").write_text('<h2 id="install"></h2>', encoding="utf-8")
    assert check_docs_site.site_link_problem(root / "site", SITE, SITE + target) == problem


def test_link_to_another_site_is_not_checked(root: Path) -> None:
    assert check_docs_site.site_link_problem(root / "site", SITE, "https://o.github.io/R/gone/")
    for link in ("https://o.github.io/r2/gone/", "https://example.com/r/gone/", "../gone/"):
        assert check_docs_site.site_link_problem(root / "site", SITE, link) is None


def test_broken_site_link_on_a_page_is_reported(root: Path) -> None:
    page = root / "site/guides/setup/index.html"
    page.write_text(f'<a href="{SITE}gone/">x</a>', encoding="utf-8")
    assert check_docs_site.problems(root) == [
        f"docs/guides/setup.md: {SITE}gone/: no such page on the site"
    ]


def test_readme_links_to_the_site_are_checked(root: Path) -> None:
    text = (
        f"**Docs: <{SITE}>**, [setup]({SITE}guides/setup/). See {SITE}guides/setup/.\n"
        "Another site: https://o.github.io/r-two/gone/\n"
    )
    (root / "README.md").write_text(text, encoding="utf-8")
    assert check_docs_site.problems(root) == []
    (root / "README.md").write_text(f"[x]({SITE}gone/) [y]({SITE}guides/setup/#gone)")
    assert check_docs_site.problems(root) == [
        f"README.md: {SITE}gone/: no such page on the site",
        f"README.md: {SITE}guides/setup/#gone: no such heading on the page",
    ]


def test_relative_link_to_a_page_that_is_not_in_git(root: Path) -> None:
    text = (
        "[a](../index.md) [b](../reference/api.md#x) [c](#here) [d][d] `[e](gone.md)`\n"
        "\n[d]: ../reference/cli.md\n\n```text\n[f](gone.md)\n```\n"
    )
    (root / "docs/guides/setup.md").write_text(text, encoding="utf-8")
    advice = "not in git, so link to the published page"
    assert check_docs_site.problems(root) == [
        f"docs/guides/setup.md: ../reference/api.md#x: {advice}",
        f"docs/guides/setup.md: ../reference/cli.md: {advice}",
    ]


@pytest.mark.parametrize(
    "block",
    [
        "```text\n```not-a-closer\n{}\n```",
        "```\n~~~\n{}\n```",
        "````\n```\n{}\n````",
        "```\n{}\n`````  ",
        "1. Step\n\n    ```bash\n    {}\n    ```",
    ],
)
def test_code_blocks_end_where_github_ends_them(block: str) -> None:
    links = block.format("[in](in.md)") + "\n\n[out](out.md)\n"
    assert check_docs_site.read_markdown(links).targets == ["out.md"]
    headings = block.format("# In") + "\n\n# Out\n"
    assert check_docs_site.heading_anchors(headings) == {"out"}


@pytest.mark.parametrize(
    "link",
    [
        "[setup](<guides/setup_(windows).md>)",
        "[setup](guides/setup_(windows).md)",
        '[setup](guides/setup_(windows).md "Set it up")',
        "[setup]\n\n[setup]: <guides/setup_(windows).md>",
    ],
)
def test_link_targets_with_parentheses(link: str) -> None:
    assert check_docs_site.read_markdown(link).targets == ["guides/setup_(windows).md"]


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("## The *fast* and __safe__ way", "the-fast-and-safe-way"),
        ("## Use [the gate](https://example.com/gate_(local)) first", "use-the-gate-first"),
        ("## Set `NO_GLYPHS` in snake_case ##", "set-no_glyphs-in-snake_case"),
        ("Underlined\n----------", "underlined"),
        ("#57 is an issue, not a heading", None),
    ],
)
def test_heading_anchors_use_the_text_of_the_heading(heading: str, anchor: str | None) -> None:
    assert check_docs_site.heading_anchors(heading) == ({anchor} if anchor else set())


def test_root_document_that_no_page_links_to(root: Path) -> None:
    (root / "site/index.html").write_text(link("README.md") + link("SECURITY.md"), encoding="utf-8")
    (root / "site/guides/setup/index.html").write_text("", encoding="utf-8")
    assert check_docs_site.problems(root) == ["DEVELOPMENT.md: no page links to it"]
