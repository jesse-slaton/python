"""Self-update functionality for the Package Manager TUI."""

import asyncio
import contextlib
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

import httpx

from glyphs import status_mark
from version import VERSION


class Updater:
    """Handle self-update operations."""

    GITHUB_REPO = "jesse-slaton/python"
    GITHUB_API_BASE = "https://api.github.com"
    RELEASE_ASSET_NAME = "packagemanager-tui.exe"
    VERSION = VERSION

    @staticmethod
    async def check_for_updates() -> str | None:
        """Check if a new version is available.

        Returns:
            New version string if available, None otherwise

        Raises:
            httpx.HTTPError: If GitHub cannot be reached or refuses the request
        """
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{Updater.GITHUB_API_BASE}/repos/{Updater.GITHUB_REPO}/releases/latest",
                follow_redirects=True,
            )
            response.raise_for_status()
            latest_version: str = response.json().get("tag_name", "").lstrip("v")

        if latest_version and latest_version != Updater.VERSION:
            return latest_version
        return None

    @staticmethod
    async def download_update(version: str) -> Path | None:
        """Download the update and check it against the digest GitHub publishes.

        Args:
            version: Version to download

        Returns:
            Path to the checked file in its own temporary folder, or None on failure
        """
        try:
            async with httpx.AsyncClient() as client:
                # Get release info
                response = await client.get(
                    f"{Updater.GITHUB_API_BASE}/repos/{Updater.GITHUB_REPO}/releases/tags/v{version}",
                    follow_redirects=True,
                )
                response.raise_for_status()
                assets = {asset.get("name"): asset for asset in response.json().get("assets", [])}

                asset = assets.get(Updater.RELEASE_ASSET_NAME)
                if not asset:
                    print(f"Could not find {Updater.RELEASE_ASSET_NAME} in release")
                    return None

                # Download the asset
                print(f"Downloading version {version}...")
                response = await client.get(asset["browser_download_url"], follow_redirects=True)
                response.raise_for_status()

                digest = f"sha256:{hashlib.sha256(response.content).hexdigest()}"
                if digest != asset.get("digest"):
                    print("The download does not match the digest GitHub publishes; not installing")
                    return None

                folder = Path(tempfile.mkdtemp())
                try:
                    (folder / Updater.RELEASE_ASSET_NAME).write_bytes(response.content)
                except OSError:
                    shutil.rmtree(folder, ignore_errors=True)
                    raise
                return folder / Updater.RELEASE_ASSET_NAME
        except Exception as e:
            print(f"Error downloading update: {e}")
            return None

    @staticmethod
    def _old_executable() -> Path:
        """Where the replaced executable is kept until the next start."""
        return Path(sys.executable).with_suffix(".exe.old")

    @staticmethod
    def remove_old_executable() -> None:
        """Delete what an earlier update left; it could not delete itself while running.

        Not while the normal path is empty: then another copy is in the middle of an
        update and may still need the old executable back.
        """
        if getattr(sys, "frozen", False) and Path(sys.executable).exists():
            with contextlib.suppress(OSError):
                Updater._old_executable().unlink(missing_ok=True)

    @staticmethod
    def apply_update(new_exe_path: Path) -> bool:
        """Apply the update by replacing the current executable.

        Windows does not let a running executable be overwritten or deleted, but
        it can be renamed. So the new file is copied beside it first, and then two
        renames swap them; an interrupted copy leaves the current one in place.

        Args:
            new_exe_path: Path to the new executable

        Returns:
            True if update was applied successfully
        """
        if not getattr(sys, "frozen", False):
            print("Cannot update: Not running as executable")
            return False

        current_exe = Path(sys.executable)
        old_exe = Updater._old_executable()
        # One name per process, so an update running at the same time cannot swap in
        # or delete this one's checked file.
        staged_exe = current_exe.with_suffix(f".exe.{os.getpid()}.new")
        try:
            shutil.copy2(new_exe_path, staged_exe)
            try:
                current_exe.replace(old_exe)
                staged_exe.replace(current_exe)
            except BaseException:  # Ctrl+C too: the normal path must not stay empty
                if not current_exe.exists():
                    old_exe.replace(current_exe)
                raise
        except OSError as e:
            print(f"Error applying update: {e}")
            if not current_exe.exists():
                print(f"The previous version is at {old_exe}; rename it to {current_exe.name}")
            return False
        finally:
            with contextlib.suppress(OSError):
                staged_exe.unlink(missing_ok=True)
        print(f"{status_mark('ok')} Update applied successfully!")
        return True

    @staticmethod
    async def perform_update() -> bool:
        """Perform a full update check and installation.

        Returns:
            True if update was successful
        """
        print(f"Current version: {Updater.VERSION}")
        print("Checking for updates...")

        try:
            new_version = await Updater.check_for_updates()
        except (httpx.HTTPError, ValueError) as e:
            print(f"{status_mark('fail')} Could not check for updates: {e}")
            return False

        if not new_version:
            print(f"{status_mark('ok')} You are running the latest version")
            return True

        print(f"New version available: {new_version}")

        # Download update
        update_file = await Updater.download_update(new_version)
        if not update_file:
            print(f"{status_mark('fail')} Failed to download update")
            return False

        # Apply update
        try:
            applied = Updater.apply_update(update_file)
        finally:
            shutil.rmtree(update_file.parent, ignore_errors=True)
        if applied:
            print(f"Restart the application to use version {new_version}")
            return True
        print(f"{status_mark('fail')} Failed to apply update")
        return False


async def main() -> None:
    """Run the updater standalone."""
    await Updater.perform_update()


if __name__ == "__main__":
    asyncio.run(main())
