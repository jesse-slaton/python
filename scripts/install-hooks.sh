#!/usr/bin/env bash
# Install the repo's git hooks.
#
# Writes a small shim for each hook into the repository's SHARED hooks
# directory ($(git rev-parse --git-common-dir)/hooks), which every linked
# worktree uses. Each shim runs the checked-out worktree's .githooks/<hook>,
# and FAILS CLOSED when that worktree's branch has no such hook (a branch cut
# before the hooks existed), so no worktree can silently commit or push
# without the local checks. core.hooksPath would make git skip the shared
# directory, so it must be unset, with one exception: a directory (typically
# a global hooks directory) that a behavioral probe proves hands every one of
# these hooks on to the shared directory (see scripts/lib-hookspath.sh). Run
# from anywhere inside the repo.

set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

HOOKS="pre-commit commit-msg pre-push"
MARKER="# installed by scripts/install-hooks.sh"

# Every check runs BEFORE anything changes, so a refusal leaves the old setup
# exactly as it was.
#
# core.hooksPath must be unset in every scope that applies to any worktree
# (system, global, local, and each linked worktree's own config), except for a
# value naming a directory the probe proves delegates every hook to the shared
# directory, and the earlier installer's local `.githooks`, which this run
# migrates away. Anything else would bypass the shared shims.
# shellcheck source=scripts/lib-hookspath.sh
. scripts/lib-hookspath.sh
hookspath_scan || { echo "FAIL: could not read core.hooksPath everywhere; nothing was changed." >&2; exit 1; }
if ! hookspath_vet "$HOOKS" 1; then
    echo "Nothing was changed. Fix the above, then re-run: bash scripts/install-hooks.sh" >&2
    exit 1
fi
legacy="$HP_LEGACY"

hooks_dir="$(git rev-parse --path-format=absolute --git-common-dir)/hooks"

# Refuse to overwrite a hook this installer did not write.
for h in $HOOKS; do
    f="$hooks_dir/$h"
    if [ -e "$f" ] && ! grep -qF "$MARKER" "$f"; then
        echo "FAIL: $f already exists and was not written by this installer; nothing was changed." >&2
        echo "Move anything you still need from it into .githooks/$h, delete it, then re-run this script." >&2
        exit 1
    fi
done

# All checks passed. If anything below fails, put the legacy setting back so
# the clone is never left with no active hooks.
if [ "$legacy" -eq 1 ]; then
    trap 'git config --local core.hooksPath .githooks; echo "install-hooks: failed; restored core.hooksPath=.githooks" >&2' ERR
fi
mkdir -p "$hooks_dir"
# Make only the files git or users execute executable; sourced libraries such
# as scripts/lib-hookspath.sh stay 100644 (so install leaves git status clean).
hook_paths=()
for h in $HOOKS; do
    hook_paths+=(".githooks/$h")
done
chmod +x "${hook_paths[@]}" scripts/install-hooks.sh scripts/check-hooks.sh \
    scripts/check-ci-locks-fresh.sh scripts/pre-push-gate.sh
for h in $HOOKS; do
    cat >"$hooks_dir/$h" <<EOF
#!/usr/bin/env bash
$MARKER
# Runs this worktree's .githooks/$h. Fails closed when the checked-out branch
# has none, so a worktree on an old branch cannot skip the local checks.
top="\$(git rev-parse --show-toplevel)" || exit 1
hook="\$top/.githooks/$h"
if [ ! -x "\$hook" ]; then
    echo "$h: \$hook is missing or not executable: this branch predates the repo hooks." >&2
    echo "$h: merge main into it (git merge origin/main) so the hooks exist, then retry." >&2
    exit 1
fi
exec "\$hook" "\$@"
EOF
    chmod +x "$hooks_dir/$h"
done

if [ "$legacy" -eq 1 ]; then
    git config --local --unset core.hooksPath
    echo "Removed the old core.hooksPath=.githooks setting (replaced by the shims)."
fi
# The probe above already printed its "accepted" note; do not repeat it.
HP_QUIET_ACCEPT=1 bash scripts/check-hooks.sh
trap - ERR
