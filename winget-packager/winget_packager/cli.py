"""Command-line interface for winget-packager."""

import argparse
import functools
import io
import sys
import traceback
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .dependencies import MODES, Choice, find_dependencies
from .installer_files import download_checked
from .manifest import (
    ARCHITECTURES,
    INSTALLER_TYPES,
    PACKAGE_ID,
    VERSION,
    Installer,
    Package,
    select_installer,
)
from .package_builder import Item, Target, fetch_item, replacing, safe_name, write_package
from .source_client import StoreSource, WingetSource

_VERSIONS_SHOWN = 10


def _package_argument(value: str) -> str:
    """Accept a package ID such as 7zip.7zip, or a product ID of the Store."""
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


def _build_argument(value: str) -> str:
    """Accept a build number such as 22631."""
    if not value.isascii() or not value.isdecimal():
        raise argparse.ArgumentTypeError(f"not a build number such as 22631: {value!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Build the command line argument parser."""
    parser = argparse.ArgumentParser(
        description="Build a Tanium Deploy package from a winget package",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Show the latest version of 7-Zip and its installers, and build nothing
  %(prog)s 7zip.7zip --list-only

  # Build a package with another version, for the user who is signed in
  %(prog)s Git.Git --version 2.55.0.5 --scope user --output ./packages
        """,
    )
    parser.add_argument("package", type=_package_argument, help="Package ID, such as 7zip.7zip")
    parser.add_argument(
        "--source",
        choices=("winget", "msstore"),
        default="winget",
        help="winget, or msstore for a product ID of the Microsoft Store (default: winget)",
    )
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
        help="Only this type of installer (default: the first of these, among those that fit"
        " equally well by language, declared scope and architecture)",
    )
    parser.add_argument(
        "--dependencies",
        choices=MODES,
        default="separate",
        help="What the package needs: as packages of their own, installed by its script, or "
        "only named in a warning (default: separate)",
    )
    parser.add_argument("--os-edition-id", help="Only this Windows edition, such as Enterprise")
    parser.add_argument(
        "--os-product-name",
        help="Only this product name in the registry; Windows 11 still says Windows 10 there",
    )
    parser.add_argument(
        "--os-build",
        type=_build_argument,
        help="Lowest Windows build, such as 22631 (default: what the manifest says)",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=Path.cwd(),
        help="Folder in which to create the package (default: current directory)",
    )
    parser.add_argument(
        "--list-only", action="store_true", help="Only show the package, and build nothing"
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
    for agreement in package.agreements:
        print(f"Agreement: {agreement}")
    print("\nInstallers:")
    for text in dict.fromkeys(map(_describe, package.installers)):
        print(f"  {text}")
    more = f" and {len(versions) - _VERSIONS_SHOWN} more" * (len(versions) > _VERSIONS_SHOWN)
    print(f"\nVersions: {', '.join(versions[:_VERSIONS_SHOWN])}{more}")


def _show_progress(done: int, total: int) -> None:
    """Show how much of a file is there, when the server gives its size."""
    if total and sys.stdout.isatty():
        end = "\n" if done >= total else ""
        print(f"\r  {done / 1024**2:,.1f} of {total / 1024**2:,.1f} MB", end=end, flush=True)


def _download_icon(
    package: Package, folder: Path, download: Callable[[str, str, Path], None]
) -> str | None:
    """Download the icon for self-service. A package is good without one, but say why."""
    # Without a query, as in a.png?v=1
    name = f"icon{Path(urlsplit(package.icon_url).path).suffix.lower()}"
    try:
        if not package.icon_url:
            raise ValueError("the manifest has none with an https address and a SHA-256")
        if name not in ("icon.ico", "icon.png", "icon.jpeg"):
            raise ValueError(f"not a known type of picture: {package.icon_url}")
        download(package.icon_url, package.icon_sha256, folder / name)
    except (OSError, ValueError) as error:
        print(f"Warning: the package has no icon: {error}")
        return None
    return name


def _show_warnings(package: Package, installer: Installer, skipped: bool) -> None:
    """Name what a package needs and will not get."""
    if skipped:
        for needed in installer.dependencies:
            name = " ".join(needed).strip()
            print(f"Warning: {package.id} needs {name}, which is not in the package")
    for name in installer.other_dependencies:
        print(f"Warning: {package.id} needs {name}, which winget does not provide")


def _build(
    main: Choice,
    folder: Path,
    dependencies: Sequence[Choice] = (),
    separate: bool = False,
    is_needed: bool = False,
) -> None:
    """Build a package in an empty folder, and those that it needs in folders in it."""
    download = functools.partial(download_checked, requests.Session())

    fetched: dict[str, tuple[Installer, Item]] = {}

    def fetch(choice: Choice) -> Item:
        package = choice.package
        # Several apps can have the same framework
        if package.id not in fetched:
            print(f"Downloading {package.name} {package.version}...")
            with_progress = functools.partial(download, progress=_show_progress)
            item = fetch_item(package, choice.installer, main.target, folder, with_progress)
            print("The SHA-256 matches the manifest")
            for text in item.warnings:
                print(f"Warning: {package.id}: {text}")
            fetched[package.id] = (choice.installer, item)
        installer, item = fetched[package.id]
        if installer != choice.installer:
            # Both files would have the same name
            raise ValueError(f"The package would need two installers of {package.id}")
        return item.with_frameworks(tuple(map(fetch, choice.frameworks)))

    def as_dependency(item: Item, minimum: str | None = None) -> Item:
        needed = item.as_dependency(minimum)
        for text in needed.warnings[len(item.warnings) :]:
            print(f"Warning: {item.package.id}: {text}")
        return needed

    first: list[Item] = []
    names: list[str] = []
    for needed in dependencies:
        if separate:
            names.append(f"{len(names) + 1}-{_folder_name(needed)}")
            new = folder / "dependencies" / names[-1]
            new.mkdir(parents=True)
            _build(needed, new, is_needed=True)
        else:
            first.append(as_dependency(fetch(needed), needed.minimum_version))
    item = fetch(main)
    if is_needed:
        item = as_dependency(item)
    item = replace(item, first=tuple(first), separate=tuple(names))
    write_package(folder, item, main.target, _download_icon(main.package, folder, download))


def _folder_name(choice: Choice) -> str:
    """Return the name of a package's folder."""
    package, target = choice.package, choice.target
    name = f"{safe_name(package.id, package.version)}-{target.architecture}"
    return name + "-user" * target.user


def _run(args: argparse.Namespace) -> int:
    """Show the package and build it; return the exit code."""
    source = StoreSource() if args.source == "msstore" else WingetSource()
    package = source.get_package(args.package, args.version)
    _print_package(package, source.get_versions(args.package))
    installer = select_installer(package, args.arch, args.scope, args.locale, args.installer_type)
    print(f"\nSelected: {_describe(installer)}\n  {installer.url}\n  SHA-256 {installer.sha256}")
    target = Target(
        architecture=args.arch,
        user=args.scope == "user",
        os_edition_id=args.os_edition_id,
        os_product_name=args.os_product_name,
        os_build=args.os_build,
    )
    main = Choice(package, installer, target)
    main, dependencies = find_dependencies(source, main, args.dependencies)
    # Every package once, also when several apps have it as a framework
    parts = [part for choice in (main, *dependencies) for part in choice.frameworks]
    for needed in {part.package.id: part for part in (*parts, *dependencies)}.values():
        print(f"Needs: {needed.package.id} {needed.package.version}, {_describe(needed.installer)}")
        for agreement in needed.package.agreements:
            print(f"  Agreement: {agreement}")
        _show_warnings(needed.package, needed.installer, skipped=False)
    _show_warnings(package, installer, skipped=args.dependencies == "skip")
    if args.list_only:
        return 0

    folder = args.output / _folder_name(main)
    print()
    with replacing(folder) as new:
        _build(main, new, dependencies, args.dependencies == "separate")
    print(f"Package created: {folder}")
    try:
        for path in sorted(path for path in folder.rglob("*") if path.is_file()):
            print(f"  {path.stat().st_size:>13,}  {path.relative_to(folder)}")
    except OSError as error:
        # The package is complete all the same
        print(f"Warning: its files cannot be listed: {error}")
    print("Next: read its README.md, then upload the files to Tanium Deploy")
    return 0


def main() -> int:
    """Main CLI entry point."""
    args = build_parser().parse_args()
    for stream in (sys.stdout, sys.stderr):
        # On Windows a file or a pipe often has a code page without the letters of some names
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("\n\nOperation cancelled by user")
        return 130
    except (ValueError, OSError) as e:
        # Also of the network, and of a folder that is in use
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"\nError: {e}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
