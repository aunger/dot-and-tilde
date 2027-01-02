# GitHub supplement

Tools and knowledge for agents that work on GitHub through its REST API (with `gh api` or `curl`) or the GitHub MCP server.
They cover what's omitted or tricky in those routes, and how GitHub's web APIs behave and misbehave in a Claude Code cloud session.

## Helpers on `PATH`

Claude Code adds this plugin's `bin/` to the Bash tool's `PATH`, so each helper runs by bare name.
Each needs Python 3.10 or later, and no `gh` CLI, and takes its token from `GITHUB_TOKEN` in the environment, never from the command line.
The read-back hook's `scripts/verify_github_write.py` needs Python 3.10 too.
Outside a Claude Code cloud session each requires that token.
In one, where the proxy is present (`CLAUDE_CODE_REMOTE` is `true` and `HTTPS_PROXY` or `https_proxy` is non-empty), each runs without `GITHUB_TOKEN` and sends no `Authorization` header; a token that is set is still sent, and the proxy replaces it.
There, their 401 and 403 messages do not blame the token: they tell a proxy refusal (a `docs.anthropic.com` `documentation_url`), quoting the proxy's message, from a GitHub refusal, which names the [`github-api-in-session`](#skills) skill.

| Command | What it does |
| --- | --- |
| `gh_issue_link.py ISSUE [--RELATION [X]...]... [--no-RELATION X...]...` | Reads and writes an issue's links. With no flags it reads all of them, which `GET /issues/{n}` does not list and `gh issue view` cannot read in a session. The relations are named for GitHub's REST collections: `--blocked_by`, `--blocking`, `--sub_issues`, `--parent` and `--relates_to`. A relation flag with values adds them, with `--no-` in front removes them, and with no values reads that relation. |
| `gh_label.py ISSUE [--labels [L]...]... [--no-labels L...]...` | Reads an issue's or pull request's labels, and adds and removes specific ones through GitHub's delta endpoints. The MCP tool's `labels` field replaces the whole set, which silently discards labels anyone else applied since it was read. |
| `gh_comment.py COMMENT [--delete]` | Reads one issue or PR conversation comment, or with `--delete` deletes it, which the MCP tools have no verb for. It does not post one. |

Each takes the thing it acts on first, and with no flags reads it; `--dry-run` previews a write, and `--json` prints a read as GitHub returned it.
`ISSUE` is `123`, `#123`, `owner/repo#123` or a github.com URL, and a bare number resolves against the `origin` remote of the current directory's repository.
Quote `#123` in a shell, where it otherwise starts a comment.
Each script's header documents its arguments and exit codes, and `--help` lists its flags.
The three share `bin/_gh_rest.py`, a module beside them that is not a command.

## Skills

| Skill | What it does |
| --- | --- |
| [`link`](skills/link/SKILL.md) | Runs `gh_issue_link.py` with its arguments unchanged: `/link 91` reads #91's links, and `/link 1 --sub 2 3 --no-rel 4` writes some. |
| [`label`](skills/label/SKILL.md) | Runs `gh_label.py` the same way. |
| [`comment`](skills/comment/SKILL.md) | Runs `gh_comment.py` the same way. It reads or deletes a comment, and cannot post one. |
| [`github-api-in-session`](skills/github-api-in-session/SKILL.md) | Records how GitHub's REST API behaves inside a Claude Code cloud session (see below). |

A person or an agent can invoke the first three.
Each makes one Bash call to its script by bare name, with every argument quoted so that `#2` reaches the script as text.
An agent that can run Bash saves a round trip by calling the script directly.

`github-api-in-session` covers how to tell whether the proxy is present; that it replaces `GITHUB_TOKEN` with its own credential, so a write lands as that credential's account; how to tell the proxy's refusals from GitHub's; how to read an issue's links, and what the issue-relationship endpoints accept; and how to move an issue to another repository.
An agent loads it on demand, when a GitHub call fails or before it reads or writes issue links, so sessions that never need it pay nothing for it.
A project that installs the plugin needs no copy of these findings in its own files.

## Hooks

`hooks/hooks.json` registers the following hooks, active in every session where the plugin is enabled:

| Event and matcher | Script | What it does |
| --- | --- | --- |
| `SessionStart` and `SubagentStart`, every agent | `scripts/scratchpad-rule.sh` | Adds the scratchpad rule (see below) to the session's and each sub-agent's context, naming the agent's subdirectory. |
| `SessionStart` | `scripts/session-start-origin-head.sh` | Sets `origin/HEAD` to the remote's default branch in the project's checkout (else the session's cwd) when it is unset or names a branch that is gone, so the review skills can diff against it; a cloud session can start without it. Fetches the default branch first if the checkout has not, and the rest of a shallow checkout's history if `origin/HEAD` and `HEAD` then have no merge base. Prints nothing unless a step fails or the remote takes longer than 10 seconds over one, then a one-line warning. Where there is no `timeout` command, as on stock macOS, a remote that does not answer holds the session for 40 seconds instead, and there is no warning. Never fails the session. |
| `PostToolUse`, `Agent` | `scripts/post-tool-use-fetch.sh` | Runs `git fetch --prune` in the project's checkout (else the session's cwd) after each sub-agent returns, so the session sees what the sub-agent pushed. Never fails the call. |
| `PostToolUse`, `mcp__github__.*` | `scripts/post-tool-use-github-readback.sh` | Reads back the text of every GitHub write and reports any difference from what was sent, or that it could not check. `scripts/verify_github_write.py` does the work. |
| `PostToolUse`, `Bash\|Write\|Edit\|NotebookEdit` | `scripts/post-tool-use-scratchpad-isolation.sh` | Warns a worktree sub-agent that reached the shared scratchpad outside its own subdirectory (see below). |

### What the read-back ignores

Before comparing, the read-back removes Claude session bylines from both texts, including the `_Generated by [Claude Code](https://claude.ai/code)_` footer, and drops trailing newlines.
dot-and-tilde's `.github/workflows/strip-session-bylines.yml` removes those within seconds of a write, so reporting them would raise an alarm over something about to be fixed.
A repository that installs this plugin without a workflow like it keeps those footers, and the hook never reports them.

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

## Maintenance

The helpers and `scripts/verify_github_write.py` send `X-GitHub-Api-Version: 2022-11-28`, and so does orchestrate's `scripts/list_labeled.py`; `git grep 2022-11-28` finds them.
Orchestrate's `scripts/ci_monitor/ci_monitor.py` sends no version header, and a request without one is served `2022-11-28` too.

Stay on `2022-11-28` for now.
GitHub serves it and `2026-03-10`, the most recent, and new features reach every supported version, so `2026-03-10` adds nothing these scripts use; the `relates_to` endpoints answer under both.
GitHub supports a version for at least 24 months after its successor's release, so `2022-11-28` lasts until at least 2028-03-10; [GitHub's breaking-changes page](https://docs.github.com/en/rest/about-the-rest-api/breaking-changes) gives no end date (checked 2026-12-08).

Before moving a caller to `2026-03-10`, check it against that version's removals on the breaking-changes page.
These are the ones nearest to what the scripts read, though none of them read any of these at 2026-12-08:

- `assignee` on issues and pull requests; read `assignees`.
- `merge_commit_sha` on pull requests.
- `rate` on `GET /rate_limit`; read `resources.core`.
- `has_downloads` on repositories.

## Testing

From the root of dot-and-tilde:

```bash
python3 -m unittest discover -s plugins/github-supplement/tests -p 'test_*.py'
for t in plugins/github-supplement/tests/test_*.sh; do bash "$t"; done
```
