# Python Utilities

Four tools for managing Windows software, and the tooling they share:

- **Package Manager TUI**: a terminal interface to search, install, update and
  remove packages with winget and the PowerShell Gallery. See its
  [command line](https://jesse-slaton.github.io/python/reference/cli/packagemanager-tui/)
  and [API](https://jesse-slaton.github.io/python/reference/packagemanager-tui/).
- **Update Catalog Fetcher**: a command-line tool that downloads a Windows update
  from the Microsoft Update Catalog and builds a Tanium Deploy package around it.
  See its [command line](https://jesse-slaton.github.io/python/reference/cli/update-catalog-fetcher/) and
  [API](https://jesse-slaton.github.io/python/reference/update-catalog-fetcher/).
- **Microsoft 365 Apps Packager**: a command-line tool that builds Tanium Deploy
  packages to install, update and remove Microsoft 365 Apps.
  See its [command line](https://jesse-slaton.github.io/python/reference/cli/m365-apps-packager/) and
  [API](https://jesse-slaton.github.io/python/reference/m365-apps-packager/).
- **Winget Packager**: a command-line tool that downloads the installer of a winget
  package and builds a Tanium Deploy package around it.
  See its [command line](https://jesse-slaton.github.io/python/reference/cli/winget-packager/) and
  [API](https://jesse-slaton.github.io/python/reference/winget-packager/).
- **Repository scripts**: the
  [checks and generators](https://jesse-slaton.github.io/python/reference/scripts/) under `scripts/`.

New here? [Get started](guides/getting-started.md) with one of them, see
[how it fits together](guides/architecture.md), or read how to
[contribute](guides/contributing.md).

## In the repository

- [README](https://github.com/jesse-slaton/python/blob/main/README.md): what the
  repository contains.
- [Development guide](https://github.com/jesse-slaton/python/blob/main/DEVELOPMENT.md):
  setup, checks, git hooks and dependency locks.
- [Security policy](https://github.com/jesse-slaton/python/blob/main/SECURITY.md):
  how to report a vulnerability.
