#!/usr/bin/env python3
r"""gh_comment.py: read or delete one GitHub issue or pull request comment via the REST API.

The GitHub MCP tools have no verb for deleting a comment, and no `gh` CLI is
available in some environments agents run in. This script reads a comment, and
with `--delete` deletes it, through a plain REST call. It does not post one.

It handles *issue* comments (`/issues/comments/{id}`), which covers pull request
conversation comments too, since pull requests are issues underneath. It does
not handle pull request review comments, the ones anchored to a line of the
diff: those live under `/pulls/comments/{id}`, and a reference to one is refused.

A plain REST call for environments with no `gh` CLI, standard library only. The
REST plumbing it shares with `gh_issue_link.py` and `gh_label.py` is in
`_gh_rest.py` beside it.

Usage
-----

    gh_comment.py COMMENT [--delete] [--dry-run] [--json]

With no flags it reads the comment, so that the default action never deletes.
`--delete` reads it, then deletes it; with `--dry-run` as well, it reads the
comment and says what would be deleted. If the DELETE answers 404, which the
one retry of a DELETE whose response was lost does for a comment the first
attempt deleted, the comment is read again, and once more after a pause if
that read still finds it: it is reported deleted only if a read finds it
gone, so a 404 that refused the delete does not pass for one. If that read
itself fails, the error says the delete answered 404 and could not be
confirmed. `--json` prints the comment as GitHub returned it; it applies only to a
read.

COMMENT is a comment id, or a comment's URL, which ends `#issuecomment-NNN` on
an issue or pull request. A bare id means a comment in the repository the
current directory's `origin` remote names, and no other remote; outside a
repository, with no `origin`, or with `origin` on another host, the script
refuses and asks for the comment's URL.

Example (bin/ is on the Bash tool's PATH, so the script runs by bare name):

    gh_comment.py \
        https://github.com/OWNER/REPO/issues/90#issuecomment-4940940270 \
        --delete

Exit codes:
    0   the comment was read, or is gone
    1   it was not (the failure is reported on stderr)
    2   the command line could not be parsed

Environment variables:
    GITHUB_TOKEN   Token with permission to delete the comment (you authored
                   it, or you have write access to the repository). Read access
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
import time

# _gh_rest.py sits beside this script. Python puts the script's directory on
# sys.path only by default: PYTHONSAFEPATH, -P and -I leave it off.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import _gh_rest as rest  # noqa: E402
from _gh_rest import EXIT_FAILED, EXIT_OK, ApiError, parse_comment_ref  # noqa: E402


def describe(payload: dict, owner: str, repo: str) -> str:
    """Name a comment by its issue and author, as `o/r#45, by login, at <time>`."""
    issue = str(payload.get("issue_url") or "").rstrip("/").rsplit("/", 1)[-1]
    where = f"{owner}/{repo}#{issue}" if issue.isdigit() else f"{owner}/{repo}"
    author = (payload.get("user") or {}).get("login") or "?"
    return f"{where}, by {author}, at {payload.get('created_at') or '?'}"


def read_comment(path: str, owner: str, repo: str, comment_id: int, token: str) -> dict:
    """The comment, or ApiError if the read does not return that comment.

    Its id is checked, not only that an object came back: a delete follows on
    the strength of this read, so anything else answering the path must not
    pass for the comment.
    """
    status, payload = rest.api("GET", path, token, missing_ok=True)
    if status == 404 or not isinstance(payload, dict) or payload.get("id") != comment_id:
        raise ApiError(
            404,
            f"comment {comment_id} not found in {owner}/{repo} (already deleted, a pull "
            "request review comment, or a wrong id or repository)",
        )
    return payload


def still_readable(path: str, token: str) -> bool:
    """Whether the comment can still be read, after its DELETE answered 404.

    A read just after a delete can be served from a replica that has not seen
    it yet, so a read that still finds the comment is tried once more after a
    pause before the delete is called refused.
    """
    for attempt in range(2):
        status, _ = rest.api("GET", path, token, missing_ok=True)
        if status == 404:
            return False
        if attempt == 0:
            time.sleep(rest.RETRY_DELAY_SECONDS)
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gh_comment.py",
        allow_abbrev=False,
        description=(
            "Read or delete one GitHub issue or pull request conversation comment; it does "
            "not post one. With no flags, read the comment."
        ),
        epilog=(
            "COMMENT is a comment id, which means the repository of the origin remote, or a "
            "comment's URL, ending #issuecomment-NNN. Pull request review comments are not "
            "handled."
        ),
    )
    parser.add_argument("comment", metavar="COMMENT", help="the comment's id or URL")
    parser.add_argument("--delete", action="store_true", help="delete the comment")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="with --delete, read the comment and say what would be deleted",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the comment as GitHub returned it; only without --delete",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    rest.tolerate_unencodable_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.json and args.delete:
        parser.error("--json applies only to a read, not to --delete")

    started = rest.token_and_ref(args.comment, parse_comment_ref)
    if started is None:
        return EXIT_FAILED
    token, (owner, repo, comment_id) = started
    path = f"/repos/{owner}/{repo}/issues/comments/{comment_id}"

    try:
        # Read first, delete second. The read is what tells a wrong id or
        # repository, which fails, from a comment the DELETE finds gone, which
        # has reached the goal: `api` retries a DELETE whose response was lost,
        # and the retry answers 404 for the comment the first attempt deleted.
        # A 404 can also refuse a delete, so it is checked with a second read.
        payload = read_comment(path, owner, repo, comment_id, token)
        where = describe(payload, owner, repo)
        described = f"comment {comment_id} on {where}"
        if args.delete and args.dry_run:
            print(f"Would delete {described}.")
            return EXIT_OK
        if args.delete:
            status, _ = rest.api("DELETE", path, token, missing_ok=True)
            gone = ""
            if status == 404:
                try:
                    readable = still_readable(path, token)
                except ApiError as error:
                    raise ApiError(
                        error.status,
                        f"the delete of {described} answered 404, so it is probably gone, "
                        f"but the read to confirm that failed: {error.message}",
                        error.payload,
                    ) from error
                if readable:
                    raise ApiError(
                        404,
                        f"HTTP 404: the delete of {described} answered 404, but the comment "
                        "can still be read, so it was not deleted; check that the token may "
                        "delete it",
                    )
                gone = " (it was already gone when the delete answered)"
            print(f"Deleted {described}{gone}.")
            return EXIT_OK
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Comment {comment_id} on {where}:")
            print(payload.get("html_url") or "")
            print()
            print(payload.get("body") or "")
        print("Nothing was deleted: pass --delete to delete the comment.", file=sys.stderr)
        return EXIT_OK
    except ApiError as error:
        print(f"Error: {error.message}", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
