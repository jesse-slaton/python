"""Tests for the test shards: scripts/ci_shards.py and the jobs in ci.yml that use them."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import ci_shards
import pytest
import yaml
from ci_shards import Shard

ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash") or "/bin/bash"
JOBS: dict[str, Any] = yaml.safe_load(
    (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
)["jobs"]
GOOD = {"one": Shard(projects=("app",)), "two": Shard(files=("tests/test_a.py",))}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Return a small repository that the shards in GOOD cover."""
    root = tmp_path / "repo"
    for name in ("pyproject.toml", "app/pyproject.toml", "app/tests/test_app.py"):
        add(root, name)
    for name in ("tests/test_a.py", "tests/conftest.py", "scripts/tool.py"):
        add(root, name)
    subprocess.run(["git", "init", "-q", str(root)], check=True)  # noqa: S603, S607
    return root


def add(root: Path, name: str) -> None:
    """Create an empty file and its folders."""
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def step(job: str, name: str) -> dict[str, Any]:
    """Return the step of a job in ci.yml by its name."""
    found: dict[str, Any] = next(s for s in JOBS[job]["steps"] if s.get("name") == name)
    return found


def test_every_project_and_test_file_is_in_one_shard() -> None:
    assert ci_shards.problems() == []


def test_a_covered_repository_has_no_problems(repo: Path) -> None:
    assert ci_shards.problems(repo, GOOD) == []


@pytest.mark.parametrize(
    ("new", "named"),
    [
        ("new-tool/pyproject.toml", "new-tool"),
        ("group/new-tool/pyproject.toml", "group/new-tool"),
        ("tests/test_b.py", "tests/test_b.py"),
        ("tests/b_test.py", "tests/b_test.py"),
        ("tests/more/test_a.py", "tests/more/test_a.py"),
        ("scripts/test_tool.py", "scripts/test_tool.py"),
    ],
)
def test_a_new_project_or_test_file_is_noticed(repo: Path, new: str, named: str) -> None:
    add(repo, new)
    assert ci_shards.problems(repo, GOOD) == [f"{named}: in no shard"]


def test_a_new_test_file_of_a_project_runs_with_the_project(repo: Path) -> None:
    add(repo, "app/tests/test_new.py")
    assert ci_shards.problems(repo, GOOD) == []


@pytest.mark.parametrize("folder", [".scratch", "build", "tests/venv", "old.egg"])
def test_a_test_file_that_pytest_does_not_find_is_noticed(repo: Path, folder: str) -> None:
    new = f"app/{folder}/test_new.py"
    add(repo, new)
    assert ci_shards.problems(repo, GOOD) == [f"{new}: in a folder that pytest skips"]
    # The list is that of pytest itself
    (repo / new).write_text("def test_new() -> None: ...\n", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]
    found = subprocess.run(command, cwd=repo / "app", check=False, capture_output=True, text=True)  # noqa: S603
    assert "test_new" not in found.stdout


def test_a_nested_project_can_be_in_a_shard(repo: Path) -> None:
    add(repo, "group/new-tool/pyproject.toml")
    shards = {**GOOD, "three": Shard(projects=("group/new-tool",))}
    assert ci_shards.problems(repo, shards) == []


def test_mistakes_in_the_list_are_noticed(repo: Path) -> None:
    (repo / "tests" / "test_a.py").unlink()
    shards = {**GOOD, "three": Shard(projects=("app", "scripts")), "four": Shard()}
    assert ci_shards.problems(repo, shards) == [
        "app: in 2 shards",
        "tests/test_a.py: not a test file",
        "scripts: not a project folder",
        "four: an empty shard",
    ]


def test_an_empty_list_is_a_problem(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    assert ci_shards.problems(tmp_path, {}) == ["there are no shards"]


def test_the_shards_together_run_what_no_name_runs() -> None:
    each = [run for name in ci_shards.SHARDS for run in ci_shards.runs([name])]
    assert ci_shards.runs() == each
    folders = [folder for folder, _ in each if folder != "."]
    listed = ci_shards._listed(ROOT)
    projects = [str(p.parent) for p in listed if p.name == "pyproject.toml" and len(p.parts) > 1]
    assert sorted(folders) == sorted(projects)


@pytest.mark.parametrize("name", ["", "no-such-shard"])
def test_an_unknown_shard_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="no such shard"):
        ci_shards.runs([name])


def test_ci_runs_every_shard_on_every_python(tmp_path: Path) -> None:
    output = tmp_path / "output"
    script = step("shards", "List the shards")["run"]
    env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "GITHUB_OUTPUT": str(output)}
    subprocess.run([BASH, "-e", "-c", script], cwd=ROOT, env=env, check=True)  # noqa: S603
    name, _, matrix = output.read_text(encoding="utf-8").partition("=")
    assert name == "matrix"
    assert json.loads(matrix) == {
        "python-version": ["3.12", "3.14"],
        "shard": list(ci_shards.SHARDS),
    }
    # Nothing in the workflow adds to the list or takes from it.
    leg = JOBS["test-leg"]
    assert leg["strategy"]["matrix"] == "${{ fromJSON(needs.shards.outputs.matrix) }}"
    assert "if" not in leg
    assert "continue-on-error" not in leg
    pytest_step = step("test-leg", "Pytest")
    assert pytest_step["run"] == 'nox -s "tests-${PYTHON_VERSION}" -- "${SHARD}"'
    assert pytest_step.keys() == {"name", "env", "run"}


def test_ci_makes_no_matrix_when_the_list_is_wrong(tmp_path: Path) -> None:
    fake = tmp_path / "python"
    fake.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    output = tmp_path / "output"
    script = step("shards", "List the shards")["run"]
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "GITHUB_OUTPUT": str(output)}
    result = subprocess.run([BASH, "-e", "-c", script], env=env, check=False)  # noqa: S603
    assert result.returncode != 0
    assert not output.exists()


@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped", ""])
@pytest.mark.parametrize("job", ["shards", "test-leg"])
def test_the_required_check_needs_success(job: str, result: str) -> None:
    summary = JOBS["test"]
    assert summary["name"] == "Test"
    # Without it GitHub skips the job when a leg fails, and a skipped required check passes.
    assert summary["if"] == "always()"
    assert sorted(summary["needs"]) == ["shards", "test-leg"]
    (only,) = summary["steps"]
    results = {f"${{{{ needs.{need}.result }}}}": "success" for need in summary["needs"]}
    results[f"${{{{ needs.{job}.result }}}}"] = result
    env = {"PATH": "/usr/bin:/bin"} | {key: results[text] for key, text in only["env"].items()}
    done = subprocess.run([BASH, "-e", "-c", only["run"]], env=env, check=False)  # noqa: S603
    assert (done.returncode == 0) == (result == "success")


def test_one_leg_uploads_the_coverage_report() -> None:
    upload = step("test-leg", "Keep the coverage report for the upload job")
    match = re.fullmatch(
        r"matrix\.python-version == '(.+)' && matrix\.shard == '(.+)'", upload["if"]
    )
    assert match
    python, shard = match.groups()
    assert python in ci_shards.PYTHONS
    project = Path(upload["with"]["path"]).parent.as_posix()
    assert project in ci_shards.SHARDS[shard].projects
