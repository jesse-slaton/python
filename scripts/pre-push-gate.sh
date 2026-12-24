#!/usr/bin/env bash
#
# pre-push-gate.sh -- static checks before a push. It runs NO tests: CI runs
# them on every pull request, and `nox -s tests` runs them locally.
#
# Steps (all run concurrently, their output printed in this order; the gate
# exits non-zero if any failed):
#   1. ruff check          -- lint (ruff version from .github/ci-requirements/lint.lock)
#   2. ruff format --check -- formatting
#   3. pre-commit          -- pre-commit run --all-files (gitleaks, typos, markdownlint-cli2, check-chars, ...)
#   4. bandit              -- same args as CI (-c pyproject.toml -r . -ll)
#   5. pip-audit           -- all four requirements files, then every CI hash
#                             lock (--disable-pip: exactly the pinned versions),
#                             as CI does
#   6. zizmor              -- the whole repository; any finding fails, as CI does
#   7. mypy                -- `mypy .`; any error fails, as CI does
#   8. actionlint          -- .github/workflows (only when installed)
#   9. CI lock freshness   -- scripts/check-ci-locks-fresh.sh, run with the
#                             hash-pinned uv from .github/ci-tools/lock-tools.lock
#
# CI runs these checks through noxfile.py; change both together.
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

LOCKS=".github/ci-requirements"
LINT_LOCK="$LOCKS/lint.lock"
TYPECHECK_LOCK="$LOCKS/typecheck.lock"
PRECOMMIT_LOCK="$LOCKS/precommit.lock"
SECURITY_LOCK="$LOCKS/security.lock"
LOCK_TOOLS=".github/ci-tools/lock-tools.lock"
PY=3.12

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

TMP="$(mktemp -d)"
# Tools put their own temporary files here too, so an interrupted gate leaves
# nothing behind (pip-audit alone builds a virtual environment per audit).
export TMPDIR="$TMP"
names=()
titles=()
pids=()

