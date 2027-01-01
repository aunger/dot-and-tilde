#!/usr/bin/env bash
# test_session_start_origin_head.sh: Shell-based tests for the github-supplement
# plugin's scripts/session-start-origin-head.sh.
#
# These tests run the real git on clones of a local repository whose default
# branch is "trunk", so they need no network.
#
# Covers:
#   (a) Sets an unset origin/HEAD to the remote's default branch, silently
#   (b) Leaves an origin/HEAD that is set as it is, without contacting the remote
#   (c) Sets an origin/HEAD again when the branch it names is gone
#   (d) Prints one warning line, with git's reason, when the remote cannot be
#       reached
#   (e) Works in $CLAUDE_PROJECT_DIR, not the hook input's cwd
#   (f) Works in the input's cwd when $CLAUDE_PROJECT_DIR is not set
#   (g) Prints one warning line when the remote never answers, without waiting
#       for it
#   (h) Sets origin/HEAD where there is no "timeout" command, as on stock macOS
#   (i) hooks/hooks.json registers the hook under SessionStart, with a limit
#       longer than the hook's own, so that the hook gets to print its warning
#
# Every run of the hook must exit 0.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$SCRIPT_DIR/../scripts/session-start-origin-head.sh"
HOOKS_JSON="$SCRIPT_DIR/../hooks/hooks.json"

PASS=0
FAIL=0

pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# Keep the user's git configuration (signing, hooks, insteadOf) out of the tests.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

REMOTE="$TMP_DIR/remote"
git init -q -b trunk "$REMOTE"
git -C "$REMOTE" -c user.name=test -c user.email=test@example.com \
    commit -q --allow-empty -m "first"
git -C "$REMOTE" branch other

# make_checkout <name>: clone the remote with origin/HEAD unset; sets CHECKOUT
make_checkout() {
    CHECKOUT="$TMP_DIR/$1"
    git clone -q "$REMOTE" "$CHECKOUT"
    git -C "$CHECKOUT" remote set-head origin --delete
}

origin_head() {
    git -C "$1" symbolic-ref --quiet refs/remotes/origin/HEAD
}

# run_hook <cwd> [env assignment...]: sets OUTPUT (stdout and stderr) and EXIT_CODE
run_hook() {
    local cwd="$1"
    shift
    OUTPUT=$(jq -cn --arg cwd "$cwd" '{hook_event_name: "SessionStart", cwd: $cwd}' \
        | env -u CLAUDE_PROJECT_DIR "$@" bash "$HOOK" 2>&1)
    EXIT_CODE=$?
}

# expect_silent <label> <checkout> <ref>: the hook printed nothing, and
# origin/HEAD in <checkout> names <ref>
expect_silent() {
    local head
    head="$(origin_head "$2")"
    if [[ $EXIT_CODE -eq 0 && -z "$OUTPUT" && "$head" == "$3" ]]; then
        pass "$1"
    else
        fail "$1: origin/HEAD is '$head', exit $EXIT_CODE, output '$OUTPUT'"
    fi
}

echo "session-start-origin-head.sh"

# (a) unset
make_checkout unset
if origin_head "$CHECKOUT" > /dev/null; then
    fail "(a) the test's checkout starts with origin/HEAD unset"
fi
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$CHECKOUT"
expect_silent "(a) sets an unset origin/HEAD to the remote's default branch" \
    "$CHECKOUT" refs/remotes/origin/trunk

# (b) already set; with the remote out of reach, contacting it would print a warning
make_checkout set
git -C "$CHECKOUT" remote set-head origin other
git -C "$CHECKOUT" remote set-url origin "$TMP_DIR/no-such-remote"
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$CHECKOUT"
expect_silent "(b) leaves an origin/HEAD that is set, without contacting the remote" \
    "$CHECKOUT" refs/remotes/origin/other

# (c) set to a branch that is gone
make_checkout dangling
git -C "$CHECKOUT" symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/gone
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$CHECKOUT"
expect_silent "(c) sets an origin/HEAD again when the branch it names is gone" \
    "$CHECKOUT" refs/remotes/origin/trunk

