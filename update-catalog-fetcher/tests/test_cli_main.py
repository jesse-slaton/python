"""End-to-end runs of the CLI with the HTTP session replaced."""

import base64
import hashlib
import json
from pathlib import Path
from unittest import mock

import pytest

from update_catalog_fetcher import catalog_client, cli

PAYLOAD = b"x" * 10_000
URL = "https://catalog.s.download.windowsupdate.com/d/windows10.0-kb5034441-x64_ab{ext}"


def dialog(*urls: str, payload: bytes = PAYLOAD) -> str:
    """The download dialog's script, with the digest of payload for each file."""
    sha256 = base64.b64encode(hashlib.sha256(payload).digest()).decode()
    return "".join(
        f"downloadInformation[0].files[{i}].url = '{url}';\n"
        f"downloadInformation[0].files[{i}].sha256 = '{sha256}';\n"
        for i, url in enumerate(urls)
    )


def row(update_id: str, title: str, *, cells: int = 8) -> str:
    values = [
        " ",
        title,
        "Windows 10",
        "Security Updates",
        "1/9/2024",
        "n/a",
        '<span>304.3 MB</span> <span class="noDisplay">319083724</span>',
        f'<input id="{update_id}" type="button" value="Download"/>',
    ]
    return "<tr>" + "".join(f"<td>{v}</td>" for v in values[:cells]) + "</tr>"


def results_page(*rows: str) -> str:
    return f'<table id="ctl00_catalogBody_updateMatches">{"".join(rows)}</table>'


TWO_UPDATES = results_page(
    "<tr><th>Title</th></tr>",
    row("id-1", "2024-01 Update for Windows 10 for x64 (KB5034441)"),
    row("id-2", "2024-01 Update for Windows 10 for x64 Second (KB5034441)"),
)


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """A requests session that serves TWO_UPDATES and an .msu download."""
    fake = mock.Mock(headers={})
    search = mock.Mock(text=TWO_UPDATES)
    download = mock.Mock(headers={"content-length": str(len(PAYLOAD))}, is_redirect=False)
    download.iter_content.return_value = [PAYLOAD[:8192], b"", PAYLOAD[8192:]]
    fake.get.side_effect = lambda url, **_: search if "Search.aspx" in url else download
    fake.post.return_value = mock.Mock(text=dialog(URL.format(ext=".msu")))
    fake.search, fake.download = search, download
    monkeypatch.setattr(catalog_client.requests, "Session", lambda: fake)
    return fake


def run(monkeypatch: pytest.MonkeyPatch, output: Path, *extra: str) -> int:
    argv = ["fetcher", "--kb", "KB5034441", "--os", "Windows 10", "--arch", "x64"]
    monkeypatch.setattr("sys.argv", [*argv, "--output", str(output), *extra])
    return cli.main()


def test_builds_a_complete_package(session, monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, "--os-build", "19045") == 0

    package = tmp_path / "KB5034441"
    names = {p.name for p in package.iterdir()}
    update_file = "windows-10-kb5034441-x64.msu"
    assert names == {
        update_file,
        "Install-KB5034441.ps1",
        "Remove-KB5034441.ps1",
        "tanium-deploy-metadata.json",
        "README.md",
    }
    assert (package / update_file).read_bytes() == PAYLOAD
    install = (package / "Install-KB5034441.ps1").read_bytes()
    assert install.startswith(b"\xef\xbb\xbf")
    assert update_file.encode() in install
    metadata = json.loads((package / "tanium-deploy-metadata.json").read_text(encoding="utf-8"))
    assert metadata["osRequirements"]["build"] == "19045"
    assert metadata["diskSpaceMB"] == 100  # the minimum: the file is small
    assert "KB5034441" in (package / "README.md").read_text(encoding="utf-8")
    out = capsys.readouterr().out
    assert "Found 2 update(s)" in out
    assert "Downloading: 100.0% (10000/10000 bytes)" in out
    assert "Package created successfully!" in out


