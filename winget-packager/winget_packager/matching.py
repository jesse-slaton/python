"""How the scripts and Tanium's rules recognize a package's software in Windows' list."""

import re

from .manifest import Package
from .versions import (
    LANGUAGES,
    Limits,
    bare_name,
    find_limits,
    is_newer,
    names_of,
    numbers_in_id,
    tie,
)

# What can follow the words of a publisher's name, as winget compares publishers
LEGAL_FORMS = (
    "AB AD AG APS AS ASA BV CO CV DOO EV GES GESMBH GMBH INC KG KS PS LLC LP LTD LTDA MBH NV PLC"
    " SL PTY PVT SA SARL SC SCA SP SPA SRL SRO COMPANY CORP CORPORATION HOLDING HOLDINGS"
    " INCORPORATED LIMITED SUBSIDIARY"
)
_GUID = re.compile(r"\{[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}\}", re.IGNORECASE)
# A version in the name of a program: 1.2, 2.0-rc1, 21.0.9+10 or 8u472-b08. A number alone
# can be a part of the name, and so can letters other than these.
_SUFFIX = r"(?:alpha|beta|preview|pre|rc|sp|[abpr])[0-9]*"
_PART = rf"[0-9]+(?:{_SUFFIX})?"
_MORE = rf"(?:[.+]{_PART})*(?:-(?:alpha|beta|preview|pre|rc|b)?\.?[0-9]+)?"
_VERSION = rf"[0-9]+(?:u[0-9]+|[.+]{_PART}){_MORE}"
_WHOLE_NUMBER = r"(?<![0-9A-Za-z.])[0-9]+(?![0-9A-Za-z.-])"
_NUMBERS = re.compile(rf"((?<![0-9.]){_VERSION}|{_WHOLE_NUMBER})", re.IGNORECASE)
_ARCHITECTURE = r"(?:x64|x86|arm64|amd64|aarch64|(?:64|32)[ -]?bit)(?: edition)?"
_REGIONS = (
    "AE|AM|AR|AT|AU|BE|BG|BR|CA|CH|CL|CN|CO|CZ|DE|DK|EE|EG|ES|FI|FR|GB|GR|HK|HR|HU|ID|IE|IL|IN"
    "|IR|IS|IT|JP|KR|KZ|LT|LU|LV|MX|MY|NL|NO|NP|NZ|PE|PH|PK|PL|PT|RO|RS|RU|SA|SE|SG|SI|SK|TH|TR"
    "|TW|UA|US|VN|ZA|valencia"
)
_LANGUAGE = rf"(?:{LANGUAGES})(?:-(?:{_REGIONS}))?"


def is_guid(text: str) -> bool:
    """Tell whether a product code is one that Windows Installer gives to one version.

    Only in braces, as Windows Installer writes it: the scripts compare it with the key of an
    entry in Windows' list.
    """
    return _GUID.fullmatch(text) is not None


def has_unusual_remark(name: str) -> bool:
    """Tell whether a name ends with a remark that Windows may not show, such as (LTS)."""
    remark = re.search(r" \(([^()]*)\)$", name)
    usual = rf"(?:{_VERSION}|{_ARCHITECTURE}|{_LANGUAGE}|user)"
    return bool(remark and not re.fullmatch(usual, remark[1], re.IGNORECASE))


def _escape(text: str) -> str:
    """Escape text for a regular expression that is also the value of a rule in Tanium."""
    text = re.sub(r"[\\^$.|?*+()\[\]{}]", r"\\\g<0>", text)
    # A quotation mark would end that value, and manifests are read with single spaces
    return text.replace('"', ".").replace(" ", " +")


def _starts_with(text: str, number: str) -> bool:
    return re.match(rf"{re.escape(number)}(?![0-9])", text) is not None


def _is_same(version: str, other: str) -> bool:
    return not is_newer(version, other) and not is_newer(other, version)


def _generalize(found: str, numbers: list[str], versions: tuple[str, ...]) -> str:
    """Turn a number in a name into a pattern that also fits other versions of the product.

    Args:
        found: The number, such as 21.0.13+2 or 2026
        numbers: The numbers in the package's ID, which must stay as they are
        versions: The version to install, as winget and as Windows show it
    """
    for number in numbers:
        if _starts_with(found, number):
            return rf"{re.escape(number)}(?:u[0-9]+|{_SUFFIX})?{_MORE}"
    is_whole = found.isdecimal()
    if not is_whole and any(_is_same(found, version) for version in versions):
        return _VERSION
    # Tabular Editor 3 is a product next to Tabular Editor 2, and has the versions 3.x
    if any(_starts_with(version, found) for version in versions):
        return re.escape(found) + _MORE
    # Manifests can have the name of another version. A number that has nothing to do with
    # the version is a part of the name, such as in Tools for CUDA 11.8.
    first = re.match("[0-9]+", found)
    if not is_whole and first and any(tie(first[0], version) for version in versions):
        return _VERSION
    return re.escape(found)


