#!/usr/bin/env bash
# github-supplement: Claude Code SessionStart and SubagentStart hook: give the
# session's agent and each sub-agent the scratchpad rule, naming the agent's own
# subdirectory (aunger/dot-and-tilde#50).
#
# Registered in the plugin's hooks/hooks.json under SessionStart and under
# SubagentStart, each with no matcher.  Every agent in a session, including each
# worktree sub-agent, gets the same scratchpad directory, so a helper one agent
# leaves at its top level can be overwritten or run by another, which then
# reports a result from a tree it never touched.
#
# The hook prints hookSpecificOutput.additionalContext for the event in the
# input's hook_event_name.  For SubagentStart, Claude Code adds it to the
# sub-agent's context and not to the parent's (tested with Claude Code 2.1.332;
# see #50); for SessionStart, to the session's own.  The rule has two points:
# keep scratch files in your own subdirectory, and check the worktree and HEAD a
# helper's result came from.  post-tool-use-scratchpad-isolation.sh warns, after
# the call, about a worktree agent that breaks the first; nothing checks the
# second.
#
# The subdirectory is the worktree's directory name when the agent's cwd lies
# under .claude/worktrees/, the name post-tool-use-scratchpad-isolation.sh checks
# for; a worktree sub-agent's directory is agent-<agent_id>.  Otherwise it is
# agent-<agent_id> for a sub-agent, and for the session's agent the base name of
# the project directory (CLAUDE_PROJECT_DIR, else the cwd).  A sub-agent spawned
# without its own worktree from inside a worktree is named after that worktree,
# so it shares the subdirectory with the agent that spawned it.  The scratchpad
# path comes from the input's scratchpad_dir when it is given.
#
# Exit code: always 0.  Unreadable input, an event other than these two, or no
# jq, prints nothing.

set -uo pipefail

command -v jq > /dev/null 2>&1 || exit 0

INPUT="$(cat)"

read_field() {
    jq -r "$1 // empty" <<< "$INPUT" 2> /dev/null
}

EVENT="$(read_field '.hook_event_name')"
CWD="$(read_field '.cwd')"
AGENT_ID="$(read_field '.agent_id')"
SCRATCHPAD="$(read_field '.scratchpad_dir')"
SCRATCHPAD="${SCRATCHPAD%/}"

case "$CWD" in
    */.claude/worktrees/*)
        SUBDIR="${CWD#*/.claude/worktrees/}"
        SUBDIR="${SUBDIR%%/*}"
        ;;
    *) SUBDIR="" ;;
esac
if [[ -z "$SUBDIR" ]]; then
    case "$EVENT" in
        SubagentStart)
            [[ -n "$AGENT_ID" ]] || exit 0
            SUBDIR="agent-$AGENT_ID"
            ;;
        SessionStart)
            PROJECT="${CLAUDE_PROJECT_DIR:-$CWD}"
            PROJECT="${PROJECT%/}"
            SUBDIR="${PROJECT##*/}"
            [[ -n "$SUBDIR" ]] || exit 0
            ;;
        *) exit 0 ;;
    esac
fi
case "$EVENT" in
    SubagentStart | SessionStart) ;;
    *) exit 0 ;;
esac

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

jq -cn --arg event "$EVENT" --arg context "$CONTEXT" \
    '{hookSpecificOutput: {hookEventName: $event, additionalContext: $context}}'
exit 0