def test_select_picks_the_indexed_update(session, monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "--select", "1") == 0
    assert "id-2" in session.post.call_args.kwargs["data"]["updateIDs"]


def test_select_out_of_range(session, monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, "--select", "2") == 1
    assert "Invalid selection 2. Only 2 update(s) found." in capsys.readouterr().out


def test_list_only_downloads_nothing(session, monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, "--list-only") == 0
    assert "[1] 2024-01 Update" in capsys.readouterr().out
    session.post.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_no_match(session, monkeypatch, tmp_path, capsys):
    session.search.text = "<html></html>"
    assert run(monkeypatch, tmp_path) == 1
    out = capsys.readouterr().out
    assert "No updates found for KB KB5034441" in out
    assert "OS Filter: Windows 10" in out
    assert "Architecture: x64" in out


@pytest.mark.parametrize(
    "path",
    [
        "d/windows10.0-kb50344410-x64.msu",
        "d/windows10.0-kb5034441%30-x64.msu",
        "kb5034441/other.msu",
        "d/other.msu?name=kb5034441",
    ],
    ids=["longer number", "encoded digit", "folder", "query"],
)
def test_an_update_that_names_no_kb_is_refused(session, monkeypatch, tmp_path, capsys, path):
    session.search.text = results_page(row("id", "Update for x64"))
    host = "https://catalog.s.download.windowsupdate.com"
    session.post.return_value.text = dialog(f"{host}/{path}")
    assert run(monkeypatch, tmp_path) == 1
    assert "neither the title nor the file names KB5034441" in capsys.readouterr().out
    assert list((tmp_path / "KB5034441").iterdir()) == []


def test_an_update_with_another_kb_is_refused(session, monkeypatch, tmp_path, capsys):
    session.search.text = results_page(row("id", "2024-01 Update for x64 (KB5034275)"))
    assert run(monkeypatch, tmp_path) == 1
    assert "run again with --kb KB5034275" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_the_file_confirms_the_kb_when_the_title_has_none(session, monkeypatch, tmp_path):
    session.search.text = results_page(row("id", "Update for x64"))
    first = URL.replace("5034441", "5043080").format(ext=".msu")
    session.post.return_value.text = dialog(first, URL.format(ext=".msu"))
    assert run(monkeypatch, tmp_path) == 0
    package = tmp_path / "KB5034441"
    metadata = json.loads((package / "tanium-deploy-metadata.json").read_text(encoding="utf-8"))
    assert 'HotFixID="KB5034441"' in metadata["installVerification"]
    remove = (package / "Remove-KB5034441.ps1").read_text(encoding="utf-8-sig")
    assert "$KBNumbers = @('5034441')" in remove


def test_every_file_of_the_update_is_packaged(session, monkeypatch, tmp_path, capsys):
    package = tmp_path / "KB5034441"
    package.mkdir()
    (package / "old.msu").write_bytes(b"from an earlier run")
    first = URL.replace("5034441", "5043080").format(ext=".msu")
    second = URL.replace("5034441", "5043081").format(ext=".msu")
    notes = URL.replace("kb5034441", "notes").format(ext=".txt")
    big = b"x" * (20 * 1024**2)
    session.post.return_value.text = dialog(
        first, notes, second, URL.format(ext=".msu"), payload=big
    )
    session.download.iter_content.return_value = [big]
    assert run(monkeypatch, tmp_path) == 0

    names = [url.rsplit("/", 1)[1] for url in (first, second)]
    for name in (*names, "windows-10-kb5034441-x64.msu"):
        assert (package / name).read_bytes() == big
    install = (package / "Install-KB5034441.ps1").read_text(encoding="utf-8-sig")
    assert f"$Required = @('{names[0]}', '{names[1]}')" in install
    assert "$Files = @('windows-10-kb5034441-x64.msu')" in install
    readme = (package / "README.md").read_text(encoding="utf-8")
    assert f"- `{names[0]}` - Required update, installed first\n- `{names[1]}` - Req" in readme
    metadata = json.loads((package / "tanium-deploy-metadata.json").read_text(encoding="utf-8"))
    assert metadata["diskSpaceMB"] == 3 * 20 * 2
    assert metadata["installOperation"]["timeout"] == 3 * 1800
    out = capsys.readouterr().out
    assert f"not in the package: {notes}" in out
    assert "Warning: old.msu is not part of this package" in out


