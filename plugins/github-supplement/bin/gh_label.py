#!/usr/bin/env python3
r"""gh_label.py: read, add and remove GitHub issue and pull request labels via the REST API.

An agent changes labels on GitHub through the REST API (with `gh api` or
`curl`) or the GitHub MCP server's `mcp__github__issue_write`. That tool's
`labels` field *replaces the whole set* rather than applying a delta, and so
does a REST call that sets the whole list (`PUT /issues/{n}/labels`, or
`labels` in a PATCH of the issue). An agent that reads the current labels,
computes the new set locally, and writes it back races anyone else who touches
labels in the meantime (another agent, a workflow, or a human), silently
discarding their change.

This script instead calls GitHub's native delta label endpoints, so it adds
and removes specific labels without ever replacing the whole set:

    POST   /issues/{n}/labels          adds labels, leaving existing ones alone
    DELETE /issues/{n}/labels/{name}   removes one label, leaving others alone

A plain REST call for environments with no `gh` CLI, standard library only. The
REST plumbing it shares with `gh_issue_link.py` and `gh_comment.py` is in
`_gh_rest.py` beside it.

Usage
-----

    gh_label.py ISSUE [--labels [LABEL]...]... [--no-labels LABEL...]... \
        [--dry-run] [--json]

With no flags it reads ISSUE's labels, and so does `--labels` with no values.
`--labels` followed by labels adds them; `--no-labels` followed by labels
removes them. `--label` and `--no-label` are aliases, and no other prefix of a
flag is accepted. Every removal runs first, one DELETE per label, then every
addition in a single POST. A call that adds or removes may not also read: a
`--labels` with no values there is refused as a command-line error, since its
labels may have been lost to the shell. A label may not be both added and
removed in one call, and may not be empty, blank, `.` or `..`, any of which
would address the labels collection itself. A label starting with `-` is given as
`--labels=-foo`, and a label with spaces is quoted as usual.

Example, the Orchestrator's "Remove: orchestrate / Add: orchestrating"
transition from the orchestrate plugin's skills/orchestrate/SKILL.md, in one
delta call instead of a read-then-replace (bin/ is on the Bash tool's PATH):

    gh_label.py aunger/gallery-button-for-pixel-camera#710 \
        --no-labels orchestrate --labels orchestrating

ISSUE may be given as `123`, `#123`, `owner/repo#123`, or a github.com issue or
pull request URL. A bare ISSUE means an issue in the repository the current
directory's `origin` remote names, and no other remote; outside a repository,
with no `origin`, or with `origin` on another host, the script refuses and asks
for `owner/repo#N`. In a shell `#123` starts a comment unless quoted, so write
`123` or `'#123'`.

A call that adds or removes reads the issue's labels first, so an issue or
repository that does not exist fails before anything is written. A label to
add must already be defined in the repository: GitHub would create any other,
so a misspelled or split label is refused, with nothing written. Removing a
label that is not on the issue is then reported and treated as success: the
goal state, the label being absent, is already met. `--dry-run` previews each
change against the labels it read, writing nothing. A read says on stderr
that nothing was written, so labels the shell dropped do not pass for a write.
`--json` prints the labels as GitHub returned them; it applies only to a call
that writes nothing.

Exit codes:
    0   every requested read, removal and addition reached its goal state
    1   at least one did not (the failure is reported on stderr)
    2   the command line could not be parsed

Environment variables:
    GITHUB_TOKEN   Token with permission to modify labels on the issue or pull
                   request (write access to the repository). Read access
                   alone is enough for a read.
                   Required outside a Claude Code cloud session. In one
                   (CLAUDE_CODE_REMOTE is "true" and HTTPS_PROXY or
                   https_proxy is set) it is optional: the session's proxy
                   supplies the credential, and without a token no
                   Authorization header is sent.
"""

import argparse
import json
import os
import sys
import urllib.parse

