"""Task entry point for local runs and CI (see DEVELOPMENT.md, "Task runner").

Every session installs its tools only from the hash locks under .github/ with
--require-hashes. ci.yml and docs.yml call these sessions, so a change to a check
is made here once. scripts/pre-push-gate.sh runs the static subset on push.
"""

import os
import sys
from pathlib import Path

import nox

# nox does not put the folder of this file on the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
import ci_shards

LOCKS = Path(".github/ci-requirements")
LOCK_TOOLS = Path(".github/ci-tools/lock-tools.lock")

# The lint/security Python. The ones of the tests are in scripts/ci_shards.py.
PYTHON = "3.12"

# Every requirements file pip-audit resolves and audits.
REQUIREMENTS = (
    "requirements-dev.txt",
    "packagemanager-tui/requirements.txt",
    "update-catalog-fetcher/requirements.txt",
    "update-catalog-fetcher/requirements-dev.txt",
)

nox.options.default_venv_backend = "uv|virtualenv"
# Without this nox skips a session whose interpreter is missing and exits 0.
nox.options.error_on_missing_interpreters = True
nox.options.sessions = ["full"]


def install(session: nox.Session, *locks: Path) -> None:
    """Install each hash lock into the session environment, hashes required."""
    for lock in locks:
        session.install("--require-hashes", "-r", str(lock))


def lock(name: str) -> Path:
    """Path of the CI hash lock compiled from <name>.in."""
    return LOCKS / f"{name}.lock"


def audit_lock_files(session: nox.Session) -> None:
    """pip-audit every CI hash lock exactly as pinned (no resolution, no venv).

    Markers are evaluated for the host, so win32-only entries are audited only
    on Windows.
    """
    ci_locks = sorted(LOCKS.glob("*.lock"))
    if not ci_locks:
        session.error(f"no locks found under {LOCKS}")
    for path in (*ci_locks, LOCK_TOOLS):
        session.run("pip-audit", "--disable-pip", "--require-hashes", "-r", str(path))


@nox.session(python=PYTHON, default=False)
def deps(session: nox.Session) -> None:
    """Install the development locks into one environment for editors and ad-hoc runs."""
    install(
        session,
        *(lock(name) for name in ("test", "typecheck", "security", "nox", "precommit", "lint")),
    )
    session.log(f"development environment ready: {session.virtualenv.location}")


@nox.session(python=PYTHON)
def lint(session: nox.Session) -> None:
    """Ruff check, ruff format check, and every pre-commit hook (incl. actionlint)."""
    install(session, lock("precommit"), lock("lint"))
    session.run("ruff", "check", ".")
    session.run("ruff", "format", "--check", ".")
    session.run("pre-commit", "run", "--all-files", "--show-diff-on-failure")


@nox.session(python=PYTHON)
def locks(session: nox.Session) -> None:
    """Re-compile every CI lock with the pinned uv and compare (needs bash)."""
    install(session, LOCK_TOOLS)
    # An outer `uv run` exports UV; unset it so nothing picks that resolver.
    session.run("bash", "scripts/check-ci-locks-fresh.sh", env={"UV": None}, external=True)


@nox.session(venv_backend="none")
def characters(session: nox.Session) -> None:
    """Reject emoji and invisible characters (stdlib only, nothing to install)."""
    session.run(sys.executable, "scripts/check_chars.py")


@nox.session(python=PYTHON)
def typecheck(session: nox.Session) -> None:
    """mypy over the whole repository."""
    install(session, lock("typecheck"))
    session.run("mypy", ".")


@nox.session(python=ci_shards.PYTHONS)
def tests(session: nox.Session) -> None:
    """Every pytest suite, or only the shards named after `--` (scripts/ci_shards.py)."""
    if problems := ci_shards.problems():
        session.error("fix SHARDS in scripts/ci_shards.py: " + "; ".join(problems))
    try:
        runs = ci_shards.runs(session.posargs)
    except ValueError as error:
        session.error(str(error))
    install(session, lock("test"))
    # Pytest exits 5 on zero collected tests, which fails.
    for folder, arguments in runs:
        with session.chdir(folder):
            session.run("python", "-m", "pytest", *arguments)


# virtualenv, not uv: pip-audit builds a venv from the session interpreter, and a
# uv-managed CPython cannot do that on macOS.
@nox.session(python=PYTHON, venv_backend="virtualenv")
def security(session: nox.Session) -> None:
    """Bandit, and pip-audit of the requirements files and CI locks."""
    install(session, lock("security"))
    session.run("bandit", "-c", "pyproject.toml", "-r", ".", "-ll", "-x", "./.venv,./.nox")
    for req in REQUIREMENTS:
        session.run("pip-audit", "-r", req)
    audit_lock_files(session)


@nox.session(python=PYTHON)
def zizmor(session: nox.Session) -> None:
    """zizmor over the workflows, with its online audits when GH_TOKEN is set (CI sets it).

    A session of its own, so the token never reaches pip-audit, which can run
    the build code of packages that no lock pins.
    """
    install(session, lock("security"))
    in_ci = "GITHUB_ACTIONS" in os.environ
    session.run("zizmor", *(["--format=github"] if in_ci else []), ".")


@nox.session(name="audit-locks", python=PYTHON, venv_backend="virtualenv", default=False)
def audit_locks(session: nox.Session) -> None:
    """pip-audit of the CI locks only (the Windows CI job's session)."""
    install(session, lock("security"))
    audit_lock_files(session)


@nox.session(python=PYTHON)
def docs(session: nox.Session) -> None:
    """Build the documentation site into site/ and check it (the Docs workflow's session)."""
    # The test lock has the Markdown parser of check_docs_site.py, and what the two tools
    # import: the reference reads their argument parsers.
    install(session, lock("docs"), lock("test"))
    session.run("python", "scripts/docs_reference.py")
    # --clean drops Zensical's page cache, so every page comes from the current sources.
    session.run("zensical", "build", "--clean", "--strict")
    session.run("python", "scripts/check_docs_site.py")
    session.run("python", "scripts/docs_reference.py", "--check")
    # The tests session has no site generator and skips the tests that need one.
    session.run("python", "-m", "pytest", "tests/test_docs_reference.py", "-o", "addopts=")


@nox.session(
    venv_backend="none",
    requires=["lint", "locks", "characters", "typecheck", "tests", "security", "zizmor", "docs"],
)
def full(session: nox.Session) -> None:
    """Every check and test CI runs (audit-locks is part of security)."""
    session.log("all CI sessions passed")
