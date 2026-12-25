"""Tanium Deploy package metadata."""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TaniumDeployMetadata:
    """Metadata for Tanium Deploy package."""

    vendor: str
    product_name: str
    product_version: str
    architecture: str
    disk_space_mb: int
    memory_mb: int
    install_command: str
    install_timeout: int
    install_success_codes: list[int]
    remove_command: str
    remove_timeout: int
    remove_success_codes: list[int]
    os_edition_id: str | None = None
    os_product_name: str | None = None
    os_build: str | None = None
    self_service_name: str | None = None
    self_service_icon: str | None = None
    install_requirements: str | None = None
    update_detection: str | None = None
    install_verification: str | None = None
    # Only for packages that have an update operation
    update_command: str | None = None
    update_timeout: int | None = None
    update_success_codes: list[int] | None = None
    timeout_unit: str | None = None

    def to_dict(self) -> dict:
        """Convert to dictionary format for JSON export."""
        result = {
            "vendor": self.vendor,
            "productName": self.product_name,
            "productVersion": self.product_version,
            "architecture": self.architecture,
            "diskSpaceMB": self.disk_space_mb,
            "memoryMB": self.memory_mb,
            "installOperation": {
                "command": self.install_command,
                "timeout": self.install_timeout,
                "successCodes": self.install_success_codes,
            },
            "removeOperation": {
                "command": self.remove_command,
                "timeout": self.remove_timeout,
                "successCodes": self.remove_success_codes,
            },
            "osRequirements": {
                "editionId": self.os_edition_id,
                "productName": self.os_product_name,
                "build": self.os_build,
            },
            "selfService": {
                "name": self.self_service_name,
                "icon": self.self_service_icon,
            },
            "requirements": self.install_requirements,
            "updateDetection": self.update_detection,
            "installVerification": self.install_verification,
        }
        if self.update_command:
            result["updateOperation"] = {
                "command": self.update_command,
                "timeout": self.update_timeout,
                "successCodes": self.update_success_codes,
            }
        if self.timeout_unit:
            result["timeoutUnit"] = self.timeout_unit
        return result


def save_metadata(metadata: TaniumDeployMetadata, output_path: Path) -> Path:
    """Save metadata to JSON file.

    Args:
        metadata: The TaniumDeployMetadata object
        output_path: Path to save the JSON file

    Returns:
        Path to the saved file
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(metadata.to_dict(), f, indent=2)

    return output_path
