"""Command-line interface for update-catalog-fetcher."""

import argparse
import math
import re
import sys
import traceback
from pathlib import Path

from .catalog_client import UpdateCatalogClient
from .metadata_generator import MetadataGenerator
from .models import WindowsUpdate, validate_kb
from .script_generator import PowerShellScriptGenerator


def progress_callback(downloaded: int, total: int) -> None:
    """Progress callback for downloads."""
    if total > 0:
        percent = (downloaded / total) * 100
        print(f"\rDownloading: {percent:.1f}% ({downloaded}/{total} bytes)", end="")
    else:
        print(f"\rDownloading: {downloaded} bytes", end="")


def _kb_argument(value: str) -> str:
    """Accept only a KB number: it becomes part of file names and scripts."""
    try:
        return validate_kb(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def build_parser() -> argparse.ArgumentParser:
    """Build the command line argument parser."""
    parser = argparse.ArgumentParser(
        description="Fetch Windows updates from Microsoft Update Catalog and generate Tanium Deploy packages",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Fetch a specific KB for Windows 11 x64
  %(prog)s --kb KB5034123 --os "Windows 11" --arch x64

  # Choose the output folder
  %(prog)s --kb 5034123 --os "Windows 11" --arch x64 --output ./packages

  # Fetch for Windows Server 2022
  %(prog)s --kb KB5034129 --os "Server operating system-21H2" --arch x64

  # Specify OS requirements for Tanium Deploy
  %(prog)s --kb KB5034123 --os "Windows 11" --arch x64 \\
           --os-edition-id Professional \\
           --os-product-name "Windows 10 Pro" \\
           --os-build 22631
        """,
    )

    parser.add_argument(
        "--kb",
        required=True,
        type=_kb_argument,
        help="KB number to fetch (e.g., KB5034123 or 5034123)",
    )

    parser.add_argument(
        "--os",
        help='Operating system filter (e.g., "Windows 10", "Windows 11", "Server operating system-21H2")',
    )

    parser.add_argument(
        "--arch",
        choices=["x64", "x86", "ARM64"],
        default="x64",
        help="Architecture filter (default: x64)",
    )

    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=Path.cwd(),
        help="Output directory for generated package (default: current directory)",
    )

    parser.add_argument(
        "--os-edition-id",
        help="Windows Edition ID for OS requirements (e.g., Professional, Enterprise)",
    )

    parser.add_argument(
        "--os-product-name",
        help="Windows Product Name for OS requirements (e.g., 'Windows 10 Pro')",
    )

    parser.add_argument(
        "--os-build",
        help="Windows Build number for OS requirements (e.g., 19045, 22631)",
    )

    parser.add_argument(
        "--allow-restart",
        action="store_true",
        help="Allow automatic restart after installation (default: disabled)",
    )

    parser.add_argument(
        "--verbose-install",
        "--verbose",
        dest="verbose",
        action="store_true",
        help="Use verbose installation instead of quiet (default: quiet; --verbose is a "
        "backward-compatible alias)",
    )

    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Only list matching updates without downloading",
    )

    parser.add_argument(
        "--select",
        type=int,
        default=0,
        help="Select specific update by index if multiple matches (default: first match)",
    )

    return parser


def _print_no_updates(args: argparse.Namespace) -> None:
    """Report that the search matched nothing, with the filters used."""
    print(f"Error: No updates found for KB {args.kb}")
    if args.os:
        print(f"  OS Filter: {args.os}")
    if args.arch:
        print(f"  Architecture: {args.arch}")


def _print_updates(updates: list[WindowsUpdate]) -> None:
    """List the matching updates with the index --select takes."""
    print(f"\nFound {len(updates)} update(s):")
    for i, update in enumerate(updates):
        print(f"\n[{i}] {update.title}")
        print(f"    KB: {update.kb}")
        print(f"    Products: {update.products}")
        print(f"    Architecture: {update.architecture or 'Unknown'}")
        print(f"    Size: {update.size}")
        print(f"    Date: {update.last_updated.strftime('%Y-%m-%d')}")


def _file_extension(download_url: str) -> str:
    """Return the package file extension named in the URL, or .bin."""
    url_lower = download_url.lower()
    return next((ext for ext in (".msu", ".cab", ".exe") if ext in url_lower), ".bin")


def _download(
    client: UpdateCatalogClient,
    update: WindowsUpdate,
    args: argparse.Namespace,
    package_dir: Path,
    kb_safe: str,
) -> str | None:
    """Download the update and the files that belong to it into package_dir.

    Returns:
        The name of the update's own file, or None when the catalog gives no
        download URL or the update cannot be tied to the requested KB
    """
    print("\nRetrieving download URL...")
    files = client.sort_files(client.get_files(update.update_id), kb_safe)
    if files is None:
        print("Error: Could not retrieve download URL")
        return None

    # The install check and the remove script look for this KB, so the files must be the
    # KB's own. The search does not promise that, but the file's name or the update's
    # title shows it.
    main = files.main
    if re.search(rf"kb{kb_safe}(?!\d)", main.name) is None:
        if update.kb is None:
            print(f"Error: neither the title nor the file names KB{kb_safe}: {main.name}")
            return None
        if files.unknown:
            print(f"Error: the catalog lists several files, and none names KB{kb_safe}:")
            for file in (main, *files.alternatives, *files.unknown):
                print(f"  {file.url}")
            return None
    update.kb = update.kb or f"KB{kb_safe}"

    update.download_url = main.url
    print(f"Download URL: {main.url}")
    for file in files.unknown:
        print(f"Warning: the catalog also lists a file that is not in the package: {file.url}")

    main_name = f"{args.os or 'windows'}-KB{kb_safe}-{args.arch}{_file_extension(main.url)}"
    main_name = main_name.replace(" ", "-").lower()
    update.required_files = [file.name for file in files.required]
    update.alternative_files = [file.name for file in files.alternatives]
    if files.alternatives:
        joined = " ".join(file.name for file in (main, *files.alternatives))
        update.file_kb_numbers = re.findall(r"kb([0-9]+)", joined)

    size = 0
    names = [*update.required_files, main_name, *update.alternative_files]
    for name, file in zip(names, [*files.required, main, *files.alternatives], strict=True):
        print(f"\nDownloading to: {name}")
        path = package_dir / name
        client.download_update(file, str(path), progress_callback=progress_callback)
        print(f"\nDownload complete, {file.digest[0].upper()} digest matches")
        size += path.stat().st_size
    update.package_mb = math.ceil(size / 1024**2)
    if main_name.endswith(".exe") and not update.is_removal_tool:
        print("Warning: .exe updates do not share their switches. Test the install script first.")
    return main_name


def _write_package_files(
    update: WindowsUpdate,
    args: argparse.Namespace,
    package_dir: Path,
    kb_safe: str,
    update_file_name: str,
) -> None:
    """Write the install and remove scripts, the metadata and the README."""
    quiet = not args.verbose
    no_restart = not args.allow_restart

    print("\nGenerating install script...")
    install_script_name = f"Install-KB{kb_safe}.ps1"
    install_script = PowerShellScriptGenerator.generate_install_script(
        update, update_file_name, quiet=quiet, no_restart=no_restart
    )
    PowerShellScriptGenerator.save_script(install_script, package_dir / install_script_name)
    print(f"Created: {install_script_name}")

    print("Generating remove script...")
    remove_script_name = f"Remove-KB{kb_safe}.ps1"
    remove_script = PowerShellScriptGenerator.generate_remove_script(
        update, quiet=quiet, no_restart=no_restart
    )
    PowerShellScriptGenerator.save_script(remove_script, package_dir / remove_script_name)
    print(f"Created: {remove_script_name}")

    print("Generating Tanium Deploy metadata...")
    metadata_file_name = "tanium-deploy-metadata.json"
    metadata = MetadataGenerator.generate_metadata(
        update,
        install_script_name,
        remove_script_name,
        update_file_name,
        os_edition_id=args.os_edition_id,
        os_product_name=args.os_product_name,
        os_build=args.os_build,
    )
    MetadataGenerator.save_metadata(metadata, package_dir / metadata_file_name)
    print(f"Created: {metadata_file_name}")

    print("Generating README...")
    readme_content = MetadataGenerator.generate_readme(
        update, update_file_name, install_script_name, remove_script_name, metadata_file_name
    )
    with (package_dir / "README.md").open("w", encoding="utf-8") as f:
        f.write(readme_content)
    print("Created: README.md")

    expected = {
        *(update_file_name, install_script_name, remove_script_name, metadata_file_name),
        *("README.md", *update.required_files, *update.alternative_files),
    }
    for item in sorted(package_dir.iterdir()):
        if item.name not in expected:
            print(f"Warning: {item.name} is not part of this package; remove it before the upload")


def _print_summary(package_dir: Path) -> None:
    """Print the finished package's contents and the next steps."""
    print(f"\n{'=' * 60}")
    print("Package created successfully!")
    print(f"Location: {package_dir}")
    print(f"{'=' * 60}")
    print("\nPackage contents:")
    for item in sorted(package_dir.iterdir()):
        size = item.stat().st_size
        size_str = f"{size:,} bytes" if size < 1024 * 1024 else f"{size / (1024 * 1024):.1f} MB"
        print(f"  - {item.name} ({size_str})")

    print("\nNext steps:")
    print("1. Review the generated scripts and metadata")
    print("2. Upload the entire package directory to Tanium Deploy")
    print("3. Configure install/remove operations using the generated scripts")
    print("4. Import metadata from tanium-deploy-metadata.json")


def _run(args: argparse.Namespace) -> int:
    """Search, then list or package the selected update; return the exit code."""
    print(f"Searching for {args.kb}...")
    client = UpdateCatalogClient()
    updates = list(client.search(kb=args.kb, os_filter=args.os, arch_filter=args.arch))

    if not updates:
        _print_no_updates(args)
        return 1

    _print_updates(updates)
    if args.list_only:
        return 0

    if args.select >= len(updates):
        print(f"\nError: Invalid selection {args.select}. Only {len(updates)} update(s) found.")
        return 1

    selected_update = updates[args.select]
    print(f"\nSelected: {selected_update.title}")

    kb_safe = args.kb.upper().replace("KB", "")
    if selected_update.kb_number not in (None, kb_safe):
        print(f"\nError: this update is {selected_update.kb}, not KB{kb_safe}.")
        print(f"To package it, run again with --kb {selected_update.kb}")
        return 1

    package_dir = args.output / f"KB{kb_safe}"
    package_dir.mkdir(parents=True, exist_ok=True)
    print(f"\nOutput directory: {package_dir}")

    update_file_name = _download(client, selected_update, args, package_dir, kb_safe)
    if update_file_name is None:
        return 1

    _write_package_files(selected_update, args, package_dir, kb_safe, update_file_name)
    _print_summary(package_dir)
    return 0


def main() -> int:
    """Main CLI entry point."""
    args = build_parser().parse_args()
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("\n\nOperation cancelled by user")
        return 130
    except Exception as e:
        print(f"\nError: {e}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