# _gh_rest.py sits beside this script. Python puts the script's directory on
# sys.path only by default: PYTHONSAFEPATH, -P and -I leave it off.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import _gh_rest as rest  # noqa: E402
from _gh_rest import EXIT_FAILED, EXIT_OK, ApiError, parse_ref  # noqa: E402

def unique(values) -> list[str]:
    """`values` in the order first given, each once."""
    return list(dict.fromkeys(values))


def quoted(labels: list[str]) -> str:
    return ", ".join(f"'{label}'" for label in labels)


def remove_label(
    base: str, slug: str, label: str, token: str, current: set[str] | None
) -> bool:
    """Remove one label. A 404 means it was already absent, which is the goal.

    `current` is the issue's label names, casefolded, as a dry run read them,
    or None for a real run. GitHub matches a label name without regard to
    case, so `DELETE .../labels/Bug` removes `bug`.
    """
    if current is not None:
        if label.casefold() in current:
            print(f"Would remove label '{label}' from {slug}.")
        else:
            print(f"Label '{label}' already absent from {slug}.")
        return True
    try:
        status, _ = rest.api(
            "DELETE",
            f"{base}/labels/{urllib.parse.quote(label, safe='')}",
            token,
            missing_ok=True,
        )
    except ApiError as error:
        print(f"Error: removing label '{label}' from {slug}: {error.message}", file=sys.stderr)
        return False
    if status == 404:
        print(f"Label '{label}' already absent from {slug}.")
    else:
        print(f"Removed label '{label}' from {slug}.")
    return True


def add_labels(
    base: str, slug: str, labels: list[str], token: str, current: set[str] | None
) -> bool:
    """Add every label in one POST, which adds to the set and never replaces it.

    `current` is as for `remove_label`; a dry run has read it, so the issue
    exists.
    """
    if current is not None:
        print(f"Would add labels {quoted(labels)} to {slug}.")
        return True
    try:
        rest.api(
            "POST",
            f"{base}/labels",
            token,
            {"labels": labels},
            missing_hint=f"{slug} not found (or the token cannot see it), so nothing was added",
        )
    except ApiError as error:
        print(f"Error: adding labels {quoted(labels)} to {slug}: {error.message}", file=sys.stderr)
        return False
    print(f"Added labels {quoted(labels)} to {slug}.")
    return True


def fetch_labels(base: str, slug: str, token: str) -> list | None:
    """The issue's labels as GitHub returns them, or None after reporting why not."""
    try:
        return rest.paged(f"{base}/labels", token, missing_ok=False, listing="labels")
    except ApiError as error:
        print(f"Error: reading the labels of {slug}: {error.message}", file=sys.stderr)
        return None


def undefined_labels(owner: str, repo: str, labels: list[str], token: str) -> list[str] | None:
    """The labels the repository does not define, or None after reporting a failed read.

    GitHub creates a label its POST names but the repository lacks, so a
    misspelled label, or an unquoted two-word one split in two, would be
    created and applied in place of the one meant. Each name is looked up as
    GitHub matches it, without regard to case.
    """
    missing = []
    for label in labels:
        path = f"/repos/{owner}/{repo}/labels/{urllib.parse.quote(label, safe='')}"
        try:
            status, _ = rest.api("GET", path, token, missing_ok=True)
        except ApiError as error:
            print(f"Error: looking up label '{label}' in {owner}/{repo}: {error.message}",
                  file=sys.stderr)
            return None
        if status == 404:
            missing.append(label)
    return missing


def label_names(labels: list) -> list[str]:
    return [str(label.get("name")) for label in labels if isinstance(label, dict)]


