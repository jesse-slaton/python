# Winget Packager

Python tool that builds [Tanium Deploy][tanium] packages from the packages of
[winget][winget], the Windows Package Manager. It downloads the installer and writes the
scripts to install, update and remove it. It runs on Windows, Linux and macOS, and needs
winget neither there nor on the computers that Tanium manages.

## Installation

```bash
cd python/winget-packager
pip install ../tanium-common -e .
```

The code shared with other tools is not on PyPI, so name both in one command.
`python -m winget_packager.cli` in a checkout needs this installation too.

## Usage

```bash
# Show the latest version of 7-Zip and its installers, and build nothing
winget-packager 7zip.7zip --list-only

# Build a package with another version, for the user who is signed in
winget-packager Git.Git --version 2.55.0.5 --scope user --output ./packages
```

```text
  package               Package ID, such as 7zip.7zip
  --version VERSION     As winget shows it (default: the latest)
  --source              winget (default), or msstore for a product ID of the Store
  --arch                Architecture of Windows: x64, x86 or arm64 (default: x64)
  --scope               machine (default), or user for the signed-in user
  --locale TAG          Only an installer for this locale, such as fr-FR
  --installer-type      Only this type (default: see below)
  --dependencies MODE   What the package needs: separate (default), integrated or skip
  --os-edition-id, --os-product-name, --os-build
                        Only computers with these values in the registry; the build is
                        the lowest one
  --output PATH, -o     Where to create the package (default: current directory)
  --list-only           Only show the package
```

When several installers fit, the tool takes the one that winget would prefer: first by the
language (none or American English, then other English, then the rest), then one that declares
its scope, then by the architecture, and last by the type: `wix`, `msi`, `burn`, `inno`,
`nullsoft`, `exe`, `msix`, `appx`. So a `nullsoft` installer that is declared for the whole
computer wins over an `msi` that declares nothing.

## The Package

```text
7zip.7zip-26.06-x64/
├── 7zip.7zip-26.06.msi           # The installer
├── icon.ico                      # For self-service, when the manifest has one
├── Install-7zip.7zip.ps1
├── Update-7zip.7zip.ps1          # The same, but fails when no version is installed. There
│                                 # is none when the installer cannot replace a version
├── Remove-7zip.7zip.ps1
├── tanium-deploy-metadata.json   # Commands, timeouts and detection rules
└── README.md                     # How to set it up in Tanium Deploy
```

Characters that are not good in the name of a file become `_`. Such a name, and one in which it
is not clear where the ID ends, also has `~` and a short hash, so that no two packages have the
same.

Install and update do nothing when the same or a newer version is installed. They compare the
installer with the manifest's SHA-256 again before they run it. The scripts work in Windows
PowerShell 5.1, also when Tanium starts the 32-bit one.

**Exit code 0** of install and update means that Windows lists this version or a newer one. For
remove it means that everything that surely is this software is gone, or that nothing was there.
Everything else is exit code 1, also when a script refuses to work because something is not
certain. The log says why. It is in the folder that the machine's variable `SUPPORT_LOGS_PATH`
names, else in the machine's `TEMP`; with `--scope user`, in the user's `TEMP`.

### Which Installers Work

| Type | Install | Remove |
| --- | --- | --- |
| `msi`, `wix` | `msiexec`; for the computer with `ALLUSERS=1`, unless the manifest sets it | `msiexec` with the product code |
| `burn`, `inno`, `nullsoft` | The manifest's switches, else winget's own | The recorded command, see below |
| `exe` | The manifest's switches | The recorded command, see below |
| `msix`, `appx` | For all users, or for one | The same |

The recorded command depends on the entry in Windows' list, and not on the new installer.
An Inno Setup entry gets the switches that ask nothing and restart nothing, an entry of
Windows Installer goes to `msiexec`, and others need a quiet command of their own. Without
one the remove script fails, unless the uninstaller itself was made with NSIS (`nullsoft`):
then it adds `/S`. When only the command names a product of Windows Installer, that must have
the name and the publisher of the software, and a version of this package.

One of these in a ZIP file works too. The tool refuses the others and says why: `portable`
programs, which have no installer (winget itself places their files), fonts, and
installers without a silent mode or without an `https` address.

