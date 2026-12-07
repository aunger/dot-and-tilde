#!/usr/bin/env python3
"""hook_state.py: Disengage and engage the orchestrate plugin's hooks.

The plugin's hooks (check_dispatch.py and orchestrator_guard.py) enforce the
Orchestrator's rules. Sometimes a person needs them out of the way: to
hand-dispatch an agent with a note, to let an Orchestrator session do other
work, or to recover from a cycle that went wrong. This module keeps the state
those hooks consult first.

State is per session, in a file the plugin owns:

    <plugin root>/.state/disengaged-sessions

one line per disengaged session: a bare session id disengages both hooks,
and a session id followed by a space and a hook name from HOOKS ("dispatch"
for check_dispatch.py, "guard" for orchestrator_guard.py) disengages that
hook alone. A hook whose payload carries a session listed for it exits 0 before
doing anything else. A file written before hooks could be named holds only
bare ids, which still read as both. The writer keeps a session with both
hooks off as a bare id, so a reader that predates the hook names still sees
it; such a reader takes a line with a hook name for an unknown session, which
leaves that hook engaged. The file is not committed (dot-and-tilde ignores
.state/), and a session that never disengaged is never listed, so a fresh
session always has its hooks.

The file is under the plugin root, not ${CLAUDE_PLUGIN_DATA}, because the
Orchestrator guard runs as a skill hook (skills/orchestrate/SKILL.md), and
Claude Code gives a skill hook only ${CLAUDE_PLUGIN_ROOT}: the variable is
unset in its process, and a skill hook command that names it does not run.
Every reader and the writer derive the path from this file's location, so
they agree wherever the plugin is installed. Under a marketplace install an
update moves the plugin root and so drops the state, which re-engages the
hooks: the safe direction. A plugin loaded from a fixed directory keeps it,
and the file only grows, by at most one line per disengaged session.

Only a person changes the state. This script runs as the plugin's
UserPromptExpansion hook (hooks/hooks.json), which Claude Code fires when a
person types a command and never when the model invokes one: on
/orch-hooks disengage, engage or status it applies the change to the session
in its payload and hands the resulting line to the skill as context.
Disengage and engage take an optional hook name and change both hooks
without one; status reports each hook. A bare /orch-hooks reports status,
followed by usage, and changes nothing. It has no command line that changes
anything, and protect_state.py refuses any tool call that names the state
file, so the model has no direct path to it either.
That last check reads the command text, so it is a guardrail, not a sandbox.

A second switch needs no skill: the environment variable
ORCHESTRATE_HOOKS_DISENGAGED, set to anything but an empty string, "0" or
"false", disengages both hooks for every session whose Claude Code process
has it; it names no hook. A command the model runs cannot set it for the
hooks, which inherit Claude Code's environment, not the shell's. While it is
set, /orch-hooks still records a disengage or engage, but every line it
reports leads with the variable, which governs until Claude Code runs
without it.

Standard library only. The hooks import hook_disengaged() from here.
"""

import json
import os
import sys

ENV_VAR = "ORCHESTRATE_HOOKS_DISENGAGED"
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE_FILE_NAME = "disengaged-sessions"

STATE_FILE = os.path.join(PLUGIN_ROOT, ".state", STATE_FILE_NAME)

SKILL_NAME = "orch-hooks"
COMMANDS = ("disengage", "engage", "status")
# The hooks /orch-hooks can name, as the state file spells them.
HOOKS = ("dispatch", "guard")
USAGE = "Usage: /%s disengage [hook] | engage [hook] | status, where hook is %s" % (
    SKILL_NAME,
    " or ".join(HOOKS) + " (both when omitted)",
)
# Nothing but /orch-hooks writes the state, so a setting outlives a later
# /orchestrate in the same session. Every line that reports it says so.
LASTS = "until the session ends or /orch-hooks changes it, even across a later /orchestrate"


def env_disengaged(environ=None):
    """Return True when the environment variable switches the hooks off."""
    value = (environ if environ is not None else os.environ).get(ENV_VAR, "")
    return value.strip().lower() not in ("", "0", "false")


def _state_file(state_file):
    """Resolve the state file at call time, so a patched STATE_FILE is honored."""
    return STATE_FILE if state_file is None else state_file


