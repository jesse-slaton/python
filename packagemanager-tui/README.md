# Package Manager TUI

Modern terminal user interface for managing Windows packages via winget and other package managers.

## Features

- **Discover Tab**: Search and install packages from winget
- **Updates Tab**: View and install available package updates
- **Installed Tab**: View and uninstall installed packages
- **Settings Tab**: Application information and keyboard shortcuts
- **Async Operations**: The screen stays usable while winget runs: an animated indicator shows that something runs, and bulk operations show which package of how many is being changed
- **Multi-Select**: Use checkboxes to select multiple packages for bulk operations
- **Adapts to the Terminal**: Column widths follow the window. When it is narrow, the longest names and IDs are cut with `…` first
- **Self-Updating**: Built-in update mechanism via `-U` flag

## Installation

### From Source

1. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

2. Run the application:

   ```bash
   python packagemanager_tui.py
   ```

### Building Portable EXE

1. Install build dependencies:

   ```bash
   pip install -r requirements.txt pyinstaller
   ```

2. Build the executable:

   ```bash
   pyinstaller build.spec
   ```

The executable will be created in the `dist/` directory as `packagemanager-tui.exe`.

### Verifying a Release Download

Each release executable has a Sigstore build-provenance attestation. With the
[GitHub CLI](https://cli.github.com/), check that this repository's release
workflow built the file you downloaded:

```bash
gh attestation verify packagemanager-tui.exe -R jesse-slaton/python \
  --signer-workflow jesse-slaton/python/.github/workflows/release.yml
```

This proves where the file came from. It is not an Authenticode signature, so
Windows SmartScreen can still warn about an unknown publisher.

## Usage

### Running the TUI

Simply run the executable or Python script:

```bash
packagemanager-tui.exe
# or
python packagemanager_tui.py
```

### Keyboard Shortcuts

- `Tab`, `Shift+Tab`, `Left`, `Right` - Switch tabs. In the search box, left and right move the text cursor
- `F6`, `Shift+F6` - Move between the list, the buttons and the search box
- `Up`, `Down` - Move in the list. `Down` also goes from the search box or a button to the list
- `Space` - Toggle package selection. A row marked `[-]` cannot be selected: winget shortened its ID, so the package cannot be named
- `Ctrl+A` - Select all packages
- `Ctrl+D` - Deselect all packages
- `Enter` - Install, update or uninstall the selected packages, depending on the tab. In the search box it starts the search
- `Ctrl+F` - Go to the search box on the Discover tab
- `Ctrl+R` - Refresh current tab; on the Discover tab, repeat the last search
- `Q`, `Esc` - Quit application. In the search box, `Q` is a letter and `Esc` goes to the list

Uninstalling always asks first, and the question starts on **Cancel**, so pressing
`Enter` twice uninstalls nothing. The question names every package. In a question, `Tab`
moves between the answers, `Up` and `Down` scroll a long list and `Esc` cancels.

### One Action at a Time

Listings run side by side, but only one installation, update or removal runs at a
time, and none starts while the list it would use is loading. Quitting in the
middle of an action asks what to do:

- **Keep running** goes back to the application
- **Finish package, then quit** lets winget end the current package and skips the rest
- **Quit now** stops winget, which can leave the current package half done. The application waits until winget has stopped, ten seconds at most, and says so when it has not

The last answer counts: **Keep running** also takes back an earlier **Finish package, then quit**.

### Command Line Options

See the [command line reference](https://jesse-slaton.github.io/python/reference/cli/packagemanager-tui/),
or run it with `--help`.

### Self-Updating

To update the application to the latest version:

```bash
packagemanager-tui.exe -U
```

Close any other open copy of the application first. This will:

1. Check GitHub releases for the latest version
2. Download the new executable if available, and check its SHA-256 digest
3. Replace the current executable (the old one is deleted at the next start)
4. Prompt to restart

If the computer stops in the moment between moving the old executable aside and
putting the new one in place, `packagemanager-tui.exe` is missing. Rename
`packagemanager-tui.exe.<number>.old` back to `packagemanager-tui.exe`.

## Requirements

- Windows 10 or later
- winget (Windows Package Manager)
- Python 3.12+ (for running from source)

## Architecture

- **packagemanager_tui.py**: Main application with Textual UI
- **package_manager.py**: Winget integration and async package operations
- **widgets.py**: Custom TUI widgets (PackageTable, SearchBox, StatusBar)
- **version.py**: The application version; bump it before tagging a release
- **updater.py**: Self-update functionality via GitHub releases
- **build.spec**: PyInstaller configuration for EXE generation

## Development

See the main repository [DEVELOPMENT.md](../DEVELOPMENT.md) for development guidelines, testing, and code quality standards.

## License

See repository LICENSE file.

## Author

Jesse Slaton
