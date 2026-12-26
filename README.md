# Python Utilities

Python-based utilities and tools.

**Documentation: <https://jesse-slaton.github.io/python/>** covers getting started, the
command line and API of each tool, and how to contribute.

## Projects

### Package Manager TUI

Modern terminal user interface for managing packages from winget and other sources.

- Built with Python and Textual framework
- Features async operations with live progress indicators
- Multi-select with checkboxes for bulk operations
- Responsive layout that adapts to terminal size

### Update Catalog Fetcher

Python tool to fetch Windows updates from Microsoft Update Catalog and generate Tanium Deploy packages.

- Search and download updates by KB number, OS, and architecture
- Generate PowerShell install/remove wrapper scripts
- Create Tanium Deploy package metadata following best practices
- WQL-based install verification using Win32_QuickFixEngineering
- Support for OS requirements using registry values

### Microsoft 365 Apps Packager

Python tool to build Tanium Deploy packages that install, update and remove Microsoft 365 Apps.

- Choose the channel, version, architecture and languages from Microsoft's file list API
- Small packages: each computer downloads the files from Microsoft and checks every one
- Detection rules that use the registry values Microsoft documents

### Winget Packager

Python tool to build Tanium Deploy packages from winget packages.

- Finds the installer in winget's public source and downloads it, usually from the publisher's
  server. It needs neither winget nor Windows
- Also takes Microsoft Store products that have their own installer
- Scripts to install, update and remove it, for the computer or for one user
- Checks the installer's hash twice: when it is downloaded, and before it runs

## Requirements

Python 3.12 or later. [Getting started](https://jesse-slaton.github.io/python/guides/getting-started/)
lists what each tool needs.

## Development

[Contributing](https://jesse-slaton.github.io/python/guides/contributing/) is the short
path from a clone to a merged pull request, and [DEVELOPMENT.md](DEVELOPMENT.md) has the
details. Report a vulnerability as [SECURITY.md](SECURITY.md) describes.

---

Created: 2025-10-15
