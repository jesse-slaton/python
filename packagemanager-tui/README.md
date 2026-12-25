# Package Manager TUI

Modern terminal user interface for managing Windows packages from winget and PowerShell modules from the PowerShell Gallery.

## Features

- **Discover Tab**: Search and install packages from winget and the PowerShell Gallery
- **Updates Tab**: View and install available package updates
- **Installed Tab**: View and uninstall installed packages
- **Settings Tab**: Turn package sources on and off and choose a dark or light theme; also shows the keyboard shortcuts
- **Async Operations**: The screen stays usable while winget and PowerShell run: an animated indicator shows that something runs, and bulk operations show which package of how many is being changed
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
- **Finish package, then quit** completes the current package and skips the rest
- **Quit now** stops winget or PowerShell, which can leave the current package half done. The application waits until that has stopped, ten seconds at most, and says so when it has not

The last answer counts: **Keep running** also takes back an earlier **Finish package, then quit**.

After an update or a removal the result is shown at once and the list is refreshed. The
result stays while the list fills again; a problem with the refresh is a notification.
The Updates and Installed tabs are also refreshed after a change on another tab, each on its
own. An Installed tab that was never filled stays empty.

### Package Sources

Every list asks winget and the PowerShell Gallery at the same time and shows the packages
of each as soon as it answers. They can be used at once, also while the list still waits
for the other source; only **Update All** waits until both have answered. When one source
fails, the list shows the packages of the other one and the error. **Update All** then
updates what is listed, and its result names the source that is missing.

For the PowerShell Gallery:

- The application uses PowerShell 7 (`pwsh`) when it is installed, else Windows PowerShell. Each has its own modules
- It uses PSResourceGet when it is there, else PowerShellGet. A Windows PowerShell that never used the gallery first needs `Install-PackageProvider NuGet`; the error says so
- The search finds modules whose name contains the text, from three letters on. Scripts are not listed
- A list that takes longer than two minutes is given up
- Installing and updating is always for the current user, and needs no administrator rights. Updating a module that is there for all users leaves that copy as it is, and the result says so
- An update is installed next to the old version, as PowerShell does it. The Installed tab lists every version, so the old one can be uninstalled there
- Uninstalling a module that is there for all users needs an administrator's terminal

**Privacy:** the scan for updates sends the names of your installed modules that came from
the gallery to the gallery, to ask for their newest versions. It runs when the application
starts and whenever the Updates tab is refreshed. Modules from other repositories are not
part of it. Turning the gallery off in the [Settings](#settings) tab prevents it, also at
the next start.

Before you install a module, know that:

- PowerShell asks whether you trust the gallery, because anyone can publish there. The application does not ask: choosing a module and installing it counts as a yes
- It does not check whether the module's files are signed
- A module that asks you to accept a license is not installed, and neither is one that needs such a module; install it with PowerShell. PSResourceGet goes by the setting in the module's own manifest, PowerShellGet by the one in the gallery. A module that has the setting only in the other place is installed

Windows PowerShell cannot load its module commands when no execution policy is set. In
that case, and only then, the application sets the policy to `RemoteSigned` for the
PowerShell process it starts; nothing is changed on the computer. A policy that you or
your organization have set stays as it is, and an error tells when it is in the way.

### Settings

The Settings tab has a switch for each package source and one for the light theme. `Up` and `Down` go from one to
the next, `Space` or `Enter` changes it. A source that is off is not asked for anything,
and its packages leave the lists at once. After turning a source on, refresh a list to
see its packages.

The choice is saved in `%APPDATA%\packagemanager-tui\settings.toml` (on other systems in
`~/.config/packagemanager-tui/settings.toml`, or under `XDG_CONFIG_HOME`):

```toml
[sources]
winget = true
powershell_gallery = false

[display]
theme = "light"
```

The application changes only the line of the switch that you change, so other settings and
your comments stay, and so does what another running copy of the application has saved. It
reports a file that it cannot read at the start, turns every source on, and does not
change the file until you have corrected or deleted it. When only a value is wrong, such
as `winget = "no"`, every source is on too, and changing that switch replaces the value.

Turning a source off during an action skips the packages of that source that are still to
come, also when you turn it on again before the action ends; the one being changed is
completed. Packages of the other source are not affected.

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
- PowerShell, for the PowerShell Gallery
- Python 3.12+ (for running from source)

## Architecture

- **packagemanager_tui.py**: Main application with Textual UI
- **package_manager.py**: Winget integration and async package operations
- **powershell_gallery.py**: PowerShell Gallery integration, through PowerShell
- **widgets.py**: Custom TUI widgets (PackageTable, SearchBox, StatusBar)
- **settings.py**: The settings file
- **version.py**: The application version; bump it before tagging a release
- **updater.py**: Self-update functionality via GitHub releases
- **build.spec**: PyInstaller configuration for EXE generation

## Development

See the main repository [DEVELOPMENT.md](../DEVELOPMENT.md) for development guidelines, testing, and code quality standards.

## License

See repository LICENSE file.

## Author

Jesse Slaton
