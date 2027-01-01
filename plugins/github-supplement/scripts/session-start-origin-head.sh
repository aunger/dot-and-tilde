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
# prints nothing unless it fails, and then one line with git's reason.
#
# Exit code: always 0.

set -uo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/project-checkout.sh"
REPO_ROOT="$(project_checkout)"

# rev-parse rather than symbolic-ref, which also accepts an origin/HEAD whose
# branch is gone, as after the remote's default branch is renamed.
git -C "$REPO_ROOT" rev-parse --verify --quiet refs/remotes/origin/HEAD > /dev/null 2>&1 \
    && exit 0

ERROR="$(git -C "$REPO_ROOT" remote set-head origin --auto 2>&1 > /dev/null)" \
    || echo "[session-start] warning: could not set origin/HEAD in $REPO_ROOT: ${ERROR//$'\n'/ }"

exit 0