def test_files_for_different_computers_are_packaged(session, monkeypatch, tmp_path):
    urls = [URL.replace("5034441", kb).format(ext=".msu") for kb in ("5033918", "5033909")]
    session.post.return_value.text = dialog(*urls)
    assert run(monkeypatch, tmp_path) == 0
    package = tmp_path / "KB5034441"
    other = urls[1].rsplit("/", 1)[1]
    install = (package / "Install-KB5034441.ps1").read_text(encoding="utf-8-sig")
    assert f"$Files = @('windows-10-kb5034441-x64.msu', '{other}')" in install
    assert "$Required = @()" in install
    remove = (package / "Remove-KB5034441.ps1").read_text(encoding="utf-8-sig")
    assert "$KBNumbers = @('5034441', '5033918', '5033909')" in remove
    metadata = json.loads((package / "tanium-deploy-metadata.json").read_text(encoding="utf-8"))
    assert metadata["installVerification"].endswith(
        'WHERE HotFixID="KB5034441" OR HotFixID="KB5033918" OR HotFixID="KB5033909"'
    )
    readme = (package / "README.md").read_text(encoding="utf-8")
    assert f"- `{other}` - The same update for other computers" in readme


def test_several_files_that_do_not_name_the_kb_are_refused(session, monkeypatch, tmp_path, capsys):
    # The KB in a folder of the URL does not count.
    urls = [URL.format(ext=".exe").replace("kb5034441", f"kb{n}") for n in (5033918, 5033909)]
    urls[1] = urls[1].replace("/d/", "/kb5034441/")
    session.post.return_value.text = dialog(*urls)
    assert run(monkeypatch, tmp_path) == 1
    out = capsys.readouterr().out
    assert "several files, and none names KB5034441" in out
    assert all(url in out for url in urls)
    assert list((tmp_path / "KB5034441").iterdir()) == []


def test_an_exe_update_asks_to_check_its_switches(session, monkeypatch, tmp_path, capsys):
    session.post.return_value.text = dialog(URL.format(ext=".exe"))
    assert run(monkeypatch, tmp_path) == 0
    assert "do not share their switches" in capsys.readouterr().out
    readme = (tmp_path / "KB5034441" / "README.md").read_text(encoding="utf-8")
    assert "## Check the Installer's Switches" in readme
    assert (
        "By\ndefault the install script uses `/quiet /norestart`. Check in `Install-KB5034441.ps1`"
        in readme
    )


def test_the_removal_tool_has_no_install_check(session, monkeypatch, tmp_path, capsys):
    title = "Windows Malicious Software Removal Tool x64 - v5.148 (KB890830)"
    session.search.text = results_page(row("id", title))
    session.post.return_value.text = dialog(URL.replace("5034441", "890830").format(ext=".exe"))
    argv = ["fetcher", "--kb", "KB890830", "--output", str(tmp_path)]
    monkeypatch.setattr("sys.argv", argv)
    assert cli.main() == 0
    package = tmp_path / "KB890830"
    metadata = json.loads((package / "tanium-deploy-metadata.json").read_text(encoding="utf-8"))
    assert metadata["installVerification"] == ""
    assert "## About This Tool" in (package / "README.md").read_text(encoding="utf-8")
    assert "do not share their switches" not in capsys.readouterr().out


