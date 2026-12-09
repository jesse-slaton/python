#!/usr/bin/env bash
#
# pre-push-gate.sh -- full local gate before push.
#
# Steps (in order, every step runs; the gate exits non-zero if any failed):
#   1. ruff check          -- lint (ruff version from .github/ci-requirements/lint.lock)
#   2. ruff format --check -- formatting
#   3. pre-commit          -- pre-commit run --all-files (gitleaks, typos, ...)
#   4. pytest              -- update-catalog-fetcher suite, as the Test legs run
#                             it; FAILS when 0 tests are collected (pytest exit 5)
#   5. bandit              -- same args as CI (-c pyproject.toml -r . -ll)
#   6. pip-audit           -- all four requirements files, then every CI hash
#                             lock (--disable-pip: exactly the pinned versions),
#                             as CI does
#   7. zizmor              -- .github/workflows; any finding fails, as CI does
#   8. mypy ratchet        -- error count must not exceed MYPY_BASELINE, which is
#                             READ from ci.yml so there is ONE number; a missing
#                             mypy summary line fails closed
#   9. actionlint          -- .github/workflows (only when installed)
#  10. CI lock freshness   -- scripts/check-ci-locks-fresh.sh, run with the
#                             hash-pinned uv from .github/ci-tools/lock-tools.lock
#
# This script mirrors .github/workflows/ci.yml; change both together.
#
# Tool strategy: with uv installed every tool runs through
# `uv run --no-project --python 3.12 --with-requirements <lock>`, where <lock>
# is the same hash lock under .github/ci-requirements/ that CI installs (the
# single source of truth for tool pins), so a fresh clone needs only uv. Without uv a tool found on PATH is
# used instead. A tool unavailable both ways is SKIPPED with a loud WARN line;
# a tool that runs and fails fails the gate. A skip is never a silent pass.
#
# Exit 0 = every step passed or was skipped with a WARN; non-zero = a failure.

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

CI_YML=".github/workflows/ci.yml"
LOCKS=".github/ci-requirements"
LINT_LOCK="$LOCKS/lint.lock"
TYPECHECK_LOCK="$LOCKS/typecheck.lock"
TEST_LOCK="$LOCKS/test.lock"
SECURITY_LOCK="$LOCKS/security.lock"
LOCK_TOOLS=".github/ci-tools/lock-tools.lock"
PY=3.12
# zizmor is not pinned in ci.yml (the action picks its own); pinned here.
ZIZMOR_VERSION="1.32.0"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# Keep tool caches/artifacts out of the tree where we can.
export PYTHONDONTWRITEBYTECODE=1

failed=()
skipped=()

# have CMD
#   Test whether CMD is on PATH.
# Arguments: $1 - command name.
# Globals set: none.
# Returns: 0 when found; non-zero otherwise.
have() { command -v "$1" >/dev/null 2>&1; }

# pin NAME LOCK
#   Read the exact pin of package NAME from hash lock LOCK, so a tool never
#   runs unpinned.
# Arguments: $1 - package name; $2 - lock file path.
# Globals set: none. Prints "NAME==x.y.z" on stdout (no newline).
# Exit: exits the whole script with 1 (and a FAIL line on stderr) when the
#   pin cannot be read; returns 0 otherwise.
pin() {
    local line
    line="$(grep -oE "^${1}==[0-9][0-9A-Za-z.]*" "$2" | head -n1)" || true
    if [ -z "$line" ]; then
        echo "FAIL: cannot read the ${1} pin from $2" >&2
        exit 1
    fi
    printf '%s' "$line"
}

# step_ok
#   Print the OK line for a step that passed.
# Arguments: none. Globals set: none.
# Returns: 0.
step_ok() { echo "OK"; }

# step_fail LABEL
#   Print a FAIL line and record the step as failed.
# Arguments: $1 - step label (may include the exit code).
# Globals set: appends LABEL to failed.
# Returns: 0.
step_fail() { echo "FAIL: $1"; failed+=("$1"); }

# step_skip NAME REASON
#   Print a loud WARN line and record the step as skipped (it did not run).
# Arguments: $1 - step name; $2 - why it could not run.
# Globals set: appends NAME to skipped.
# Returns: 0.
step_skip() {
    echo "WARN: SKIP $1 -- $2 (this step did NOT run; install uv or the tool)"
    skipped+=("$1")
}

# run_step NAME COMMAND...
#   Run COMMAND and record its outcome; never aborts the gate.
# Arguments: $1 - step name; $2... - the command and its arguments.
# Globals set: via step_fail, appends to failed when COMMAND fails.
# Returns: 0 (the outcome is recorded, not returned).
run_step() {
    local name="$1"
    shift
    if "$@"; then step_ok; else step_fail "$name (exit $?)"; fi
}