### Microsoft Store

```bash
winget-packager XPDP273C0XHQH2 --source msstore --list-only
```

Products whose ID starts with `XP` have an installer from their publisher. The Store's
source gives its address and SHA-256 to everybody. That answer has no hash or signature of its
own, so only the HTTPS connection to Microsoft protects it. The source gives only the current
version, for the market US. It often does not say under which name Windows lists the software,
so compare the rules with care. It also does not say which other products have the same name, so
the scripts trust only the product code of an MSI file or a bundle, and only that of this
version. So they remove an MSI file or a bundle of the version in the package, but update no older
one. **With any other installer they install the product, but never update or remove it.** The
metadata has no update operation in both cases, because Tanium would start it again and again.
Use the same software from winget's own source for that.

All other products are MSIX packages that Microsoft gives only to a signed-in computer, or
with a license to an administrator who signs in with Microsoft Entra ID. The tool refuses
them, and respects a publisher who does not allow offline downloads. It does not build a
package that calls winget on the computer either: Microsoft [does not support][system]
`winget.exe` for SYSTEM. Two other ways:

- The same app can be in winget's own source. Look there first.
- An administrator can run `winget download` and get the files and the license.

### Dependencies

A manifest can name other packages that must be there first, such as the Visual C++ runtime.

- `separate` builds a package for each, with its own rules, in the folder `dependencies` of
  the main package. The numbers give the order. Deploy them first, for example in a bundle.
- `integrated` puts their installers into the main package. Its script first installs each
  one that is missing or older than the manifest asks for. When Windows shows other versions of
  it than winget, each one older than that in the package is replaced. The remove script leaves
  them.
- `skip` only warns, also about the framework packages of an MSIX app. Then the app can be
  installed only where these are there already.

With `integrated`, install and update do nothing only when the software and all of these are
there, and at the end they check all of them again. So running the install script again repairs
what is missing. But Tanium does not start it for that: its rules look only at the software
itself, and say that it is installed.

When the installer of a dependency needs an older version to be removed first, the tool warns,
because other programs on the computer may need it. A separate package also replaces an older
version that would be good enough.

What a dependency needs is included too. When several packages need the same one, the
highest version that they ask for counts. Without `skip`, the framework packages of an MSIX app
go into its own package, because Windows adds them together with the app. An integrated
package is only for computers that can run all of its parts. The tool cannot
provide Windows features and software that winget does not have, so it warns about them.

### For One User

With `--scope user` the software goes into the profile of the signed-in user. SYSTEM has a
profile of its own that nobody uses, so these scripts refuse to run as SYSTEM. In Tanium,
let every operation run as the active user. Tanium's rules look at the software of every
user who is signed in, and the scripts only at that of the active user.

The tool refuses an installer that the manifest declares only for the other scope, or whose
elevation cannot work. When a manifest leaves something open, the tool warns, and the
package's README says it too. A dependency that exists only for the whole computer needs
`--dependencies separate`: its own package runs as SYSTEM.

### What Counts as the Software

Removing the wrong software is the worst thing that a package can do. So the scripts touch
an entry in Windows' list of installed software only when all of this is true:

1. **It has the name.** After the package's name, only a version with a dot or an
   architecture may follow, and another language when the package's name has one.
   `Tabular Editor` is not `Tabular Editor 3`, and `PhpStorm` is not `PhpStorm (EAP)`.
2. **It has the publisher**, compared as winget does, without legal forms such as Inc. A
   product code that is a GUID, or the upgrade code of an MSI file, will do as well.
3. **Its version belongs to this package.** A number in the ID limits it:
   `Python.Python.3.13` is for 3.13.x, and `OpenJS.NodeJS.22` for 22.x. The tool refuses to
   build when neither the version nor the name has that number.

An MSIX package has an exact name with the ID of its publisher, so the scripts look only for
that, and nothing else in this section matters for it.

The tool also looks in winget's index for other packages with the same name and the same
publisher, code or first part of the ID. The same product in another language, architecture
or file type is no problem. For others there are two cases:

