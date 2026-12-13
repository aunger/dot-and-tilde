# Orchestrate: a multi-agent development cycle as a Claude Code plugin

`/orchestrate <issue-number>` runs a GitHub issue through a fixed development cycle: a Programmer works it on its own branch and opens a PR (or explains on the issue why not), a Reviewer reviews on GitHub, the two debate until the Reviewer says `LGTM`, a CI Monitor reports the checks that matter, a Verification Planner files every before-merging requirement as a tracking issue, and a Verifier carries them out.
The session that runs the skill is the **Orchestrator**: it dispatches, labels, and routes, and never does the work itself.

The plugin is self-contained: everything about the cycle lives here, and everything about the project it runs in lives in the project (its instructions and one configuration file).
That split is what lets the plugin move to other projects, or out of this one, without either side losing anything.

## Layout

| Path                           | What it is                                                                                                                                                                                       |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `.claude-plugin/plugin.json`   | The plugin manifest.                                                                                                                                                                             |
| `skills/orchestrate/SKILL.md`  | The `/orchestrate` skill: the Orchestrator's rules, the label protocol, and the routing between rounds. Loads when the user invokes it, never on its own.                                        |
| `agents/`                      | One sub-agent per role: `programmer`, `reviewer`, `verification-planner`, `verifier`. Each runs in its own git worktree.                                                                         |
| `reference/`                   | Documents the skill and the agents read on demand, so no agent's context carries a phase it is not in.                                                                                           |
| `hooks/hooks.json`             | The plugin's hooks: the dispatch-form check on every Agent call, the `/orch-hooks` handler, and the check that keeps tool calls away from the hook state.                                        |
| `scripts/hooks/`               | The hook scripts: `check_dispatch.py`, `orchestrator_guard.py` (registered by the Orchestrator skill for the session that runs it), `hook_state.py`, `protect_state.py`, and the form validator. |
| `skills/orch-hooks/SKILL.md`   | `/orch-hooks disengage` and `/orch-hooks engage`: switch both hooks, or the one named, off or back on for the rest of the current session, a later `/orchestrate` included. User-invoked only.   |
| `scripts/ci_monitor/`          | The CI Monitor, with its README and tests.                                                                                                                                                       |
| `scripts/dispatch_cost.py`     | Reports a cycle's token spend from the session transcripts, while they exist.                                                                                                                    |
| `scripts/check_config.py`      | Validates a project configuration file; it runs as a single file, so a project's CI can fetch it alone (see "Project configuration").                                                            |
| `scripts/list_labeled.py`      | Lists the open issues and PRs carrying a label, with linked items, their states and PR head branches, so the Orchestrator can resolve a launch that names a label.                               |

Every script is standard-library Python or plain bash, with its tests in a `test_*` file beside it.

The GitHub REST helpers the cycle calls, `update_gh_labels.sh`, `link_gh_issues.py` and `delete_gh_comment.sh`, belong to the github-supplement plugin, which this plugin declares as a dependency.
Claude Code puts that plugin's `bin/` on the Bash tool's `PATH`, so the cycle runs them by bare name.

## Progressive revelation

Nothing here loads into a session on its own.
The Orchestrator skill sets `disable-model-invocation: true`, so its description is not even listed to the model; only `/orchestrate` loads it.
The skill holds the rules every phase needs and names the reference file for each later phase (`reference/ci-monitor-loop.md` once a Reviewer says `LGTM`, `reference/verification.md` once the named checks are green), so the Orchestrator reads a phase when it reaches it.
Each agent definition is its own system prompt and names the reference files its role reads (`reference/review-cycle.md` for the Author and Reviewer, `reference/nested-subagents.md` for any agent that delegates), so a Reviewer never carries the Planner's procedure and the Programmer never carries the Monitor loop.
The scripts' READMEs load only when an agent reads a file beside them.

## Communication rules

