"""Tests for the Tanium Deploy metadata."""

import json
from pathlib import Path

from tanium_common.metadata import TaniumDeployMetadata, save_metadata


def make_metadata() -> TaniumDeployMetadata:
    return TaniumDeployMetadata(
        vendor="Microsoft",
        product_name="Test Product",
        product_version="1.0",
        architecture="x64",
        disk_space_mb=100,
        memory_mb=512,
        install_command="install.ps1",
        install_timeout=1800,
        install_success_codes=[0, 3010],
        remove_command="remove.ps1",
        remove_timeout=1200,
        remove_success_codes=[0, 3010],
        os_edition_id="Professional",
        os_product_name="Windows 10 Pro",
        os_build="19045",
        install_requirements='Registry Path exists "HKLM:\\Software\\Test"',
        install_verification="SELECT * FROM Win32_QuickFixEngineering",
    )


def test_to_dict() -> None:
    result = make_metadata().to_dict()
    assert result["vendor"] == "Microsoft"
    assert result["productName"] == "Test Product"
    assert result["architecture"] == "x64"
    assert result["installOperation"]["command"] == "install.ps1"
    assert result["installOperation"]["successCodes"] == [0, 3010]
    assert result["osRequirements"]["editionId"] == "Professional"
    assert result["requirements"] == 'Registry Path exists "HKLM:\\Software\\Test"'


def test_optional_parts_are_left_out_unless_set() -> None:
    metadata = make_metadata()
    assert metadata.to_dict().keys().isdisjoint({"updateOperation", "timeoutUnit"})
    metadata.update_command = "update.ps1"
    metadata.update_timeout = 60
    metadata.update_success_codes = [0]
    metadata.timeout_unit = "seconds"
    result = metadata.to_dict()
    operation = {"command": "update.ps1", "timeout": 60, "successCodes": [0]}
    assert (result["updateOperation"], result["timeoutUnit"]) == (operation, "seconds")


def test_save_creates_the_folder(tmp_path: Path) -> None:
    path = save_metadata(make_metadata(), tmp_path / "new" / "metadata.json")
    assert json.loads(path.read_text(encoding="utf-8")) == make_metadata().to_dict()
