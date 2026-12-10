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

# hookspath_run_bounded LIMIT SANDBOX WORKDIR CMD...
#   Run CMD from WORKDIR with stdin from SANDBOX/stdin and stdout+stderr to
#   SANDBOX/log, for at most LIMIT seconds. CMD runs in its own process group
#   (job control, `set -m`), so on timeout the whole group, including anything
#   CMD started, gets TERM and then KILL. Pure bash, no timeout(1), so it works
#   on stock macOS and Linux. The group id is kept in SANDBOX/pgid while CMD
#   runs, for the cleanup trap in hookspath_delegates.
# Arguments: $1 - whole seconds; $2 - sandbox directory; $3 - directory to run
#   in; $4... - the command.
# Globals set: none. Creates SANDBOX/timedout when the limit was hit.
# Returns: CMD's exit status; 124 when the limit was hit.
hookspath_run_bounded() {
    local limit="$1" sb="$2" workdir="$3" pid watch rc=0
    shift 3
    rm -f "$sb/timedout"
    set -m
    # The brace group's 2>/dev/null only hides what bash itself prints while
    # forking (bash 3.2 can warn "child setpgid ... Operation not permitted"
    # under load); CMD's own output still goes to SANDBOX/log.
    { (cd "$workdir" && exec "$@") <"$sb/stdin" >"$sb/log" 2>&1 & } 2>/dev/null
    pid=$!
    (
        sleep "$limit"
        : >"$sb/timedout"
        kill -TERM -- "-$pid" 2>/dev/null
        sleep 2
        kill -KILL -- "-$pid" 2>/dev/null
    ) </dev/null >/dev/null 2>&1 &
    watch=$!
    set +m
    printf '%s %s\n' "$pid" "$watch" >"$sb/pgid"
    # The redirect drops only bash's job report for a killed CMD ("<pid>
    # Killed: 9 ..."); the caller prints the real reason, and rc is unchanged.
    { wait "$pid" || rc=$?; } 2>/dev/null
    kill -KILL -- "-$watch" 2>/dev/null
    wait "$watch" 2>/dev/null
    rm -f "$sb/pgid"
    if [ -f "$sb/timedout" ]; then return 124; fi
    return "$rc"
}

