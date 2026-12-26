"""Finds the packages that a package needs."""

from dataclasses import dataclass, replace

from .manifest import MSIX_TYPES, Installer, Package, select_installer
from .package_builder import Target
from .source_client import StoreSource, WingetSource
from .versions import is_newer

MODES = ("separate", "integrated", "skip")
# Far more than any package needs. It keeps a mistake in the manifests from going on and on
_MAX_PACKAGES = 100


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


def _read_all(source: WingetSource | StoreSource, main: Choice, mode: str) -> dict[str, Choice]:
    """Read everything that is needed, by its ID in lower case, and check the versions.

    Each package is read once, with the highest version that any other one asks for.
    """
    found = {main.package.id.lower(): main}
    waiting = [main]
    while waiting:
        parent = waiting.pop(0)
        for package_id, minimum in parent.installer.dependencies:
            key = package_id.lower()
            if key not in found:
                if len(found) > _MAX_PACKAGES:
                    raise ValueError(f"{main.package.id} needs more than {_MAX_PACKAGES} packages")
                package = source.get_package(package_id)
                installer, target = _select(package, main.target, mode)
                found[key] = Choice(package, installer, target)
                waiting.append(found[key])
            choice = found[key]
            if is_newer(minimum, choice.package.version):
                what = "this is" if key == main.package.id.lower() else "winget has only"
                raise ValueError(
                    f"{parent.package.id} needs {choice.package.id} {minimum}, and {what}"
                    f" {choice.package.version}"
                )
            if is_newer(minimum, choice.minimum_version):
                found[key] = replace(choice, minimum_version=minimum)
    return found


def find_dependencies(
    source: WingetSource | StoreSource, main: Choice, mode: str
) -> tuple[Choice, list[Choice]]:
    """Find everything that an installer needs.

    Args:
        source: Where to look for the packages
        main: The package that needs them
        mode: One of MODES. With "separate", a dependency may be for the other scope. With
            "integrated" one script installs everything, so it may not. With "skip" nothing
            is looked for

    Returns:
        The package with its frameworks, and what to install before it, in this order. A
        package can be both: a framework of an MSIX package, and needed by another program

    Raises:
        ValueError: If a dependency does not exist, is too old, or has no installer that fits
    """
    if mode == "skip":
        return main, []
    first = main.package.id.lower()
    choices = _read_all(source, main, mode)
    needs = {
        key: [name.lower() for name, _ in choice.installer.dependencies if name.lower() != first]
        for key, choice in choices.items()
    }

    def is_framework(parent: str, child: str) -> bool:
        """Windows adds an MSIX package and the ones that it needs in one step."""
        return {choices[parent].installer.type, choices[child].installer.type} <= set(MSIX_TYPES)

    def add_frameworks(key: str) -> Choice:
        parts: dict[str, Choice] = {}
        seen = {key}

        def visit(parent: str) -> None:
            for child in needs[parent]:
                if child not in seen and is_framework(parent, child):
                    seen.add(child)
                    visit(child)
                    parts[child] = choices[child]

        visit(key)
        return replace(choices[key], frameworks=tuple(parts.values()))

    # A dict keeps the order. The end of a circle is where it began
    order: dict[str, None] = {}
    wanted, started, finished = set[str](), set[str](), set[str]()

    def visit(key: str) -> None:
        started.add(key)
        for child in needs[key]:
            if not is_framework(key, child):
                wanted.add(child)
            if child not in started:
                visit(child)
            elif child in finished & wanted:
                order.setdefault(child)
        finished.add(key)
        if key in wanted:
            order.setdefault(key)

    visit(first)
    return add_frameworks(first), [add_frameworks(key) for key in order]
