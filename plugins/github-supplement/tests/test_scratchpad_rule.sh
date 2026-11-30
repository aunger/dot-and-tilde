#!/usr/bin/env bash
# test_scratchpad_rule.sh: Shell-based tests for the github-supplement plugin's
# scripts/scratchpad-rule.sh.
#
# The hook reads a SessionStart or SubagentStart payload on stdin and needs
# nothing else, so these tests feed it payloads and check the exit code and its
# JSON output.
#
# Covers:
#   (a) A worktree sub-agent is told its worktree's subdirectory of the
#       scratchpad_dir it was given
#   (b) A sub-agent outside .claude/worktrees/ is told agent-<agent_id>
#   (c) Without scratchpad_dir, the subdirectory is still named, and the
#       wording says it is a subdirectory of the scratchpad
#   (d) The context carries both points of the rule
#   (e) The output's hookEventName is the input's event
#   (f) The session's agent is told the base name of CLAUDE_PROJECT_DIR, else
#       of its cwd, or its worktree's name when it runs in one
#   (g) A trailing "/" on scratchpad_dir does not double the separator
#   (h) Unreadable input, another event, no agent_id for a sub-agent outside a
#       worktree, or no jq, prints nothing and exits 0
#   (i) hooks/hooks.json registers the hook under SessionStart and SubagentStart
#
# Modeled on test_post_tool_use_scratchpad_isolation.sh.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$SCRIPT_DIR/../scripts/scratchpad-rule.sh"
HOOKS_JSON="$SCRIPT_DIR/../hooks/hooks.json"

PASS=0
FAIL=0

pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

SP="/tmp/claude-0/-home-user-repo/0000-session/scratchpad"
WT="agent-a1b2c3"
WT_CWD="/home/user/repo/.claude/worktrees/$WT"
TOP_CWD="/home/user/repo"

# payload <event> <cwd> <agent_id> <scratchpad_dir>; an empty argument is left out
payload() {
    jq -cn --arg event "$1" --arg cwd "$2" --arg id "$3" --arg sp "$4" \
        '(if $event == "" then {} else {hook_event_name: $event} end)
         + (if $cwd == "" then {} else {cwd: $cwd} end)
         + (if $id == "" then {} else {agent_id: $id} end)
         + (if $sp == "" then {} else {scratchpad_dir: $sp} end)'
}

# run_hook <payload> [env assignment...]: sets OUTPUT, EXIT_CODE and CONTEXT
run_hook() {
    local input="$1"
    shift
    OUTPUT=$(printf '%s' "$input" | env -u CLAUDE_PROJECT_DIR "$@" bash "$HOOK" 2>&1)
    EXIT_CODE=$?
    CONTEXT=$(jq -r '.hookSpecificOutput.additionalContext // empty' <<< "$OUTPUT" 2> /dev/null)
}

# expect_context <label> <text the context must contain>...
expect_context() {
    local label="$1"
    shift
    if [[ $EXIT_CODE -ne 0 ]]; then
        fail "$label: expected exit 0, got $EXIT_CODE with '$OUTPUT'"
        return
    fi
    local text
    for text in "$@"; do
        if [[ "$CONTEXT" != *"$text"* ]]; then
            fail "$label: context lacks '$text': '$CONTEXT'"
            return
        fi
    done
    pass "$label"
}

expect_silent() {
    local label="$1"
    if [[ $EXIT_CODE -eq 0 && -z "$OUTPUT" ]]; then
        pass "$label"
    else
        fail "$label: expected silent exit 0, got $EXIT_CODE with '$OUTPUT'"
    fi
}

event_of_output() {
    jq -r '.hookSpecificOutput.hookEventName' <<< "$OUTPUT" 2> /dev/null
}

echo "scratchpad-rule.sh"

# (a) worktree sub-agent
run_hook "$(payload SubagentStart "$WT_CWD/app" "zz99" "$SP")"
expect_context "(a) a worktree sub-agent gets its worktree's subdirectory" "$SP/$WT/"

