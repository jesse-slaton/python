"""Command-line interface for m365-apps-packager."""

import argparse
import re
import shutil
import sys
import traceback
from pathlib import Path
from uuid import uuid4

from .filelist_client import ARCHITECTURES, CHANNELS, LANGUAGE, VERSION, FileList, FileListClient
from .package_builder import EXCLUDABLE_APPS, PRODUCTS, PackageOptions, write_package
from .script_generator import SETUP_FILE


def _version_argument(value: str) -> str | None:
    """Accept 'latest', a full version, or a build such as 20625.20206."""
    if value.lower() == "latest":
        return None
    version = f"16.0.{value}" if re.fullmatch(r"[0-9]+\.[0-9]+", value) else value
    if VERSION.fullmatch(version) is None:
        raise argparse.ArgumentTypeError(f"not a Microsoft 365 Apps version: {value!r}")
    return version


def _language_argument(value: str) -> str:
    """Accept a language tag such as en-us, in any case."""
    if LANGUAGE.fullmatch(value.lower()) is None:
        raise argparse.ArgumentTypeError(f"not a language tag such as en-us: {value!r}")
    return value.lower()


def build_parser() -> argparse.ArgumentParser:
    """Build the command line argument parser."""
    parser = argparse.ArgumentParser(
        description="Build a Tanium Deploy package that installs Microsoft 365 Apps",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Show the latest version of the Current channel and its files, and build nothing
  %(prog)s --list-only

  # A chosen version with two languages and without Access
  %(prog)s --channel MonthlyEnterprise --version 16.0.20625.20204 \\
           --language en-us --language fr-fr --exclude-app Access --output ./packages
        """,
    )
    parser.add_argument(
        "--channel", choices=CHANNELS, default="Current", help="Update channel (default: Current)"
    )
    parser.add_argument(
        "--version",
        type=_version_argument,
        default="latest",
        help="Version, such as 16.0.20625.20206 (default: the latest the API gives)",
    )
    parser.add_argument(
        "--arch", choices=ARCHITECTURES, default="x64", help="Architecture (default: x64)"
    )
    parser.add_argument(
        "--language",
        action="append",
        type=_language_argument,
        metavar="TAG",
        help="Language such as en-us; repeat it for more, the main one first (default: en-us)",
    )
    parser.add_argument(
        "--product",
        choices=PRODUCTS,
        default="O365ProPlusRetail",
        help="Product ID (default: O365ProPlusRetail, Microsoft 365 Apps for enterprise)",
    )
    parser.add_argument(
        "--exclude-app",
        action="append",
        choices=EXCLUDABLE_APPS,
        default=[],
        metavar="APP",
        help=f"App to leave out; repeat it for more ({', '.join(EXCLUDABLE_APPS)})",
    )
    parser.add_argument(
        "--force-app-shutdown",
        action="store_true",
        help="Close running Office apps, which can lose unsaved work (default: the script fails)",
    )
    parser.add_argument(
        "--switch-channel",
        action="store_true",
        help="Also move an Office that is not newer from another channel to this one (default: leave it)",
    )
    parser.add_argument(
        "--disable-updates",
        action="store_true",
        help="Stop Office from updating itself (default: it does, from Microsoft)",
    )
    parser.add_argument(
        "--allow-cdn-fallback",
        action="store_true",
        help="Let setup.exe download languages that are installed but not in the package",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=Path.cwd(),
        help="Folder in which to create the package (default: current directory)",
    )
    parser.add_argument(
        "--list-only", action="store_true", help="Only list the files, and build nothing"
    )
    return parser


def _print_file_list(file_list: FileList) -> None:
    """Show the chosen version and its files."""
    print(f"Channel:      {file_list.channel}")
    print(f"Version:      {file_list.version}")
    print(f"Architecture: {file_list.architecture}")
    print(f"Languages:    {', '.join(file_list.languages)}")
    print("\nFiles:")
    for file in file_list.files:
        check = f"SHA-256 in {file.hash_cab}" if file.hash_cab else "Microsoft signature"
        print(f"  {file.size:>13,}  {file.path}  ({check})")
    print(f"  {file_list.total_size:>13,}  bytes in {len(file_list.files)} files")


def _print_versions(client: FileListClient, channel: str) -> None:
    """Show what else the channel offers. Without an answer, the chosen version is still good."""
    try:
        versions = ", ".join(client.get_versions(channel))
    except (OSError, ValueError) as e:
        print(f"\nWarning: could not list the versions of this channel: {e}", file=sys.stderr)
    else:
        print(f"\nVersions the API lists for this channel: {versions}")


def _run(args: argparse.Namespace) -> int:
    """List the files of the chosen version and build its package; return the exit code."""
    client = FileListClient()
    languages = list(dict.fromkeys(args.language or ["en-us"]))
    file_list = client.get_file_list(args.channel, args.arch, languages, args.version)
    _print_file_list(file_list)
    _print_versions(client, args.channel)
    if args.list_only:
        return 0

    options = PackageOptions(
        product=args.product,
        excluded_apps=tuple(dict.fromkeys(args.exclude_app)),
        force_app_shutdown=args.force_app_shutdown,
        disable_updates=args.disable_updates,
        allow_cdn_fallback=args.allow_cdn_fallback,
        switch_channel=args.switch_channel,
    )
    name = f"M365Apps-{file_list.channel}-{file_list.version}-{file_list.architecture}"
    package_dir = args.output / name
    # It can have other options or be in use, and the name does not tell
    if package_dir.exists():
        raise ValueError(f"{package_dir} already exists: delete it or choose another --output")
    # Under another name until it is complete, so that nobody uploads half a package
    unfinished = args.output / f"{name}.{uuid4().hex}.partial"
    unfinished.mkdir(parents=True)
    try:
        print("\nDownloading setup.exe (its signature is checked on each computer)...")
        setup_sha256 = client.download_setup(unfinished / SETUP_FILE)
        write_package(unfinished, file_list, options, setup_sha256)
        unfinished.rename(package_dir)
    finally:
        shutil.rmtree(unfinished, ignore_errors=True)
    print(f"Package created: {package_dir}")
    for item in sorted(package_dir.iterdir()):
        print(f"  {item.stat().st_size:>13,}  {item.name}")
    print("Next: read its README.md, then upload the files to Tanium Deploy")
    return 0


def main() -> int:
    """Main CLI entry point."""
    args = build_parser().parse_args()
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("\n\nOperation cancelled by user")
        return 130
    except ValueError as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"\nError: {e}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
