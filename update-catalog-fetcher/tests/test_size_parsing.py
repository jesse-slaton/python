"""Catalog size strings to whole megabytes."""

import pytest

from update_catalog_fetcher.metadata_generator import MetadataGenerator


@pytest.mark.parametrize(
    ("size", "megabytes"),
    [
        ("500 KB", 1),
        ("2048 KB", 2),
        ("304.3 MB", 304),
        ("0.2 MB", 1),
        ("1,024.5 MB", 1024),
        ("1.5 GB", 1536),
        ("1 tb", 1048576),
        ("1.5\u00a0GB", 1536),
        ("12 B", 100),
        ("500 \u212aB", 100),
        ("unknown", 100),
        ("1.2.3 MB", 100),
        ("", 100),
    ],
)
def test_parse_size(size: str, megabytes: int) -> None:
    assert MetadataGenerator._parse_size_to_mb(size) == megabytes
