"""Tests for the local grammar step in .githooks/pre-commit.

Each test runs the real hook against a throwaway Git repository with a strict
stand-in for the prose-tooling client. Every environment variable the hook or
the client reads is cleared first, so the developer's shell cannot change a
result. The hook runs under /bin/bash (3.2 on macOS) with a controlled PATH.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / ".githooks" / "pre-commit"
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
MIXED_CASE_PROXY_VARS = ("Http_Proxy", "Ftp_Proxy", "No_Proxy")
HOOK_VARS = (
    "BASH_ENV",
    "PROSE_TOOLING_DIR",
    "PROSE_TOOLING_PYTHON",
    "PROSE_LINT_SERVER",
    "PROSE_LINT_BACKEND",
    "NO_PROXY",
    "no_proxy",
    *PROXY_VARS,
    *MIXED_CASE_PROXY_VARS,
)
DOC = "# Doc\n\nSome text.\n"

# A stand-in as strict as the real prose_check.py for the invocation the hook
# makes: same flags in the same form, real files in the working directory,
# proxy variables absent, and config files present only as staged.
STAND_IN_CLIENT = r"""import json, os, sys
from pathlib import Path

spec = json.loads(Path(os.environ["PROSE_STUB_SPEC"]).read_text(encoding="utf-8"))

def fail(message):
    print(f"prose stand-in: {message}", file=sys.stderr)
    raise SystemExit(97)

argv = sys.argv[1:]
if not os.path.isabs(sys.argv[0]):
    fail(f"client path is not absolute: {sys.argv[0]}")
if Path(sys.argv[0]).resolve() != Path(spec["client"]).resolve():
    fail(f"client path {sys.argv[0]} != {spec['client']}")
if len(argv) < 5 or argv[:2] != ["--lang", "en-US"]:
    fail(f"missing --lang en-US: {argv!r}")
if argv[2:4] != ["--server", spec["server"]]:
    fail(f"server mismatch: {argv[2:4]!r} != {spec['server']!r}")
if argv[4] != "--":
    fail(f"file list not preceded by --: {argv!r}")
files = argv[5:]
if sorted(files) != sorted(spec["files"]) or len(files) != len(spec["files"]):
    fail(f"files mismatch: {files!r} != {spec['files']!r}")
# urllib reads every variable whose name ends in _proxy, in any case.
for name in os.environ:
    if name.lower().endswith("_proxy") and name not in ("NO_PROXY", "no_proxy"):
        fail(f"proxy variable {name} was not cleared")
for name in ("NO_PROXY", "no_proxy"):
    if os.environ.get(name) != "localhost,127.0.0.1,::1,[::1]":
        fail(f"NO_PROXY {name} not set to loopback: {os.environ.get(name)!r}")
cwd = Path.cwd().resolve()
if cwd == Path(spec["repo"]).resolve():
    fail("client ran in the repository working tree instead of the staged tree")
for rel, content in spec["contents"].items():
    path = cwd / rel
    if not path.is_file():
        fail(f"staged file missing: {rel}")
    if path.read_text(encoding="utf-8") != content:
        fail(f"staged content mismatch for {rel}: {path.read_text(encoding='utf-8')!r}")
for name, content in spec["configs"].items():
    path = cwd / name
    if content is None:
        if path.exists():
            fail(f"config {name} should be absent in the staged tree")
    elif not path.is_file() or path.read_text(encoding="utf-8") != content:
        fail(f"config {name} does not match the staged content")
with open(spec["log"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"files": files, "cwd": str(cwd), "argv": argv}) + "\n")
mode = spec.get("mode", "pass")
if mode == "fail":
    print("doc.md:1: [ERROR] STUB_RULE grammatical problem")
    raise SystemExit(1)
if mode == "warn":
    print("doc.md:1: [warn] STUB_RULE advisory problem")
    raise SystemExit(0)
if mode == "unreachable":
    print("prose-check: LanguageTool server unreachable at " + spec["server"], file=sys.stderr)
    raise SystemExit(2)