# (d) the remote cannot be reached; git's own message for this spans several lines
make_checkout unreachable
git -C "$CHECKOUT" remote set-url origin "$TMP_DIR/no-such-remote"
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$CHECKOUT"
if [[ $EXIT_CODE -eq 0 && "$OUTPUT" != *$'\n'* \
    && "$OUTPUT" == "[session-start] warning: "*"$CHECKOUT: fatal: '$TMP_DIR/no-such-remote'"* ]]; then
    pass "(d) prints one warning line with git's reason when the remote cannot be reached"
else
    fail "(d) expected one warning line and exit 0, got exit $EXIT_CODE with '$OUTPUT'"
fi

# (e) and (f) which checkout
make_checkout project
PROJECT="$CHECKOUT"
make_checkout cwd
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$PROJECT"
expect_silent "(e) sets it in \$CLAUDE_PROJECT_DIR" "$PROJECT" refs/remotes/origin/trunk
expect_silent "(e) leaves the input's cwd alone when \$CLAUDE_PROJECT_DIR is set" "$CHECKOUT" ""
run_hook "$CHECKOUT"
expect_silent "(f) sets it in the input's cwd when \$CLAUDE_PROJECT_DIR is not set" \
    "$CHECKOUT" refs/remotes/origin/trunk

# (g) a remote that never answers: git's ext transport talks to a "sleep".  The
# "timeout" here runs the real one with 1 second in place of the hook's limit,
# which it records for (i).  The hook's output ends only when every process git
# started has exited, so a quick finish means that none was left running.
make_checkout stalled
git -C "$CHECKOUT" config protocol.ext.allow always
git -C "$CHECKOUT" remote set-url origin "ext::sleep 60"
mkdir "$TMP_DIR/short"
cat > "$TMP_DIR/short/timeout" << EOF
#!/usr/bin/env bash
echo "\$1" > "$TMP_DIR/limit"
shift
exec "$(command -v timeout)" 1 "\$@"
EOF
chmod +x "$TMP_DIR/short/timeout"
SECONDS=0
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$CHECKOUT" PATH="$TMP_DIR/short:$PATH"
LIMIT="$(cat "$TMP_DIR/limit" 2> /dev/null)"
if [[ $EXIT_CODE -eq 0 && $SECONDS -lt 20 \
    && "$OUTPUT" == "[session-start] warning: "*"$CHECKOUT: no answer from the remote in $LIMIT seconds" ]]; then
    pass "(g) prints one warning line when the remote never answers, without waiting for it"
else
    fail "(g) expected one warning line and exit 0, got exit $EXIT_CODE after $SECONDS s with '$OUTPUT'"
fi

# (h) no timeout command
make_checkout no-timeout
mkdir "$TMP_DIR/bin"
for tool in bash cat dirname git jq; do
    ln -s "$(command -v "$tool")" "$TMP_DIR/bin/$tool"
done
run_hook "$CHECKOUT" CLAUDE_PROJECT_DIR="$CHECKOUT" PATH="$TMP_DIR/bin"
expect_silent "(h) sets origin/HEAD where there is no timeout command" \
    "$CHECKOUT" refs/remotes/origin/trunk

# (i) wiring
if jq -e --argjson limit "${LIMIT:-null}" \
    '.hooks.SessionStart[].hooks[]
     | select(.command | contains("scripts/session-start-origin-head.sh"))
     | $limit != null and .timeout > $limit' \
    "$HOOKS_JSON" > /dev/null 2>&1; then
    pass "(i) hooks.json registers the hook under SessionStart, with a longer limit"
else
    fail "(i) hooks.json registers the hook under SessionStart, with a longer limit"
fi

# Summary--------------------------------------------------------------------
echo ""
echo "Results: $PASS passed, $FAIL failed."
if [[ $FAIL -gt 0 ]]; then
    exit 1
fi
exit 0
