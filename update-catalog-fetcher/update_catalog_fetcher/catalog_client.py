"""Client for interacting with Microsoft Update Catalog."""

import base64
import hashlib
import re
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin
from uuid import uuid4

import requests
from bs4 import BeautifulSoup

from .models import CatalogFile, PackageFiles, WindowsUpdate

# Cells in a result row: icon, title, products, classification, date, version,
# size and the Download button. Shorter rows are headers or notices.
MIN_RESULT_CELLS = 8
# One field of a file in the download dialog's script.
FILE_FIELD = re.compile(r"\.files\[(\d+)\]\.(url|digest|sha256) = '([^']*)'")
# An update package that names its KB. Its name is used in paths and scripts as it is.
UPDATE_FILE_NAME = re.compile(r"[a-z0-9._-]*kb[0-9]+[a-z0-9._-]*\.msu")
# The two services the catalog serves files from. Plain HTTP is fine: every download
# is compared with the digest from the catalog's page, and that page uses HTTPS.
DOWNLOAD_LINK = re.compile(
    r"https?://[a-zA-Z0-9.-]+\.(?:windowsupdate|delivery\.mp\.microsoft)\.com/[^\s'\"]+"
)
MAX_REDIRECTS = 5


class UpdateCatalogClient:
    """Client for searching and downloading from Microsoft Update Catalog."""

    BASE_URL = "https://www.catalog.update.microsoft.com"
    SEARCH_URL = f"{BASE_URL}/Search.aspx"
    DOWNLOAD_URL = f"{BASE_URL}/DownloadDialog.aspx"

    def __init__(self, session: requests.Session | None = None):
        """Initialize the catalog client.

        Args:
            session: Optional requests session for connection pooling
        """
        self.session = session or requests.Session()
        self.session.headers.update(
            {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        )

    def search(
        self,
        kb: str | None = None,
        query: str | None = None,
        os_filter: str | None = None,
        arch_filter: str | None = None,
    ) -> Iterator[WindowsUpdate]:
        """Search for updates in the Microsoft Update Catalog.

        Args:
            kb: KB number to search for (e.g., 'KB5034123' or '5034123')
            query: Free-text search query
            os_filter: OS filter (e.g., 'Windows 10', 'Server operating system-21H2')
            arch_filter: Architecture filter (e.g., 'x64', 'x86', 'ARM64')

        Yields:
            WindowsUpdate objects matching the search criteria
        """
        # Construct search query
        search_query = self._build_search_query(kb, query, os_filter, arch_filter)

        # Perform search
        params = {"q": search_query}
        response = self.session.get(self.SEARCH_URL, params=params)
        response.raise_for_status()

        # Parse results
        soup = BeautifulSoup(response.text, "html.parser")

        # Find the results table
        results_table = soup.find("table", {"id": "ctl00_catalogBody_updateMatches"})
        if not results_table:
            return

        # Parse each row
        for row in results_table.find_all("tr"):
            cells = row.find_all("td")
            if len(cells) < MIN_RESULT_CELLS:
                continue

            # Extract update data
            update = self._parse_update_row(cells)
            if update and self._matches_filters(update, os_filter, arch_filter):
                yield update

    def _build_search_query(
        self,
        kb: str | None,
        query: str | None,
        os_filter: str | None,
        arch_filter: str | None,
    ) -> str:
        """Build search query string."""
        parts = []

        if kb:
            # Normalize KB number
            kb_normalized = kb.upper()
            if not kb_normalized.startswith("KB"):
                kb_normalized = f"KB{kb_normalized}"
            parts.append(kb_normalized)

        if query:
            parts.append(query)

        if os_filter and not any(os_filter.lower() in p.lower() for p in parts):
            parts.append(os_filter)

        if arch_filter and not any(arch_filter.lower() in p.lower() for p in parts):
            parts.append(arch_filter)

        return " ".join(parts) if parts else ""

    def _parse_update_row(self, cells: list) -> WindowsUpdate | None:
        """Parse a table row into a WindowsUpdate object."""
        try:
            # Extract title and KB
            title_cell = cells[1]
            title = title_cell.get_text(strip=True)

            # Extract KB number from title or ID
            # Whole numbers only: never the ASCII start of a longer one
            kb_match = re.search(r"(?a:KB\d+)(?!\d)", title, re.IGNORECASE)
            kb = kb_match.group(0) if kb_match else None

            # Extract products
            products = cells[2].get_text(strip=True)

            # Extract classification
            classification = cells[3].get_text(strip=True)

            # Extract date
            date_str = cells[4].get_text(strip=True)
            last_updated = datetime.strptime(date_str, "%m/%d/%Y")

            # Extract version
            version = cells[5].get_text(strip=True)
            if version.lower() == "n/a":
                version = ""

            # Extract size
            # The cell's second span is hidden and holds the size in bytes
            size = (cells[6].find("span") or cells[6]).get_text(strip=True)

            # The Download button's ID is the update ID
            button = cells[7].find("input")
            update_id = button.get("id", "") if button else ""

            # Try to extract architecture from title
            arch = self._extract_architecture(title)

            return WindowsUpdate(
                title=title,
                kb=kb,
                products=products,
                classification=classification,
                last_updated=last_updated,
                version=version or None,
                size=size,
                update_id=update_id,
                architecture=arch,
            )
        except (IndexError, ValueError, AttributeError):
            return None

    def _extract_architecture(self, title: str) -> str | None:
        """Extract architecture from update title."""
        title_lower = title.lower()
        if "x64" in title_lower or "amd64" in title_lower:
            return "x64"
        if "arm64" in title_lower:
            return "ARM64"
        if "x86" in title_lower or "32-bit" in title_lower:
            return "x86"
        return None

    def _matches_filters(
        self,
        update: WindowsUpdate,
        os_filter: str | None,
        arch_filter: str | None,
    ) -> bool:
        """Check if update matches the specified filters."""
        if os_filter and os_filter.lower() not in update.products.lower():
            return False

        # An update whose title names no architecture matches every filter.
        return not (
            arch_filter
            and update.architecture
            and arch_filter.lower() != update.architecture.lower()
        )

    def get_files(self, update_id: str) -> list[CatalogFile]:
        """Get every file the catalog lists for an update.

        Args:
            update_id: The update ID from the catalog

        Returns:
            The files in the catalog's order; empty when there are none
        """
        response = self.session.post(
            self.DOWNLOAD_URL,
            data={"updateIDs": f'[{{"size":0,"updateID":"{update_id}","uidInfo":"{update_id}"}}]'},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response.raise_for_status()

        fields: dict[str, dict[str, str]] = {}
        for index, name, value in FILE_FIELD.findall(response.text):
            fields.setdefault(index, {})[name] = value
        return [
            CatalogFile(file["url"], sha256=file.get("sha256", ""), sha1=file.get("digest", ""))
            for file in fields.values()
            if DOWNLOAD_LINK.fullmatch(file.get("url", ""))
        ]

    @staticmethod
    def sort_files(files: list[CatalogFile], kb_number: str) -> PackageFiles | None:
        """Sort an update's files by their role; None when there are none.

        The catalog lists the updates that an update depends on before the file named
        after its KB. When no file has that name, the files are the same update for
        different computers, as .NET Framework updates have.

        Raises:
            ValueError: If two different files have the same name
        """
        files = list(dict.fromkeys(files))
        if not files:
            return None
        if len({file.name for file in files}) < len(files):
            raise ValueError("The catalog lists different files with the same name")

        named = [f for f in files if re.search(rf"kb{kb_number}(?!\d)", f.name)]
        main = (named or files)[0]
        before = files[: files.index(main)] if named else []
        updates = [f for f in files if f != main and UPDATE_FILE_NAME.fullmatch(f.name)]
        required = [f for f in updates if f in before]
        alternatives = [] if named or not UPDATE_FILE_NAME.fullmatch(main.name) else updates
        used = [main, *required, *alternatives]
        return PackageFiles(main, required, alternatives, [f for f in files if f not in used])

    def _open_download(self, url: str) -> requests.Response:
        """Request a file, following redirects only to the services in DOWNLOAD_LINK.

        The digest protects the file, but not the hosts that a redirect could reach.
        """
        for _ in range(MAX_REDIRECTS + 1):
            response = self.session.get(url, stream=True, allow_redirects=False)
            if not response.is_redirect:
                response.raise_for_status()
                return response
            response.close()
            url = urljoin(url, response.headers["location"])
            if not DOWNLOAD_LINK.fullmatch(url):
                raise ValueError(f"The download was redirected to {url}")
        raise ValueError("The download was redirected too many times")

    def download_update(
        self,
        file: CatalogFile,
        output_path: str,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> str:
        """Download an update file.

        Args:
            file: The file to download, from get_files
            output_path: Path to save the downloaded file
            progress_callback: Optional callback for progress updates

        Returns:
            Path to the downloaded file

        Raises:
            ValueError: If the catalog gives no digest, or the download does not
                match it or is redirected to another service. After any error no new
                file is left behind
        """
        algorithm, expected = file.digest
        response = self._open_download(file.url)

        total_size = int(response.headers.get("content-length", 0))
        downloaded = 0
        digest = hashlib.new(algorithm, usedforsecurity=algorithm != "sha1")

        # Under another name until it is checked, so that neither a partial nor a
        # wrong download is ever taken for the update, and an earlier good one stays.
        # The name is this download's own: another run may write to the same folder.
        path = Path(output_path)
        partial = path.with_name(f"{path.name}.{uuid4().hex}.partial")
        partial.touch(exist_ok=False)
        try:
            with partial.open("wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        digest.update(chunk)
                        downloaded += len(chunk)
                        if progress_callback:
                            progress_callback(downloaded, total_size)

            if base64.b64encode(digest.digest()).decode() != expected:
                raise ValueError(f"The download does not match the catalog's {algorithm} digest")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
        return output_path