# uvrun SPECS CMD...
#   Run CMD via `uv run --no-project --python $PY --with <spec>... -- CMD...`.
# Arguments: $1 - space-separated requirement specs, each passed as --with;
#   $2... - the command and its arguments.
# Globals set: none (reads PY).
# Returns: the exit status of uv run (that of CMD, or uv's own on failure).
uvrun() {
    local specs="$1" args=() s
    shift
    for s in $specs; do args+=(--with "$s"); done
    uv run --no-project --python "$PY" "${args[@]}" -- "$@"
}

# uvlock LOCK CMD...
#   Run CMD via `uv run --no-project --python $PY --with-requirements LOCK -- CMD...`,
#   i.e. with exactly the tools pinned in hash lock LOCK.
# Arguments: $1 - lock file path; $2... - the command and its arguments.
# Globals set: none (reads PY).
# Returns: the exit status of uv run (that of CMD, or uv's own on failure).
uvlock() {
    local lock="$1"
    shift
    uv run --no-project --python "$PY" --with-requirements "$lock" -- "$@"
}

# tool_run BIN LOCK CMD...
#   Run CMD via uv with hash lock LOCK when uv is installed, else directly when
#   BIN is on PATH.
# Arguments: $1 - the tool's binary name; $2 - lock file path; $3... - the
#   command and its arguments.
# Globals set: none.
# Returns: CMD's exit status; 127 (printing nothing) only when the tool is
#   unavailable both ways.
tool_run() {
    local bin="$1" lock="$2"
    shift 2
    if have uv; then
        uvlock "$lock" "$@"
    elif have "$bin"; then
        "$@"
    else
        return 127
    fi
}

# available TOOL
#   Test whether TOOL can run, via uv or from PATH.
# Arguments: $1 - the tool's binary name.
# Globals set: none.
# Returns: 0 when uv or TOOL is on PATH; non-zero otherwise.
available() { have uv || have "$1"; }

RUFF="$(pin ruff "$LINT_LOCK")"
BANDIT="$(pin bandit "$SECURITY_LOCK")"
PIPAUDIT="$(pin pip-audit "$SECURITY_LOCK")"
MYPY="$(pin mypy "$TYPECHECK_LOCK")"

echo "=== ruff check ($RUFF) ==="
if available ruff; then
    run_step "ruff check" tool_run ruff "$LINT_LOCK" ruff check .
else step_skip "ruff check" "neither uv nor ruff on PATH"; fi

echo ""
echo "=== ruff format --check ==="
if available ruff; then
    run_step "ruff format" tool_run ruff "$LINT_LOCK" ruff format --check .
else step_skip "ruff format" "neither uv nor ruff on PATH"; fi

echo ""
echo "=== pre-commit run --all-files ==="
if have pre-commit; then
    run_step "pre-commit" pre-commit run --all-files
elif have uv; then
    run_step "pre-commit" uvrun "pre-commit" pre-commit run --all-files
else step_skip "pre-commit" "neither pre-commit nor uv installed"; fi

echo ""
echo "=== pytest (update-catalog-fetcher) ==="
# pytest exits 5 when it collects no tests; that must fail the gate, as in CI.
# fetcher_tests
#   Run the update-catalog-fetcher pytest suite as the CI Test legs do (in a
#   subshell, from update-catalog-fetcher/).
# Arguments: none.
# Globals set: none.
# Returns: pytest's exit status (5 when no tests are collected); 127 when
#   neither uv nor a python3 with pytest is available.
fetcher_tests() {
    (
        cd update-catalog-fetcher
        if have uv; then
            uv run --no-project --python "$PY" --with-requirements "../$TEST_LOCK" -- python -m pytest
        elif have python3 && python3 -c 'import pytest' 2>/dev/null; then
            python3 -m pytest
        else
            exit 127
        fi
    )
}
if have uv || { have python3 && python3 -c 'import pytest' 2>/dev/null; }; then
    run_step "pytest" fetcher_tests
else step_skip "pytest" "neither uv nor a python3 with pytest installed"; fi

echo ""
echo "=== bandit ($BANDIT) ==="
# -x adds .venv, which bandit's exclude_dirs does not cover (CI has no .venv).
if available bandit; then
    run_step "bandit" tool_run bandit "$SECURITY_LOCK" bandit -c pyproject.toml -r . -ll -x ./.venv
else step_skip "bandit" "neither uv nor bandit on PATH"; fi

