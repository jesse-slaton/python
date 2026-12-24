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

## Requirements

Python 3.12 or later. [Getting started](https://jesse-slaton.github.io/python/guides/getting-started/)
lists what each tool needs.

## Development

[Contributing](https://jesse-slaton.github.io/python/guides/contributing/) is the short
path from a clone to a merged pull request, and [DEVELOPMENT.md](DEVELOPMENT.md) has the
details. Report a vulnerability as [SECURITY.md](SECURITY.md) describes.

---

Created: 2025-10-15
