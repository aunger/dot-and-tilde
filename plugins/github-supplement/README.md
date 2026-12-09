# GitHub supplement

Tools for agents that work on GitHub through the GitHub MCP server, covering what the server's tools leave out.

## Helpers on `PATH`

Claude Code adds this plugin's `bin/` to the Bash tool's `PATH`, so each helper runs by bare name.
Each needs no `gh` CLI, and takes its token from `GITHUB_TOKEN` in the environment, never from the command line.
Outside a Claude Code cloud session each requires that token.
In one, where the proxy is present (`CLAUDE_CODE_REMOTE` is `true` and `HTTPS_PROXY` or `https_proxy` is non-empty), each runs without `GITHUB_TOKEN` and sends no `Authorization` header; a token that is set is still sent, and the proxy replaces it.
There, their 401 and 403 messages do not blame the token: they tell a proxy refusal (a `docs.anthropic.com` `documentation_url`) from a GitHub refusal, and name the [`github-api-in-session`](#skill) skill.

| Command | What it does |
| --- | --- |
| `update_gh_labels.sh OWNER REPO NUMBER [--add L]... [--remove L]...` | Adds and removes specific labels through GitHub's delta endpoints. The MCP tool's `labels` field replaces the whole set, which silently discards labels anyone else applied since it was read. |
| `link_gh_issues.py add OWNER REPO NUMBER (--blocked-by N \| --parent-of N)` | Records an issue dependency or a sub-issue. |
| `delete_gh_comment.sh OWNER REPO COMMENT_ID` | Deletes one issue or PR comment, which the MCP tools have no verb for. |

Each script's header documents its arguments and exit codes.

## Skill

[`github-api-in-session`](skills/github-api-in-session/SKILL.md) records how GitHub's REST API behaves inside a Claude Code cloud session: how to tell whether the proxy is present; that it replaces `GITHUB_TOKEN` with its own credential, so a write lands as that credential's account; how to tell the proxy's refusals from GitHub's; and what the issue-relationship endpoints accept.
An agent loads it on demand, when a GitHub call fails or before it writes issue links, so sessions that never need it pay nothing for it.
A project that installs the plugin needs no copy of these findings in its own files.

## Hooks

`hooks/hooks.json` registers one script for `SessionStart` and `SubagentStart`, and three `PostToolUse` hooks, active in every session where the plugin is enabled:

| Event and matcher | Script | What it does |
| --- | --- | --- |
| `SessionStart` and `SubagentStart`, every agent | `scripts/scratchpad-rule.sh` | Adds the scratchpad rule (see below) to the session's and each sub-agent's context, naming the agent's subdirectory. |
| `PostToolUse`, `Agent` | `scripts/post-tool-use-fetch.sh` | Runs `git fetch --prune` in the project's checkout (else the session's cwd) after each sub-agent returns, so the session sees what the sub-agent pushed. Never fails the call. |
| `PostToolUse`, `mcp__github__.*` | `scripts/post-tool-use-github-readback.sh` | Reads back the text of every GitHub write and reports any difference from what was sent, or that it could not check. `scripts/verify_github_write.py` does the work. |
| `PostToolUse`, `Bash\|Write\|Edit\|NotebookEdit` | `scripts/post-tool-use-scratchpad-isolation.sh` | Warns a worktree sub-agent that reached the shared scratchpad outside its own subdirectory (see below). |

### Scratchpad files

Every agent in a session, including each worktree sub-agent, is given the same scratchpad directory.
A helper left at its top level can be overwritten or run by another agent, which then reports results from a tree it never touched.

- Keep scratch files in a subdirectory of the scratchpad named after your worktree directory (`agent-<id>`), or for the top-level agent, the checkout directory, never at its top level.
- A helper that reports a test result prints the worktree path and `HEAD` it ran against, and you check both before reporting.

The second point is what catches a crossed result; the first only makes one rarer.
`scripts/scratchpad-rule.sh` gives the session's agent and every sub-agent both points, so a project that installs the plugin needs no copy of them in its own `CLAUDE.md` or `AGENTS.md`.
The subdirectory it names is the worktree's directory name when the agent runs in a worktree under `.claude/worktrees/` (for a worktree sub-agent, `agent-<agent_id>`).
Outside a worktree it is `agent-<agent_id>` for a sub-agent and the project directory's name for the session's agent.
A sub-agent spawned without its own worktree from inside one is named after that worktree, so it shares the subdirectory of the agent that spawned it.
The `PostToolUse` scratchpad hook warns a worktree agent about the first point, after the call has run; nothing checks the second.

## Testing

From the root of dot-and-tilde:

```bash
python3 -m unittest discover -s plugins/github-supplement/tests -p 'test_*.py'
for t in plugins/github-supplement/tests/test_*.sh; do bash "$t"; done
```