def read_state(state_file=None):
    """Return {session id: set of disengaged hook names}, in the file's order.

    A bare session id means every hook. A line naming a hook this version
    does not know, or carrying more than two words, is skipped.
    """
    try:
        with open(_state_file(state_file), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return {}
    state = {}
    for line in lines:
        words = line.split()
        if len(words) == 1:
            state.setdefault(words[0], set()).update(HOOKS)
        elif len(words) == 2 and words[1] in HOOKS:
            state.setdefault(words[0], set()).add(words[1])
    return state


def write_state(state, state_file=None):
    """Write the state back, one bare id for a session with every hook off."""
    state_file = _state_file(state_file)
    lines = []
    for session, hooks in state.items():
        if set(HOOKS) <= hooks:
            lines.append(session)
        else:
            lines.extend("%s %s" % (session, hook) for hook in HOOKS if hook in hooks)
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    with open(state_file, "w", encoding="utf-8") as handle:
        handle.writelines(line + "\n" for line in lines)


def hook_disengaged(hook, session_id, state_file=None, environ=None):
    """Return True when the named hook should exit early for this session.

    Either the environment variable is set, which covers both hooks, or the
    state file lists the session for this hook. A hook with no session id in
    its payload is governed by the environment variable alone.
    """
    if env_disengaged(environ):
        return True
    if not session_id:
        return False
    return hook in read_state(state_file).get(session_id, ())


def disengage(session_id, state_file=None, environ=None, hook=None):
    """Disengage one hook for the session, or both when hook is None."""
    state = read_state(state_file)
    hooks = state.get(session_id, set()) | _named(hook)
    if hooks != state.get(session_id):
        state[session_id] = hooks
        write_state(state, state_file)
    return _change_line("disengaged", session_id, hook, environ)


def engage(session_id, state_file=None, environ=None, hook=None):
    """Engage one hook for the session, or both when hook is None."""
    state = read_state(state_file)
    if session_id in state:
        state[session_id] -= _named(hook)
        if not state[session_id]:
            del state[session_id]
        write_state(state, state_file)
    return _change_line("engaged", session_id, hook, environ)


def _named(hook):
    return set(HOOKS) if hook is None else {hook}


def _session_line(state, session_id, hook):
    subject = "orchestrate hooks" if hook is None else "orchestrate %s hook" % hook
    return "%s %s for session %s %s" % (subject, state, session_id, LASTS)


def _change_line(state, session_id, hook, environ):
    """Report a disengage or engage, saying so when the variable overrides it.

    The change is recorded either way, so it takes effect once Claude Code
    runs without the variable, but the line leads with what governs now.
    """
    if not env_disengaged(environ):
        return _session_line(state, session_id, hook)
    what = "session %s" % session_id
    if hook is not None:
        what = "the %s hook of %s" % (hook, what)
    return (
        "%s. /orch-hooks recorded %s as %s, which applies once Claude Code"
        " runs without the variable and lasts %s" % (ENV_LINE, what, state, LASTS)
    )


ENV_LINE = (
    "orchestrate hooks disengaged for every session by %s while Claude Code's"
    " environment sets it; /orch-hooks and /orchestrate do not change it" % ENV_VAR
)


def status(session_id, state_file=None, environ=None):
    if env_disengaged(environ):
        return ENV_LINE
    if not session_id:
        return (
            "orchestrate hooks engaged unless a session is listed in %s; a listed session"
            " stays disengaged for the hooks listed %s" % (_state_file(state_file), LASTS)
        )
    off = read_state(state_file).get(session_id, set())
    each = ", ".join("%s %s" % (hook, "disengaged" if hook in off else "engaged") for hook in HOOKS)
    return "orchestrate hooks for session %s: %s, each %s" % (session_id, each, LASTS)


def is_skill_command(command_name):
    """Return True for the command names /orch-hooks can arrive under.

    A plugin skill reports its full `plugin:skill` name, and a bare name
    invokes it too while nothing else claims it, so the last segment decides.
    """
    return isinstance(command_name, str) and command_name.split(":")[-1] == SKILL_NAME


def _valid_args(words):
    """Return True for no words, `status`, or `disengage` or `engage` with at most one hook."""
    if len(words) <= 1:
        return not words or words[0] in COMMANDS
    return len(words) == 2 and words[0] in ("disengage", "engage") and words[1] in HOOKS


def expansion_output(payload, state_file=None, environ=None):
    """Return the JSON object the UserPromptExpansion hook prints, or None to stay silent."""
    if not isinstance(payload, dict) or not is_skill_command(payload.get("command_name")):
        return None
    words = str(payload.get("command_args") or "").split()
    if not _valid_args(words):
        return {
            "decision": "block",
            "reason": "%s. A disengage or engage lasts %s." % (USAGE, LASTS),
        }
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return {
            "decision": "block",
            "reason": "The hook received no session id, so it changed nothing.",
        }
    command = words[0] if words else None
    hook = words[1] if len(words) == 2 else None
    if command == "disengage":
        line = disengage(session_id, state_file, environ, hook)
    elif command == "engage":
        line = engage(session_id, state_file, environ, hook)
    else:
        line = status(session_id, state_file, environ)
    if command is None:
        # A bare /orch-hooks reports status and how to change it. The usage
        # rides on the one result line, the only text known to reach the user,
        # whose status part already says how long the setting lasts.
        line = "%s. %s" % (line, USAGE)
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptExpansion",
            "additionalContext": "orch-hooks result: " + line,
        }
    }


def main():
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError) as error:
        sys.stderr.write("[orchestrate] hook_state.py could not read its input: %s\n" % error)
        return 0
    try:
        output = expansion_output(payload)
    except Exception as error:  # noqa: BLE001 - a broken hook must never wedge a session
        sys.stderr.write("[orchestrate] hook_state.py failed: %r\n" % (error,))
        return 0
    if output is not None:
        print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
