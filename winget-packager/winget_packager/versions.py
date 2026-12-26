"""Versions as winget compares them, and the series that a package is limited to."""

import functools
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import zip_longest

# The languages in winget's own list of locales, and more that Mozilla uses
LANGUAGES = (
    "af|am|ar|as|ast|az|be|bg|bn|br|bs|ca|cs|cy|da|de|el|en|es|et|eu|fa|fi|fil|fr|fy|ga|gd|gl|gu"
    "|he|hi|hr|hu|hy|id|is|it|ja|ka|kk|km|kn|ko|lb|lo|lt|lv|mk|ml|mn|mr|ms|mt|nb|ne|nl|nn|no|or"
    "|pa|pl|pt|ro|ru|si|sk|sl|sq|sr|sv|sw|ta|te|th|tr|uk|ur|uz|vi|zh"
    "|ach|an|cak|dsb|eo|ff|fur|gn|hsb|ia|kab|lij|ltg|my|oc|rm|sat|sc|sco|skr|son|szl|tg|tl|trs|xh"
)
_ID_LANGUAGE = re.compile(rf"(?:{LANGUAGES})(?:-(?:[A-Z]{{2}}|[A-Z][a-z]{{3}}|valencia))?")
# Parts of an ID that say how a product is packed, and not which product it is
_PACKAGING = {
    *("x64", "x86", "arm64", "arm", "amd64", "win32", "win64", "32", "64", "bit", "32bit", "64bit"),
    *("msi", "exe", "msix", "appx", "wix", "inno", "nsis", "nullsoft", "burn", "zip", "installer"),
    *("machine", "user", "portable", "offline", "online", "multilingual", "mui"),
}
# The scripts have the same expression
UNCLEAR = re.compile(
    r"^(?!(?:[0-9]+\.){2,}[0-9]+-[0-9]+$)[0-9.]*(?![\s_-]*(?:\([^()]*\)\s*$|(?:alpha|beta|preview|pre|rc)[^a-z]))[\s,_-].*[0-9]",
    re.IGNORECASE,
)
_NUMBER = r"[0-9]+(?:[._][0-9]+)*"


@functools.lru_cache(maxsize=4096)
def _split(version: str) -> list[tuple[int, bool, str]]:
    """Split a version into parts that compare in the right order."""
    text = re.sub(r"^[^0-9.]+(?=[0-9])", "", version.strip())
    parts = (re.fullmatch(r"([0-9]*)(.*)", part.strip()) for part in text.split("."))
    # A part without text is newer: 1.0-beta comes before 1.0
    return [(int(part[1] or 0), not part[2], part[2].lower()) for part in parts if part]


def is_newer(version: str, other: str) -> bool:
    """Compare two versions as winget and the scripts do: part by part, number before text."""
    pairs = zip_longest(_split(version), _split(other), fillvalue=(0, True, ""))
    return next((mine > its for mine, its in pairs if mine != its), False)


def _numbers(version: str) -> str:
    """Return the numbers that a version starts with: 9.0.0-rc.2 is a 9.0.0.

    There are none without a digit, as in ".", and when more digits follow that can belong to
    them, as in 2,6 or 2 Update 6.
    A pre-release, a remark in brackets, and a build after three numbers, as in 8.1.25-0, do
    not change what the version is.
    """
    text = re.sub(r"^[^0-9.]+(?=[0-9])", "", version.strip())
    if UNCLEAR.search(text):
        return ""
    numbers = re.sub(r"[^0-9.].*", "", text)
    return numbers if re.search("[0-9]", numbers) else ""


@dataclass(frozen=True)
class Rival:
    """Another package whose software can have the same name in Windows' list.

    ``shared_codes`` are the product codes that both packages have, as bare_code() returns
    them. Without ``lists_codes``, winget has none of this package, so it can have any.
    """

    id: str
    versions: tuple[str, ...]
    shared_codes: tuple[str, ...] = ()
    lists_codes: bool = True


def bare_code(code: str) -> str:
    """Return a product code as it can be compared: manifests have some without the braces."""
    return code.strip("{}").lower()


@dataclass(frozen=True)
class Limits:
    """Which versions of software with the right name belong to a package.

    They are from ``lowest`` to before ``below``. An empty one sets no limit. When ``exact``
    is set, not even the version tells the ``rivals`` apart, and only a product code that is
    a GUID can.
    """

    lowest: str = ""
    below: str = ""
    exact: bool = False
    rivals: tuple[str, ...] = ()

    def allow(self, version: str) -> bool:
        """Tell whether a version is within the limits, by its numbers alone."""
        if not (self.lowest or self.below):
            return True
        version = _numbers(version)
        return (
            bool(version)
            and not (self.lowest and is_newer(self.lowest, version))
            and (not self.below or is_newer(self.below, version))
        )