echo ""
echo "=== pip-audit ($PIPAUDIT) ==="
# pip-audit builds a throwaway venv per requirements file. A uv-MANAGED CPython
# on macOS cannot do that (the copied interpreter aborts: dyld cannot find
# libpython, so ensurepip dies with SIGABRT), so prefer a system interpreter
# >= 3.12 (e.g. Homebrew) and fall back to uv's managed 3.12 (fine on Linux).
# Only the audit uses this; resolution of these pins does not depend on 3.12.
# audit_all
#   pip-audit the four project requirements files, then every CI hash lock as
#   pinned (--disable-pip --require-hashes). Every audit runs even after one
#   fails.
# Arguments: none.
# Globals set: none (reads PY, SECURITY_LOCK, LOCKS, LOCK_TOOLS).
# Returns: 0 when every audit passed; otherwise the exit status of the last
#   audit that failed.
audit_all() {
    local req rc=0 audit_py
    audit_py="$PY"
    if have uv; then
        audit_py="$(uv python find --python-preference only-system ">=${PY}" 2>/dev/null)" || audit_py="$PY"
    fi
    for req in requirements-dev.txt \
        packagemanager-tui/requirements.txt \
        update-catalog-fetcher/requirements.txt \
        update-catalog-fetcher/requirements-dev.txt; do
        echo "--- pip-audit ${req}"
        if have uv; then
            uv run --no-project --python "$audit_py" --with-requirements "$SECURITY_LOCK" -- pip-audit -r "$req" || rc=$?
        else
            pip-audit -r "$req" || rc=$?
        fi
    done
    # The CI locks: audited as pinned (no resolution, no venv), as ci.yml does.
    for req in "$LOCKS"/*.lock "$LOCK_TOOLS"; do
        echo "--- pip-audit ${req} (locked versions)"
        if have uv; then
            uv run --no-project --python "$audit_py" --with-requirements "$SECURITY_LOCK" -- pip-audit --disable-pip --require-hashes -r "$req" || rc=$?
        else
            pip-audit --disable-pip --require-hashes -r "$req" || rc=$?
        fi
    done
    return "$rc"
}
if available pip-audit; then
    run_step "pip-audit" audit_all
else step_skip "pip-audit" "neither uv nor pip-audit on PATH"; fi

echo ""
echo "=== zizmor ($ZIZMOR_VERSION) ==="
if have uvx; then
    run_step "zizmor" uvx --python "$PY" "zizmor==${ZIZMOR_VERSION}" .github/workflows
elif have zizmor; then
    run_step "zizmor" zizmor .github/workflows
else step_skip "zizmor" "neither uvx nor zizmor on PATH"; fi

echo ""
echo "=== mypy ratchet ($MYPY) ==="
# mypy_ratchet
#   Run mypy and compare its error count with MYPY_BASELINE read from ci.yml.
#   mypy's own exit code is ignored; the count decides.
# Arguments: none.
# Globals set: none (reads CI_YML, TMP; writes $TMP/mypy.log).
# Returns: 0 when the count is at or below the baseline; 1 when it is above,
#   the baseline cannot be read, or mypy printed no result summary.
mypy_ratchet() {
    local baseline log="$TMP/mypy.log" count
    baseline="$(grep -oE 'MYPY_BASELINE: "[0-9]+"' "$CI_YML" | head -n1 | grep -oE '[0-9]+')" || true
    if [ -z "$baseline" ]; then
        echo "cannot read MYPY_BASELINE from $CI_YML"
        return 1
    fi
    # Judged by the count below, not mypy's exit code.
    mypy_cmd >"$log" 2>&1 || true
    cat "$log"
    # A crash or config error prints no summary line; never read that as 0 errors.
    if ! grep -qE '^(Found [0-9]+ errors? in|Success: no issues found)' "$log"; then
        echo "mypy did not produce a result summary"
        return 1
    fi
    count="$(grep -c ': error:' "$log" || true)"
    echo "mypy errors: ${count} (baseline ${baseline})"
    if [ "$count" -gt "$baseline" ]; then
        echo "mypy errors rose from ${baseline} to ${count}"
        return 1
    fi
}
# mypy_cmd
#   Run `mypy .` with the typecheck lock via uv, or from PATH when uv is absent.
# Arguments: none.
# Globals set: none (reads TYPECHECK_LOCK).
# Returns: mypy's exit status.
mypy_cmd() {
    if have uv; then
        uvlock "$TYPECHECK_LOCK" mypy .
    else
        mypy .
    fi
}
if available mypy; then
    run_step "mypy ratchet" mypy_ratchet
else step_skip "mypy ratchet" "neither uv nor mypy on PATH"; fi

echo ""
echo "=== actionlint ==="
if have actionlint; then
    run_step "actionlint" actionlint
else step_skip "actionlint" "actionlint not installed (pre-commit also runs it)"; fi

echo ""
echo "=== CI lock freshness ==="
# Runs with the hash-pinned uv CI uses: inside the uv run env, `uv` on PATH is
# that pinned copy. `uv run` also exports UV=<outer uv>; it is unset so nothing
# downstream can pick the outer resolver, and the script itself refuses any uv
# whose version differs from the lock-tools.lock pin.
if have uv; then
    run_step "CI lock freshness" uvlock "$LOCK_TOOLS" env -u UV bash scripts/check-ci-locks-fresh.sh
else step_skip "CI lock freshness" "uv not installed"; fi

echo ""
if [ "${#skipped[@]}" -gt 0 ]; then
    echo "WARN: skipped steps: ${skipped[*]}"
fi
if [ "${#failed[@]}" -gt 0 ]; then
    echo "GATE FAILED: ${failed[*]}"
    exit 1
fi
echo "All hard checks passed."
