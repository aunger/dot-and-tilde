---
name: label
description: Read, add or remove a GitHub issue's or pull request's labels with gh_label.py, which never replaces the whole set. No flags reads; --labels L... adds; --no-labels L... removes.
argument-hint: "ISSUE [--labels [LABEL]...]... [--no-labels LABEL...]... [--dry-run] [--json]"
---

# Read or change labels

Arguments: `$ARGUMENTS`

If no arguments were given, ask which issue or pull request, and stop.

Otherwise make exactly one Bash call: `gh_label.py` by bare name, then the arguments, unchanged and in order, each in single quotes, so that `#2` and `$(...)` reach the script as text rather than as a shell comment or a command.
Write a single quote inside an argument as `'\''`.
Put no path and no interpreter in front of the name: the github-supplement plugin puts it on the Bash tool's `PATH`, and the orchestrate plugin's guard allows the script only by bare name.
Then report what the script printed, and its exit code when that is not 0.

## Examples

| Invocation | Bash call | Effect |
| --- | --- | --- |
| `/label 7` | `gh_label.py '7'` | Reads #7's labels, in the `origin` remote's repository. |
| `/label o/r#7 --no-labels orchestrate --labels orchestrating` | `gh_label.py 'o/r#7' '--no-labels' 'orchestrate' '--labels' 'orchestrating'` | Removes `orchestrate`, then adds `orchestrating`. |
| `/label 7 --label "changes requested"` | `gh_label.py '7' '--label' 'changes requested'` | Adds one label with a space in it. |
| `/label 7 --labels=-wip` | `gh_label.py '7' '--labels=-wip'` | Adds a label that starts with `-`. |

Every removal runs first, then one addition of every label; a label may not be both added and removed in one call, and removing an absent label succeeds.
`--label` and `--no-label` are aliases.
`gh_label.py --help` lists every flag, and the script's header documents the rest.
An agent that can run Bash can call `gh_label.py` directly, which saves loading this skill.
