#!/usr/bin/env bash
# github-supplement: Claude Code SessionStart hook: set origin/HEAD in a checkout
# that has none (aunger/dot-and-tilde#153).
#
# Registered in the plugin's hooks/hooks.json under SessionStart with no matcher.
# A cloud session's checkout can come from a fetch of one branch rather than a
# "git clone", with refs/remotes/origin/HEAD unset, and the review skills diff
# against origin/HEAD.
# Where the ref resolves, the hook does nothing and does not contact the remote.
#
# origin/HEAD can only name a branch whose remote-tracking ref exists, and a
# session started on another branch has not fetched the default one, so the hook
# fetches it first where it is missing (aunger/dot-and-tilde#158).  The fetch sets
# no --depth, which could cut the default branch off above the commit where the
# checkout's branch left it.  A shallow checkout can still lack that commit, and
# only then does the hook fetch the rest of the history.
#
# A SessionStart hook's stdout goes into the session's context, so the hook
# prints nothing unless it fails, and then one line with the reason.
#
# The session waits for the hook, and git sets no limit on its own wait for a
# remote that accepts the connection and never answers, so "timeout" sets one on
# each git command that contacts the remote.
# Stock macOS has no "timeout" command.  There the longer limit on the hook's
# entry in hooks.json ends a stall, without the warning.
#
# Exit code: always 0.

set -uo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/project-checkout.sh"
REPO_ROOT="$(project_checkout)"

# rev-parse rather than symbolic-ref, which also accepts an origin/HEAD whose
# branch is gone, as after the remote's default branch is renamed.
git -C "$REPO_ROOT" rev-parse --verify --quiet refs/remotes/origin/HEAD > /dev/null 2>&1 \
    && exit 0

LIMIT=10 # seconds, for each command that contacts the remote
WITH_LIMIT=()
command -v timeout > /dev/null && WITH_LIMIT=(timeout "$LIMIT")

# warn <what went wrong>: print the warning, with git's reason, and end the hook
warn() {
    echo "[session-start] warning: $1: ${OUTPUT//$'\n'/ }"
    exit 0
}

# remote_git <git argument...>: run git in the checkout under the limit; sets
# OUTPUT to what it printed, or to the reason when the limit ended it
remote_git() {
    local status
    # The expansion is guarded because bash before 4.4, as on stock macOS, takes
    # an empty array for an unset variable under "set -u".
    OUTPUT="$(${WITH_LIMIT[@]+"${WITH_LIMIT[@]}"} git -C "$REPO_ROOT" "$@" 2>&1)"
    status=$?
    # timeout exits 124 when it ends the command; git has given no reason then.
    [[ $status -eq 124 ]] && OUTPUT="the remote took longer than $LIMIT seconds"
    return "$status"
}

NOT_SET="could not set origin/HEAD in $REPO_ROOT"

remote_git ls-remote --symref origin HEAD || warn "$NOT_SET"
if [[ ! $OUTPUT =~ ref:\ refs/heads/([^[:space:]]+)[[:space:]]HEAD ]]; then
    OUTPUT="the remote names no default branch"
    warn "$NOT_SET"
fi
BRANCH="${BASH_REMATCH[1]}"
FETCH=(fetch --quiet origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH")

git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/remotes/origin/$BRANCH" > /dev/null \
    || remote_git "${FETCH[@]}" \
    || warn "$NOT_SET"
OUTPUT="$(git -C "$REPO_ROOT" remote set-head origin "$BRANCH" 2>&1)" || warn "$NOT_SET"

# --unshallow completes every branch in the checkout, not only the one fetched.
# It is an error in a checkout that is not shallow.
if [[ "$(git -C "$REPO_ROOT" rev-parse --is-shallow-repository)" == true ]] \
    && ! git -C "$REPO_ROOT" merge-base refs/remotes/origin/HEAD HEAD > /dev/null 2>&1; then
    remote_git "${FETCH[@]}" --unshallow \
        || warn "origin/HEAD and HEAD have no merge base in $REPO_ROOT, and could not fetch more history"
fi

exit 0
