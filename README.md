# dot-and-tilde

A Claude Code plugin marketplace of personal development tooling.

| Plugin | What it is |
| --- | --- |
| [`orchestrate`](plugins/orchestrate/README.md) | A multi-agent development cycle for GitHub issues, started with `/orchestrate <issue>`. Depends on github-supplement. |
| [`github-supplement`](plugins/github-supplement/README.md) | GitHub REST helpers the MCP tools lack, on the Bash tool's `PATH`; hooks that fetch after sub-agents, read back GitHub writes, and give sub-agents the scratchpad rule, warning worktree agents that leave their own scratchpad subdirectory; and the `github-api-in-session` skill on how GitHub's REST API behaves in a cloud session. |
| [`bag-o-agents`](plugins/bag-o-agents/agents/) | General-purpose sub-agents: `deep-planner`. |
| [`agent-citizenship`](plugins/agent-citizenship/README.md) | Skills for any project: `code-edit` for editing code, `pr-creation` for opening a pull request, `writing` for issue descriptions and comments. A project's `CLAUDE.md` or `AGENTS.md` names them and adds its own commands and files. |

The `ersatz` plugin, lightly modified copies of tools built into Claude Code, moved to [aunger/ersatz](https://github.com/aunger/ersatz).
This repository's `SessionStart` hook installs it in cloud sessions from `.claude/ersatz-pinned`, a marketplace that pins it (see Installing).

The plugins were written in [aunger/gallery-button-for-pixel-camera](https://github.com/aunger/gallery-button-for-pixel-camera) (GB4PC).
A bare issue number such as `#748` in their code and comments is a GB4PC issue, not one of this repository's; Markdown that GitHub renders spells such references out in full, as `aunger/gallery-button-for-pixel-camera#748`.

## Installing

For whatever is on the default branch:

```bash
claude plugin install orchestrate --marketplace aunger/dot-and-tilde
```

`--marketplace` adds this marketplace in the same call, and a plugin's dependencies install with it.

To pin a project to one commit, commit a marketplace in the project whose entries point here with `git-subdir` sources and a full `sha`, and install from that.
A marketplace source such as `aunger/dot-and-tilde#<ref>` takes a branch or tag but not a commit, so the pin goes on each plugin entry.
List every plugin the project installs, dependencies included, since a dependency resolves in the marketplace its dependent came from.

The plugin manifests set no `version` on purpose.
Claude Code takes a manifest's `version` before anything else and keeps an install on its cached copy until that string changes, so a pinned version would make moving the `sha` do nothing.
Without one, a `git-subdir` plugin's version is its commit.
`claude plugin validate` warns that no version is set; that warning is expected.

A cloud session does not install plugins a repository declares in its `.claude/settings.json`.
A project there installs them with this repository's `.claude/install-plugins.sh`, which its `SessionStart` hook fetches at the commit its marketplace pins and runs (the orchestrate plugin's README, "Installing from a `SessionStart` hook"), then the user runs `/reload-skills`.

For development, `claude --plugin-dir plugins` loads every plugin in a checkout for one session.

In this repository, `.claude/settings.json` has a `SessionStart` hook that runs `.claude/install-plugins.sh` on this repository's own marketplace in cloud sessions, the same script a consuming project runs on its pinned one.
It installs every plugin in `.claude-plugin/marketplace.json` at local scope for this checkout, so all of them (their skills, agents and hooks) load in sessions whose working directory is this repository.
They load from the checkout, so edits under `plugins/` apply at the next session start or `/reload-plugins`.
The first run in a session installs them after Claude Code has started, so the user runs `/reload-skills` once.
If `.claude/settings.local.json` turns any of them off, the script changes nothing and prints the `claude plugin enable` command that turns it back on.
Run `.claude/install-plugins.sh .` from the root of a local checkout to do the same there; the comment at its top describes the rest.

The same hook command then runs the script on `.claude/ersatz-pinned`, a marketplace that pins the `ersatz` plugin to one commit of [aunger/ersatz](https://github.com/aunger/ersatz), so cloud sessions here keep it after its move.
The two runs are in one command because Claude Code runs the hooks for an event in parallel, and both runs rewrite the same plugin settings.
The command reports a run that fails with a warning line on stdout, which the session sees, and goes on to the next.
On a computer, run `.claude/install-plugins.sh .claude/ersatz-pinned` to do the same.
Nothing bumps that pin: to move it, set the entry's `sha` to a newer full commit of aunger/ersatz.

That marketplace is named `ersatz-pinned`, apart from aunger/ersatz's own `ersatz`: Claude Code keeps one source per marketplace name for the whole user, so sharing the name would point a user's own install of ersatz at this pin.
If you have also installed `ersatz@ersatz`, both copies load in this checkout; turn one off here, such as with `claude plugin disable ersatz@ersatz --scope local`.

A checkout that installed ersatz from this repository's own marketplace, before the plugin moved, keeps a record of `ersatz@dot-and-tilde`, which no longer loads.
Remove it with `claude plugin uninstall ersatz@dot-and-tilde --scope local`.

## Testing

From the repository root, as CI does.
CI runs the tests through the `run-python-tests` action of [aunger/vcs-automation](https://github.com/aunger/vcs-automation), at the commit `.github/workflows/test.yml` pins.
The four commands after the three validations put a checkout of that repository beside this one at that commit, cloning it the first time, and run the tests through it, so discovery and skips match CI's.

```bash
for p in plugins/*/; do claude plugin validate "$p"; done
claude plugin validate .
claude plugin validate .claude/ersatz-pinned
sha=$(grep -o 'run-python-tests@[0-9a-f]\{40\}' .github/workflows/test.yml | cut -d@ -f2)
[ -d ../vcs-automation ] || git clone -q https://github.com/aunger/vcs-automation ../vcs-automation
git -C ../vcs-automation fetch -q origin "$sha" && git -C ../vcs-automation checkout -q "$sha"
TEST_PATHS=$'plugins\ntests' ../vcs-automation/run-python-tests/run_tests.sh
python3 plugins/orchestrate/scripts/ci_monitor/test_ci_monitor.py
```

The action runs every `test_*.sh` under `plugins` and `tests` with bash, besides the Python tests, so `tests/test_install_plugins.sh` and `tests/test_install_bootstrap.sh` run there too.
Run one alone with `bash tests/test_install_plugins.sh`.

## Repository automation

The workflows in `.github/workflows` call [aunger/vcs-automation](https://github.com/aunger/vcs-automation)'s actions, each pinned to the commit of one release tag, with the tag in a comment, so Dependabot's `github-actions` entry bumps them together.
Besides running the tests, they check that no job a pull request can trigger checks out its code with a write token, strip session bylines, label issues and pull requests by title and changed files, copy an issue's labels onto the pull request that closes it, snooze and wake issues, archive stale `test-failure` issues, and report branches to clean up.

The orchestrate plugin's label protocol runs here, and `administrative-merge-holds.yml` is its merge gate: its job, `Administrative merge holds (not failure)`, fails while an open pull request at the head commit carries a blocking label.
`.claude/orchestrate.json` is the plugin's configuration for this repository.

Several of the label actions read the same table, and each workflow passes its own copy.
`tests/test_workflow_tables.py` fails when two copies differ, and when `.claude/orchestrate.json` stops matching the merge gate and `test.yml`.

`dependency-audit` and `install-pinned-requirements` are not used: the plugins' scripts and tests import only the standard library, so there is no Python lock to audit or install.

## Contributing

Commits, pull requests and comments here carry no attribution, trailer or session link for an AI tool.
For contributors who use Claude Code, `.claude/settings.json` turns all of Claude Code's own attribution off.
