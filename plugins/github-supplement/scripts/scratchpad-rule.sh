#!/usr/bin/env bash
# github-supplement: Claude Code SubagentStart hook: give each sub-agent the
# scratchpad rule, naming its own subdirectory (aunger/dot-and-tilde#50).
#
# Registered in the plugin's hooks/hooks.json under SubagentStart, with no
# matcher, so it runs for every sub-agent.  Every agent in a session, including
# each worktree sub-agent, gets the same scratchpad directory, so a helper one
# agent leaves at its top level can be overwritten or run by another, which then
# reports a result from a tree it never touched.
#
# The hook prints hookSpecificOutput.additionalContext, which Claude Code adds
# to the sub-agent's context and not to the parent's (tested with Claude Code
# 2.1.332; see #50).  The rule has two points: keep scratch files in your own
# subdirectory, and check the worktree and HEAD a helper's result came from.
# post-tool-use-scratchpad-isolation.sh warns, after the call, about a worktree
# agent that breaks the first; nothing checks the second.
#
# The subdirectory is the worktree's directory name when the sub-agent's cwd lies
# under .claude/worktrees/, the name post-tool-use-scratchpad-isolation.sh checks
# for.  Otherwise it is "agent-<agent_id>".  The scratchpad path comes from the
# input's scratchpad_dir when it is given.
#
# Exit code: always 0.  Unreadable input, or no jq, prints nothing.

set -uo pipefail

command -v jq > /dev/null 2>&1 || exit 0

INPUT="$(cat)"

read_field() {
    jq -r "$1 // empty" <<< "$INPUT" 2> /dev/null
}

CWD="$(read_field '.cwd')"
AGENT_ID="$(read_field '.agent_id')"
SCRATCHPAD="$(read_field '.scratchpad_dir')"

case "$CWD" in
    */.claude/worktrees/*)
        SUBDIR="${CWD#*/.claude/worktrees/}"
        SUBDIR="${SUBDIR%%/*}"
        ;;
    *) SUBDIR="" ;;
esac
if [[ -z "$SUBDIR" ]]; then
    [[ -n "$AGENT_ID" ]] || exit 0
    SUBDIR="agent-$AGENT_ID"
fi

if [[ -n "$SCRATCHPAD" ]]; then
    WHERE="$SCRATCHPAD/$SUBDIR/"
else
    WHERE="the scratchpad's $SUBDIR/ subdirectory"
fi

CONTEXT="Scratchpad rule (github-supplement plugin): every agent in this session, \
including each worktree sub-agent, shares one scratchpad directory, so a file one \
agent leaves there can be overwritten or run by another. \
Keep your scratch files under $WHERE, never at the scratchpad's top level or in \
another agent's subdirectory. \
A helper that reports a test result must print the worktree path and git HEAD it \
ran against; check both before you report the result."

jq -cn --arg context "$CONTEXT" \
    '{hookSpecificOutput: {hookEventName: "SubagentStart", additionalContext: $context}}'
exit 0