A sub-agent receives the **dispatch form** of `reference/dispatch-form.md` and nothing else: five lines naming the repository, the issue, the PR, the branch, and a verification-plan comment id, each `None` where it does not apply.
Everything else it needs is on GitHub, where it reads it fresh each round.
The Orchestrator never summarizes, interprets, or adds context, and never carries one agent's words to another; Author and Reviewer argue in PR comments.

Two hooks enforce this rather than ask for it:

- `hooks/hooks.json` runs `scripts/hooks/check_dispatch.py` before every Agent call.
  A call whose `subagent_type` is one of this plugin's agents is refused, with the reason and the form printed for the model, unless its `prompt` is exactly the form.
- The Orchestrator skill registers `scripts/hooks/orchestrator_guard.py` for the rest of the session that invoked `/orchestrate`.
  In that session's main conversation (never in a sub-agent) it refuses `Edit`, `Write` and `NotebookEdit`; allows `Read` and `Grep` only on Markdown or files under the project's `.claude/` or the plugin's directory, never under `.claude/worktrees/` in any letter case, and refuses a `Grep` from the project's `.claude/`, the project root or a directory above it, whose search would reach there; lets `Bash` and `Monitor` run only the commands the skill names (`date`, `sleep`, a few `git` subcommands, and the plugin's own scripts), with no shell operators; and refuses a `SendMessage` that is not the form.
  Those are the file and shell side of the Orchestrator's "may not" rules in executable form.
  The GitHub MCP tools are not checked, so not reading a PR's diff or comments stays a rule the Orchestrator keeps.

To switch the hooks off for a session, a person runs `/orch-hooks disengage` (`/orch-hooks engage` restores them, `/orch-hooks status` or a bare `/orch-hooks` reports each one's state).
To change one hook alone, name it after `disengage` or `engage`: `dispatch` for the dispatch-form check, `guard` for the Orchestrator guard, as in `/orch-hooks disengage guard`.
The setting lasts until the session ends or `/orch-hooks` changes it; a later `/orchestrate` in the same session does not reset it.
A `UserPromptExpansion` hook makes the change: Claude Code fires that event when a person types a command, never when the model invokes one, and the skill is user-invoked only besides.
The hook records the session id in `.state/disengaged-sessions` under the plugin root, alone when both hooks are off or followed by the hook's name when one is; each enforcing hook reads that file first and exits before doing anything for a session listed for it.
A file written before hooks could be named lists bare session ids, which still mean both.
The file is not under `${CLAUDE_PLUGIN_DATA}` because the Orchestrator guard is a skill hook, and Claude Code gives a skill hook only `${CLAUDE_PLUGIN_ROOT}`; under a marketplace install an update moves the root and drops the state, which re-engages the hooks, while a plugin loaded from a fixed directory keeps it.
Nothing else writes the file, and `scripts/hooks/protect_state.py` refuses any Bash, Monitor, Write or Edit call, in any session or agent, whose command or path names it.
That check reads text, so it stops the obvious route rather than every route; in Orchestrator mode the guard's command allowlist covers the rest.
Setting the environment variable `ORCHESTRATE_HOOKS_DISENGAGED` to anything but empty, `0` or `false` in Claude Code's own environment disengages both hooks for every session that has it; it has no per-hook form.
While it is set, every `/orch-hooks` line reports that the variable governs; a `disengage` or `engage` is still recorded and applies once Claude Code runs without it.

Each agent returns one fixed signal (the Reviewer's `LGTM` / `Changes requested` / `Cannot work`, the Verifier's three) or a plain location report, and the Orchestrator routes on that alone.

## Project configuration

The plugin reads a project's facts from `.claude/orchestrate.json` at the project root (`${CLAUDE_PROJECT_DIR}`), a JSON object with these keys.
Keys beginning with `_` are comments.

| Key                           | Required | Read by                       | Meaning                                                                                                                                                                                                                     |
| ----------------------------- | -------- | ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `repository`                  | yes      | Orchestrator, agents, Monitor | `OWNER/REPO`. The Orchestrator passes it to the Monitor as `--repo`.                                                                                                                                                        |
| `named_checks`                | yes      | Orchestrator                  | The CI check names the cycle drives to green. A check is green when its conclusion is `success`, `neutral`, or `skipped`. Keep a merge gate that is red by design off this list.                                            |
| `verification_plan_marker`    | no       | Planner, Verifier             | One HTML comment that is the whole first line of the verification-plan comment, and how later runs find it. Default `<!-- orchestrate-verification-plan -->`. Keep a project's historical marker so old comments are found. |
| `default_model`               | no       | Orchestrator                  | The model for every role unless the user or a `model-author-<model>` / `model-reviewer-<model>` label says otherwise. Default `opus`.                                                                                       |
| `max_rounds`                  | no       | Orchestrator                  | Programmer / Reviewer rounds before the cycle stops and escalates. Default `4`.                                                                                                                                             |
| `ignored_check_regex`         | no       | Monitor, Reviewer             | Check names left out of the Monitor's verdict (a merge gate). Regex.                                                                                                                                                        |
| `artifact_name_regex`         | no       | Monitor                       | Which run artifacts carry per-test markers. Regex.                                                                                                                                                                          |
| `test_marker_regex`           | no       | Monitor                       | The marker that prefixes each test's JSON payload. Regex.                                                                                                                                                                   |
| `interesting_step_regex`      | no       | Monitor                       | Steps that print a line on a non-failing conclusion. Regex.                                                                                                                                                                 |
| `deferred_verdict_step_regex` | no       | Monitor                       | Steps whose own `success` is not a test verdict. Regex.                                                                                                                                                                     |

The five regex keys are the CI Monitor's own configuration; `scripts/ci_monitor/README.md` explains each, and the Monitor ignores every other key.
`scripts/check_config.py` reports a missing or malformed key.
It imports only the standard library and nothing beside it, so it runs as a single file from wherever it is: a checkout of dot-and-tilde, the installed plugin's directory (the `installPath` that `claude plugin list --json` reports), or a copy fetched alone.
To check against the commit a project's marketplace pins, without checking out dot-and-tilde, fetch the script at that commit and run it.
From the root of gallery-button-for-pixel-camera, whose marketplace is `.claude/gb4pc-tools/.claude-plugin/marketplace.json` (added in aunger/gallery-button-for-pixel-camera#1390):

```bash
marketplace=.claude/gb4pc-tools/.claude-plugin/marketplace.json
url=$(python3 -c '
import json, sys
[source] = [p["source"] for p in json.load(open(sys.argv[1]))["plugins"] if p["name"] == "orchestrate"]
print("https://raw.githubusercontent.com/{url}/{sha}/{path}/scripts/check_config.py".format(**source))
' "$marketplace") &&
script=$(curl -fsSL "$url") &&
python3 -c "$script" .claude/orchestrate.json
```

It exits non-zero if the marketplace has no single `orchestrate` entry, if the fetch fails, or if the check does.
It expects a `git-subdir` source whose `url` is a GitHub `OWNER/REPO` and which pins a `sha`, as gallery-button-for-pixel-camera's entries are; with those, a project that pins a fork or another path checks the script it installs.
Pin a commit on dot-and-tilde's `main`: a commit that no branch, tag or pull request reaches any longer, after a force-push for instance, can be garbage-collected and stop fetching.
This checks the pinned commit, which is what a fresh install gets; an existing install stays on its old commit until the marketplace and the plugin are updated.
gallery-button-for-pixel-camera's `scripts/test_orchestrate_config.py` runs the same check in its tests, fetching the script its own way.

## Labels

The protocol uses these labels, which the project must have:

| Label                     | Meaning                                                                                                            |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `orchestrate`             | A human marks an issue or PR ready for the cycle. Replaced by `orchestrating` at launch.                           |
| `orchestrating`           | On the issue and the PR for the whole cycle; removed when the Orchestrator concludes. A merge gate may hold on it. |
| `changes requested`       | An Author round is owed (after a `Changes requested` review, a failed named check, or a failed verification).      |
| `changes done`            | The Author returned; removed when the Reviewer returns.                                                            |
| `verification needed`     | Before-merging items are open.                                                                                     |
| `verified`                | Every before-merging item is confirmed, or there were none.                                                        |
| `model-author-<model>`    | Run the Author on `<model>`.                                                                                       |
| `model-reviewer-<model>`  | Run the Reviewer on `<model>`.                                                                                     |
| `effort-author-<level>`   | Run the Author at effort `<level>`: `low`, `medium`, `high`, `xhigh` or `max`.                                     |
| `effort-reviewer-<level>` | Run the Reviewer at effort `<level>`.                                                                              |

The last four rows are label families, and a project creates only the members it uses.
A role's model and its effort are separate labels, set independently.
A model or effort the user names at launch wins over the label; with neither a choice nor a label, the role runs on `default_model`, at the effort Claude Code gives a sub-agent when none is set (the skill's "Model and effort selection").
Neither is checked against the other; Claude's [effort documentation](https://platform.claude.com/docs/en/build-with-claude/effort) says which levels each model supports.
Each of the four prefixes is a mutually exclusive group (the merge gate's `exclusive-prefixes`, below), so a work item carries at most one label of each.

Transitions are applied with github-supplement's `update_gh_labels.sh`, never with a tool that replaces the whole label set.

### The merge gate

The cycle never merges, and nothing in it opens a merge gate early: a project that wants its merges held while a cycle runs supplies the gate itself.
[aunger/vcs-automation](https://github.com/aunger/vcs-automation)'s `check-blocking-labels` action is the gate this protocol pairs with.
It fails, holding the merge through a required check named after its job, while any open pull request at the head commit carries one of its `blocking-labels`, which for this protocol are `orchestrating`, `verification needed`, `changes requested` and `changes done`.
Its README's section [The merge gate and orchestrate's labels](https://github.com/aunger/vcs-automation#the-merge-gate-and-orchestrates-labels) gives the wiring:

- the job that runs it, with `enforce-mutually-exclusive-labels` before it in the same job;
- the exclusive sets that keep the protocol's paired labels apart, and the exclusive prefixes `model-author-`, `model-reviewer-`, `effort-author-` and `effort-reviewer-`;
- `propagate-issue-labels`' `excluded-labels`, which stops an issue's protocol labels being copied onto its pull request, since the two carry them separately;
- and `wake-snoozed-issues`' `remove-on-wake`, which takes them off a woken issue so it does not resume mid-cycle.

The project's `.claude/orchestrate.json` leaves the gate's check off `named_checks` and matches it with `ignored_check_regex`, since it is red for the whole cycle by design.
In gallery-button-for-pixel-camera the gate is the `Administrative merge holds (not failure)` job of `administrative-merge-holds.yml`, which its `ignored_check_regex` matches.

## What the project supplies

The agents load the project's `CLAUDE.md` or `AGENTS.md` like any sub-agent, and defer to it for everything that is the project's rather than the cycle's: how to build and test, how to write a PR description, how to write an issue or a comment, attribution footers, and dependency pinning.
The plugin repeats none of that.

## Loading

Every part of the plugin loads only when Claude Code loads the directory **as a plugin**, together with github-supplement.
No file sits at the directory's top level as `SKILL.md`, so nothing in it loads as a plain project skill, where the plugin's path variables are not set: when the plugin is not loaded, `/orchestrate` is simply not there.

Install it from a marketplace that lists both plugins:

- **dot-and-tilde's own marketplace**, for whatever is on its default branch: `claude plugin install orchestrate --marketplace aunger/dot-and-tilde`.
- **A project's own marketplace**, committed in the project, whose entries use `git-subdir` sources with a `sha` to pin both plugins to one dot-and-tilde commit. This is how a project fixes the version it runs.
  The dependency resolves in the marketplace the plugin was installed from, so that marketplace lists github-supplement too.
- **A checkout of dot-and-tilde**, for development: `--plugin-dir` or `CLAUDE_CODE_PLUGIN_DIRS` set to its `plugins/` directory loads every plugin in it for one session.

A cloud session never installs plugins a repository declares in its `.claude/settings.json`.
A project installs them instead with dot-and-tilde's `.claude/install-plugins.sh`, which its `SessionStart` hook runs (see "Installing from a `SessionStart` hook" below), then asks the user to run `/reload-skills`, which picks up the newly installed skills in the running session.

With the plugin loaded, the Orchestrator skill's full name is `/orchestrate:orchestrate` and `/orchestrate` invokes it unless another command already uses that name; likewise `/orchestrate:orch-hooks` and `/orch-hooks`.

## Installing in a project

1. Install this plugin and github-supplement (see "Loading" above).
2. Write `<project>/.claude/orchestrate.json` (the table above) and check it with `scripts/check_config.py` (see "Project configuration").
3. Create the labels above.
4. Say in the project's `CLAUDE.md` or `AGENTS.md` that the cycle is started with `/orchestrate <issue>`, and keep the project's own conventions there.

A `GITHUB_TOKEN` with write access to issues and labels must be in the environment of the session; the scripts take it from there, never from the command line.
The sessions that run the cycle need the GitHub MCP server, which the agents use for every read and write the scripts do not cover.

### Installing from a `SessionStart` hook

A project's `SessionStart` hook runs dot-and-tilde's `.claude/install-plugins.sh`, fetched at the commit the project's marketplace pins, so the project keeps no copy.
With gallery-button-for-pixel-camera's marketplace, `.claude/gb4pc-tools`:

```bash
marketplace_dir="$CLAUDE_PROJECT_DIR/.claude/gb4pc-tools"
script=$(
    tmp=$(mktemp -d) && trap 'rm -rf "$tmp"' EXIT &&
    read -r url sha < <(python3 -c 'import json, sys; s = json.load(open(sys.argv[1]))["plugins"][0]["source"]; print(s["url"], s["sha"])' "$marketplace_dir/.claude-plugin/marketplace.json") &&
    git init -q --bare "$tmp" &&
    timeout 120 git --git-dir "$tmp" fetch -q --depth 1 "https://github.com/$url" "$sha" &&
    git --git-dir "$tmp" show FETCH_HEAD:.claude/install-plugins.sh
) &&
bash -c "$script" install-plugins.sh "$marketplace_dir" ||
echo "[session-start] warning: installing the plugins failed (exit $?); any it installed load after /reload-skills, any it moved after a restart. To retry, rerun this hook from the Bash tool with CLAUDE_PROJECT_DIR=$CLAUDE_PROJECT_DIR."
```

The lines fetch with git, not from raw.githubusercontent.com, because a cloud environment may allow only github.com, which the plugins' own `git-subdir` installs need anyway.
Every `SessionStart`, including resume, `/clear` and compaction, fetches again; when that fails, the hook prints the warning and goes on.
Pin a commit on `main` that has the fix for aunger/dot-and-tilde#49; an earlier commit's script ignores its argument.
See the comment at the top of the script for what it does and prints.

## Validating

From the root of dot-and-tilde:

```bash
claude plugin validate plugins/orchestrate
python3 -m unittest discover -s plugins/orchestrate/scripts -p 'test_*.py'
python3 -m unittest discover -s plugins/orchestrate/scripts/hooks -p 'test_*.py'
python3 plugins/orchestrate/scripts/ci_monitor/test_ci_monitor.py
```