def _series(parts: Iterable[int]) -> Limits:
    """Return the limits of all versions that start with these numbers."""
    numbers = list(parts)
    after = [*numbers[:-1], numbers[-1] + 1]
    return Limits(".".join(map(str, numbers)), ".".join(map(str, after)))


def tie(number: str, version: str) -> Limits | None:
    """Find the series of a version that a number in a name or an ID means.

    Args:
        number: Such as 3.13, 3_1, 21 or 2026
        version: Such as 3.13.17

    Returns:
        The limits, or None when the number has nothing to do with the version
    """
    if not _numbers(version):
        return None
    wanted = [int(part) for part in re.split(r"[._]", number)]
    parts = [part[0] for part in _split(version)]
    if parts[: len(wanted)] == wanted:
        return _series(wanted)
    if len(wanted) == 1:
        # Snagit 2026 has the versions 26.x, and Java 8 has 1.8.x
        if wanted[0] - 2000 == parts[0]:
            return _series(parts[:1])
        if parts[:2] == [1, *wanted]:
            return _series(parts[:2])
    # The driver kit 10.0.22621 has the version 10.1.22621
    same_build = len(wanted) > 2 and wanted[:1] + wanted[2:3] == parts[:1] + parts[2:3]  # noqa: PLR2004
    return _series(parts[:3]) if same_build else None


def numbers_in_id(package_id: str) -> list[str]:
    """Return the numbers in an ID that can stand for a series, without the publisher's name.

    2015+ means 2015 and later, so it is not a series, and 64-bit is an architecture.
    """
    text = package_id.partition(".")[2]
    return re.findall(rf"(?<![0-9A-Za-z+_-])[vV]?({_NUMBER})(?![0-9A-Za-z+_-])", text)


def bare_name(name: str) -> str:
    """Return a normalized name of the index without its architecture, as in app(X64)."""
    return re.sub(r"\([A-Z0-9]+\)$", "", name)


def short_name(name: str) -> str:
    """Return a normalized name of the index without a number at its end."""
    return re.sub(r"[0-9]+u?$", "", bare_name(name))


def names_of(names: Iterable[str], versions: Iterable[str]) -> dict[str, bool]:
    """Return the names of a package in the index, and what they are without a version.

    winget leaves a part of some versions, as in eclipsetemurinjrewithhotspot21. Then the
    number is the start of a version. In stardockstart11 it is a part of the name.

    Returns:
        The names, and whether the index has them in just this form
    """
    digits = tuple(re.sub("[^0-9]", "", version) for version in versions)
    found = dict.fromkeys(map(bare_name, names), True)
    for name in list(found):
        short = short_name(name)
        rest = name.removeprefix(short).rstrip("u")
        if short and any(text.startswith(rest) for text in digits):
            found.setdefault(short, False)
    return found


def have_same_name(
    package_id: str, names: dict[str, bool], other_id: str, others: dict[str, bool]
) -> bool:
    """Tell whether two packages have a name in common, from names_of().

    postgresql15 and postgresql12 have none: only both without their numbers are the same, and
    these are the numbers in the IDs, which a script looks for in the name.
    """
    common = names.keys() & others.keys()
    if any(names[name] or others[name] for name in common):
        return True
    numbers, other_numbers = set(numbers_in_id(package_id)), set(numbers_in_id(other_id))
    return bool(common) and not (numbers and other_numbers and numbers.isdisjoint(other_numbers))


def without_language(package_id: str) -> str:
    """Return an ID without its language: Mozilla.Firefox for Mozilla.Firefox.de."""
    return ".".join(part for part in package_id.split(".") if not _ID_LANGUAGE.fullmatch(part))


def _differences(package_id: str, other: str) -> set[str]:
    """Return the words that only one of two IDs has, apart from languages."""

    def words(text: str) -> set[str]:
        return set(re.split(r"[._-]", without_language(text).lower()))

    return words(package_id) ^ words(other)


def _is_same_product(package_id: str, version: str, versions: list[str], rival: Rival) -> bool:
    """Tell whether a rival is the same product in another language or packaging.

    It also is when the only difference is the series that the version belongs to, as for
    GIMP.GIMP and GIMP.GIMP.3. Either way both must count their versions alike.

    Args:
        package_id: The package's ID
        version: The version to install
        versions: All versions of the package, oldest first
        rival: The other package, with its versions oldest first
    """
    for word in _differences(package_id, rival.id) - _PACKAGING:
        if not word.isdecimal() or not tie(word, version):
            return False
    return bool(rival.versions) and not (
        is_newer(versions[0], rival.versions[-1]) or is_newer(rival.versions[0], versions[-1])
    )


def _compare(version: str, other: str) -> int:
    """Return a number above, at or below zero, for sorting."""
    return is_newer(version, other) - is_newer(other, version)


