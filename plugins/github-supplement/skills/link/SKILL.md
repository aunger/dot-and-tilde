---
name: link
description: Read or write a GitHub issue's links with gh_issue_link.py. Relations, each with its alias - blocked_by (bby), blocking (bkg), sub_issues (sub), parent (par), relates_to (rel). No flags reads every link; --RELATION X adds, --no-RELATION X removes, --RELATION alone reads.
argument-hint: "ISSUE [--RELATION [X]...]... [--no-RELATION X...]... [--replace-parent] [--dry-run] [--json]"
---

# Read or write issue links

Arguments: `$ARGUMENTS`

If no arguments were given, ask which issue, and stop.

Otherwise make exactly one Bash call: `gh_issue_link.py` by bare name, then the arguments, unchanged and in order, each in single quotes, so that `#2` and `$(...)` reach the script as text rather than as a shell comment or a command.
Write a single quote inside an argument as `'\''`.
Put no path and no interpreter in front of the name: the github-supplement plugin puts it on the Bash tool's `PATH`.
Then report what the script printed, and its exit code when that is not 0.

## Examples

| Invocation | Bash call | Effect |
| --- | --- | --- |
| `/link 91` | `gh_issue_link.py '91'` | Reads every link of #91 in the `origin` remote's repository. |
| `/link 1 --sub 2 3 --no-rel 4` | `gh_issue_link.py '1' '--sub' '2' '3' '--no-rel' '4'` | Makes #2 and #3 sub-issues of #1, then removes #1's related link to #4. |
| `/link o/r#5 --blocked_by 7` | `gh_issue_link.py 'o/r#5' '--blocked_by' '7'` | Records that o/r#5 is blocked by o/r#7. |
| `/link 7 --parent 3 --replace-parent` | `gh_issue_link.py '7' '--parent' '3' '--replace-parent'` | Moves #7 under #3, even out of another parent. |
| `/link 7 --bkg --json` | `gh_issue_link.py '7' '--bkg' '--json'` | Prints what #7 blocks, as GitHub returned it. |

A relation flag with values adds them, the same flag with `--no-` in front removes them, and the flag with no values reads that relation; the operations run in the order typed.
A call that adds or removes may not also read: there, a flag with no values is refused, since its values may have been lost.
A bare `X` is an issue in `ISSUE`'s repository, and a bare `ISSUE` one in the `origin` remote's; elsewhere, name it in full as `owner/repo#N`.
`gh_issue_link.py --help` lists every flag, and the script's header documents the rest.
An agent that can run Bash can call `gh_issue_link.py` directly, which saves loading this skill.
