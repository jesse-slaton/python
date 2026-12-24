# Contributing to this site

The guides are Markdown files under `docs/`, the reference pages are generated from
the code, and `zensical.toml` holds the configuration and the navigation.
[Zensical](https://zensical.org/) builds the site.

## Build it locally

```bash
nox -s docs
```

This installs the pinned tools, builds the site into `site/` in strict mode and
checks the result. The `Docs` workflow runs the same session on every pull request.
The [development guide](https://github.com/jesse-slaton/python/blob/main/DEVELOPMENT.md#task-runner-nox)
explains how to run nox.

To read the site while you write:

```bash
.nox/docs/bin/zensical serve
```

On Windows:

```powershell
.nox\docs\Scripts\zensical.exe serve
```

## Change a reference page

Edit the docstring or the argument parser it comes from, then run `nox -s docs`. It
runs `scripts/docs_reference.py`, which writes the pages to `docs/reference/`; they are
never committed. The script fails when a public module, class or function has no
docstring. After the build it renders the reference again from the code and fails when
the site differs.

The preview does not follow changes in Python files. Stop it, write the pages again and
start it as above:

```bash
.nox/docs/bin/python scripts/docs_reference.py
```

On Windows, use `.nox\docs\Scripts\python.exe`.

A new module gets its section without further work. A new project directory needs an
entry in `PROJECTS`, and a new argument parser one in `COMMANDS`; the script says so
when one is missing.

A module docstring with a `Usage:` block is shown as plain text, exactly as written.

Link to a reference page by its address on the published site, for example
`https://jesse-slaton.github.io/python/reference/scripts/`. A relative link would break
for someone who reads the guide on GitHub, where the generated pages do not exist.

## Add a guide

1. Write the page under `docs/`.
2. Add it to `nav` in `zensical.toml`.
3. Run `nox -s docs`.

The build fails on a broken link or heading anchor between pages.
`scripts/check_docs_site.py` covers what the build misses: a navigation entry
without a page, a page without a navigation entry, and a link to a file, heading or
published page that does not exist.