def name_pattern(package: Package, version: str, display_name: str = "") -> str:
    """Return a regular expression for the name in Windows' list, in any version.

    Manifests give that name only when it is not the package's name. After the package's
    name, this also allows a version and an architecture, and another language when the
    name has a language.

    Args:
        package: The package
        version: The version to install, as Windows shows it
        display_name: The name in Windows' list, when the manifest or the MSI file has it
    """
    text = display_name or re.sub(rf" \({_LANGUAGE}\)$", "", package.name, flags=re.IGNORECASE)
    numbers = [number.replace("_", ".") for number in numbers_in_id(package.id)]
    versions = (version, package.version)
    pattern = "".join(
        _generalize(part, numbers, versions) if position % 2 else _escape(part)
        for position, part in enumerate(_NUMBERS.split(text))
    )
    if display_name:
        return f"^{pattern} *$"
    remarks = [_VERSION, _ARCHITECTURE, "user"]
    if text != package.name:
        remarks.append(_LANGUAGE)
    remark = f"(?:{'|'.join(remarks)})"
    return (
        rf"^{pattern}(?:[ _-]+(?:(?:version |release |v)?{_VERSION}|{_ARCHITECTURE})"
        rf"|[ _-]*\({remark}(?:,? {remark})*\))* *$"
    )


def _publisher_key(name: str) -> str:
    """Return a publisher's name as winget compares it, and as the scripts do."""
    # Without remarks in brackets, and with s.r.o. as one word
    name = re.sub(r"(?<=\b\w)[./](?=\w\b)", "", re.sub(r"\([^()]*\)", "", name))
    words: list[str] = []
    for word in filter(None, re.split(r"[\W_]+", name)):
        if words and word.upper() in LEGAL_FORMS.split():
            break
        words.append(word)
    return "".join(words).lower()


def is_known(package: Package, name: str, publisher: str) -> bool:
    """Tell whether winget's index has a name and a publisher for a package.

    Its rivals were found with those names. With another one the software can have other
    rivals. This compares almost as winget does, and a difference only makes a name unknown.
    """
    version = rf"(?<![0-9A-Za-z])(?:version |release |v)?{_VERSION}(?![0-9A-Za-z])"
    text = re.sub(version, " ", name, flags=re.IGNORECASE)
    text = re.sub(rf"\b{_ARCHITECTURE}\b|\({_LANGUAGE}\)", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[\W_]+", "", text).lower()
    # The same names as in the search: without a number in the ID, only those of the index
    known = set(map(bare_name, package.known_names))
    if numbers_in_id(package.id):
        known |= names_of(known, package.versions).keys()
    return text in known and _publisher_key(publisher) in package.known_publishers


def _names(name: str, number: str) -> bool:
    """Tell whether a name has a number from an ID."""
    return re.search(rf"(?<![0-9.]){re.escape(number)}(?![0-9])", name) is not None


def names_series(package: Package, display_name: str = "") -> bool:
    """Tell whether a package's name in Windows' list has the number of its series."""
    numbers = [number.replace("_", ".") for number in numbers_in_id(package.id)]
    return bool(numbers) and all(_names(display_name or package.name, n) for n in numbers)


def limit_versions(package: Package, version: str, display_name: str = "") -> Limits:
    """Limit the versions that belong to a package: its own series, and no rival's version.

    Args:
        package: The package, with its versions and rivals
        version: The version to install, as Windows shows it
        display_name: The name in Windows' list, when the manifest or the MSI file has it

    Raises:
        ValueError: If neither the version nor the name has a number that the ID has
    """
    name, own = display_name or package.name, Limits()
    for number in numbers_in_id(package.id):
        dotted = number.replace("_", ".")
        series = tie(number, version)
        if series:
            # The longest number is the narrowest series, and one ID has no two that disagree
            own = max(
                own, series, key=lambda limits: limits.lowest.count(".") if limits.lowest else -1
            )
        elif not _names(name, dotted):
            raise ValueError(
                f"{package.id} is for the series {dotted}, but Windows lists it as {name!r}"
                f" with the version {version}. Nothing there tells it from another series"
            )
    return find_limits(package.id, version, package.versions, package.rivals, own)