- **Only the number in the ID is another.** `GIMP.GIMP` starts at version 3, because
  `GIMP.GIMP.2` has all of 2.x. The scripts and the rules leave those versions alone.
- **Nothing tells them apart**, as for `VideoLAN.VLC` and `VideoLAN.VLC.Nightly`, and most
  packages with a beta or another edition. A gap between their versions is no boundary:
  winget does not list every version, and there will be more. Then only a product code (a
  GUID) counts that winget lists for this package and no other, or the script's own record
  (see below). Without them the scripts install nothing over such software, and they update
  and remove nothing. The tool warns, and the package's README says what you can do.

**The install script records what it installs** when nothing else tells it apart. It writes the
entry's place in Windows' list to `HKLM\SOFTWARE\WingetPackager\Installed\<package ID>`, or to
`HKCU` for one user, with a hash of everything in the entry and of the size and time of the
programs that it names: the uninstaller and the icon. An MSI file for x86 has a record of its
own, `<package ID> (32-bit)`. Update and remove accept the entry as long as none of this
has changed. So they refuse when the software has updated itself, and Tanium starts such an
update again and again.

- **What it cannot tell apart:** another edition that has replaced the software, has written the
  same entry with the same version, and has programs with the same names, sizes and times. Many
  installers write a new uninstaller each time, but not all do. When another edition is installed
  at the same moment as this package, the script can record the entry of that one.
- **Only programs on this computer count**, and not those of Windows. The scripts look at none on
  a network. An entry without such a program is recorded only when its key is a product code.
- **Nothing is recorded** when several entries are new, when an entry names no such program, when
  winget lists the same version for another package with this name, or when it lists no
  readable version of one. For the last two, the metadata has an update operation
  only when an older version can have a record, or a product code that only this package has.
- **An older version beside the new one** stays in the record, and is removed with it. When the
  new one has replaced programs that both use, the scripts do not know the older one any more,
  unless a product code shows what it is. Then they stop at the next update too, until somebody
  has removed it.
- **A script with administrator rights** does not trust a record in `HKCU`, because any program
  of that user can write there.

An entry without a version, or with an unclear one such as `2 Update 6`, is certain only when
the package has no limits. When the name or the publisher in an MSI file is not one that
winget knows for the package, the tool cannot find the others, so nothing tells them apart.
Then only the product code in that file counts.

When something is not certain, the scripts leave it alone and name it in the log. The install
script stops when that has the name and the publisher, because its installer could replace it.
The remove script fails, unless it also found what it was looking for. So it can succeed and leave
an older copy, when an update has installed the new version beside that one: read the
warnings in the log. When an installation adds nothing certain to the list, the error names
every entry that is new.

An entry that the scripts may not read could be the software. The remove script then fails when
it finds nothing else, and the install script stops when an older version or another package
would matter.

### Tanium's Rules

The rules use Tanium's [Installed Application][rules] attributes: the name, the version and
the kind of list. **They cannot compare the publisher or a product code.** So other software
with the same name can make a rule say "installed" where the scripts say that it is not.
They have the same lowest and highest version as the scripts. Each limit is a comparison of
its own, so on a computer with two series, two entries can meet them together. The tool warns
when that can happen.

The name and version come from the MSI or MSIX file, or else from the manifest. Manifests can be
wrong, so **compare the rules with a computer that has the software**.

An MSIX app for all users is also found by its entry in the registry, which exists before
anybody has used the app. Microsoft does not document that place. When only some users have
the app, the rules count it as installed. So Tanium can leave out the installation, and offers
the update only when a user has an older version. The scripts do not count it: they add the app
for all users, and the remove script takes it from everybody.

A bundle has an app for each architecture. The tool looks only at the one for `--arch`, so the
package is only for that.

## Where the Data Comes From

The tool reads `https://cdn.winget.microsoft.com/cache`, the source that winget itself
uses. It is built from the public repository [microsoft/winget-pkgs][pkgs].

- **It names the latest version.** The repository does not: GitHub's API allows 60 requests
  an hour without an account, and versions must be compared by winget's own rules.
