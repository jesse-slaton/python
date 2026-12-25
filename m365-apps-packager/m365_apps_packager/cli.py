"""Command-line interface for m365-apps-packager."""

import argparse
import re
import sys
import traceback

from .filelist_client import ARCHITECTURES, CHANNELS, LANGUAGE, VERSION, FileList, FileListClient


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
        description="List the files of a Microsoft 365 Apps version",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # The latest version of the Current channel, 64-bit, English
  %(prog)s

  # A chosen version with two languages
  %(prog)s --channel MonthlyEnterprise --version 16.0.20625.20204 \\
           --language en-us --language fr-fr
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
    """List the files of the chosen version; return the exit code."""
    client = FileListClient()
    languages = list(dict.fromkeys(args.language or ["en-us"]))
    file_list = client.get_file_list(args.channel, args.arch, languages, args.version)
    _print_file_list(file_list)
    _print_versions(client, args.channel)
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
