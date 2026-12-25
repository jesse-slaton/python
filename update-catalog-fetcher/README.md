# Update Catalog Fetcher

Python tool to fetch Windows updates from Microsoft Update Catalog and generate Tanium Deploy packages with PowerShell wrapper scripts.

## Features

- Search and download updates from Microsoft Update Catalog
- Filter by KB number, OS version, and architecture
- Generate PowerShell install/remove wrapper scripts
- Create Tanium Deploy package metadata (JSON)
- Follows Tanium best practices for hotfix packages:
  - WQL-based install verification using `Win32_QuickFixEngineering`
  - Bogus registry path for install requirements
  - OS detection using registry values instead of "Restrict Operating Systems"

## Installation

```bash
# Clone the repository
cd python/update-catalog-fetcher

# Install dependencies
pip install -r requirements.txt

# Install the package, and the code it shares with other tools of this repository
pip install ../tanium-common -e .
```

The shared code is not on PyPI, so name both in one command. `python -m
update_catalog_fetcher.cli` needs this installation too.

## Usage

### Basic Usage

Fetch a specific KB for Windows 11 x64:

```bash
update-catalog-fetcher --kb KB5034123 --os "Windows 11" --arch x64
```

### Specifying Output Directory

```bash
update-catalog-fetcher --kb 5034123 --os "Windows 11" --arch x64 --output ./packages
```

### Windows Server Example

```bash
update-catalog-fetcher --kb KB5034129 --os "Server operating system-21H2" --arch x64
```

### With OS Requirements

Specify OS requirements for Tanium Deploy using registry values:

```bash
update-catalog-fetcher --kb KB5034123 --os "Windows 11" --arch x64 \
    --os-edition-id Professional \
    --os-product-name "Windows 10 Pro" \
    --os-build 22631
```

Windows 11 keeps "Windows 10" in the registry's `ProductName`, so tell the versions
apart by the build number.

### List Matching Updates

List updates without downloading:

```bash
update-catalog-fetcher --kb KB5034123 --os "Windows 11" --arch x64 --list-only
```

### Select Specific Update

If multiple updates match, select by index:

```bash
update-catalog-fetcher --kb KB5034123 --os "Windows 11" --arch x64 --select 1
```

## Command-Line Options