# hookspath_probe_one DIR HOOK SANDBOX
#   Run DIR/HOOK the way git would, from BOTH the main worktree SANDBOX/main
#   and the throwaway linked worktree SANDBOX/wt (every hook, both contexts, so
#   a hook that hands off only from a linked worktree, or only from the main
#   clone, is refused), whose shared hooks directory holds a sentinel HOOK
#   (written by hookspath_delegates), once with the sentinel passing and once
#   per failing exit status (1, 2, 3, 126, 127, 128, 130, 143 and 255). pre-push is probed, with the remote
#   named origin, using two multi-ref inputs: two new refs and no main branch
#   at all, then three updates of existing refs with main LAST. So a hook that
#   forwards only the first ref, delegates only for main, only for new refs or
#   only for short pushes, or skips origin, is caught. DIR/HOOK delegates only
#   if, every time, it ran the sentinel with git's arguments and git's stdin
#   byte for byte (the ref list for pre-push, an empty stdin for pre-commit
#   and commit-msg, as in real git) unchanged, from the worktree root (the
#   working directory git gives every hook, compared as physical paths), and
#   its own exit status
#   followed the sentinel's (0 on pass, non-zero on every failure). Each run
#   is bounded by HOOKS_PROBE_TIMEOUT seconds (default 60); a run that does
#   not finish in time is a refusal. commit-msg is handed git's own message
#   path, in both forms git uses: the relative `.git/COMMIT_EDITMSG` from the
#   main worktree root, and the absolute per-worktree path (rev-parse
#   --git-path COMMIT_EDITMSG) from the linked worktree, so a wrapper that
#   conditions on either form is refused. The path is compared byte for byte.
# Arguments: $1 - absolute hooks directory; $2 - hook name (pre-commit,
#   commit-msg or pre-push); $3 - sandbox directory.
# Globals read: HOOKS_PROBE_TIMEOUT (validated by hookspath_delegates).
# Globals set: none. Rewrites SANDBOX/{ran,out,rc,want,stdin,stdin.got,cwd,log}. Prints the
#   reason for a failure on stderr.
# Returns: 0 when DIR/HOOK delegates; 1 otherwise.
hookspath_probe_one() {
    local dir="$1" h="$2" sb="$3" want_rc got stdin_data commit parent zero
    local -a args=() inputs=("") forms=(wt main)
    local expect_cwd got_cwd form workdir
    if [ ! -x "$dir/$h" ]; then
        echo "  $dir/$h is missing or not executable, so git would run no $h hook at all" >&2
        return 1
    fi
    case "$h" in
        pre-push)
            # Named origin, like most real pushes; the probe never contacts it.
            args=(origin "$sb/remote.git")
            commit="$(cat "$sb/commit")"
            parent="$(cat "$sb/parent")"
            zero=0000000000000000000000000000000000000000
            # The first input only creates refs (all-zero remote sha); the
            # second only updates existing ones, the common push, and has three
            # lines.
            inputs=(
                "refs/heads/probe-a $commit refs/heads/probe-a $zero
refs/tags/probe-b $commit refs/tags/probe-b $zero"
                "refs/heads/probe-c $commit refs/heads/probe-c $parent
refs/heads/probe-d $commit refs/heads/probe-d $parent
refs/heads/main $commit refs/heads/main $parent"
            )
            ;;
    esac
    for form in "${forms[@]}"; do
        # Git runs every hook from the worktree root, so that is where the repo
        # hook must end up. Both sides are physical paths (macOS /tmp is
        # /private/tmp).
        workdir="$sb/wt"
        if [ "$form" = main ]; then workdir="$sb/main"; fi
        expect_cwd="$(cd "$workdir" && pwd -P)" || return 1
        if [ "$h" = commit-msg ]; then
            # Git's own message path: relative in the main worktree, absolute
            # (under the per-worktree git dir) in a linked one.
            if [ "$form" = main ]; then
                args=(.git/COMMIT_EDITMSG)
                printf 'probe\n' >"$workdir/.git/COMMIT_EDITMSG" || return 1
            else
                args=("$(git -C "$sb/wt" rev-parse --git-path COMMIT_EDITMSG)") || return 1
                printf 'probe\n' >"${args[0]}" || return 1
            fi
        fi
        for stdin_data in "${inputs[@]}"; do
            if [ "${#args[@]}" -gt 0 ]; then printf 'args:%s\n' "${args[@]}"; fi >"$sb/want"
            # The failing statuses the repo hooks really return: 1 (the hooks and
            # the pre-commit framework), 2 (.githooks/pre-push on a bad PUSH_GATE),
            # 127 and 128 (a missing command or a git fatal under `set -e`), plus 3,
            # 126 (not executable), 130 and 143 (INT and TERM) and 255 (the top
            # of the range). This is a representative set, NOT every status from 1
            # to 255: a hook that passes some other specific status through as 0
            # is not caught.
            for want_rc in 0 1 2 3 126 127 128 130 143 255; do
                rm -f "$sb/ran" "$sb/out" "$sb/stdin.got" "$sb/cwd"
                printf '%s\n' "$want_rc" >"$sb/rc"
                # git gives pre-commit and commit-msg an empty stdin, so those
                # hooks get a zero-byte file; pre-push gets its ref list exactly.
                if [ "$h" = pre-push ]; then
                    printf '%s\n' "$stdin_data" >"$sb/stdin"
                else
                    : >"$sb/stdin"
                fi
                got=0
                hookspath_run_bounded "${HOOKS_PROBE_TIMEOUT:-60}" "$sb" "$workdir" \
                    "$dir/$h" ${args[@]+"${args[@]}"} || got=$?
                if [ -f "$sb/timedout" ]; then
                    echo "  $dir/$h did not finish within ${HOOKS_PROBE_TIMEOUT:-60}s and was stopped (a hook that hangs would hang git too; raise HOOKS_PROBE_TIMEOUT if it is only slow)" >&2
                    return 1
                fi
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
                # The input the repo hook saw is compared byte for byte with what
                # git passed (blank lines and the final newline included); for
                # the other hooks that is nothing, so injected input is caught.
                if ! cmp -s "$sb/want" "$sb/out" || ! cmp -s "$sb/stdin" "$sb/stdin.got"; then
                    echo "  $dir/$h ran the repository's $h hook with different arguments or input than git passed" >&2
                    return 1
                fi
                # git runs the hook from the worktree root; a global hook that
                # changes directory before handing off would run the repo hook
                # elsewhere.
                got_cwd="$(cat "$sb/cwd" 2>/dev/null)"
                if [ "$got_cwd" != "$expect_cwd" ]; then
                    echo "  $dir/$h changed directory before handing off: the repository's $h hook ran in '$got_cwd', not in the worktree root '$expect_cwd' where git runs it" >&2
                    return 1
                fi
            done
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
#   in its shared hooks directory, and runs DIR/<hook> there, from both the main
#   and the linked worktree, through hookspath_probe_one. The sandbox repository
#   has a remote named origin, so the pre-push probe's remote resolves from both. Repository-locating variables (GIT_DIR and friends)
#   are cleared for the probe. This RUNS the hooks in DIR, just as git already
#   does on every commit and push while that core.hooksPath is set. The
#   sandbox is removed, and any probe hook still running is killed, on every
#   exit including INT and TERM.
# Arguments: $1 - absolute hooks directory; $2 - space-separated hook names.
# Globals read: HOOKS_PROBE_TIMEOUT (seconds per hook run, default 60; must
#   be a whole number from 1 to 3600).
# Globals set: none. Prints the reason for a refusal on stderr.
# Returns: 0 when every hook delegates; 1 when any does not, or when the
#   sandbox cannot be built or the timeout is invalid (fails closed).
hookspath_delegates() {
    local dir="$1" hooks="$2" t="${HOOKS_PROBE_TIMEOUT:-60}" t_ok=1
    # Digits only, no leading zero, at most 4 digits (checked before the
    # numeric compare, so a huge value cannot overflow it), and at most 3600.
    case "$t" in
        "" | *[!0-9]* | 0*) t_ok=0 ;;
        *) if [ "${#t}" -gt 4 ] || [ "$t" -gt 3600 ]; then t_ok=0; fi ;;
    esac
    if [ "$t_ok" -eq 0 ]; then
        echo "  HOOKS_PROBE_TIMEOUT='${HOOKS_PROBE_TIMEOUT}' is not a whole number of seconds from 1 to 3600" >&2
        return 1
    fi
    (
        sb=""
        # hookspath_cleanup
        #   EXIT trap of the probe subshell: kill any probe hook still running
        #   (its process group and its watchdog's, from SANDBOX/pgid), then
        #   remove the sandbox.
        # Arguments: none.
        # Globals read: sb (the sandbox directory; empty until it is made).
        # Globals set: none.
        # Returns: the status of its last command (ignored by the trap).
        # shellcheck disable=SC2329 # invoked by the EXIT trap below
        hookspath_cleanup() {
            local hook_pg watch_pg
            if [ -n "$sb" ] && [ -f "$sb/pgid" ] && read -r hook_pg watch_pg <"$sb/pgid"; then
                kill -KILL -- "-$hook_pg" "-$watch_pg" 2>/dev/null
            fi
            if [ -n "$sb" ]; then rm -rf "$sb"; fi
        }
        trap hookspath_cleanup EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        sb="$(mktemp -d "${TMPDIR:-/tmp}/hookspath-probe.XXXXXX")" || exit 1
        sb="$(cd "$sb" && pwd -P)" || exit 1
        # The sentinel below embeds the sandbox path in single-quoted shell
        # text, so each ' in it is written as '\'' . It is not passed in the
        # environment: a global hook may scrub that before it hands off. A
        # newline cannot be told apart from a path separator by the tools that
        # read these paths back, so it is refused outright.
        case "$sb" in
            *"
"*)
                echo "  TMPDIR ('${TMPDIR:-/tmp}') contains a newline; set TMPDIR to a directory whose path has none" >&2
                exit 1
                ;;
        esac
        sq="'\\''"
        sbq="${sb//\'/$sq}"
        unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY \
            GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_PREFIX GIT_NAMESPACE GIT_CEILING_DIRECTORIES
        # No hook may fire while the sandbox itself is built.
        g=(git -C "$sb/main" -c "core.hooksPath=$sb/nohooks")
        git init -q "$sb/main" || exit 1
        # A pre-push hook is handed the remote name, so `origin` must resolve
        # (to a path nothing contacts) from the main and the linked worktree.
        "${g[@]}" remote add origin "$sb/remote.git" || exit 1
        tree="$("${g[@]}" mktree </dev/null)" || exit 1
        parent="$("${g[@]}" -c user.name=probe -c user.email=probe@invalid \
            commit-tree -m probe-parent "$tree")" || exit 1
        commit="$("${g[@]}" -c user.name=probe -c user.email=probe@invalid \
            commit-tree -m probe -p "$parent" "$tree")" || exit 1
        printf '%s\n' "$parent" >"$sb/parent"
        printf '%s\n' "$commit" >"$sb/commit"
        "${g[@]}" update-ref refs/heads/main "$commit" || exit 1
        "${g[@]}" worktree add -q --no-checkout --detach "$sb/wt" "$commit" >/dev/null || exit 1
        for h in $hooks; do
            cat >"$sb/main/.git/hooks/$h" <<EOF
#!/bin/sh
: >'$sbq/ran'
for a in "\$@"; do printf 'args:%s\n' "\$a"; done >'$sbq/out'
cat >'$sbq/stdin.got'
pwd -P >'$sbq/cwd'
exit "\$(cat '$sbq/rc')"
EOF
            chmod +x "$sb/main/.git/hooks/$h"
            hookspath_probe_one "$dir" "$h" "$sb" || exit 1
        done
    )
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
# Globals read: HP_WT, HP_SCOPE, HP_VALUE (from hookspath_scan);
#   HP_QUIET_ACCEPT=1 suppresses the per-directory "accepted" note (set by
#   install-hooks.sh for its trailing check-hooks.sh, which would repeat it).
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
            if [ "${HP_QUIET_ACCEPT:-0}" != 1 ]; then
                echo "note: core.hooksPath='$value' (scope: $scope) delegates every repo hook to the shared hooks directory; accepted"
            fi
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
                echo "  fix: unset it (git -C '$wt' config --$scope --unset core.hooksPath), or make each of its hooks ($hooks) end by running \"\$(git rev-parse --git-common-dir)/hooks/<name>\" with the same arguments and stdin, exiting non-zero whenever that hook fails and zero when it passes" >&2
                ;;
            *)
                echo "  fix: it comes from the '$scope' scope (GIT_CONFIG_* or -c); remove it there" >&2
                ;;
        esac
    done
    rm -f "$errf"
    [ "$HP_BAD" -eq 0 ]
}