- **Every file has a hash.** The index has the hash of each package's list of versions, the
  list has the hash of each manifest, and the manifest has the hash of each installer. The
  tool checks them all. The index itself is signed, but only Windows can check that. Here
  the HTTPS connection to Microsoft protects it.
- **Microsoft does not document its format.** A change would stop the tool with an error.

Anyone can propose a manifest, so the tool does not trust its text. It checks everything
that goes into a path or a script, and downloads only from public `https` addresses, also
after a redirect. Installers usually come from the publisher's server. When an environment
variable such as `HTTPS_PROXY` sets a proxy, the proxy looks up the names, so only the proxy
can keep downloads away from private addresses.

## Before You Deploy

- **Try the package on one computer first**, best on one that has an older version: install,
  update and remove it there.
- **Look at the command that Windows has recorded** to uninstall the software. The remove
  script runs it as SYSTEM, and so does an update that first removes the older version. This
  lists it on a computer, here for 7-Zip:

  ```powershell
  $Lists = 'HKLM:\Software', 'HKLM:\Software\WOW6432Node'
  Get-ItemProperty ($Lists -replace '$', '\Microsoft\Windows\CurrentVersion\Uninstall\*') |
      Where-Object DisplayName -like '7-Zip*' |
      Format-List DisplayName, UninstallString, QuietUninstallString
  ```

- **Only administrators may write that program**, and the folder that it is in: `icacls` shows
  who can. Nor may others rename or delete a folder above it, because they could put their own
  in its place. Anyone who can replace the program gets the rights of SYSTEM.
- **Choose the computers for the remove operation yourself.** The limits of `--os-edition-id`,
  `--os-product-name` and `--os-build` are in the rules to install and update. The remove script
  removes the software on every computer that Tanium runs it on.
- **A command without quotes can start another program** when its path has spaces. For
  `C:\Program Files\App\un.exe`, Windows itself tries `C:\Program.exe` first. The scripts take
  the first part that ends in `.exe` and is a file. Check that this is the right one.

## Good to Know

- **Read the license and the agreements** before you deploy the package. The tool shows them
  and puts them in the README, and warns when a switch of the installer seems to accept one.
- **A restart is never started by the scripts.** When an installer asks for one, the script
  succeeds with a warning in the log. When Windows does not list the new version before the
  restart, the script fails, and the error says to restart and run it again.
- **`ProductName` in the registry says Windows 10 on Windows 11 too.** Use `--os-build`.
- **The remove script removes every version** of the software. For an MSI file, these are the
  ones for its architecture: another package can be for the others. When the software is there
  only for another architecture, the remove script fails and names it.
- **Some updates first remove the older version**, when the manifest says so. When such an
  update then fails, the software can be missing. The error says whether it is. Then run the
  install operation: the update operation needs an installed version.
- **A new build replaces the folder** of the old one when it is complete. The folder's name has
  only the ID, the version, the architecture and the scope, so use another `--output` for a
  package with another installer, other `--dependencies` or other limits for Windows. It also deletes
  the files that you have added there. A build that fails changes nothing. The tool replaces
  only a complete package, and no link, and nothing that changes during the build.
- **`--arch arm64` can select an x64 installer** when there is no other. Windows on ARM runs
  most of them; test it.

## Development

From the repository root, `nox -s tests` runs every suite with the tools CI uses. In this
folder:

```bash
pytest
```

The suite fails below the coverage floor in `pyproject.toml`; add `--no-cov` to run only
part of it. `tests/test_winget_scripts.py` runs the generated scripts in PowerShell with
stubs for the Windows commands. `tests/test_real_packages.py` compares 87 real packages with
each other, to see that no script takes the software of another. The code shared with the
other tools for Tanium is in `../tanium-common`.

## License

MIT

[pkgs]: https://github.com/microsoft/winget-pkgs
[rules]: https://docs.tanium.com/en/user-guides/tanium-endpoint-management/software-management/reference-applicability-rule-syntax
[system]: https://learn.microsoft.com/en-us/windows/package-manager/winget/troubleshooting
[tanium]: https://docs.tanium.com/en/user-guides/tanium-endpoint-management/software-management/managing-software
[winget]: https://learn.microsoft.com/en-us/windows/package-manager/
