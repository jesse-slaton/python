"""Tests for finding what a package needs."""

from unittest import mock

import pytest

from winget_packager.dependencies import Choice, find_dependencies
from winget_packager.manifest import Installer, Package
from winget_packager.package_builder import Target


def make_package(
    name: str, *needs: tuple[str, str], scope: str = "machine", kind: str = "msi"
) -> Package:
    installer = Installer(
        kind, "x64", scope, "", f"https://example.com/{name}", "ab" * 32, dependencies=needs
    )
    return Package(f"V.{name}", "2.0", name, "Vendor", "", "", (installer,))


def find_all(
    main: Package, *others: Package, mode: str = "separate", target: Target | None = None
) -> tuple[Choice, list[Choice]]:
    packages = {package.id: package for package in others}
    source = mock.Mock(get_package=mock.Mock(side_effect=lambda package_id: packages[package_id]))
    choice = Choice(main, main.installers[0], target or Target())
    return find_dependencies(source, choice, mode)


def find(
    main: Package, *others: Package, mode: str = "separate", target: Target | None = None
) -> list[Choice]:
    return find_all(main, *others, mode=mode, target=target)[1]


def names(choices: tuple[Choice, ...] | list[Choice]) -> list[str]:
    return [choice.package.name for choice in choices]


def test_what_a_dependency_needs_comes_before_it() -> None:
    found = find(
        make_package("App", ("V.One", "1.0"), ("V.Two", "")),
        make_package("One", ("V.Three", "0.5")),
        make_package("Two", ("V.One", "1.1"), ("V.App", "")),
        make_package("Three", ("V.One", "")),
    )
    assert [(choice.package.id, choice.minimum_version) for choice in found] == [
        ("V.Three", "0.5"),
        ("V.One", "1.1"),
        ("V.Two", ""),
    ]
    assert found[0].installer.url == "https://example.com/Three"


def test_a_dependency_keeps_the_kind_of_computer_but_not_the_conditions() -> None:
    target = Target("arm64", os_edition_id="Enterprise", os_product_name="W", os_build="22631")
    [choice] = find(make_package("App", ("V.One", "")), make_package("One"), target=target)
    assert choice.target == Target("arm64")


def test_only_a_separate_package_can_have_another_scope() -> None:
    main = make_package("App", ("V.One", ""), scope="user")
    user = Target(user=True)
    [choice] = find(main, make_package("One"), target=user)
    assert choice.target == Target(user=False)
    [choice] = find(main, make_package("One", scope="user"), target=user)
    assert choice.target == user
    with pytest.raises(
        ValueError, match=r"V\.One 2\.0 has no installer for the scope user\. The package needs it"
    ):
        find(main, make_package("One"), target=user, mode="integrated")


def test_a_dependency_without_an_installer_is_an_error() -> None:
    with pytest.raises(ValueError, match=r"^V\.One 2\.0 has no installer for x86 Windows\. The"):
        find(make_package("App", ("V.One", "")), make_package("One"), target=Target("x86"))


@pytest.mark.parametrize("minimums", [("1.9", "1.10"), ("1.10", "1.9"), ("", "1.10")])
def test_the_highest_minimum_version_counts(minimums: tuple[str, str]) -> None:
    first, second = minimums
    one, two = make_package("One", ("V.Base", first)), make_package("Two", ("V.Base", second))
    found = find(make_package("App", ("V.One", ""), ("V.Two", "")), one, two, make_package("Base"))
    assert names(found) == ["Base", "One", "Two"]
    assert found[0].minimum_version == "1.10"


def test_a_minimum_version_that_winget_does_not_have() -> None:
    message = r"V\.App needs V\.One 2\.1, and winget has only 2\.0"
    with pytest.raises(ValueError, match=message):
        find(make_package("App", ("V.One", "2.1")), make_package("One"))
    # Also when an earlier parent was content with it
    main = make_package("App", ("V.One", "1.0"), ("V.Two", ""))
    with pytest.raises(ValueError, match=r"V\.Two needs V\.One 3"):
        find(main, make_package("One"), make_package("Two", ("V.One", "3")))