def read_labels(base: str, slug: str, token: str, as_json: bool) -> bool:
    labels = fetch_labels(base, slug, token)
    if labels is None:
        return False
    if as_json:
        print(json.dumps({"issue": slug, "labels": labels}, indent=2))
        return True
    names = label_names(labels)
    if not names:
        print(f"{slug} labels: none")
        return True
    print(f"{slug} labels ({len(names)}):")
    for name in names:
        print(f"    {name}")
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gh_label.py",
        allow_abbrev=False,
        description=(
            "Read, add and remove the labels of a GitHub issue or pull request through "
            "GitHub's delta endpoints. With no flags, read the labels."
        ),
        epilog=(
            "ISSUE is 123, #123, owner/repo#123, or a github.com issue or pull request URL; "
            "a bare ISSUE means the repository of the origin remote. Removals run first, "
            "then one addition of every label. A label starting with '-' is given as "
            "--labels=-foo."
        ),
    )
    parser.add_argument("issue", metavar="ISSUE", help="the issue or pull request to label")
    rest.add_flag_pair(
        parser,
        "labels",
        "label",
        dest="ops",
        metavar="LABEL",
        add_help="with values, add each label; with none, read the labels",
        remove_help="remove each label",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would change without writing anything",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the labels as GitHub returned them; only for a call that writes nothing",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    rest.tolerate_unencodable_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    ops = args.ops or []
    adds = unique(value for op in ops if not op.remove for value in op.values)
    removes = unique(value for op in ops if op.remove for value in op.values)
    reads = not ops or any(op.reads for op in ops)
    if args.json and (adds or removes):
        parser.error("--json applies only to a call that writes nothing")
    # `gh_label.py o/r#7 --no-labels orchestrate --labels`, whose label was
    # lost, would otherwise remove `orchestrate`, read, and exit 0.
    rest.refuse_a_read_in_a_write(parser, ops)

    # A label goes into the REST path as one segment, and `quote` leaves `.`
    # as it is, so an empty, `.` or `..` label addresses the labels collection
    # itself: `DELETE .../issues/7/labels/.` collapses to "remove all labels",
    # and `GET /repos/o/r/labels/.` answers the repository's label list,
    # passing the check that a label to add is defined.
    unaddressable = [label for label in adds + removes if label.strip() in ("", ".", "..")]
    if unaddressable:
        print(
            f"Error: label {quoted(unaddressable)} cannot be added or removed: a label may not "
            "be empty, blank, '.' or '..'. Nothing was written.",
            file=sys.stderr,
        )
        return EXIT_FAILED

    both = [label for label in adds if label in removes]
    if both:
        print(
            f"Error: label {quoted(both)} cannot be both added and removed in the same call.",
            file=sys.stderr,
        )
        return EXIT_FAILED

    started = rest.token_and_ref(args.issue, parse_ref)
    if started is None:
        return EXIT_FAILED
    token, (owner, repo, number) = started
    slug = f"{owner}/{repo}#{number}"
    base = f"/repos/{owner}/{repo}/issues/{number}"

    # A call that writes reads the issue's labels first. A DELETE answers 404
    # both for a label the issue lacks and for an issue or repository that
    # does not exist; without the read, `gh_label.py o/typo#5 --no-labels x`
    # reported 'already absent' and exited 0. A dry run previews against the
    # labels read, so its preview and exit code match the real run's.
    current = None
    if adds or removes:
        labels = fetch_labels(base, slug, token)
        if labels is None:
            return EXIT_FAILED
        if args.dry_run:
            current = {name.casefold() for name in label_names(labels)}
    if adds:
        missing = undefined_labels(owner, repo, adds, token)
        if missing is None:
            return EXIT_FAILED
        if missing:
            print(
                f"Error: label {quoted(missing)} is not defined in {owner}/{repo}, and adding "
                "it would create it. Create it there first, or check the name: an unquoted "
                "two-word label is two labels. Nothing was written.",
                file=sys.stderr,
            )
            return EXIT_FAILED

    ok = True
    for label in removes:
        ok = remove_label(base, slug, label, token, current) and ok
    if adds:
        ok = add_labels(base, slug, adds, token, current) and ok
    if reads:
        ok = read_labels(base, slug, token, args.json) and ok
    if not adds and not removes:
        print(
            "Nothing was written: no label flag was given values, so this only read. "
            "If you meant to add or remove labels, check that they reached the script.",
            file=sys.stderr,
        )
    return EXIT_OK if ok else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
