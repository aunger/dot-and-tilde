#!/usr/bin/env python3
"""orchestrator_guard.py: PreToolUse hook that keeps the Orchestrator in role.

Registered by the frontmatter of the Orchestrator skill
(skills/orchestrate/SKILL.md) when /orchestrate is invoked, for the rest of
that session, on Edit, Write, NotebookEdit, Read, Grep, Bash, Monitor and
SendMessage. It applies only to the main session, the one the Orchestrator
runs in: a payload that carries `agent_id` comes from a sub-agent and passes
through, since the Programmer edits and the Verifier reads whatever it needs.

In the main session it enforces the file and shell side of the Orchestrator's
non-negotiable rules from that skill:

- Edit, Write and NotebookEdit are refused: the Orchestrator edits no file.
- Read is refused except for a Markdown file, or a file under the project's
  `.claude/` (the project configuration) or this plugin's directory (its
  reference files); a path under `.claude/worktrees/`, where the sub-agents'
  checkouts live, is refused whatever it is, whether it is there as written or
  once its dot segments and symlinks are resolved, and in any letter case. So
  is a `.claude` directory outside the project, such as ~/.claude/projects/
  with its transcripts. The Orchestrator reads project instructions, not
  source.
- Grep is refused unless it searches a path Read would allow, or only
  Markdown files (a `glob` whose every pattern ends in `.md` or `.markdown`,
  with no negation), since its matches are file content. Either way it is
  refused when its search would reach `.claude/worktrees/`: a search of a
  `.claude` directory itself (the project's or another), of the project
  root, or of any directory above it, including the session's cwd when no
  `path` is given. Glob, which returns names only, is not covered.
- Bash and Monitor run only the commands the skill tells the Orchestrator to
  run (see BASH_ALLOWED_FORMS): `date`, `sleep`, a few read-only or
  branch-creating `git` subcommands, and this plugin's own label, Monitor,
  config-check and cost scripts. A command carrying any shell operator,
  redirection or expansion is refused outright, so an allowed command cannot
  smuggle another one.
- SendMessage must carry exactly the dispatch form of
  reference/dispatch-form.md, because resuming a sub-agent is the only
  message the Orchestrator sends an agent.

Not covered: the GitHub MCP tools. The rule that the Orchestrator reads only
the titles, labels and states of the issue and the PR stays a rule there.

A refusal exits 2 with the reason on stderr, which Claude Code puts in front
of the model. /orch-hooks disengage, or /orch-hooks disengage guard to leave
the dispatch-form check on, switches the guard off for the session that runs
it. A fault in this script exits 0 after a warning, so a broken hook
never blocks a session.

Standard library only.
"""

import json
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch_form import form_errors, refusal
from hook_state import hook_disengaged

EDIT_TOOLS = frozenset({"Edit", "Write", "NotebookEdit"})
SHELL_TOOLS = frozenset({"Bash", "Monitor"})

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The plugin scripts the Orchestrator runs, relative to the plugin root.
PLUGIN_SCRIPTS = frozenset(
    {
        "scripts/ci_monitor/ci_monitor.py",
        "scripts/check_config.py",
        "scripts/dispatch_cost.py",
        "scripts/list_labeled.py",
    }
)
# Commands the Orchestrator runs by bare name from a plugin this one depends on.
# Claude Code adds each plugin's bin/ to the Bash tool's PATH but not to a hook
# process's PATH, so the guard cannot resolve these the way the Bash tool will;
# it allows the exact names, with no path and no interpreter in front of them.
BARE_COMMANDS = frozenset({"update_gh_labels.sh"})
INTERPRETERS = frozenset({"python3", "python", "bash", "sh"})
GIT_SUBCOMMANDS = frozenset({"branch", "fetch", "status", "rev-parse", "ls-remote"})
# `git branch` may create a branch or list them, but not delete, move, copy or force.
GIT_BRANCH_REFUSED_FLAGS = frozenset(
    {"-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy", "-f", "--force"}
)
# Characters that would let one command line run, redirect or expand into more.
SHELL_METACHARACTERS = frozenset(";&|<>`$\n\r()")

BASH_ALLOWED_FORMS = (
    "date [-u] [+FORMAT]",
    "sleep SECONDS",
    "git {branch,fetch,status,rev-parse,ls-remote} ... (git branch creates or lists only)",
    "update_gh_labels.sh ... (from the github-supplement plugin, by bare name)",
    "python3 <plugin root>/scripts/ci_monitor/ci_monitor.py ...",
    "python3 <plugin root>/scripts/check_config.py ...",
    "python3 <plugin root>/scripts/dispatch_cost.py ...",
    "python3 <plugin root>/scripts/list_labeled.py OWNER REPO LABEL",
)