def has_same_numbers(version: str, other: str) -> bool:
    """Tell whether Windows can show two versions alike, as 1.10 and 1.10-beta.1."""
    return _compare(_numbers(version), _numbers(other)) == 0


_KEY = functools.cmp_to_key(_compare)


def _sort(versions: Iterable[str]) -> list[str]:
    """Sort versions, oldest first."""
    return sorted(versions, key=_KEY)


def _find_series(package_id: str, rival: Rival) -> Limits | None:
    """Return the series of a rival whose ID has only another number, as GIMP.GIMP.2.

    Only the number shows where its versions end. Those in winget's list do not: other
    versions exist, and both products will get more.
    """
    if not _differ_by_number(package_id, rival.id):
        return None
    numbers = set(numbers_in_id(rival.id)) - set(numbers_in_id(package_id))
    found = {tie(number, version) for number in numbers for version in rival.versions}
    return found.pop() if len(found) == 1 else None


def _differ_by_number(package_id: str, other: str) -> bool:
    """Tell whether two IDs differ only by a number, as GIMP.GIMP and GIMP.GIMP.2 do."""
    return all(word.isdecimal() for word in _differences(package_id, other) - _PACKAGING)


def _is_outside(package_id: str, rival: Rival, own: Limits) -> bool:
    """Tell whether a rival is for another series than this package.

    Its own number shows it, as for Python 3.12, or it is the same product without a number.
    That none of its versions in winget's list is in this series would not be enough.
    """
    if _differ_by_number(package_id, rival.id) and not any(map(own.allow, rival.versions)):
        return True
    for number in numbers_in_id(rival.id):
        found = {tie(number, version) for version in rival.versions}
        series = found.pop() if len(found) == 1 else None
        if series and not series.allow(own.lowest) and not own.allow(series.lowest):
            return True
    return False


def _is_dotnet_preview(package_id: str, rival: Rival) -> bool:
    """Tell whether a rival has the previews of all series of a part of .NET.

    Other products have betas of a series that is released already.
    """
    words = {word for word in _differences(package_id, rival.id) if not word.isdecimal()}
    return package_id.startswith("Microsoft.DotNet.") and words - _PACKAGING == {"preview"}


def are_readable(versions: Sequence[str]) -> bool:
    """Tell whether a package has versions, and none such as "latest", which can be any."""
    return bool(versions) and all(map(_numbers, versions))


def _exclude(own: Limits, version: str, series: Iterable[Limits]) -> Limits | None:
    """Limit a package to the versions around its own one that are in none of the series."""
    lowest, below = own.lowest, own.below
    for other in series:
        if other.allow(version):
            return None
        if is_newer(other.lowest, version):
            below = min(filter(None, (below, other.lowest)), key=_KEY)
        else:
            lowest = max(filter(None, (lowest, other.below)), key=_KEY)
    return Limits(lowest, below)


def find_limits(
    package_id: str, version: str, versions: Iterable[str], rivals: Iterable[Rival], own: Limits
) -> Limits:
    """Limit the versions of a package so that no version of a rival fits.

    Args:
        package_id: The package's ID
        version: The version to install, as Windows shows it
        versions: All versions of the package, as Windows shows them
        rivals: The packages whose software can have the same name
        own: The limits that the package's own series sets
    """
    versions = _sort({version, *versions})
    rivals = [replace(rival, versions=tuple(_sort(rival.versions))) for rival in rivals]

    others = [r for r in rivals if not _is_same_product(package_id, version, versions, r)]
    inside = [
        r for r in others if not are_readable(r.versions) or not _is_outside(package_id, r, own)
    ]
    if not inside:
        return own
    limits = None
    if are_readable(versions) and all(are_readable(rival.versions) for rival in inside):
        series = [found for rival in inside if (found := _find_series(package_id, rival))]
        if len(series) == len(inside):
            limits = _exclude(own, version, series)
        elif own.below and all(
            _is_dotnet_preview(package_id, rival) and is_newer(rival.versions[-1], own.below)
            for rival in inside
        ):
            # The previews of .NET 8 have become those of .NET 11, and Microsoft makes none of a
            # series after its first release. So what is newer than the last preview in the
            # list, and is in the list itself, is newer than every preview. Only the numbers
            # count, as in Limits.allow(): 8.0.0 is not newer than 8.0.0-rc.1.
            theirs = _sort(_numbers(t) for r in inside for t in r.versions if own.allow(t))
            if not theirs:
                return own
            later = [t for t in versions if own.allow(t) and is_newer(_numbers(t), theirs[-1])]
            limits = Limits(_numbers(later[0]), own.below) if version in later else None
    names = tuple(sorted(rival.id for rival in inside))
    return limits or replace(own, exact=True, rivals=names)
