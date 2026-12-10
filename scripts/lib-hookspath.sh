# shellcheck shell=bash
# Sourced by scripts/install-hooks.sh and scripts/check-hooks.sh.
#
# The repo's hooks run from shims in the SHARED hooks directory
# ($(git rev-parse --git-common-dir)/hooks). A core.hooksPath makes git look
# somewhere else instead, so it is refused UNLESS a behavioral probe proves the
# directory it names hands every repo hook on to that shared directory (a
# "chaining" global hooks directory). The probe runs the hooks and watches
# what they do; it never trusts their text.

# hookspath_scan
#   Collect every core.hooksPath value that applies to any worktree of this
#   repository (system, global, local, worktree and command scopes). Paths and
#   values are read NUL-delimited (`git worktree list --porcelain -z`,
#   `git config -z`), so a newline in a path cannot truncate it. A worktree
#   whose directory no longer exists is skipped (nothing can commit there;
#   `git worktree prune` removes it).
# Arguments: none. Must run inside the repository.
# Globals set: HP_WT, HP_SCOPE, HP_VALUE (parallel arrays: worktree path,
#   config scope, raw value), one entry per value per worktree.
# Returns: 0 on a complete scan (the arrays may be empty); 1 when any read
#   fails (only "setting absent", git config exit 1, counts as no value), so a
#   read error never looks clean.
hookspath_scan() {
    HP_WT=()
    HP_SCOPE=()
    HP_VALUE=()
    local rec wt rc scope value tmp
    tmp="$(mktemp -d)" || return 1
    if ! git worktree list --porcelain -z >"$tmp/list"; then
        echo "FAIL: cannot list worktrees" >&2
        rm -rf "$tmp"
        return 1
    fi
    while IFS= read -r -d '' rec; do
        case "$rec" in
            "worktree "*) wt="${rec#worktree }" ;;
            *) continue ;;
        esac
        [ -d "$wt" ] || continue
        rc=0
        git -C "$wt" config -z --show-scope --get-all core.hooksPath >"$tmp/cfg" 2>"$tmp/err" || rc=$?
        if [ "$rc" -eq 1 ]; then
            continue
        elif [ "$rc" -ne 0 ]; then
            echo "FAIL: cannot read core.hooksPath for worktree $wt: $(cat "$tmp/err")" >&2
            rm -rf "$tmp"
            return 1
        fi
        while IFS= read -r -d '' scope && IFS= read -r -d '' value; do
            HP_WT+=("$wt")
            HP_SCOPE+=("$scope")
            HP_VALUE+=("$value")
        done <"$tmp/cfg"
    done <"$tmp/list"
    rm -rf "$tmp"
    return 0
}

