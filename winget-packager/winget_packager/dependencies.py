"""Finds the packages that a package needs."""

from dataclasses import dataclass, replace

from .manifest import MSIX_TYPES, Installer, Package, select_installer
from .package_builder import Target
from .source_client import WingetSource
from .versions import is_newer

MODES = ("separate", "integrated", "skip")


@dataclass(frozen=True)
class Choice:
    """A package and the installer for a kind of computer.

    For a dependency, ``minimum_version`` is the oldest version that is good enough.
    ``frameworks`` are the MSIX packages that Windows adds together with this one.
    """

    package: Package
    installer: Installer
    target: Target
    minimum_version: str = ""
    frameworks: tuple["Choice", ...] = ()


def _select(package: Package, target: Target, mode: str) -> tuple[Installer, Target]:
    """Choose the installer of a dependency, for the same scope when there is one."""
    # Conditions on Windows are for the package itself
    targets = [replace(target, os_edition_id=None, os_product_name=None, os_build=None)]
    if mode == "separate":
        targets.append(replace(targets[0], user=not target.user))
    problems = []
    for candidate in targets:
        scope = "user" if candidate.user else "machine"
        try:
            return select_installer(package, target.architecture, scope), candidate
        except ValueError as error:
            problems.append(str(error))
    raise ValueError(f"{problems[0]}. The package needs it; --dependencies skip leaves it out")


def find_dependencies(source: WingetSource, main: Choice, mode: str) -> tuple[Choice, list[Choice]]:
    """Find everything that an installer needs.

    Args:
        source: Where to look for the packages
        main: The package that needs them
        mode: With "separate", a dependency may be for the other scope. With "integrated"
            one script installs everything, so it may not

    Returns:
        The package with its frameworks, and what to install before it, in this order

    Raises:
        ValueError: If a dependency does not exist, is too old, or has no installer that fits
    """
    found: dict[str, Choice] = {}

    def complete(parent: Choice, path: frozenset[str]) -> Choice:
        frameworks: dict[str, Choice] = {}
        for package_id, minimum in parent.installer.dependencies:
            key = package_id.lower()
            if key in path:
                continue
            needed = source.get_package(package_id)
            if is_newer(minimum, needed.version):
                raise ValueError(
                    f"{parent.package.id} needs {needed.id} {minimum}, and winget has only"
                    f" {needed.version}"
                )
            if key in found:
                # Good enough for one of them is not always good enough for the other
                if is_newer(minimum, found[key].minimum_version):
                    found[key] = replace(found[key], minimum_version=minimum)
                continue
            chosen, target = _select(needed, main.target, mode)
            child = complete(Choice(needed, chosen, target, minimum), path | {key})
            if {parent.installer.type, chosen.type} <= set(MSIX_TYPES):
                # Windows adds an MSIX package and its frameworks in one step
                parts = (*child.frameworks, replace(child, frameworks=()))
                frameworks |= {part.package.id: part for part in parts}
            else:
                found[key] = child
        return replace(parent, frameworks=tuple(frameworks.values()))

    main = complete(main, frozenset({main.package.id.lower()}))
    return main, list(found.values())