def test_frameworks_belong_to_the_msix_package_that_needs_them() -> None:
    core = make_package("Core", kind="appx")
    frame = make_package("Frame", ("V.Core", ""), kind="appx")
    tool = make_package("Tool", ("V.Frame", ""), ("V.Lib", ""), kind="msix")
    main, found = find_all(
        make_package("App", ("V.Tool", ""), ("V.Core", ""), kind="msix"),
        core,
        frame,
        tool,
        make_package("Lib"),
    )
    assert names(main.frameworks) == ["Core", "Frame", "Tool"]
    assert names(found) == ["Lib"]
    # An app that is a dependency of a program keeps its own
    main, found = find_all(
        make_package("App", ("V.Tool", "")), core, frame, tool, make_package("Lib")
    )
    assert (names(main.frameworks), names(found)) == ([], ["Lib", "Tool"])
    assert names(found[1].frameworks) == ["Core", "Frame"]
    assert not any(part.frameworks for part in found[1].frameworks)


def test_a_circle_ends() -> None:
    one, two = make_package("One", ("V.Two", "")), make_package("Two", ("V.One", ""))
    assert names(find(make_package("App", ("V.One", "")), one, two)) == ["Two", "One"]


def test_a_circle_does_not_hide_a_version_that_is_too_old() -> None:
    one = make_package("One", ("V.Two", ""))
    with pytest.raises(ValueError, match=r"V\.Two needs V\.One 3\.0, and winget has only 2\.0"):
        find(make_package("App", ("V.One", "1.0")), one, make_package("Two", ("V.One", "3.0")))
    with pytest.raises(ValueError, match=r"V\.Two needs V\.App 3\.0, and this is 2\.0"):
        find(make_package("App", ("V.One", "")), one, make_package("Two", ("v.app", "3.0")))
    two = make_package("Two", ("V.One", "1.5"), ("V.App", "2.0"))
    found = find(make_package("App", ("V.One", "1.0")), one, two)
    assert [(c.package.name, c.minimum_version) for c in found] == [("Two", ""), ("One", "1.5")]


@pytest.mark.parametrize("is_first", [False, True])
def test_the_order_in_a_manifest_does_not_change_the_frameworks(is_first: bool) -> None:
    needs = [("V.Tool", ""), ("V.Core", "1.0")]
    if is_first:
        needs.reverse()
    core = make_package("Core", kind="appx")
    tool = make_package("Tool", ("V.Core", "1.9"), kind="msix")
    # A program needs Core too, so it is also installed on its own
    main, found = find_all(make_package("App", *needs), core, tool)
    assert main.frameworks == ()
    assert sorted(names(found)) == ["Core", "Tool"]
    [parent] = (choice for choice in found if choice.package.name == "Tool")
    assert names(parent.frameworks) == ["Core"]
    assert {c.minimum_version for c in (*found, *parent.frameworks)} == {"", "1.9"}
    # For an MSIX package they are only frameworks
    main, found = find_all(make_package("App", *needs, kind="msix"), core, tool)
    assert (names(main.frameworks), found) == (["Core", "Tool"], [])
    assert main.frameworks[0].minimum_version == "1.9"


def test_a_framework_in_a_circle_with_a_program() -> None:
    one = make_package("One", ("V.Lib", ""), kind="msix")
    lib = make_package("Lib", ("V.One", ""))
    main, found = find_all(make_package("App", ("V.One", ""), kind="msix"), one, lib)
    assert names(main.frameworks) == ["One"]
    assert sorted(names(found)) == ["Lib", "One"]


def test_each_package_is_read_once() -> None:
    layers = 12
    packages = [
        make_package(
            f"{side}{layer}",
            *((f"V.{other}{layer + 1}", "") for other in "AB" if layer < layers),
            kind="msix",
        )
        for layer in range(1, layers + 1)
        for side in "AB"
    ]
    by_id = {package.id: package for package in packages}
    source = mock.Mock(get_package=mock.Mock(side_effect=lambda package_id: by_id[package_id]))
    app = make_package("App", ("V.A1", ""), ("V.B1", ""), kind="msix")
    main, found = find_dependencies(source, Choice(app, app.installers[0], Target()), "separate")
    assert source.get_package.call_count == len(main.frameworks) == 2 * layers
    assert found == []


def test_an_endless_chain_is_an_error() -> None:
    def get_package(package_id: str) -> Package:
        return make_package(package_id[2:], (f"{package_id}x", ""))

    app = make_package("App", ("V.x", ""))
    source = mock.Mock(get_package=get_package)
    with pytest.raises(ValueError, match=r"V\.App needs more than 100 packages"):
        find_dependencies(source, Choice(app, app.installers[0], Target()), "separate")


def test_nothing_is_looked_for_when_dependencies_are_skipped() -> None:
    main, found = find_all(make_package("App", ("V.Missing", "")), mode="skip")
    assert (main.package.name, main.frameworks, found) == ("App", (), [])
