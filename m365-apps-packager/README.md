# Microsoft 365 Apps Packager

Python tool that builds [Tanium Deploy][tanium] packages to install, update and remove
Microsoft 365 Apps. It takes the channel, version, architecture and languages from
Microsoft's [file list API][api].

## Installation

```bash
cd python/m365-apps-packager
pip install ../tanium-common -e .
```

The code shared with other tools is not on PyPI, so name both in one command.
`python -m m365_apps_packager.cli` in a checkout needs this installation too.

## Usage

```bash
# Show the latest version of the Current channel and its files, and build nothing
m365-apps-packager --list-only

# A chosen version with two languages and without Access
m365-apps-packager --channel MonthlyEnterprise --version 16.0.20625.20204 \
    --language en-us --language fr-fr --exclude-app Access --output ./packages
```

```text
  --channel CHANNEL     Current, CurrentPreview, MonthlyEnterprise, SemiAnnual or
                        SemiAnnualPreview (default: Current)
  --version VERSION     Such as 16.0.20625.20206 (default: the latest the API gives)
  --arch {x64,x86}      Architecture of Office (default: x64, with the ARM64 parts)
  --language TAG        Such as en-us; repeat it for more. The first one sets the
                        language of shortcuts and menus (default: en-us)
  --product ID          O365ProPlusRetail (enterprise, the default) or
                        O365BusinessRetail
  --exclude-app APP     App to leave out; repeat it for more
  --force-app-shutdown  Close running Office apps, which can lose unsaved work
  --switch-channel      Also move an Office that is not newer from another channel to
                        this one
  --disable-updates     Stop Office from updating itself
  --allow-cdn-fallback  Let setup.exe download languages that are installed but not in
                        the package
  --output PATH, -o     Where to create the package (default: current directory)
  --list-only           Only list the files
```

## The Package

```text
M365Apps-Current-16.0.20625.20206-x64/
├── setup.exe                     # Office Deployment Tool, about 7 MB
├── configuration.xml             # Install and update settings
├── configuration-remove.xml      # Removes this product and leaves Visio and Project
├── filelist.json                 # What each computer downloads
├── Install-M365Apps.ps1
├── Update-M365Apps.ps1           # The same, but fails when Office is not installed
├── Remove-M365Apps.ps1
├── tanium-deploy-metadata.json   # Commands, timeouts and detection rules
└── README.md                     # How to set it up in Tanium Deploy
```

### Why the Office Files Are Not in It

One version is about 4 GB. Each computer downloads it from Microsoft with BITS, the Windows
download service. Tanium could send the files as a ZIP and extract it, but:

- Tanium [advises][tanium] free disk space of three times the package files: about 12 GB.
- Microsoft [advises][lean] against packages with the Office files in them: they are slow
  to send and soon out of date.

This has two costs. Every computer needs access to `officecdn.microsoft.com`, and a package
works only as long as Microsoft keeps its version there. An update also downloads all files,
while Office's own updates download only what changed.

### What Is Verified

| Files | Check on each computer |
| --- | --- |
| `.dat`, almost all of the download | SHA-256 that Microsoft publishes in a signed cabinet |
| `.cab` and `.cat` | Microsoft's signature, and the version in the cabinet that names it |
| `setup.exe` | Microsoft's signature, and the SHA-256 of the file the tool packed |

A file that fails is deleted, and nothing is installed. Not covered:

- **`setup.exe` when the package is built.** Microsoft publishes no hash, and Python cannot
  check its signature. Microsoft documents only the [Download Center][odt] page, not the
  direct address that the tool uses.
- **Files that Office downloads itself**: with `--allow-cdn-fallback`, and its own updates.

### Detection

The rules and scripts read `OfficePackageVersion` and `OfficeProductReleaseIds` under
`HKLM\SOFTWARE\Microsoft\Office\ClickToRun\Inventory\Office\16.0`. Microsoft [documents][detect]
these for detection, and says not to use `VersionToReport`. The architecture comes from
`Platform` and the channel from `UpdateChannel`, both under `ClickToRun\Configuration`.

## Good to Know

- **No downgrade.** The scripts do nothing when the same or a newer version is installed,
  whatever its channel. With `--switch-channel`, the same version on another channel is
  moved, and a newer version there makes the script fail. They look again after the
  download.
- **Channels change only with `--switch-channel`.** Without it, the scripts and the update
  rule leave an Office on another channel alone. With it, the script succeeds only when
  Office is on the new channel in the end. It fails when Office is newer than the package,
  and when an update policy keeps the old channel.
- **An existing package folder is never changed.** Its name does not show every option, so
  the tool refuses to build into it. Delete it, or choose another `--output`.
- **One package at a time.** A script fails at once while another one of this tool runs on
  the computer. Run it again later.
- **Only administrators may be able to write to the folder a package runs from.** SYSTEM
  runs the scripts and `setup.exe` there. The scripts check `setup.exe`, but nothing checks
  the scripts. This was not verified for Tanium's own package folder.
- **One architecture for each computer.** The scripts fail before the download when Office
  has the other one. Tanium's own architecture field means the computer: 32-bit Office also
  installs on 64-bit Windows.
- **An update applies the whole configuration.** Repeat the `--exclude-app` options of the
  installation, or those apps can come back.
- **More languages on the computer than in the package** can make an update fail. Add them
  with `--language`, or use `--allow-cdn-fallback`.
- **Running Office apps** can make the script fail unless you use `--force-app-shutdown`.
- **After a failure** the files stay in `%ProgramFiles%\M365AppsStage` for the next run. The
  remove script deletes them.

The file list API has its own surprises:

- **It reports no errors.** It answers an unknown channel with `SemiAnnual`, an unknown
  architecture with `x64`, and any version number with a list. The tool compares each
  answer with the request, and looks up every file on the content delivery network.
- **It has no Beta Channel.**
- **Its latest version can be older than the newest release.** Give `--version` for a newer
  one. The network has a version only for the channels that released it.
- **It gives `http` addresses.** The tool uses the same addresses over `https`.

## Development

From the repository root, `nox -s tests` runs every suite with the tools CI uses. In this
folder:

```bash
pytest
```

The suite fails below the coverage floor in `pyproject.toml`; add `--no-cov` to run only
part of it. `tests/test_m365_scripts.py` runs the generated scripts in PowerShell with
stubs for the Windows commands. The code shared with `update-catalog-fetcher` is in
`../tanium-common`.

## License

MIT

[api]: https://learn.microsoft.com/en-us/office/client-developer/shared/manageability-applications-with-the-office-365-click-to-run-installer
[detect]: https://learn.microsoft.com/en-us/microsoft-365-apps/updates/microsoft-guidance-on-office-build-install
[lean]: https://learn.microsoft.com/en-us/microsoft-365-apps/best-practices/build-dynamic-lean-universal-packages
[odt]: https://www.microsoft.com/en-us/download/details.aspx?id=49117
[tanium]: https://docs.tanium.com/en/user-guides/tanium-endpoint-management/software-management/managing-software