MODE_NOTE = (
    "This session is in Orchestrator mode (/orchestrate); its guard stays registered until the "
    "session ends. The Orchestrator dispatches a Programmer for any change to the tree and a "
    "Reviewer for any judgement of it; it does neither itself. For other work, start a new "
    "session, or have the user run /orch-hooks disengage guard."
)


def _in_worktree(path):
    """Return True when `path`, as written or resolved, runs through `.claude/worktrees/`.

    Both forms have their dot segments removed, so `.claude/./worktrees` and
    `.claude/x/../worktrees` count. The written form catches a
    `.claude/worktrees` that is itself a symlink to elsewhere; the resolved
    form, which `_within` also uses, catches a symlink into a worktree. A path
    that cannot be resolved counts, so that it is refused.

    The comparison ignores case on every filesystem, so `.Claude/Worktrees`
    counts: on a case-insensitive one, such as macOS's default APFS, it names
    the same directory, and `realpath` there does not restore the on-disk case.
    It uses `str.casefold`, Unicode default case folding as APFS applies it,
    not `str.lower`, which leaves U+017F LONG S as it is although `worktreeſ`
    folds to `worktrees`. A genuinely distinct `.claude/Worktrees` on a
    case-sensitive filesystem is refused too; that cost is accepted.
    """
    try:
        forms = (os.path.normpath(path), os.path.realpath(path))
    except ValueError:
        return True
    for form in forms:
        parts = form.replace("\\", "/").casefold().split("/")
        if any(
            parts[index] == ".claude" and parts[index + 1] == "worktrees"
            for index in range(len(parts) - 1)
        ):
            return True
    return False


def _within(path, directory, ignore_case=False):
    """Return True when `path` is `directory` or lies under it, once both are resolved.

    With `ignore_case`, both are case-folded first, as `_in_worktree` folds.
    """
    if not directory:
        return False
    try:
        path, directory = os.path.realpath(path), os.path.realpath(directory)
        if ignore_case:
            path, directory = path.casefold(), directory.casefold()
        relative = os.path.relpath(path, directory)
    except ValueError:
        return False
    return relative == "." or not relative.startswith("..")


def _covers_worktree(root, project):
    """Return True when a recursive search from `root` would reach the project's worktrees.

    That is when the project's `.claude/worktrees` lies under `root`, compared
    ignoring case as `_in_worktree` does. `root` is refused as well when it is
    in a worktree or is a `.claude` directory itself, the project's or another,
    tested as `_in_worktree` tests its `worktrees` child. A `.claude/worktrees`
    deeper under `root` that is not the project's is not looked for. Whether
    ripgrep's ignore rules would skip the worktrees is not considered: a
    project need not list them in .gitignore.
    """
    if _in_worktree(os.path.join(root, "worktrees")):
        return True
    return bool(project) and _within(
        os.path.join(project, ".claude", "worktrees"), root, ignore_case=True
    )


def project_dir(payload=None):
    """Return the project root: $CLAUDE_PROJECT_DIR, which Claude Code exports to hooks, else cwd."""
    directory = os.environ.get("CLAUDE_PROJECT_DIR")
    if not directory and isinstance(payload, dict):
        directory = payload.get("cwd")
    return directory or None


def read_allowed(path, project=None):
    """Return True when the Orchestrator may Read `path`.

    Markdown anywhere, or any file under the project's `.claude/` or this
    plugin's own directory, but nothing under `.claude/worktrees/`. A
    `.claude` directory elsewhere, such as ~/.claude/projects/ with its
    sub-agent transcripts, is not the project's and is not allowed.
    """
    if not isinstance(path, str) or not path:
        return False
    if _in_worktree(path):
        return False
    if path.lower().endswith((".md", ".markdown")):
        return True
    if _within(path, PLUGIN_ROOT):
        return True
    return bool(project) and _within(path, os.path.join(project, ".claude"))


def grep_allowed(tool_input, project=None, cwd=None):
    """Return True when the Orchestrator may run this Grep.

    Its search root, `path` or else the session's `cwd` (the payload's, which
    is where the Grep tool searches; the hook process's when absent), must not
    cover the project's `.claude/worktrees/` (see `_covers_worktree`), so
    neither the project's `.claude/` nor any directory above it may be
    searched, whatever the glob. Within that, the path must be one Read
    allows, or the glob Markdown only.
    """
    path = tool_input.get("path")
    has_path = isinstance(path, str) and bool(path)
    if _covers_worktree(path if has_path else (cwd or "."), project):
        return False
    if has_path and read_allowed(path, project):
        return True
    return markdown_glob(tool_input.get("glob"))


