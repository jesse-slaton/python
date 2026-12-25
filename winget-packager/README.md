# Winget Packager

Python tool that builds [Tanium Deploy][tanium] packages from the packages of
[winget][winget], the Windows Package Manager. It runs on Windows, Linux and macOS, and
does not need winget.

For now it shows a package, its installers and the one that fits a kind of computer.

## Installation

```bash
cd python/winget-packager
pip install ../tanium-common -e .
```

The code shared with other tools is not on PyPI, so name both in one command.
`python -m winget_packager.cli` in a checkout needs this installation too.

## Usage

```bash
# Show the latest version of 7-Zip and its installers
winget-packager 7zip.7zip

# Another version, with the installer for the user who is signed in
winget-packager Git.Git --version 2.55.0.5 --scope user
```

## Where the Data Comes From

The tool reads `https://cdn.winget.microsoft.com/cache`, the source that winget itself
uses. It is built from the public repository [microsoft/winget-pkgs][pkgs].

- **It names the latest version.** The repository does not: GitHub's API allows 60 requests
  an hour without an account, and versions must be compared by winget's own rules.
- **Every file has a hash.** The index has the hash of each package's list of versions, the
  list has the hash of each manifest. The tool checks both. It shows the hash of an installer
  from the manifest, but does not download the installer. The index itself is signed, but
  only Windows can check that. Here the HTTPS connection to Microsoft protects it.
- **Microsoft does not document its format.** A change would stop the tool with an error.

## License

MIT

[pkgs]: https://github.com/microsoft/winget-pkgs
[tanium]: https://docs.tanium.com/en/user-guides/tanium-endpoint-management/software-management/managing-software
[winget]: https://learn.microsoft.com/en-us/windows/package-manager/
