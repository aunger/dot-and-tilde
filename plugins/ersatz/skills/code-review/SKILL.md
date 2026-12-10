---
name: code-review
description: Review the current diff, or a PR number/branch/path target, for correctness bugs (plus broken CLAUDE.md rules) at the effort level given first, before any target (low|medium|high|xhigh|max: from few high-confidence findings to many, some uncertain); with no level given, it uses the session's effort level. Pass --comment to post findings as inline PR comments, or --fix to apply them to the working tree after the review. Pass --max-findings <n> to report up to n findings, or --max-findings all for every finding.
when_to_use: Use the max level only when the user, or instructions such as CLAUDE.md or a skill, explicitly ask for it, never on your own judgment: it is the costliest level and starts many reviewer subagents.
argument-hint: "[low|medium|high|xhigh|max] [--fix] [--comment] [--max-findings <n>|all|default] [target]"
context: fork
agent: general-purpose
allowed-tools: Bash(python3 "${CLAUDE_SKILL_DIR}/render.py":*)
---

This review's instructions depend on the arguments and on the repository, so a
script assembles them. Before anything else, run this one command from the
repository's working directory, alone, with nothing chained, piped or
redirected:

```
python3 "${CLAUDE_SKILL_DIR}/render.py" --session-effort=${CLAUDE_EFFORT} -- '<arguments>'
```

- Replace `<arguments>` with the text between the backticks on the
  "Arguments" line below, copied exactly, keeping the single quotes around it.
  Write any single quote inside it as `'\''`. If that text is empty, leave out
  `-- '<arguments>'`.
- If you have no Agent tool, add `--no-agent` before `--`.

Arguments: `$ARGUMENTS`

What the command prints is the whole of this review's instructions: carry them
out exactly as if they were written here, and do not start reviewing before you
have them. If the command fails or is refused, report that and stop.