# hookspath_resolve VALUE
#   Turn a core.hooksPath value into the absolute directory git would use. A
#   leading `~` or `~/` expands to $HOME, as git does. A RELATIVE value is
#   refused: git resolves it against whichever worktree runs the hook, so one
#   value names a different directory per worktree and cannot be probed once.
# Arguments: $1 - the raw config value.
# Globals set: none. Prints the absolute path on stdout.
# Returns: 0 with the path printed; 1 (nothing printed) for a relative or
#   empty value.
hookspath_resolve() {
    local v="$1"
    case "$v" in
        \~) v="$HOME" ;;
        \~/*) v="$HOME/${v#\~/}" ;;
    esac
    case "$v" in
        /*) printf '%s\n' "$v" ;;
        *) return 1 ;;
    esac
}

# hookspath_probe_one DIR HOOK SANDBOX
#   Run DIR/HOOK the way git would, from the throwaway linked worktree
#   SANDBOX/wt whose shared hooks directory holds a sentinel HOOK (written by
#   hookspath_delegates), once with the sentinel passing and once per failing
#   exit status (1 and 3). pre-push is probed with two multi-ref inputs, one
#   naming no main branch at all and one with main as its LAST ref, so a hook
#   that forwards only the first ref, or delegates only for pushes to main, is
#   caught. DIR/HOOK delegates only if, every time, it ran the sentinel with
#   git's arguments (and, for pre-push, every line of git's stdin) unchanged,
#   and its own exit status followed the sentinel's (0 on pass, non-zero on
#   every failure).
# Arguments: $1 - absolute hooks directory; $2 - hook name (pre-commit,
#   commit-msg or pre-push); $3 - sandbox directory.
# Globals set: none. Rewrites SANDBOX/{ran,out,rc,want,log}. Prints the
#   reason for a failure on stderr.
# Returns: 0 when DIR/HOOK delegates; 1 otherwise.
hookspath_probe_one() {
    local dir="$1" h="$2" sb="$3" want_rc got stdin_data commit zero
    local -a args=() inputs=("")
    if [ ! -x "$dir/$h" ]; then
        echo "  $dir/$h is missing or not executable, so git would run no $h hook at all" >&2
        return 1
    fi
    case "$h" in
        commit-msg) args=("$sb/msg") ;;
        pre-push)
            args=(probe-remote "$sb/remote.git")
            commit="$(cat "$sb/commit")"
            zero=0000000000000000000000000000000000000000
            inputs=(
                "refs/heads/probe-a $commit refs/heads/probe-a $zero
refs/tags/probe-b $commit refs/tags/probe-b $zero"
                "refs/heads/probe-c $commit refs/heads/probe-c $zero
refs/heads/main $commit refs/heads/main $zero"
            )
            ;;
    esac
    for stdin_data in "${inputs[@]}"; do
        {
            if [ "${#args[@]}" -gt 0 ]; then printf 'args:%s\n' "${args[@]}"; fi
            if [ -n "$stdin_data" ]; then printf '%s\n' "$stdin_data" | sed 's/^/stdin:/'; fi
        } >"$sb/want"
        # 1 is how the repo hooks (and the pre-commit framework) fail, so a hook
        # that passes on only some non-zero statuses must be caught on 1 too.
        for want_rc in 0 1 3; do
            rm -f "$sb/ran" "$sb/out"
            printf '%s\n' "$want_rc" >"$sb/rc"
            got=0
            (
                cd "$sb/wt" || exit 1
                printf '%s\n' "$stdin_data" | "$dir/$h" ${args[@]+"${args[@]}"}
            ) >"$sb/log" 2>&1 || got=$?
            if [ ! -f "$sb/ran" ]; then
                echo "  $dir/$h did not run the repository's shared $h hook (\$(git rev-parse --git-common-dir)/hooks/$h)" >&2
                return 1
            fi
            if [ "$want_rc" -eq 0 ] && [ "$got" -ne 0 ]; then
                echo "  $dir/$h exited $got although the repository's $h hook passed" >&2
                return 1
            fi
            if [ "$want_rc" -ne 0 ] && [ "$got" -eq 0 ]; then
                echo "  $dir/$h exited 0 although the repository's $h hook failed (it ignores the repo hook's result)" >&2
                return 1
            fi
            if ! cmp -s "$sb/want" "$sb/out"; then
                echo "  $dir/$h ran the repository's $h hook with different arguments or input than git passed" >&2
                return 1
            fi
        done
    done
    return 0
}

# hookspath_delegates DIR HOOKS
#   Behavioral probe: decide whether hooks directory DIR delegates each hook in
#   HOOKS to the repository's shared hooks directory, as a chaining global
#   hooks directory does. Builds a throwaway repository plus a linked worktree
#   of it (so the per-worktree git dir and the common dir differ, and a hook
#   that looks in the wrong one is caught), installs a sentinel for each hook
#   in its shared hooks directory, and runs DIR/<hook> there through
#   hookspath_probe_one. Repository-locating variables (GIT_DIR and friends)
#   are cleared for the probe. This RUNS the hooks in DIR, just as git already
#   does on every commit and push while that core.hooksPath is set.
# Arguments: $1 - absolute hooks directory; $2 - space-separated hook names.
# Globals set: none. Prints the reason for a refusal on stderr.
# Returns: 0 when every hook delegates; 1 when any does not, or when the
#   sandbox cannot be built (fails closed).
hookspath_delegates() {
    local dir="$1" hooks="$2" sb rc=0
    sb="$(mktemp -d)" || return 1
    sb="$(cd "$sb" && pwd -P)" || return 1
    (
        unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY \
            GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_PREFIX GIT_NAMESPACE GIT_CEILING_DIRECTORIES
        # No hook may fire while the sandbox itself is built.
        g=(git -C "$sb/main" -c "core.hooksPath=$sb/nohooks")
        git init -q "$sb/main" || exit 1
        tree="$("${g[@]}" mktree </dev/null)" || exit 1
        commit="$("${g[@]}" -c user.name=probe -c user.email=probe@invalid \
            commit-tree -m probe "$tree")" || exit 1
        printf '%s\n' "$commit" >"$sb/commit"
        "${g[@]}" update-ref refs/heads/main "$commit" || exit 1
        "${g[@]}" worktree add -q --no-checkout --detach "$sb/wt" "$commit" >/dev/null || exit 1
        printf 'probe\n' >"$sb/msg"
        for h in $hooks; do
            cat >"$sb/main/.git/hooks/$h" <<EOF
#!/bin/sh
: >'$sb/ran'
for a in "\$@"; do printf 'args:%s\n' "\$a"; done >'$sb/out'
if [ '$h' = pre-push ]; then
    while IFS= read -r line; do [ -n "\$line" ] && printf 'stdin:%s\n' "\$line"; done >>'$sb/out'
fi
exit "\$(cat '$sb/rc')"
EOF
            chmod +x "$sb/main/.git/hooks/$h"
            hookspath_probe_one "$dir" "$h" "$sb" || exit 1
        done
    ) || rc=1
    rm -rf "$sb"
    return "$rc"
}

# hookspath_vet HOOKS ALLOW_LEGACY
#   Judge every value hookspath_scan found. A value passes when it resolves to
#   an absolute directory that hookspath_delegates proves hands every hook in
#   HOOKS on to the shared hooks directory. With ALLOW_LEGACY=1 the earlier
#   installer's local `.githooks` value is also accepted (install-hooks.sh
#   migrates it away). Each distinct directory is probed once, and a value
#   from a scope shared by all worktrees is reported once.
# Arguments: $1 - space-separated hook names; $2 - 1 to accept the legacy
#   local value, 0 to refuse it.
# Globals read: HP_WT, HP_SCOPE, HP_VALUE (from hookspath_scan).
# Globals set: HP_LEGACY (1 when the legacy value was seen and accepted),
#   HP_BAD (number of refused values). Prints a note per accepted directory on
#   stdout and the reason plus a fix per refused value on stderr.
# Returns: 0 when nothing was refused; 1 otherwise.
hookspath_vet() {
    local hooks="$1" allow_legacy="$2" i j scope value wt key dir seen ok cached errf
    local -a seen_keys=() probed_dirs=() probed_ok=()
    HP_LEGACY=0
    HP_BAD=0
    errf="$(mktemp)" || return 1
    for i in ${HP_WT[@]+"${!HP_WT[@]}"}; do
        scope="${HP_SCOPE[$i]}" value="${HP_VALUE[$i]}" wt="${HP_WT[$i]}"
        if [ "$allow_legacy" = 1 ] && [ "$scope" = local ] && [ "$value" = ".githooks" ]; then
            # shellcheck disable=SC2034 # read by install-hooks.sh
            HP_LEGACY=1
            continue
        fi
        # Shared scopes repeat once per worktree; judge each only once.
        if [ "$scope" = worktree ]; then key="worktree:$wt:$value"; else key="$scope:$value"; fi
        seen=0
        for j in ${seen_keys[@]+"${!seen_keys[@]}"}; do
            if [ "${seen_keys[$j]}" = "$key" ]; then seen=1; fi
        done
        if [ "$seen" -eq 1 ]; then continue; fi
        seen_keys+=("$key")
        ok=0
        : >"$errf"
        if dir="$(hookspath_resolve "$value")"; then
            cached=0
            for j in ${probed_dirs[@]+"${!probed_dirs[@]}"}; do
                if [ "${probed_dirs[$j]}" = "$dir" ]; then
                    cached=1
                    ok="${probed_ok[$j]}"
                fi
            done
            if [ "$cached" -eq 0 ]; then
                if hookspath_delegates "$dir" "$hooks" 2>"$errf"; then ok=1; fi
                probed_dirs+=("$dir")
                probed_ok+=("$ok")
            fi
        else
            echo "  a relative or empty value names a different directory per worktree; only an absolute (or ~/) path can be verified" >"$errf"
        fi
        if [ "$ok" -eq 1 ]; then
            echo "note: core.hooksPath='$value' (scope: $scope) delegates every repo hook to the shared hooks directory; accepted"
            continue
        fi
        HP_BAD=$((HP_BAD + 1))
        echo "FAIL: core.hooksPath='$value' (scope: $scope, worktree $wt) would bypass the shared hook shims:" >&2
        if [ -s "$errf" ]; then
            cat "$errf" >&2
        else
            echo "  (the same directory as a value refused above)" >&2
        fi
        case "$scope" in
            local | global | system | worktree)
                echo "  fix: unset it (git -C '$wt' config --$scope --unset core.hooksPath), or make each of its hooks ($hooks) end by running \"\$(git rev-parse --git-common-dir)/hooks/<name>\" with the same arguments and stdin, exiting with that hook's status" >&2
                ;;
            *)
                echo "  fix: it comes from the '$scope' scope (GIT_CONFIG_* or -c); remove it there" >&2
                ;;
        esac
    done
    rm -f "$errf"
    [ "$HP_BAD" -eq 0 ]
}