# (b) sub-agent outside a worktree
run_hook "$(payload SubagentStart "$TOP_CWD" "a6c7f03f" "$SP")"
expect_context "(b) a sub-agent outside a worktree gets agent-<agent_id>" "$SP/agent-a6c7f03f/"

# (c) no scratchpad_dir
run_hook "$(payload SubagentStart "$WT_CWD" "zz99" "")"
expect_context "(c) without scratchpad_dir the subdirectory is still named" \
    "under the scratchpad's $WT/ subdirectory"

# (d) both points of the rule
run_hook "$(payload SubagentStart "$WT_CWD" "zz99" "$SP")"
expect_context "(d) the context carries both points of the rule" \
    "never at the scratchpad's top level" "worktree path and git HEAD"

# (e) output event
if [[ "$(event_of_output)" == "SubagentStart" ]]; then
    pass "(e) a SubagentStart input gives a SubagentStart output"
else
    fail "(e) a SubagentStart input gives a SubagentStart output: '$OUTPUT'"
fi

# (f) the session's agent
run_hook "$(payload SessionStart "$TOP_CWD/sub" "" "$SP")" CLAUDE_PROJECT_DIR="$TOP_CWD"
expect_context "(f) the session's agent gets the project directory's name" "$SP/repo/"
if [[ "$(event_of_output)" == "SessionStart" ]]; then
    pass "(e) a SessionStart input gives a SessionStart output"
else
    fail "(e) a SessionStart input gives a SessionStart output: '$OUTPUT'"
fi

run_hook "$(payload SessionStart "/home/user/other/" "" "$SP")"
expect_context "(f) without CLAUDE_PROJECT_DIR, the cwd's name" "$SP/other/"

run_hook "$(payload SessionStart "$WT_CWD" "" "$SP")" CLAUDE_PROJECT_DIR="$WT_CWD"
expect_context "(f) a session started in a worktree gets the worktree's name" "$SP/$WT/"

# (g) trailing slash
run_hook "$(payload SubagentStart "$WT_CWD" "zz99" "$SP/")"
if [[ "$CONTEXT" == *"$SP/$WT/"* && "$CONTEXT" != *"//"* ]]; then
    pass "(g) a trailing / on scratchpad_dir is not doubled"
else
    fail "(g) a trailing / on scratchpad_dir is not doubled: '$CONTEXT'"
fi

# (h) nothing to say
run_hook "not json"
expect_silent "(h) unreadable input"

run_hook ""
expect_silent "(h) empty input"

run_hook "$(payload SubagentStart "$TOP_CWD" "" "$SP")"
expect_silent "(h) no agent_id for a sub-agent outside a worktree"

run_hook "$(payload PostToolUse "$WT_CWD" "zz99" "$SP")"
expect_silent "(h) another event"

NO_JQ="$(mktemp -d)"
ln -s "$(command -v bash)" "$NO_JQ/bash"
ln -s "$(command -v cat)" "$NO_JQ/cat"
OUTPUT=$(PATH="$NO_JQ" "$NO_JQ/bash" "$HOOK" 2>&1 <<< "$(payload SubagentStart "$WT_CWD" "zz99" "$SP")")
EXIT_CODE=$?
rm -rf "$NO_JQ"
expect_silent "(h) no jq on PATH"

# (i) wiring
for event in SessionStart SubagentStart; do
    if jq -e --arg e "$event" \
        '.hooks[$e][].hooks[] | select(.command | contains("scripts/scratchpad-rule.sh"))' \
        "$HOOKS_JSON" > /dev/null 2>&1; then
        pass "(i) hooks.json registers the hook under $event"
    else
        fail "(i) hooks.json registers the hook under $event"
    fi
done

# Summary--------------------------------------------------------------------
echo ""
echo "Results: $PASS passed, $FAIL failed."
if [[ $FAIL -gt 0 ]]; then
    exit 1
fi
exit 0