def test_a_changed_download_stops_the_run(session, monkeypatch, tmp_path, capsys):
    session.post.return_value.text = dialog(URL.format(ext=".msu"), payload=b"other")
    assert run(monkeypatch, tmp_path) == 1
    assert "does not match the catalog's sha256 digest" in capsys.readouterr().err
    assert list((tmp_path / "KB5034441").iterdir()) == []


def test_no_download_url(session, monkeypatch, tmp_path, capsys):
    session.post.return_value.text = "nothing"
    assert run(monkeypatch, tmp_path) == 1
    assert "Could not retrieve download URL" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("ext", "saved"), [(".cab", ".cab"), (".EXE", ".exe"), (".msu?x=1", ".msu"), ("", ".bin")]
)
def test_extension_follows_the_url(session, monkeypatch, tmp_path, ext, saved):
    session.post.return_value.text = dialog(URL.format(ext=ext))
    assert run(monkeypatch, tmp_path) == 0
    assert (tmp_path / "KB5034441" / f"windows-10-kb5034441-x64{saved}").exists()


def test_download_without_a_length(session, monkeypatch, tmp_path, capsys):
    session.download.headers = {}
    assert run(monkeypatch, tmp_path) == 0
    assert "Downloading: 10000 bytes" in capsys.readouterr().out


def test_interrupt(session, monkeypatch, tmp_path, capsys):
    session.get.side_effect = KeyboardInterrupt()
    assert run(monkeypatch, tmp_path) == 130
    assert "cancelled by user" in capsys.readouterr().out


def test_failure_prints_the_error_and_traceback(session, monkeypatch, tmp_path, capsys):
    session.get.side_effect = OSError("offline")
    assert run(monkeypatch, tmp_path) == 1
    err = capsys.readouterr().err
    assert "Error: offline" in err
    assert "Traceback" in err


@pytest.mark.parametrize(("cells", "code"), [(6, 1), (7, 1), (8, 0)])
def test_rows_need_eight_cells(session, monkeypatch, tmp_path, cells, code):
    session.search.text = results_page(row("id", "KB1 x64", cells=cells))
    assert run(monkeypatch, tmp_path, "--list-only") == code


def test_options_reach_the_generated_files(session, monkeypatch, tmp_path):
    os_options = ("--os-edition-id", "Pro", "--os-product-name", "Windows 10 Pro")
    assert run(monkeypatch, tmp_path / "default", *os_options) == 0
    assert run(monkeypatch, tmp_path / "loud", "--verbose-install", "--allow-restart") == 0

    default, loud = (
        [
            (tmp_path / run_name / "KB5034441" / f"{script}-KB5034441.ps1").read_text(
                encoding="utf-8-sig"
            )
            for script in ("Install", "Remove")
        ]
        for run_name in ("default", "loud")
    )
    assert "Install-UpdateFile $Name $true $true\n        if ($ExitCode -eq 3010)" in default[0]
    assert "$NoRestart = $false -or" in loud[0]
    assert "Install-UpdateFile $Name $false $NoRestart" in loud[0]
    for value, remove in (("$true", default[1]), ("$false", loud[1])):
        assert f"if ({value}) {{ $Removal.ArgumentList += '/quiet' }}" in remove
        assert f"if ({value} -or $i -lt $Removals.Count - 1) {{" in remove
    metadata = tmp_path / "default" / "KB5034441" / "tanium-deploy-metadata.json"
    requirements = json.loads(metadata.read_text(encoding="utf-8"))["osRequirements"]
    assert requirements == {"editionId": "Pro", "productName": "Windows 10 Pro", "build": None}


def test_without_an_os_or_a_named_architecture(session, monkeypatch, tmp_path):
    session.search.text = results_page(row("id", "Update with no architecture (KB5034441)"))
    argv = ["fetcher", "--kb", "KB5034441", "--arch", "ARM64", "--output", str(tmp_path)]
    monkeypatch.setattr("sys.argv", argv)
    assert cli.main() == 0
    assert (tmp_path / "KB5034441" / "windows-kb5034441-arm64.msu").exists()