def markdown_glob(glob):
    """Return True when every pattern in a Grep `glob` is a positive Markdown glob.

    The Grep tool splits `glob` into patterns on whitespace, and on commas
    outside braces, and passes each to ripgrep. Each must end in `.md` or
    `.markdown` and must not be a negation (`!`), since ripgrep reads a glob
    made only of negations as everything except them. Unbalanced braces are
    refused, since where the tool would split them is unclear.
    """
    if not isinstance(glob, str):
        return False
    patterns, current, depth = [], "", 0
    for char in glob:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
        if char.isspace() or (char == "," and depth == 0):
            patterns.append(current)
            current = ""
        else:
            current += char
    patterns.append(current)
    patterns = [pattern for pattern in patterns if pattern]
    return (
        depth == 0
        and bool(patterns)
        and all(
            not pattern.startswith("!") and pattern.lower().endswith((".md", ".markdown"))
            for pattern in patterns
        )
    )


def _plugin_script(word, cwd):
    """Return the plugin-relative path `word` names, or None if it names no plugin script."""
    path = word if os.path.isabs(word) else os.path.join(cwd or os.getcwd(), word)
    try:
        relative = os.path.relpath(os.path.realpath(path), os.path.realpath(PLUGIN_ROOT))
    except ValueError:
        return None
    relative = relative.replace("\\", "/")
    return relative if relative in PLUGIN_SCRIPTS else None


def command_allowed(command, cwd=None):
    """Return True when the Orchestrator may run `command` through Bash or Monitor."""
    if not isinstance(command, str) or not command.strip():
        return False
    if any(char in SHELL_METACHARACTERS for char in command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    program, args = words[0], words[1:]
    if program == "date":
        return all(arg in ("-u", "--utc") or arg.startswith("+") for arg in args)
    if program == "sleep":
        return len(args) == 1 and args[0].isdigit()
    if program == "git":
        if not args or args[0] not in GIT_SUBCOMMANDS:
            return False
        if args[0] == "branch":
            return not any(arg in GIT_BRANCH_REFUSED_FLAGS for arg in args[1:])
        return True
    if program in BARE_COMMANDS:
        return True
    if program in INTERPRETERS:
        return bool(args) and _plugin_script(args[0], cwd) is not None
    return _plugin_script(program, cwd) is not None


def decide(payload):
    """Return (exit_code, message) for a hook payload."""
    if not isinstance(payload, dict) or payload.get("agent_id"):
        return 0, ""
    if hook_disengaged("guard", payload.get("session_id")):
        return 0, ""
    tool = payload.get("tool_name")
    if not isinstance(tool, str):
        return 0, ""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool in EDIT_TOOLS:
        return (
            2,
            "[orchestrate] refused: the Orchestrator does not edit or write files. " + MODE_NOTE,
        )
    if tool == "Read":
        path = tool_input.get("file_path")
        if read_allowed(path, project_dir(payload)):
            return 0, ""
        return 2, (
            "[orchestrate] refused: the Orchestrator does not read source files (%r). It reads "
            "Markdown, the project's .claude/ and the plugin's own files only, never under "
            ".claude/worktrees/, where the sub-agents' checkouts are. " % path
        ) + MODE_NOTE
    if tool == "Grep":
        if grep_allowed(tool_input, project_dir(payload), payload.get("cwd")):
            return 0, ""
        return 2, (
            "[orchestrate] refused: Grep returns file content, and the Orchestrator reads only "
            "Markdown, the project's .claude/ and the plugin's own files (outside "
            ".claude/worktrees/). Give a `path` it may read, or a `glob` whose every pattern ends in .md "
            "or .markdown (no `!` negation), and a `path` whose search cannot reach .claude/worktrees/: not .claude/ "
            "itself, the project root or a directory above it (with no `path`, the search starts "
            "at the cwd). Search a subdirectory such as .claude/skills/ or docs/, or a single "
            "file, instead. "
        ) + MODE_NOTE
    if tool in SHELL_TOOLS:
        command = tool_input.get("command")
        if command is None and tool == "Monitor":
            return 0, ""
        if command_allowed(command, payload.get("cwd")):
            return 0, ""
        return 2, (
            "[orchestrate] refused: in Orchestrator mode %s runs only these commands, one per call, "
            "with no shell operators, redirections or expansions:\n%s\n"
            % (tool, "\n".join("  " + form for form in BASH_ALLOWED_FORMS))
        ) + MODE_NOTE
    if tool == "SendMessage":
        errors = form_errors(tool_input.get("message"))
        if not errors:
            return 0, ""
        return 2, refusal("this SendMessage", errors)
    return 0, ""


def main():
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError) as error:
        sys.stderr.write(
            "[orchestrate] orchestrator_guard.py could not read its input: %s\n" % error
        )
        return 0
    try:
        code, message = decide(payload)
    except Exception as error:  # noqa: BLE001 - a broken hook must never wedge a session
        sys.stderr.write("[orchestrate] orchestrator_guard.py failed: %r\n" % (error,))
        return 0
    if message:
        sys.stderr.write(message + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