See the [command line reference](https://jesse-slaton.github.io/python/reference/cli/update-catalog-fetcher/),
or run `update-catalog-fetcher --help`.

## Download Check

Every download is compared with the SHA-256 digest the catalog publishes, or with
its SHA-1 digest when the catalog gives no SHA-256. When it does not match, the
file is deleted and the run stops.

## Updates With Several Files

The catalog lists several files for some updates. The package holds all of them:

- **Updates it depends on**, such as the checkpoint update for Windows 11 24H2. The
  catalog lists them before the requested one, and the install script installs them
  in that order, always quietly and without a restart. It goes on when one is
  already installed or does not apply to the computer.
- **Files for different computers**, such as one for each .NET Framework version. The
  install script tries each, and at least one must apply. Windows can record such an
  update under the KB in the file's name, so the install check and the remove script
  look for all of the KBs.

The remove script removes only the requested update, under every KB that is installed. Any other file is left out,
with a warning. Copy the package to the computer before you install it: on some
versions of Windows 11 24H2, `wusa.exe` fails on a network share that holds more
than one `.msu` file.

## Generated Package Structure

When you run the tool, it creates a package directory with the following structure:

```text
KB5034123/
├── windows-11-kb5034123-x64.msu  # Update file
├── Install-KB5034123.ps1           # Install wrapper script
├── Remove-KB5034123.ps1            # Remove wrapper script
├── tanium-deploy-metadata.json    # Tanium Deploy metadata
└── README.md                       # Package documentation
```

An update with several files has those `.msu` files next to its own.

## Tanium Deploy Integration

1. **Upload the package**: Upload the entire package directory to Tanium Deploy

2. **Configure install operation**:

   ```powershell
   powershell.exe -ExecutionPolicy Bypass -File ".\Install-KB5034123.ps1"
   ```

3. **Configure remove operation**:

   ```powershell
   powershell.exe -ExecutionPolicy Bypass -File ".\Remove-KB5034123.ps1"
   ```

4. **Import metadata**: Use `tanium-deploy-metadata.json` for suggested package settings

5. **Install verification**: The metadata includes a WQL query for `Win32_QuickFixEngineering` to verify installation

   The Malicious Software Removal Tool (KB890830) has no such query, because Windows does not list it as an
   installed update. Configure its package without a check. The install script succeeds when the tool ran and
   ended with code 0; the result of the scan is in `%windir%\debug\mrt.log` on each computer

6. **Install requirements**: Uses a bogus registry path per Tanium best practices for hotfixes

## Tanium Deploy Metadata

The generated `tanium-deploy-metadata.json` includes:

- Vendor, product name, and version information
- Architecture and system requirements
- Install/remove commands with timeouts and success codes
- OS requirements (EditionID, ProductName, Build)
- Install verification using WQL query
- Self-service information
- Disk space and memory requirements

Example metadata:

```json
{
  "vendor": "Microsoft",
  "productName": "2024-01 Cumulative Update for Windows 11 Version 23H2 for x64-based Systems",
  "productVersion": "KB5034123",
  "architecture": "x64",
  "diskSpaceMB": 1276,
  "memoryMB": 512,
  "installOperation": {
    "command": "powershell.exe -ExecutionPolicy Bypass -File \".\\Install-KB5034123.ps1\"",
    "timeout": 1800,
    "successCodes": [0, 3010]
  },
  "removeOperation": {
    "command": "powershell.exe -ExecutionPolicy Bypass -File \".\\Remove-KB5034123.ps1\"",
    "timeout": 1200,
    "successCodes": [0, 3010]
  },
  "osRequirements": {
    "editionId": null,
    "productName": null,
    "build": null
  },
  "selfService": {
    "name": "KB5034123 - Security Updates",
    "icon": null
  },
  "requirements": "Registry Path exists \"HKLM:\\Software\\Tanium\\Deploy\\BogusPath\"",
  "updateDetection": null,
  "installVerification": "SELECT HotFixID FROM Win32_QuickFixEngineering WHERE HotFixID=\"KB5034123\""
}
```

## How It Works

See the [diagram of the flow](https://jesse-slaton.github.io/python/guides/architecture/#update-catalog-fetcher)
and the [API reference](https://jesse-slaton.github.io/python/reference/update-catalog-fetcher/).

## Requirements

- Python 3.12+
- beautifulsoup4
- requests

## Development

Install development dependencies:

```bash
pip install -r requirements-dev.txt
```

Run tests:

```bash
pytest
```

The suite fails below the coverage floor in `pyproject.toml`; add `--no-cov` to
run only part of it. `tests/test_properties.py` holds Hypothesis property tests
for the code that handles catalog text.

Code quality checks:

```bash
ruff check .
mypy update_catalog_fetcher
```

## Future Enhancements

- [ ] Tanium REST/GraphQL API integration to create packages automatically
- [ ] Integration with Microsoft Graph Windows Updates API
- [ ] Batch processing of multiple KBs
- [ ] Supersedence checking

## References

- [Tanium Deploy Documentation](https://help.tanium.com/bundle/ug_deploy_cloud/page/deploy/managing_software.html)
- [Microsoft Update Catalog](https://www.catalog.update.microsoft.com/)
- [Win32_QuickFixEngineering WMI Class](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-quickfixengineering)

## Related Issues

- Python repo issue #4: Python implementation: Microsoft Update Catalog package fetcher
- tanium-powershell repo issue #8: Original PowerShell version specification

## License

MIT

## Author

Jesse Slaton

---

**Generated**: 2025-10-16
