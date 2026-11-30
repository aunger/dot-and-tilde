#!/usr/bin/env bash
# test_subagent_start_scratchpad.sh: Shell-based tests for the github-supplement
# plugin's scripts/subagent-start-scratchpad.sh.
#
# The hook reads a SubagentStart payload on stdin and needs nothing else, so
# these tests feed it payloads and check the exit code and its JSON output.
#
# Covers:
#   (a) A worktree sub-agent is told its worktree's subdirectory of the
#       scratchpad_dir it was given
#   (b) A sub-agent outside .claude/worktrees/ is told agent-<agent_id>
#   (c) Without scratchpad_dir, the subdirectory is still named
#   (d) The context carries both points of the rule
#   (e) The output is a SubagentStart hookSpecificOutput
#   (f) Unreadable input, or no agent_id outside a worktree, prints nothing
#       and exits 0
#   (g) hooks/hooks.json registers the hook under SubagentStart
#
# Modeled on test_post_tool_use_scratchpad_isolation.sh.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$SCRIPT_DIR/../scripts/subagent-start-scratchpad.sh"
HOOKS_JSON="$SCRIPT_DIR/../hooks/hooks.json"

PASS=0
FAIL=0

pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

SP="/tmp/claude-0/-home-user-repo/0000-session/scratchpad"
WT="agent-a1b2c3"
WT_CWD="/home/user/repo/.claude/worktrees/$WT"
TOP_CWD="/home/user/repo"

# payload <cwd> <agent_id> <scratchpad_dir>; an empty argument is left out
payload() {
    jq -cn --arg cwd "$1" --arg id "$2" --arg sp "$3" \
        '{hook_event_name: "SubagentStart", agent_type: "general-purpose"}
         + (if $cwd == "" then {} else {cwd: $cwd} end)
         + (if $id == "" then {} else {agent_id: $id} end)
         + (if $sp == "" then {} else {scratchpad_dir: $sp} end)'
}

# run_hook <payload>: sets OUTPUT, EXIT_CODE and CONTEXT
run_hook() {
    OUTPUT=$(printf '%s' "$1" | bash "$HOOK" 2>&1)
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

echo "subagent-start-scratchpad.sh"

# (a) worktree sub-agent
run_hook "$(payload "$WT_CWD/app" "zz99" "$SP")"
expect_context "(a) a worktree sub-agent gets its worktree's subdirectory" "$SP/$WT/"

# (b) sub-agent outside a worktree
run_hook "$(payload "$TOP_CWD" "a6c7f03f" "$SP")"
expect_context "(b) a sub-agent outside a worktree gets agent-<agent_id>" "$SP/agent-a6c7f03f/"

# (c) no scratchpad_dir
run_hook "$(payload "$WT_CWD" "zz99" "")"
expect_context "(c) without scratchpad_dir the subdirectory is still named" "$WT/"

# (d) both points of the rule
run_hook "$(payload "$WT_CWD" "zz99" "$SP")"
expect_context "(d) the context carries both points of the rule" \
    "never at the scratchpad's top level" "worktree path and git HEAD"

# (e) output shape
if [[ "$(jq -r '.hookSpecificOutput.hookEventName' <<< "$OUTPUT" 2> /dev/null)" == "SubagentStart" ]]; then
    pass "(e) the output is a SubagentStart hookSpecificOutput"
else
    fail "(e) the output is a SubagentStart hookSpecificOutput: '$OUTPUT'"
fi

# (f) nothing to say
run_hook "not json"
expect_silent "(f) unreadable input"

run_hook ""
expect_silent "(f) empty input"

run_hook "$(payload "$TOP_CWD" "" "$SP")"
expect_silent "(f) no agent_id outside a worktree"

# (g) wiring
if jq -e '.hooks.SubagentStart[].hooks[] | select(.command | contains("scripts/subagent-start-scratchpad.sh"))' \
    "$HOOKS_JSON" > /dev/null 2>&1; then
    pass "(g) hooks.json registers the hook under SubagentStart"
else
    fail "(g) hooks.json registers the hook under SubagentStart"
fi

# Summary--------------------------------------------------------------------
echo ""
echo "Results: $PASS passed, $FAIL failed."
if [[ $FAIL -gt 0 ]]; then
    exit 1
fi
exit 0
