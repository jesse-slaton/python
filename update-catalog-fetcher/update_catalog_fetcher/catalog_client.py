"""Client for interacting with Microsoft Update Catalog."""

import re
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
from bs4 import BeautifulSoup

from .models import WindowsUpdate

# Cells in a result row: icon, title, products, classification, date, version,
# size and the Download button. Shorter rows are headers or notices.
MIN_RESULT_CELLS = 8
# The two services the catalog serves files from. HTTPS only: nothing else checks yet
# that a download is what the catalog offered.
DOWNLOAD_LINK = re.compile(
    r"https://[a-zA-Z0-9.-]+\.(?:windowsupdate|delivery\.mp\.microsoft)\.com/[^\s'\"]+"
)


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

    def get_download_urls(self, update_id: str) -> list[str]:
        """Get the URL of every file the catalog lists for an update.

        Args:
            update_id: The update ID from the catalog

        Returns:
            The URLs in the catalog's order; empty when there are none
        """
        response = self.session.post(
            self.DOWNLOAD_URL,
            data={"updateIDs": f'[{{"size":0,"updateID":"{update_id}","uidInfo":"{update_id}"}}]'},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response.raise_for_status()
        return list(dict.fromkeys(DOWNLOAD_LINK.findall(response.text)))

    def get_download_url(self, update_id: str, kb_number: str | None = None) -> str | None:
        """Get the download URL for a specific update.

        Args:
            update_id: The update ID from the catalog
            kb_number: The KB number without its prefix. An update can list the
                updates it depends on first, so the file named after this KB wins

        Returns:
            Download URL or None if not found
        """
        return self.choose_download_url(self.get_download_urls(update_id), kb_number)

    @staticmethod
    def file_name(url: str) -> str:
        """The decoded name of the file a URL points to, in lower case."""
        return unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()

    @staticmethod
    def choose_download_url(urls: list[str], kb_number: str | None) -> str | None:
        """Pick the file named after the KB, else the first; None when there are none."""
        pattern = rf"kb{kb_number}(?!\d)"
        names = [(url, UpdateCatalogClient.file_name(url)) for url in urls if kb_number]
        named = [url for url, name in names if re.search(pattern, name)]
        return next(iter(named or urls), None)

    def download_update(
        self,
        update: WindowsUpdate,
        output_path: str,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> str:
        """Download an update file.

        Args:
            update: The WindowsUpdate to download
            output_path: Path to save the downloaded file
            progress_callback: Optional callback for progress updates

        Returns:
            Path to the downloaded file
        """
        # Get download URL if not already set
        if not update.download_url:
            update.download_url = self.get_download_url(update.update_id, update.kb_number)

        if not update.download_url:
            raise ValueError(f"No download URL found for update {update.update_id}")

        # Download the file
        # The catalog's links answer directly. A redirect could lead away from HTTPS.
        response = self.session.get(update.download_url, stream=True, allow_redirects=False)
        response.raise_for_status()
        if response.status_code in range(300, 400):
            raise ValueError(f"The download was redirected: {update.download_url}")

        total_size = int(response.headers.get("content-length", 0))
        downloaded = 0

        with Path(output_path).open("wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(downloaded, total_size)

        return output_path
