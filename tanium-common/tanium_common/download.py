"""Checked downloads: of files that go into a package, and of what describes them."""

import hashlib
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import requests

MAX_REDIRECTS = 5
MAX_BYTES = 20 * 1024**3  # more than any installer needs, and less than most disks have
_TIMEOUT = 60  # seconds without any answer


def _drop_redirect_body(response: requests.Response, **_: Any) -> None:
    """Close a redirect at once: Requests would read all of its body, of any size."""
    if response.is_redirect:
        response.close()


def _open(session: requests.Session, url: str, allowed: Callable[[str], bool]) -> requests.Response:
    """Request a file, following only the redirects that ``allowed`` accepts."""
    for _ in range(MAX_REDIRECTS + 1):
        response = session.get(
            url,
            stream=True,
            allow_redirects=False,
            timeout=_TIMEOUT,
            hooks={"response": _drop_redirect_body},
        )
        if not response.is_redirect:
            return response
        response.close()
        url = urljoin(url, response.headers["location"])
        if not allowed(url):
            raise ValueError(f"The download was redirected to {url}")
    raise ValueError("The download was redirected too many times")


def _read(response: requests.Response, limit: int) -> Iterator[bytes]:
    """Yield the content in parts, and stop a server that sends more than the limit."""
    size = 0
    for chunk in response.iter_content(chunk_size=65536):
        size += len(chunk)
        if size > limit:
            raise ValueError(f"The download is larger than {limit:,} bytes")
        yield chunk


def fetch(session: requests.Session, url: str, allowed: Callable[[str], bool], limit: int) -> bytes:
    """Return a small file.

    Args:
        session: The session to download with
        url: The address of the file, which the caller has checked
        allowed: Tells whether a redirect to an address may be followed
        limit: The most bytes to accept

    Raises:
        ValueError: If the file is too large, or is redirected to an address that is not
            allowed
    """
    with closing(_open(session, url, allowed)) as response:
        response.raise_for_status()
        return b"".join(_read(response, limit))


def download(  # noqa: PLR0913  the digest is one value in two parts, and progress is optional
    session: requests.Session,
    url: str,
    path: Path,
    *,
    algorithm: str,
    expected: bytes,
    allowed: Callable[[str], bool],
    progress: Callable[[int, int], None] | None = None,
    limit: int = MAX_BYTES,
) -> None:
    """Download a file and keep it only when its digest is the expected one.

    Args:
        session: The session to download with
        url: The address of the file, which the caller has checked
        path: Where to save it
        algorithm: The digest's algorithm, such as sha256
        expected: The digest
        allowed: Tells whether a redirect to an address may be followed. The digest
            protects the file, but not the hosts that a redirect could reach
        progress: Called with the bytes so far and in total (0 when unknown)
        limit: The most bytes to accept

    Raises:
        ValueError: If the file does not match, is too large, or is redirected to an
            address that is not allowed. After any error no new file is left behind
    """
    digest = hashlib.new(algorithm, usedforsecurity=algorithm != "sha1")
    with closing(_open(session, url, allowed)) as response:
        response.raise_for_status()
        size = response.headers.get("content-length", "")
        total = int(size) if size.isascii() and size.isdecimal() else 0
        downloaded = 0

        # Under another name until it is checked, so that neither a partial nor a wrong
        # download is ever taken for the file, and an earlier good one stays. The name is
        # this download's own: another run may write to the same folder.
        partial = path.with_name(f"{path.name}.{uuid4().hex}.partial")
        file = partial.open("xb")
        try:
            with file:
                for chunk in _read(response, limit):
                    file.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if progress:
                        progress(downloaded, total)
            if digest.digest() != expected:
                raise ValueError(f"The download does not match its {algorithm} digest: {url}")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
