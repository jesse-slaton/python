# Standards

What a change to this repository needs. Ruff, mypy and the character check enforce
part of it, with the settings in `pyproject.toml`; reviewers look at the rest.

## Tests

- Every public function has a test.
- Aim for more than 80% coverage in every module and more than 90% in critical ones.
- A project with `fail_under` in its `pyproject.toml` has an enforced floor:
  CI fails when coverage drops below it. Raise it as coverage grows.
- CI also uploads the report of `update-catalog-fetcher` to
  [Codecov](https://codecov.io/gh/jesse-slaton/python), for information only: no
  `codecov/*` check is required. It signs in with the workflow's own identity, so no
  token is stored.

## Type hints

Every parameter and return value has a type hint. Use the built-in generic types and
`X | None`, not their older forms from `typing`:

```python
def process_packages(packages: list[str], options: dict[str, str] | None = None) -> bool:
    """Process a list of packages."""
```

## Docstrings

Every public module, class and function has a docstring in Google style, with `Args`,
`Returns` and `Raises` where they apply. The reference pages of this site are built
from them.

```python
def install_package(package_name: str, version: str | None = None) -> bool:
    """Install a package using the package manager.

    Args:
        package_name: Name of the package to install
        version: Specific version to install

    Returns:
        True if installation succeeded, False otherwise

    Raises:
        PackageNotFoundError: If the package does not exist
    """
```

## Names

| Kind | Style |
| --- | --- |
| Functions and variables | `snake_case` |
| Classes | `PascalCase` |
| Constants | `UPPER_CASE` |
| Private members | `_leading_underscore` |

## Characters: no emoji, nothing invisible

`scripts/check_chars.py` rejects emoji, invisible and look-alike characters in every
tracked file and commit message, because they make text harder to find. Typographic
quotes and dashes are allowed in Markdown only. The
[reference](https://jesse-slaton.github.io/python/reference/scripts/#check_chars) lists
the exact rules and the one way to exempt a file, `.emoji-allow.toml`.

- Literal check marks, ballot boxes and ballot X marks are rejected in every file. Write
  `- [x]` in Markdown, and get a console check or cross mark from `status_mark` in
  `packagemanager-tui/glyphs.py`. It returns an ASCII word unless the output is a
  terminal and `NO_GLYPHS` is unset.
- Files are UTF-8. UTF-16 is read too, and an invalid byte is reported as
  `U+FFFD [invalid-utf8]` where it stands.
- An `exclude` pattern that is absolute or matches everything (`*`, `**`, `**/*`) is a
  configuration error.
- In a commit message, git's comment lines and the diff below the scissors line are
  ignored, since git discards them.
- `scripts/gen_emoji_ranges.py` regenerates the emoji ranges from Unicode's data.
