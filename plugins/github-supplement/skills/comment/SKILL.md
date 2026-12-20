---
name: comment
description: Reads or deletes one existing GitHub issue or pull request comment; it does not post one. Runs gh_comment.py with a comment id or URL - no flags reads, --delete deletes.
argument-hint: "COMMENT [--delete] [--dry-run] [--json]"
---

# Read or delete a comment

Arguments: `$ARGUMENTS`

This skill cannot post a comment. If the arguments ask for one to be posted, or none were given, say so and stop.

Otherwise make exactly one Bash call: `gh_comment.py` by bare name, then the arguments, unchanged and in order, each in single quotes, so that a URL's `#issuecomment-` and any `$(...)` reach the script as text rather than as a shell comment or a command.
Write a single quote inside an argument as `'\''`.
Put no path and no interpreter in front of the name: the github-supplement plugin puts it on the Bash tool's `PATH`.
Then report what the script printed, and its exit code when that is not 0.

## Examples

| Invocation | Bash call | Effect |
| --- | --- | --- |
| `/comment 4940940270` | `gh_comment.py '4940940270'` | Reads the comment, in the `origin` remote's repository. |
| `/comment https://github.com/o/r/issues/5#issuecomment-123 --delete` | `gh_comment.py 'https://github.com/o/r/issues/5#issuecomment-123' '--delete'` | Deletes it. |
| `/comment 123 --delete --dry-run` | `gh_comment.py '123' '--delete' '--dry-run'` | Reads it and says what would be deleted. |

A pull request review comment, the kind anchored to a line of the diff, is refused.
`gh_comment.py --help` lists every flag, and the script's header documents the rest.
An agent that can run Bash can call `gh_comment.py` directly, which saves loading this skill.
