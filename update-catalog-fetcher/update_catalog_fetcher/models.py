"""Data models for Windows updates."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import unquote, urlsplit

_KB_PATTERN = re.compile(r"(?:KB)?\d+", re.IGNORECASE | re.ASCII)


# The Malicious Software Removal Tool runs once and leaves no installed update behind.
# On Windows 11 it exits with 1 at once when it gets /norestart.
REMOVAL_TOOL_KB = "890830"


def validate_kb(kb: str) -> str:
    """Return ``kb`` unchanged if it is an optional KB prefix plus digits.

    Raises:
        ValueError: If ``kb`` does not fully match ``(?:KB)?\\d+`` (case-insensitive, ASCII).
    """
    if _KB_PATTERN.fullmatch(kb) is None:
        raise ValueError(f"invalid KB identifier: {kb!r}")
    return kb


@dataclass(frozen=True)
class CatalogFile:
    """A file the catalog offers for an update, with its base64 digests."""

    url: str
    sha256: str = ""
    sha1: str = ""

    @property
    def name(self) -> str:
        """The decoded file name in the URL, in lower case."""
        return unquote(urlsplit(self.url).path.rsplit("/", 1)[-1]).lower()

    @property
    def digest(self) -> tuple[str, str]:
        """The strongest digest given: its algorithm and base64 value.

        The catalog leaves SHA-256 empty for some files, but not SHA-1.

        Raises:
            ValueError: If there is no digest at all
        """
        if self.sha256:
            return "sha256", self.sha256
        if self.sha1:
            return "sha1", self.sha1
        raise ValueError(f"The catalog gives no digest for {self.url}")


@dataclass(frozen=True)
class PackageFiles:
    """The catalog's files for one update, by their role in the package."""

    main: CatalogFile
    required: list[CatalogFile]
    alternatives: list[CatalogFile]
    unknown: list[CatalogFile]


@dataclass
class WindowsUpdate:
    """Represents a Windows update from the Microsoft Update Catalog."""

    title: str
    kb: str | None
    products: str
    classification: str
    last_updated: datetime
    version: str | None
    size: str
    update_id: str
    architecture: str | None
    download_url: str | None = None
    # Other files in the package: updates to install before this one, and files of this
    # update for other computers (such as one for each .NET Framework version).
    required_files: list[str] = field(default_factory=list)
    alternative_files: list[str] = field(default_factory=list)
    package_mb: int = 0  # size of all downloaded files; 0 before the download
    # KB numbers in the file names when each file is for other computers. Windows can
    # record such an update under its file's KB and not under the title's.
    file_kb_numbers: list[str] = field(default_factory=list)

    @property
    def is_removal_tool(self) -> bool:
        """Whether this is the malware removal tool and not an update that gets installed."""
        return self.kb_number == REMOVAL_TOOL_KB

    @property
    def kb_numbers(self) -> list[str]:
        """Every KB number Windows may record this update under, its own first."""
        own = [self.kb_number] if self.kb_number else []
        return list(dict.fromkeys([*own, *self.file_kb_numbers]))

    @property
    def kb_number(self) -> str | None:
        """Extract KB number without the 'KB' prefix (any case)."""
        if self.kb:
            return re.sub(r"^kb", "", self.kb, flags=re.IGNORECASE)
        return None
