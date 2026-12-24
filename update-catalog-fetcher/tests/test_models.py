"""Tests for data models."""

from datetime import datetime

from update_catalog_fetcher.models import WindowsUpdate


class TestWindowsUpdate:
    """Tests for WindowsUpdate model."""

    def test_kb_number_property(self):
        """Test KB number extraction."""
        update = WindowsUpdate(
            title="Test Update",
            kb="KB5034441",
            products="Windows 10",
            classification="Security Updates",
            last_updated=datetime.now(),
            version="1.0",
            size="100 MB",
            update_id="12345",
            architecture="x64",
        )

        assert update.kb_number == "5034441"

    def test_kb_number_lowercase(self):
        """Test KB number extraction with lowercase."""
        update = WindowsUpdate(
            title="Test Update",
            kb="kb5034441",
            products="Windows 10",
            classification="Security Updates",
            last_updated=datetime.now(),
            version="1.0",
            size="100 MB",
            update_id="12345",
            architecture="x64",
        )

        assert update.kb_number == "5034441"

    def test_kb_number_none(self):
        """Test KB number when None."""
        update = WindowsUpdate(
            title="Test Update",
            kb=None,
            products="Windows 10",
            classification="Security Updates",
            last_updated=datetime.now(),
            version="1.0",
            size="100 MB",
            update_id="12345",
            architecture="x64",
        )

        assert update.kb_number is None
