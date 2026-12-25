"""Command-line interface for winget-packager."""

import argparse
import sys
import traceback

from .manifest import (
    ARCHITECTURES,
    INSTALLER_TYPES,
    PACKAGE_ID,
    VERSION,
    Installer,
    Package,
    select_installer,
)
from .source_client import WingetSource

_VERSIONS_SHOWN = 10


def _package_argument(value: str) -> str:
    """Accept a package ID such as 7zip.7zip."""
    if PACKAGE_ID.fullmatch(value) is None:
        raise argparse.ArgumentTypeError(f"not a package ID such as 7zip.7zip: {value!r}")
    return value


def _version_argument(value: str) -> str | None:
    """Accept 'latest' or a version."""
    if value.lower() == "latest":
        return None
    if VERSION.fullmatch(value) is None:
        raise argparse.ArgumentTypeError(f"not a version: {value!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Build the command line argument parser."""
    parser = argparse.ArgumentParser(
        description="Build a Tanium Deploy package from a winget package",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Show the latest version of 7-Zip and its installers
  %(prog)s 7zip.7zip

  # Another version, with the installer for the user who is signed in
  %(prog)s Git.Git --version 2.55.0.5 --scope user
        """,
    )
    parser.add_argument("package", type=_package_argument, help="Package ID, such as 7zip.7zip")
    parser.add_argument(
        "--version",
        type=_version_argument,
        default="latest",
        help="Version as winget shows it (default: the latest)",
    )
    parser.add_argument(
        "--arch", choices=ARCHITECTURES, default="x64", help="Windows architecture (default: x64)"
    )
    parser.add_argument(
        "--scope",
        choices=("machine", "user"),
        default="machine",
        help="Install for the computer, or for the signed-in user (default: machine)",
    )
    parser.add_argument(
        "--locale", metavar="TAG", help="Only an installer for this locale, such as fr-FR"
    )
    parser.add_argument(
        "--installer-type",
        choices=INSTALLER_TYPES,
        help="Only this type of installer (default: the first of these that fits)",
    )
    return parser


def _describe(installer: Installer) -> str:
    """Describe an installer in one line."""
    parts = [installer.architecture, installer.type + (" in a ZIP" if installer.is_zip else "")]
    parts += filter(None, (installer.scope, installer.locale))
    return ", ".join(parts) + (f" (not usable: {installer.problem})" if installer.problem else "")


def _print_package(package: Package, versions: list[str]) -> None:
    """Show a package, its installers and its other versions."""
    print(f"Package:   {package.name} ({package.id})")
    print(f"Publisher: {package.publisher}")
    print(f"Version:   {package.version}")
    print(f"License:   {package.license}")
    print("\nInstallers:")
    for text in dict.fromkeys(map(_describe, package.installers)):
        print(f"  {text}")
    more = f" and {len(versions) - _VERSIONS_SHOWN} more" * (len(versions) > _VERSIONS_SHOWN)
    print(f"\nVersions: {', '.join(versions[:_VERSIONS_SHOWN])}{more}")


def _run(args: argparse.Namespace) -> int:
    """Show the package and the installer that fits; return the exit code."""
    source = WingetSource()
    package = source.get_package(args.package, args.version)
    _print_package(package, source.get_versions(args.package))
    installer = select_installer(package, args.arch, args.scope, args.locale, args.installer_type)
    print(f"\nSelected: {_describe(installer)}\n  {installer.url}\n  SHA-256 {installer.sha256}")
    for name, minimum in installer.dependencies:
        print(f"  Needs {name} {minimum}".rstrip())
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