# cleanup
#   Stop every step still running, then delete the temporary files. Runs on any
#   exit: background jobs ignore SIGINT and do not notice a closed output pipe.
# Arguments: none.
# Globals set: none (reads pids and TMP).
# Exit: keeps the script's exit status.
cleanup() {
    local rc=$? p tries
    trap '' INT TERM HUP PIPE
    for p in ${pids[@]+"${pids[@]}"}; do
        if [ -n "$p" ]; then kill -- "-$p" 2>/dev/null || true; fi
    done
    # Wait up to 5 seconds, then force it: no tool may still write to the folder
    # when it is deleted.
    for p in ${pids[@]+"${pids[@]}"}; do
        tries=50
        while [ -n "$p" ] && [ "$tries" -gt 0 ] && kill -0 -- "-$p" 2>/dev/null; do
            sleep 0.1
            tries=$((tries - 1))
        done
        # Bounded too: a dead process that nothing reaps still answers kill.
        tries=20
        while [ -n "$p" ] && [ "$tries" -gt 0 ] && kill -9 -- "-$p" 2>/dev/null; do
            sleep 0.1
            tries=$((tries - 1))
        done
    done
    rm -rf "$TMP"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 141' PIPE
trap 'exit 143' TERM

# start_step NAME TITLE COMMAND...
#   Start COMMAND in the background with its output buffered; report_steps
#   prints it and records the outcome.
# Arguments: $1 - step name; $2 - heading text; $3... - command and arguments.
# Globals set: appends to names, titles and pids.
# Returns: 0.
start_step() {
    local i="${#names[@]}"
    names+=("$1")
    titles+=("$2")
    shift 2
    # Job control gives each step its own process group, so the trap can stop
    # the tools a step started and not only its wrapper shell.
    set -m
    "$@" >"$TMP/$i.log" 2>&1 </dev/null &
    pids+=("$!")
    set +m
}

# skip_step NAME TITLE REASON
#   Record a step that cannot run; report_steps prints a loud WARN for it.
# Arguments: $1 - step name; $2 - heading text; $3 - why it could not run.
# Globals set: appends to names, titles, pids (empty) and skipped.
# Returns: 0.
skip_step() {
    echo "WARN: SKIP $1 -- $3 (this step did NOT run; install uv or the tool)" \
        >"$TMP/${#names[@]}.log"
    names+=("$1")
    titles+=("$2")
    pids+=("")
    skipped+=("$1")
}

# report_steps
#   Wait for each step in start order, print its heading and output, then OK or
#   FAIL.
# Arguments: none.
# Globals set: appends to failed for each step that exited non-zero.
# Returns: 0.
report_steps() {
    local i rc
    for ((i = 0; i < ${#names[@]}; i++)); do
        rc=0
        # The heading comes first, so a step that hangs is the last one named.
        echo ""
        echo "=== ${titles[i]} ==="
        if [ -n "${pids[i]}" ]; then wait "${pids[i]}" || rc=$?; fi
        cat "$TMP/$i.log"
        if [ -z "${pids[i]}" ]; then continue; fi
        if [ "$rc" -eq 0 ]; then
            echo "OK"
        else
            echo "FAIL: ${names[i]} (exit $rc)"
            failed+=("${names[i]} (exit $rc)")
        fi
    done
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
PRECOMMIT="$(pin pre-commit "$PRECOMMIT_LOCK")"
BANDIT="$(pin bandit "$SECURITY_LOCK")"
PIPAUDIT="$(pin pip-audit "$SECURITY_LOCK")"
ZIZMOR="$(pin zizmor "$SECURITY_LOCK")"
MYPY="$(pin mypy "$TYPECHECK_LOCK")"

# step NAME TITLE BIN LOCK CMD...
#   Start CMD through tool_run, or record a skip when BIN is unavailable.
# Arguments: $1 - step name; $2 - heading; $3 - tool binary; $4 - lock file
#   path; $5... - the command and its arguments.
# Globals set: via start_step or skip_step.
# Returns: 0.
step() {
    local name="$1" title="$2" bin="$3" lock="$4"
    shift 4
    if available "$bin"; then
        start_step "$name" "$title" tool_run "$bin" "$lock" "$@"
    else skip_step "$name" "$title" "neither uv nor $bin on PATH"; fi
}

step "ruff check" "ruff check ($RUFF)" ruff "$LINT_LOCK" ruff check .
step "ruff format" "ruff format --check" ruff "$LINT_LOCK" ruff format --check .
step "pre-commit" "pre-commit run --all-files ($PRECOMMIT)" pre-commit "$PRECOMMIT_LOCK" \
    pre-commit run --all-files
# -x adds .venv and .nox, which bandit's exclude_dirs does not cover.
step "bandit" "bandit ($BANDIT)" bandit "$SECURITY_LOCK" \
    bandit -c pyproject.toml -r . -ll -x ./.venv,./.nox

# pip-audit builds a throwaway venv per requirements file. A uv-MANAGED CPython
# on macOS cannot do that (the copied interpreter aborts: dyld cannot find
# libpython, so ensurepip dies with SIGABRT), so prefer a system interpreter
# >= 3.12 (e.g. Homebrew) and fall back to uv's managed 3.12 (fine on Linux).
# Only the audit uses this; resolution of these pins does not depend on 3.12.
# audit_one PYTHON ARGS...
#   Run `pip-audit ARGS...` via uv on PYTHON, or from PATH when uv is absent.
# Arguments: $1 - interpreter for uv; $2... - pip-audit arguments.
# Globals set: none (reads SECURITY_LOCK).
# Returns: pip-audit's exit status.
audit_one() {
    local audit_py="$1"
    shift
    if have uv; then
        uv run --no-project --python "$audit_py" --with-requirements "$SECURITY_LOCK" -- pip-audit "$@"
    else
        pip-audit "$@"
    fi
}

# audit_all
#   pip-audit the four project requirements files, then every CI hash lock as
#   pinned (--disable-pip --require-hashes). The audits run concurrently and
#   print in that order; every one runs even after one fails.
# Arguments: none.
# Globals set: none (reads PY, TMP, LOCKS, LOCK_TOOLS).
# Returns: 0 when every audit passed; otherwise the exit status of the last
#   audit (in print order) that failed.
audit_all() {
    local req i rc=0 status audit_py labels=() jobs=()
    audit_py="$PY"
    if have uv; then
        audit_py="$(uv python find --python-preference only-system ">=${PY}" 2>/dev/null)" || audit_py="$PY"
    fi
    for req in requirements-dev.txt \
        packagemanager-tui/requirements.txt \
        update-catalog-fetcher/requirements.txt \
        update-catalog-fetcher/requirements-dev.txt; do
        audit_one "$audit_py" -r "$req" >"$TMP/audit.${#jobs[@]}" 2>&1 &
        labels+=("$req")
        jobs+=("$!")
    done
    # The CI locks: audited as pinned (no resolution, no venv), as CI does.
    for req in "$LOCKS"/*.lock "$LOCK_TOOLS"; do
        audit_one "$audit_py" --disable-pip --require-hashes -r "$req" >"$TMP/audit.${#jobs[@]}" 2>&1 &
        labels+=("$req (locked versions)")
        jobs+=("$!")
    done
    for ((i = 0; i < ${#jobs[@]}; i++)); do
        status=0
        wait "${jobs[i]}" || status=$?
        echo "--- pip-audit ${labels[i]}"
        cat "$TMP/audit.$i"
        if [ "$status" -ne 0 ]; then rc="$status"; fi
    done
    return "$rc"
}
if available pip-audit; then
    start_step "pip-audit" "pip-audit ($PIPAUDIT)" audit_all
else skip_step "pip-audit" "pip-audit ($PIPAUDIT)" "neither uv nor pip-audit on PATH"; fi

step "zizmor" "zizmor ($ZIZMOR)" zizmor "$SECURITY_LOCK" zizmor .
step "mypy" "mypy ($MYPY)" mypy "$TYPECHECK_LOCK" mypy .

if have actionlint; then
    start_step "actionlint" "actionlint" actionlint
else skip_step "actionlint" "actionlint" "actionlint not installed (pre-commit also runs it)"; fi

# Runs with the hash-pinned uv CI uses: inside the uv run env, `uv` on PATH is
# that pinned copy. `uv run` also exports UV=<outer uv>; it is unset so nothing
# downstream can pick the outer resolver, and the script itself refuses any uv
# whose version differs from the lock-tools.lock pin.
if have uv; then
    start_step "CI lock freshness" "CI lock freshness" \
        uvlock "$LOCK_TOOLS" env -u UV bash scripts/check-ci-locks-fresh.sh
else skip_step "CI lock freshness" "CI lock freshness" "uv not installed"; fi

report_steps
pids=() # all finished: nothing left for cleanup to stop

echo ""
if [ "${#skipped[@]}" -gt 0 ]; then
    echo "WARN: skipped steps: ${skipped[*]}"
fi
if [ "${#failed[@]}" -gt 0 ]; then
    echo "GATE FAILED: ${failed[*]}"
    exit 1
fi
echo "All hard checks passed."
