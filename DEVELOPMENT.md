# Development Guide

This document outlines the development workflow, tools, and best practices for the Python Utilities repository.

## Prerequisites

- Python 3.12 or higher
- pip (Python package manager)
- git

Check your Python version:

```bash
python --version
```

## Initial Setup

1. Clone the repository:

   ```bash
   git clone <repository-url>
   cd python
   ```

2. Create and activate a virtual environment:

   ```bash
   # Windows
   python -m venv venv
   venv\Scripts\activate

   # Linux/macOS
   python -m venv venv
   source venv/bin/activate
   ```

3. Install development dependencies:

   ```bash
   pip install -r requirements-dev.txt
   ```

4. Install project-specific dependencies:

   ```bash
   cd packagemanager-tui
   pip install -r requirements.txt
   ```

## Task runner (nox)

`noxfile.py` is the one entry point for installing dependencies, linting and
testing, and `ci.yml` and `docs.yml` call the same sessions. Each session builds
its own environment under `.nox/` and installs only from the hash locks, with
`--require-hashes`. With [uv](https://docs.astral.sh/uv/) installed, nox needs no
install of its own:

```bash
uv run --no-project --python 3.12 \
  --with-requirements .github/ci-requirements/nox.lock -- nox -s full
```

Without uv, install the lock into a virtual environment
(`python -m pip install --require-hashes -r .github/ci-requirements/nox.lock`)
and run `nox -s full`. The examples below shorten either form to `nox`.

| Session | What it runs | CI job |
| --- | --- | --- |
| `deps` | Installs the test, typecheck, security, nox, precommit and lint locks into `.nox/deps` for editors | none |
| `lint` | `ruff check`, `ruff format --check`, `pre-commit run --all-files` (actionlint included) | `Lint` |
| `locks` | CI lock freshness (needs bash) | `Lint` |
| `characters` | `scripts/check_chars.py` | `Characters` |
| `typecheck` | `mypy .` | `Typecheck` |
| `tests` | Both pytest suites, on Python 3.12 and 3.14 (`tests-3.12`, `tests-3.14`) | `Test leg` |
| `security` | bandit, pip-audit of the requirements files and CI locks | `Security` |
| `zizmor` | zizmor on the workflows | `Security` |
| `audit-locks` | pip-audit of the CI locks only | `Security (Windows locks)` |
| `docs` | Builds the documentation site into `site/` in strict mode and checks it | `Build site` |
| `full` | Every session above except `deps` and `audit-locks` (the default) | all of them |

`full` fails when any session fails, and a missing interpreter is a failure, not
a skip (uv downloads one when it can). It does not run CodeQL, and pip-audit
evaluates lock markers for the host, so win32-only entries are audited only on
Windows. zizmor runs its online audits only when `GH_TOKEN` is set, as in CI. On
macOS, `security` needs a system Python (for example Homebrew's): add
`--python-preference only-system` to the `uv run` command.

## Development Tools

### Testing with pytest

Run all tests:

```bash
pytest
```

Run tests with coverage report:

```bash
pytest --cov=. --cov-report=term-missing
```

Run specific test file:

```bash
pytest tests/test_module.py
```

Run tests with verbose output:

```bash
pytest -v
```

### Code Quality with Ruff

Ruff is a fast Python linter that replaces flake8, isort, pyupgrade, and more.

Check code for issues:

```bash
ruff check .
```

Auto-fix issues where possible:

```bash
ruff check --fix .
```

Format code:

```bash
ruff format .
```

### Type Checking with mypy

Run type checking:

```bash
mypy .
```

### Code Formatting with Black

Format all Python files:

```bash
black .
```

Check formatting without making changes:

```bash
black --check .
```

### Static Analysis

#### Pylint

Run comprehensive code analysis:

```bash
pylint **/*.py
```

Generate report for SonarQube:

```bash
pylint **/*.py --output-format=parseable > pylint-report.txt
```

#### Bandit (Security Analysis)

Scan for security issues:

```bash
bandit -r . -f json -o bandit-report.json
```

#### Vulture (Dead Code Detection)

Find unused code:

```bash
vulture .
```

### SonarQube Analysis

If you have SonarQube set up, run analysis with:

```bash
sonar-scanner
```

Configuration is in `sonar-project.properties`.

## Code Quality Standards

### Code Coverage Target

- `update-catalog-fetcher` has an enforced floor (`fail_under` in its `pyproject.toml`): CI fails when
  coverage drops below it. Raise it as coverage grows
- CI also uploads that report to [Codecov](https://codecov.io/gh/jesse-slaton/python), for information
  only: no `codecov/*` check is required. It signs in with the workflow's own identity, so no token is stored
- Maintain >80% code coverage for all modules
- Critical modules should have >90% coverage
- All public functions must have tests

### Type Hints

- All function parameters and return values must have type hints
- Use `typing` module for complex types
- Example:

```python
from typing import List, Dict, Optional


def process_packages(packages: List[str], options: Optional[Dict[str, str]] = None) -> bool:
    """Process a list of packages."""
    pass
```

### Docstrings

- All public functions, classes, and modules must have docstrings
- Use Google-style docstrings
- Include Args, Returns, and Raises sections where applicable
- Example:

```python
def install_package(package_name: str, version: Optional[str] = None) -> bool:
    """Install a package using the package manager.

    Args:
        package_name: Name of the package to install
        version: Specific version to install (optional)

    Returns:
        True if installation succeeded, False otherwise

    Raises:
        PackageNotFoundError: If package doesn't exist
        InstallationError: If installation fails
    """
    pass
```

### Naming Conventions

- Functions and variables: `snake_case`
- Classes: `PascalCase`
- Constants: `UPPER_CASE`
- Private members: `_leading_underscore`

## Pre-commit Workflow

Before committing code, run these checks:

1. Format code:

   ```bash
   ruff format .
   black .
   ```

2. Fix linting issues:

   ```bash
   ruff check --fix .
   ```

3. Run type checking:

   ```bash
   mypy .
   ```

4. Run tests with coverage:

   ```bash
   pytest --cov=. --cov-report=term-missing
   ```

5. Security scan:

   ```bash
   bandit -r .
   ```

### Git hooks and the local gate

Install the hooks once per clone (every worktree uses them):

```bash
bash scripts/install-hooks.sh
```

This writes small shims into the clone's shared hooks directory
(`git rev-parse --git-common-dir`/hooks). Each shim runs the checked-out
worktree's `.githooks/<hook>` and refuses the commit or push when that branch has
no such hook (a branch cut before the hooks existed: merge main into it).
Do not run `pre-commit install` (it would replace the shim).
`bash scripts/check-hooks.sh` verifies the wiring.

`core.hooksPath` makes git run hooks from that directory INSTEAD of the shared
one, so both scripts refuse it, with one exception: a chaining hooks directory
(typically a global one, `git config --global core.hooksPath ~/.config/git/hooks`)
whose `pre-commit`, `commit-msg` and `pre-push` each end by running
`"$(git rev-parse --git-common-dir)/hooks/<name>"` with the same arguments (and,
for `pre-push`, the same stdin; `pre-commit` and `commit-msg` get none) and exit
non-zero whenever that hook fails and zero when it passes (git only tells zero
from non-zero, so mapping one failing status to another is fine; `exec` or
`exit $?` are the simple ways). For example:

```sh
#!/bin/sh
# ... your own global checks ...
repo_hooks="$(git rev-parse --git-common-dir)/hooks"
[ -x "$repo_hooks/commit-msg" ] && exec "$repo_hooks/commit-msg" "$@"
exit 0
```

The scripts do not read the hook text to decide this. They PROBE it: in a
throwaway repository (with a linked worktree, so the common dir differs from the
worktree's git dir) they place a sentinel hook in the shared hooks directory and
run each of your hooks there, every hook from both the main worktree and the linked one (so a hook that hands off only in a linked worktree, or only in the main clone, is refused), once with the sentinel passing and once per
failing exit status (1, 2, 3, 126, 127, 128, 130, 143 and 255); `pre-push` is run as a push to a
remote named `origin` with two multi-ref inputs, one creating refs and naming no
`main` branch at all, one updating three existing refs. `commit-msg` is run with git's own message path, in both forms git uses: the relative `.git/COMMIT_EDITMSG` from the main worktree and the absolute `<git-dir>/COMMIT_EDITMSG` (from `git rev-parse --git-path COMMIT_EDITMSG`) from the linked worktree, so a hook that conditions on that path is probed the way a real commit runs it. Your directory is
accepted only if every hook ran the sentinel with git's arguments, its exact
input (byte for byte; an empty stdin for `pre-commit` and `commit-msg`, as in
git) and the working directory git uses (the worktree root; a hook that `cd`s
elsewhere before handing off is refused, one that changes directory and returns
is fine), and exited non-zero on every failure and zero on a pass; otherwise both
scripts fail, name the hook and the reason, and change nothing. The probe tests that representative set of failing statuses, not every status from 1 to 255, so a hook that passes some other specific status through as 0 is not caught. The probe is behavioral, so it also cannot detect a global hook that skips
delegation conditionally on the environment, on repository content (an env
var, the staged files) or on arguments and refs the probe does not use (another
remote name, a branch name); such a hook is your responsibility. A relative
`core.hooksPath` is always refused (it names a different directory in each
worktree). Note that the
probe RUNS your global hooks, just as git does on every commit; keep them free
of side effects outside the repository they run in. Each probe run is limited to
`HOOKS_PROBE_TIMEOUT` seconds (default 60, at most 3600); a hook that runs longer is stopped
and the directory is refused. The scripts never change
your global configuration. Other tools' post-* githooks (`post-commit`,
`post-merge`, `post-checkout`) coexist with this setup, in the shared hooks
directory or a global one, because the installer owns only `pre-commit`,
`commit-msg` and `pre-push`.

- `pre-commit`: runs the pre-commit framework's pre-commit hooks (gitleaks,
  typos, markdownlint-cli2, actionlint, whitespace, check-chars). Warns and
  skips the framework when `pre-commit` is not installed, but still runs the
  local grammar check below. `markdownlint-cli2` checks Markdown structure
  (`.markdownlint-cli2.jsonc`, line length MD013 off) on `.md`, `.MD` and
  `.markdown` files, excluding generated or vendored directories at the
  repository root; the framework also runs it in the gate and CI.
- Local grammar check (in `.githooks/pre-commit` only, not in
  `.pre-commit-config.yaml` or CI): on staged Markdown, runs the
  `prose-tooling` LanguageTool client (`bin/prose_check.py --lang en-US
  --server <url> -- <files>`) from `PROSE_TOOLING_DIR` (default
  `~/Developer/prose-tooling`, using its `.venv` Python or
  `PROSE_TOOLING_PYTHON`) on a temporary tree exported from the index, with
  its configs (`.prose-lint.toml`, `.gitignore`) taken from the index too. A
  relative `PROSE_TOOLING_DIR` or `PROSE_TOOLING_PYTHON` resolves against the
  repository root. A missing default checkout prints a skip notice.
  Blocking findings (exit 1) stop the commit; warn-level findings print but
  do not block. These also block: a set-but-wrong override, an unsafe staged
  path (newline, carriage return or backslash), a staged config that is not a
  regular file, a failure to list the staged files, and a client error (exit
  2: the server is unreachable or cannot start, or `PROSE_LINT_BACKEND` is
  invalid). Only a local server is accepted: `PROSE_LINT_SERVER` (default
  `http://localhost:8081`) must be an http(s) URL for `localhost`,
  `127.0.0.1` or `::1`, and every `*_proxy` variable (in any case) is cleared
  for that call.
- `commit-msg`: runs the conventional-commit check. Same warn-and-skip fallback.
- `pre-push`: requires every commit being pushed to be signed (only commits not
  already on the remote are checked), then runs the local gate. There is no
  skip switch; `PUSH_GATE` accepts only empty or `full`.

The gate runs the static checks of `.github/workflows/ci.yml`: ruff check and
format, pre-commit (including typos, markdownlint-cli2, check-chars and
actionlint), bandit, pip-audit, zizmor, mypy and CI lock freshness. It does NOT
run the tests or build the documentation site: CI does both on every pull request,
and `nox -s tests docs` does them locally. The steps run concurrently and print in
a fixed order. Run it by hand with:

```bash
bash scripts/pre-push-gate.sh
```

With uv installed it needs nothing else; tools run from the same hash locks CI
installs (`.github/ci-requirements/`). Without uv, tools found on `PATH` are used
and a missing tool is skipped with a loud `WARN` line. When a static check
changes, change `noxfile.py` and the gate together.
`bash scripts/check-hooks.sh` verifies the wiring.

### Updating CI tool pins

Every `pip install` in `.github/workflows/` installs a hash lock with
`--require-hashes`. Each install surface has an input
`.github/ci-requirements/<name>.in` (exact tool pins, plus `-r` includes of the
project requirements files) and a generated lock `<name>.lock`. Every lock is
resolved from scratch (no preferences from the old lock) with
`--exclude-newer <EXCLUDE_NEWER>`, a fixed RFC 3339 timestamp set at the top of
`scripts/check-ci-locks-fresh.sh` (the only place it lives). uv ignores every
file uploaded after it, so the resolution is reproducible. To change a pin:

1. Edit the `.in` (or the included project `requirements.txt`), and/or advance
   `EXCLUDE_NEWER` (to a moment in the past) to pick up newer releases, which
   is also how transitive dependencies move.
2. Re-compile every lock with the recipe CI checks:

   ```bash
   bash scripts/check-ci-locks-fresh.sh --write
   ```

3. Commit the `.in`, the script (if the timestamp moved) and the `.lock` files
   together. Never edit a `.lock` by hand.

`bash scripts/check-ci-locks-fresh.sh` (run by `nox -s locks` in the Lint job,
and by the local gate) fails when a lock no longer matches a fresh resolution of its `.in`, and
refuses to run with a uv other than the pinned one. It resolves with
`--prerelease disallow`, so a requirement that only a release newer than
`EXCLUDE_NEWER` satisfies fails to resolve (advance `EXCLUDE_NEWER`) instead of
silently locking a pre-release. Pre-release pins are not allowed in CI locks;
pin a stable release instead.

`nox.in` pins only nox, which CI installs on the runner itself; `typecheck.in`
includes it so mypy can check `noxfile.py`. pre-commit is pinned in
`precommit.in`, zizmor in `security.in`, and the site generator in `docs.in`.
Mermaid, which the site loads in the browser, is pinned in `zensical.toml`.

The Lint job's ruff comes from `lint.in`, while the test legs get the ruff that
`test.lock` resolves, which comes from `update-catalog-fetcher/requirements-dev.txt`
(included by `test.in`). A ruff bump there (or an `EXCLUDE_NEWER` advance that
moves the resolved ruff) needs the matching `ruff==` bump in `lint.in`. The
script fails when `lint.in`'s ruff differs from the one `test.lock` resolves.
It does not check the root `requirements-dev.txt`'s ruff floor.

Dependabot does not update these locks (see the comment in
`.github/dependabot.yml`). The uv that runs the check is itself hash-pinned in
`.github/ci-tools/lock-tools.lock`; regenerate it with the command in its header.

## Running the Package Manager TUI

```bash
cd packagemanager-tui
python packagemanager_tui.py
```

## Project Structure

```text
python/
├── packagemanager-tui/          # TUI application
│   ├── packagemanager_tui.py    # Main application
│   └── requirements.txt          # App-specific dependencies
├── tests/                        # Test files
├── requirements-dev.txt          # Development dependencies
├── pyproject.toml                # Project metadata and tool config (incl. Ruff)
├── sonar-project.properties      # SonarQube configuration
└── DEVELOPMENT.md                # This file

```

## Continuous Integration

All CI pipelines should run:

1. Ruff linting and formatting checks
2. mypy type checking
3. pytest with coverage reporting
4. Bandit security scanning
5. SonarQube analysis (if configured)

## Troubleshooting

### Import errors

Make sure your virtual environment is activated and dependencies are installed.

### Type checking failures

Ensure all third-party dependencies have type stubs installed (packages starting with `types-`).

### Coverage too low

Run `pytest --cov=. --cov-report=html` to generate an HTML coverage report and identify untested code.

## Additional Resources

- [Ruff Documentation](https://docs.astral.sh/ruff/)
- [pytest Documentation](https://docs.pytest.org/)
- [mypy Documentation](https://mypy.readthedocs.io/)
- [Textual Documentation](https://textual.textualize.io/)
- [PEP 8 Style Guide](https://peps.python.org/pep-0008/)

## Character policy (emoji and invisible characters)

`python3 scripts/check_chars.py` (CI job `Characters`, pre-commit hook `check-chars`,
and the commit-msg stage) fails on emoji, U+FE0F, zero-width characters, a mid-file
BOM, the no-break space, bidi controls, and literal check/ballot glyphs in any
tracked file. Typographic quotes and dashes are rejected in code and config but
allowed in Markdown prose. Console check/cross marks go through
`packagemanager-tui/glyphs.py` (`status_mark`), which returns ASCII words unless
stdout is a TTY and `NO_GLYPHS` is unset. The only allowlist is `exclude = [...]`
in `.emoji-allow.toml` (vendored files and test fixtures; a reviewed change);
a pattern that matches everything (`*`, `**`, `**/*`) or an absolute one is a
config error, and a leading `./` is ignored.

The bidi set also includes U+200E, U+200F and U+061C (direction marks). They go
beyond the ranges listed in #57 because they are the same class of invisible
direction control. Files must be valid UTF-8 (or UTF-16 with a BOM, or BOM-less
mostly-ASCII UTF-16, which is detected and decoded); an invalid byte is reported
as `U+FFFD [invalid-utf8]` at its location. In `--message` mode (commit-msg) git's
comment lines and the `git commit -v` diff below the scissors line are ignored,
since git discards them.
Regenerate the vendored ranges with `scripts/gen_emoji_ranges.py` (see its docstring).