raise SystemExit(0)
"""


class Sandbox:
    """A throwaway repo with the real hook, an isolated environment, and stubs."""

    def __init__(self, tmp_path: Path, *, pre_commit_rc: int | None = 0) -> None:
        self.tmp = tmp_path
        home, self.tempdir, bin_dir = (tmp_path / n for n in ("home", "tmp", "bin"))
        for directory in (home, self.tempdir, bin_dir):
            directory.mkdir()
        gitconfig = tmp_path / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = t\n\temail = t@example.invalid\n[commit]\n\tgpgsign = false\n",
            encoding="utf-8",
        )
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for name in HOOK_VARS:
            self.env.pop(name, None)
        self.env.update(
            HOME=str(home),
            GIT_CONFIG_GLOBAL=str(gitconfig),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            TMPDIR=str(self.tempdir),
            PATH=f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
        )
        if pre_commit_rc is None:
            # A system-wide pre-commit in /usr/bin or /bin must not count as installed.
            sysbin = tmp_path / "sysbin"
            sysbin.mkdir()
            for system_dir in (Path("/usr/bin"), Path("/bin")):
                for tool in system_dir.iterdir():
                    link = sysbin / tool.name
                    if tool.name != "pre-commit" and not link.is_symlink():
                        link.symlink_to(tool)
            self.env["PATH"] = f"{bin_dir}{os.pathsep}{sysbin}"
        self.pre_commit_log = tmp_path / "pre-commit.log"
        if pre_commit_rc is not None:
            self._pre_commit_stub(bin_dir / "pre-commit", pre_commit_rc)
        self.client_log = tmp_path / "prose-client.log"
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        hooks = self.repo / ".githooks"
        hooks.mkdir()
        shutil.copy2(HOOK, hooks / "pre-commit")
        (hooks / "pre-commit").chmod(0o755)
        self.ok("init", "-q", "-b", "main")
        self.staged: dict[str, str] = {}

    def _pre_commit_stub(self, stub: Path, rc: int) -> None:
        """A pre-commit stand-in that accepts only the hook's exact arguments."""
        stub.write_text(
            "#!/bin/sh\n"
            '[ "$*" = "run --hook-stage pre-commit" ] || { echo "bad args: $*" >&2; exit 99; }\n'
            f"printf '%s\\n' \"$*\" >> {shlex.quote(str(self.pre_commit_log))}\n"
            f"exit {rc}\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        git_bin = shutil.which("git", path=self.env["PATH"]) or "/usr/bin/git"
        return subprocess.run(  # noqa: S603 - test-controlled argv
            [git_bin, *args],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def ok(self, *args: str) -> None:
        result = self.git(*args)
        assert result.returncode == 0, result.stderr

    def stage(self, rel: str, content: str = DOC) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.ok("add", "--", rel)
        self.staged[rel] = content

    def stage_symlink(self, rel: str, target: str) -> None:
        (self.repo / rel).symlink_to(target)
        self.ok("add", "--", rel)

    def commit(self) -> None:
        self.ok("commit", "-q", "-m", "chore: baseline")

    def tooling(
        self,
        files: list[str],
        *,
        configs: dict[str, str | None] | None = None,
        server: str = "http://localhost:8081",
        mode: str = "pass",
        relative_dir: bool = False,
    ) -> None:
        """Create a prose-tooling checkout whose strict stand-in client must be
        handed exactly FILES, holding what was staged under those names."""
        root = self.repo / "tools" / "prose" if relative_dir else self.tmp / "tooling"
        (root / "bin").mkdir(parents=True)
        client = root / "bin" / "prose_check.py"
        client.write_text(STAND_IN_CLIENT, encoding="utf-8")
        (root / ".venv" / "bin").mkdir(parents=True)
        (root / ".venv" / "bin" / "python").symlink_to(sys.executable)
        spec = self.tmp / "prose-spec.json"
        spec.write_text(
            json.dumps(
                {
                    "client": str(client.resolve()),
                    "repo": str(self.repo.resolve()),
                    "server": server,
                    "files": files,
                    "contents": {name: self.staged[name] for name in files},
                    "configs": configs or {},
                    "mode": mode,
                    "log": str(self.client_log),
                }
            ),
            encoding="utf-8",
        )
        self.env["PROSE_TOOLING_DIR"] = "tools/prose" if relative_dir else str(root)
        self.env["PROSE_STUB_SPEC"] = str(spec)
        if server != "http://localhost:8081":
            self.env["PROSE_LINT_SERVER"] = server

    def run(self) -> subprocess.CompletedProcess[str]:
        """Run the hook; it must never leave its temporary directory behind."""
        bash = shutil.which("bash", path=self.env["PATH"]) or "/bin/bash"
        result = subprocess.run(  # noqa: S603 - test-controlled argv
            [bash, str(self.repo / ".githooks" / "pre-commit")],
            cwd=self.repo,
            env=self.env,
            input="",
            capture_output=True,
            text=True,
            check=False,
        )
        assert list(self.tempdir.iterdir()) == [], "the hook left a temporary directory behind"
        return result

    @property
    def client_ran(self) -> bool:
        return self.client_log.exists()

    def passes(self) -> None:
        """The commit proceeds and the client ran."""
        result = self.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert self.client_ran

    def blocks(self, message: str, *, client_ran: bool = False) -> None:
        """The commit is blocked with MESSAGE, with the client run or not."""
        result = self.run()
        assert result.returncode != 0
        assert message in result.stderr
        assert self.client_ran is client_ran


@pytest.fixture
def box(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def test_skips_with_notice_when_prose_tooling_is_absent(box: Sandbox) -> None:
    box.stage("doc.md")
    result = box.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "prose-tooling not found" in result.stderr
    assert "grammar check skipped" in result.stderr
    assert box.pre_commit_log.read_text(encoding="utf-8") == "run --hook-stage pre-commit\n"


def test_no_staged_markdown_runs_no_client(box: Sandbox) -> None:
    box.stage("notes.txt", "plain\n")
    box.tooling([])
    assert box.run().returncode == 0
    assert not box.client_ran


def test_checks_staged_content_on_a_local_server(box: Sandbox) -> None:
    staged = "# Doc\n\nStaged sentence.\n"
    box.stage("doc.md", staged)
    # An unstaged edit in the working copy must not be what gets checked.
    (box.repo / "doc.md").write_text("# Doc\n\nWorking copy sentence.\n", encoding="utf-8")
    box.stage(".prose-lint.toml", 'note = "staged"\n')
    (box.repo / ".prose-lint.toml").write_text('note = "working"\n', encoding="utf-8")
    box.stage(".gitignore", "staged-ignore\n")
    # The client never reads these two, so they must not be exported.
    box.stage(".typos.toml", "x = 1\n")
    box.stage(".markdownlint-cli2.jsonc", "{}\n")
    server = "http://127.0.0.1:18081"
    box.tooling(
        ["doc.md"],
        configs={
            ".prose-lint.toml": 'note = "staged"\n',
            ".gitignore": "staged-ignore\n",
            ".typos.toml": None,
            ".markdownlint-cli2.jsonc": None,
        },
        server=server,
        relative_dir=True,  # resolved against the repository root
    )
    box.env.update(dict.fromkeys(PROXY_VARS, "http://proxy.invalid:1"))
    box.passes()


def test_mixed_case_proxy_variables_are_cleared_for_an_ipv6_server(box: Sandbox) -> None:
    box.stage("doc.md")
    box.tooling(["doc.md"], server="http://[::1]:8081")
    box.env.update(dict.fromkeys(MIXED_CASE_PROXY_VARS, "http://proxy.invalid:1"))
    box.passes()


def test_staged_config_deletion_has_no_working_copy_fallback(box: Sandbox) -> None:
    box.stage(".prose-lint.toml", 'note = "old"\n')
    box.commit()
    box.ok("rm", "--cached", ".prose-lint.toml")
    assert (box.repo / ".prose-lint.toml").exists()  # working copy still present
    box.stage("doc.md")
    box.tooling(["doc.md"], configs={".prose-lint.toml": None})
    box.passes()


def test_staged_config_symlink_blocks(box: Sandbox) -> None:
    box.stage("doc.md")
    box.stage("real.toml", "x = 1\n")
    box.stage_symlink(".prose-lint.toml", "real.toml")
    box.tooling(["doc.md"])
    box.blocks("not a regular file")


@pytest.mark.parametrize("children", [["settings.toml"], ["a.toml", "b.toml"]])
def test_staged_config_directory_blocks(box: Sandbox, children: list[str]) -> None:
    box.stage("doc.md")
    for child in children:
        box.stage(f".prose-lint.toml/{child}", "x = 1\n")
    box.tooling(["doc.md"])
    box.blocks("is a directory in the index")


def test_untracked_working_copy_configs_are_not_used(box: Sandbox) -> None:
    box.stage("doc.md")
    (box.repo / ".prose-lint.toml").write_text('note = "local"\n', encoding="utf-8")
    (box.repo / "real.txt").write_text("*.md\n", encoding="utf-8")
    (box.repo / ".gitignore").symlink_to("real.txt")
    box.tooling(["doc.md"], configs={".prose-lint.toml": None, ".gitignore": None})
    box.passes()


@pytest.mark.parametrize(
    "names",
    [
        ["note with space.md", "-leading.md"],
        ["0:a.md"],
        ["UPPER.MD", "Mixed.Md", "long.markdown", "Caps.MARKDOWN"],
    ],
)
def test_unusual_and_mixed_case_names_are_checked(box: Sandbox, names: list[str]) -> None:
    for name in names:
        box.stage(name, f"# {name}\n\nText.\n")
    box.tooling(names)
    box.passes()


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("bad\nname.md", "newline or carriage return"),
        ("bad\rname.md", "newline or carriage return"),
        ("back\\slash.md", "backslash"),
    ],
)
def test_unsafe_names_block_before_the_client_runs(box: Sandbox, name: str, message: str) -> None:
    box.stage(name)
    # The stand-in would accept this exact list, so only the hook's own block
    # can stop the commit.
    box.tooling([name])
    box.blocks(message)


def test_renamed_file_is_checked_as_a_new_path_and_deleted_file_is_not(box: Sandbox) -> None:
    box.stage("old.md")
    box.stage("gone.md")
    box.commit()
    box.ok("mv", "old.md", "renamed.md")
    box.ok("rm", "-q", "gone.md")
    box.staged["renamed.md"] = DOC
    box.tooling(["renamed.md"])
    box.passes()


def test_symlink_replaced_by_a_regular_file_is_checked(box: Sandbox) -> None:
    box.stage_symlink("was-link.md", "elsewhere")
    box.commit()
    (box.repo / "was-link.md").unlink()
    box.stage("was-link.md")  # a type change in the index
    box.tooling(["was-link.md"])
    box.passes()


def test_symlinked_markdown_is_not_checked(box: Sandbox) -> None:
    box.stage("doc.md")
    box.stage_symlink("link.md", "doc.md")
    box.tooling(["doc.md"])
    box.passes()


@pytest.mark.parametrize(
    "server",
    [
        "http://example.com:8081",
        "http://localhost.evil.example:8081",
        "HTTP://Example.COM:8081",
        "ftp://localhost:8081",
        "http://localhost:notaport",
        "http://localhost:65536",
        "http://localhost:000008081",
        "http://localhost:8081 ",
    ],
)
def test_non_local_or_invalid_server_is_refused(box: Sandbox, server: str) -> None:
    box.stage("doc.md")
    box.tooling(["doc.md"], server=server)
    result = box.run()
    assert result.returncode != 0, server
    assert "not a local server" in result.stderr or "not a valid http(s) URL" in result.stderr
    assert not box.client_ran


@pytest.mark.parametrize(
    "server",
    ["HTTP://LOCALHOST:8081", "https://127.0.0.1", "http://[::1]:65535/api"],
)
def test_local_server_is_accepted_in_any_case(box: Sandbox, server: str) -> None:
    box.stage("doc.md")
    box.tooling(["doc.md"], server=server)
    box.passes()


@pytest.mark.parametrize(
    ("mode", "blocks", "message"),
    [
        ("pass", False, ""),
        ("warn", False, ""),
        ("fail", True, "prose-lint blocked the commit"),
        ("unreachable", True, "PROSE_LINT_BACKEND"),
    ],
)
def test_client_exit_status_decides_the_commit(
    box: Sandbox, mode: str, blocks: bool, message: str
) -> None:
    box.stage("doc.md")
    box.tooling(["doc.md"], mode=mode)
    result = box.run()
    assert (result.returncode != 0) is blocks, result.stdout + result.stderr
    assert message in result.stderr
    if mode == "unreachable":
        assert "prose-lint-server.sh start" in result.stderr
    if mode == "warn":
        assert "[warn]" in result.stdout


@pytest.mark.parametrize(
    ("pre_commit_rc", "mode", "message"),
    [
        (None, "fail", "pre-commit is not installed"),
        (1, "pass", ""),
    ],
)
def test_grammar_runs_when_pre_commit_is_missing_or_fails(
    tmp_path: Path, pre_commit_rc: int | None, mode: str, message: str
) -> None:
    box = Sandbox(tmp_path, pre_commit_rc=pre_commit_rc)
    box.stage("doc.md")
    box.tooling(["doc.md"], mode=mode)
    box.blocks(message, client_ran=True)


def test_relative_python_override_resolves_against_the_repository_root(box: Sandbox) -> None:
    box.stage("doc.md")
    box.tooling(["doc.md"])
    (box.repo / "tools").mkdir(exist_ok=True)
    (box.repo / "tools" / "py").symlink_to(sys.executable)
    box.env["PROSE_TOOLING_PYTHON"] = "tools/py"
    box.passes()


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        ("PROSE_TOOLING_DIR", "missing-tools", "prose_check.py"),
        ("PROSE_TOOLING_PYTHON", "missing/python", "which is not a file"),
    ],
)
def test_bad_override_variables_block(
    box: Sandbox, variable: str, value: str, message: str
) -> None:
    box.stage("doc.md")
    box.env[variable] = value
    result = box.run()
    assert result.returncode != 0
    assert variable in result.stderr
    assert message in result.stderr


def test_unreadable_index_blocks_instead_of_skipping(box: Sandbox) -> None:
    box.stage("doc.md")
    box.tooling(["doc.md"])
    garbage = box.tmp / "garbage-index"
    garbage.write_bytes(b"not an index file\n" * 8)
    box.env["GIT_INDEX_FILE"] = str(garbage)
    box.blocks("cannot list the staged files")
