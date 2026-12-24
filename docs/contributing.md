# Contributing to this site

The pages are Markdown files under `docs/`, and `zensical.toml` holds the
configuration and the navigation. [Zensical](https://zensical.org/) builds them.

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

## Add a page

1. Write the page under `docs/`.
2. Add it to `nav` in `zensical.toml`.
3. Run `nox -s docs`.

The build fails on a broken link or heading anchor between pages.
`scripts/check_docs_site.py` covers what the build misses: a navigation entry
without a page, a page without a navigation entry, and a link to a file, heading or
published page that does not exist.
