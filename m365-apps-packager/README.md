# Microsoft 365 Apps Packager

Python tool that reads the [Microsoft 365 Apps file list API][api] to find every file of a
version. It is the first part of a tool that builds Tanium Deploy packages.

## Installation

```bash
cd python/m365-apps-packager
pip install ../tanium-common -e .
```

The code shared with other tools is not on PyPI, so name both in one command.
`python -m m365_apps_packager.cli` in a checkout needs this installation too.

## Usage

```bash
# The latest version of the Current channel, 64-bit, English
m365-apps-packager

# A chosen version with two languages; the first one sets the shell language
m365-apps-packager --channel MonthlyEnterprise --version 16.0.20625.20204 \
    --language en-us --language fr-fr
```

The tool only lists files. It downloads none of them.

```text
  --channel CHANNEL     Current, CurrentPreview, MonthlyEnterprise, SemiAnnual or
                        SemiAnnualPreview (default: Current)
  --version VERSION     Such as 16.0.20625.20206 (default: the latest the API gives)
  --arch {x64,x86}      Architecture (default: x64)
  --language TAG        Such as en-us; repeat it for more (default: en-us)
```

## What the API Does Not Tell You

- **It reports no errors.** It answers an unknown channel with `SemiAnnual`, an unknown
  architecture with `x64`, and any version number with a list. The tool compares each
  answer with the request, and asks the content delivery network (CDN) for every file.
- **It has no Beta Channel**, and no ARM64: the x64 files include the ARM64 parts.
- **Its latest version can be older than the newest release.** Give `--version` for a newer
  one. The CDN has a version only for the channels that released it.
- **It gives `http` addresses.** The same files are on the CDN over `https`, which the tool
  uses.
- **It gives no hashes itself.** For each `.dat` file it names a cabinet that holds the
  SHA-256. The cabinets and catalogs have a Microsoft signature instead.

## Development

The tests use the hash lock that CI uses. From the repository root, `nox -s tests` runs
every suite. In this folder:

```bash
pytest
```

The suite fails below the coverage floor in `pyproject.toml`; add `--no-cov` to run only
part of it.

[api]: https://learn.microsoft.com/en-us/office/client-developer/shared/manageability-applications-with-the-office-365-click-to-run-installer
