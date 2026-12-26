# Getting started

Every tool needs Python 3.12 or later. Get the code first:

```bash
git clone https://github.com/jesse-slaton/python.git
cd python
```

Each tool gets its own virtual environment below, so their packages stay apart.

## Package Manager TUI

It runs on Windows 10 or later and needs
[winget](https://learn.microsoft.com/windows/package-manager/winget/). PowerShell, which
is part of Windows, adds modules from the
[PowerShell Gallery](https://www.powershellgallery.com/).

```powershell
cd packagemanager-tui
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python packagemanager_tui.py
```

The app opens on the **Discover** tab. Press Ctrl+F, type a package name and press Enter
to search. Press Esc to go to the list, mark packages with Space, then press Enter or
choose **Install Selected**. The **Updates** tab
fills itself when the app starts. The **Installed** tab stays empty until you choose
**Refresh List**. **Settings** lists the keyboard shortcuts.

- A row marked `[-]` cannot be selected: winget shortened its ID, so the app cannot name
  the package.
- When a package is listed more than once and winget cannot tell the copies apart, select
  all of them or none. The app refuses to update or uninstall only some.
- The app accepts the terms of winget's package sources for you. To read them first, run
  `winget list` in a terminal before you start the app.
- When winget or PowerShell cannot search or list packages, the status line shows the error.
- Modules from the PowerShell Gallery are installed for you only, without PowerShell's
  question whether you trust the gallery. The
  [README](https://github.com/jesse-slaton/python/blob/main/packagemanager-tui/README.md#package-sources)
  has the details.

The [command line page](https://jesse-slaton.github.io/python/reference/cli/packagemanager-tui/)
lists the options.

There is no release yet, so running from source is the only way for now. A release will
add a single executable that needs no Python to the
[releases page](https://github.com/jesse-slaton/python/releases), and the README explains
[how to check that this repository built it](https://github.com/jesse-slaton/python/blob/main/packagemanager-tui/README.md#verifying-a-release-download).

## Update Catalog Fetcher

It runs on any system with Python; the packages it builds are for Windows. Start in
the repository's root folder. If you just ran the package manager, leave its environment
with `deactivate` and go back with `cd ..`.

```bash
cd update-catalog-fetcher
python -m venv .venv
source .venv/bin/activate    # in PowerShell: .\.venv\Scripts\Activate.ps1
pip install ../tanium-common -e .
```

The code it shares with other tools is not on PyPI, so name both folders in one command.

First list the updates that match a KB number. This downloads nothing:

```bash
update-catalog-fetcher --kb KB5034123 --os "Windows 11" --list-only
```

Each match has an index in brackets. This KB has one update for each version of
Windows 11, and the catalog decides their order, so read the titles and note the index of
yours. The same command without `--list-only` downloads the first match, a file of
several hundred megabytes. For another one, add its index, for example `--select 1`:

```bash
update-catalog-fetcher --kb KB5034123 --os "Windows 11" --output packages
```

The result is a folder, `packages/KB5034123`, with the update, a PowerShell script to
install it, one to remove it, the Tanium Deploy metadata and a README with the next
steps. Read the scripts before you upload the folder to Tanium Deploy.

Every download is compared with the digest that the catalog publishes, and a file that
does not match is not kept. Some updates need another one installed first. The folder then
holds both, and the install script installs them in the right order.

The [command line page](https://jesse-slaton.github.io/python/reference/cli/update-catalog-fetcher/)
lists every option, for example to pick an architecture or allow a restart.

## Microsoft 365 Apps Packager

It also runs on any system with Python. Start in the repository's root folder, in a new
terminal or after `deactivate` and `cd ..`.

```bash
cd m365-apps-packager
python -m venv .venv
source .venv/bin/activate    # in PowerShell: .\.venv\Scripts\Activate.ps1
pip install ../tanium-common -e .
```

First list the files of the latest version. This builds nothing:

```bash
m365-apps-packager --list-only
```

Then build a package. This example has English and leaves out Access:

```bash
m365-apps-packager --exclude-app Access --output packages
```

The result is a folder with the scripts to install, update and remove Office, the Tanium
Deploy metadata and a README with the next steps. The package is small: each computer
downloads the Office files, about 4 GB, from Microsoft and checks every one. The
[command line page](https://jesse-slaton.github.io/python/reference/cli/m365-apps-packager/)
lists every option.

## Winget Packager

It also runs on any system with Python, and does not need winget. Start in the
repository's root folder, in a new terminal or after `deactivate` and `cd ..`.

```bash
cd winget-packager
python -m venv .venv
source .venv/bin/activate    # in PowerShell: .\.venv\Scripts\Activate.ps1
pip install ../tanium-common -e .
```

First look at a package. This lists its installers and versions, and builds nothing:

```bash
winget-packager 7zip.7zip --list-only
```

Then build a Tanium Deploy package with the installer that it selected:

```bash
winget-packager 7zip.7zip --output packages
```

The result is a folder with the installer, the scripts to install, update and remove it, the
Tanium Deploy metadata and a README with the next steps. The installer has the SHA-256 from
winget's manifest, and the scripts check that again on each computer. When the software needs
other packages first, they are in the folder `dependencies`. Try the package on one
computer first: its README says what to compare. The
[command line page](https://jesse-slaton.github.io/python/reference/cli/winget-packager/)
lists every option.
