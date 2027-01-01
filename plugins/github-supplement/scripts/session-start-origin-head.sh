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
# A SessionStart hook's stdout goes into the session's context, so the hook
# prints nothing unless it fails, and then one line with the reason.
#
# The session waits for the hook, and git sets no limit on its own wait for a
# remote that accepts the connection and never answers, so "timeout" sets one.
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

LIMIT=10 # seconds
SET_HEAD=(git -C "$REPO_ROOT" remote set-head origin --auto)
command -v timeout > /dev/null && SET_HEAD=(timeout "$LIMIT" "${SET_HEAD[@]}")

ERROR="$("${SET_HEAD[@]}" 2>&1 > /dev/null)"
STATUS=$?
# timeout exits 124 when it ends the command; git has given no reason then.
[[ $STATUS -eq 124 ]] && ERROR="no answer from the remote in $LIMIT seconds"
[[ $STATUS -eq 0 ]] \
    || echo "[session-start] warning: could not set origin/HEAD in $REPO_ROOT: ${ERROR//$'\n'/ }"

exit 0
