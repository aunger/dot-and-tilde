#!/usr/bin/env python3
"""list_labeled.py: list the open issues and PRs that carry a label.

The Orchestrator runs this to turn a launch that names its work items in words,
such as "/orchestrate the issues labeled `orchestrate`", into numbers. Its guard
(scripts/hooks/orchestrator_guard.py) refuses `gh`, and a session may have no
GitHub MCP server, so without this script such a launch cannot be resolved.

It prints only what the Orchestrator may already know about a work item: its
number, whether it is an issue or a PR, its title, its labels, the numbers and
open/closed states of the items linked to it, and a PR's head branch, which the
dispatch form's `Branch` field needs. It reads PR descriptions and issue
timelines to find those links, but prints no text from them.

Usage
-----

    list_labeled.py <owner> <repo> <label>

One line per open item carrying <label>, issues and PRs alike, in number order,
tab-separated:

    #48<TAB>issue<TAB><title><TAB>labels: a, b<TAB>linked PRs: #46 closed, #53 open on fix/x
    #60<TAB>pr<TAB><title><TAB>labels: a<TAB>branch: feature/y<TAB>linked issues: #55, #56

A linked PR reads `merged`, `closed`, `open on <head branch>`, `open from a
fork` when its head branch is in another repository, where a Programmer cannot
push, or `open on a branch the dispatch form cannot carry` when the name fails
the form's Branch pattern (scripts/hooks/dispatch_form.py: at most 64 of git's
plainest ref characters), which the dispatch hook would refuse. A labeled PR
reads `branch: none (fork)` or `branch: none (name the dispatch form cannot
carry)` in those two cases. A list with no entries reads `none`. When nothing carries the label, the script says so on
stdout and still exits 0.

The Orchestrator guard refuses a command line holding `$`, a backtick, `(`,
`)`, `|`, `&`, `;`, `<` or `>`, so a label containing one of them cannot be
looked up through it.

What counts as linked
---------------------

A PR is linked to an issue when the PR's description closes it with a closing
keyword (`close`, `fix` or `resolve`, in any of their GitHub forms, followed by
`#N`, `owner/repo#N` or the issue's github.com URL). For a PR the script reads
its own description; for an issue it reads the descriptions of the PRs in its
timeline's cross-references. Only references within <owner>/<repo> are listed,
since a dispatch names one repository.

Not seen: a link made only from the Development sidebar. GitHub exposes those
through GraphQL (`closingIssuesReferences`), which Claude Code cloud sessions
cannot reach, and REST has no list of them. A keyword inside a code block is
counted, although GitHub ignores it there.

Exit codes:
    0   the listing was printed
    1   a GitHub request failed or the arguments were wrong (reason on stderr)

Required environment variables:
    GITHUB_TOKEN   Token with read access to the repository's issues and PRs.

Standard library only, like github-supplement's `link_gh_issues.py`.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "hooks"))

from dispatch_form import branch_allowed  # noqa: E402

API_ROOT = "https://api.github.com"
REQUEST_TIMEOUT_SECONDS = 15
EXIT_OK = 0
EXIT_FAILED = 1

USAGE = "Usage: list_labeled.py <owner> <repo> <label>"

_NAME = r"[A-Za-z0-9_.-]+"
CLOSING_REFERENCE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
    r"(?:"
    rf"(?:(?P<owner>{_NAME})/(?P<repo>{_NAME}))?#(?P<number>\d+)"
    rf"|https://github\.com/(?P<url_owner>{_NAME})/(?P<url_repo>{_NAME})/issues/(?P<url_number>\d+)"
    r")\b",
    re.IGNORECASE,
)
_NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')


def closed_issues(body, owner, repo):
    """Return the numbers of issues in owner/repo that `body` closes, sorted."""
    numbers = set()
    for match in CLOSING_REFERENCE.finditer(body or ""):
        if match.group("number"):
            ref_owner, ref_repo = match.group("owner"), match.group("repo")
            number = match.group("number")
        else:
            ref_owner, ref_repo = match.group("url_owner"), match.group("url_repo")
            number = match.group("url_number")
        if ref_owner is None or (
            ref_owner.lower() == owner.lower() and ref_repo.lower() == repo.lower()
        ):
            numbers.add(int(number))
    return sorted(numbers)


def _in_repository(item, owner, repo):
    """Return True when an issue or PR object from the API belongs to owner/repo."""
    url = item.get("repository_url") or ""
    return url.lower().endswith("/repos/%s/%s" % (owner.lower(), repo.lower()))


def get_pages(url, token):
    """Yield each JSON page of a paginated GitHub REST listing."""
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    while url:
        if not url.startswith(API_ROOT + "/"):
            raise ValueError("refusing to follow %r off %s" % (url, API_ROOT))
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            yield json.load(response)
            match = _NEXT_LINK.search(response.headers.get("Link") or "")
        url = match.group(1) if match else None


def _listing(get, url):
    """Return every item of a paginated listing."""
    return [item for page in get(url) for item in page]


def linked_prs(get, owner, repo, number):
    """Return (number, state) for each PR in owner/repo whose description closes issue `number`."""
    url = "%s/repos/%s/%s/issues/%d/timeline?per_page=100" % (API_ROOT, owner, repo, number)
    pulls = {}
    for event in _listing(get, url):
        if event.get("event") != "cross-referenced":
            continue
        source = (event.get("source") or {}).get("issue") or {}
        if "pull_request" not in source or not _in_repository(source, owner, repo):
            continue
        if number in closed_issues(source.get("body"), owner, repo):
            pulls[source["number"]] = source
    return [(n, pr_state(get, owner, repo, pulls[n])) for n in sorted(pulls)]


# Sentinels, not strings, so that no real branch name can be mistaken for one.
FORK = object()
UNCARRIABLE = object()


def head_branch(get, owner, repo, number):
    """Return PR `number`'s head branch, FORK, or UNCARRIABLE.

    FORK when the head lives in another repository; UNCARRIABLE when its name
    fails the dispatch form's Branch pattern.
    """
    url = "%s/repos/%s/%s/pulls/%d" % (API_ROOT, owner, repo, number)
    pull = next(iter(get(url)))
    head = pull.get("head") or {}
    head_repo = (head.get("repo") or {}).get("full_name") or ""
    if head_repo.lower() != ("%s/%s" % (owner, repo)).lower():
        return FORK
    ref = head.get("ref")
    return ref if branch_allowed(ref) else UNCARRIABLE


def pr_state(get, owner, repo, pull):
    """Return how a linked PR reads: merged, closed, or open with its branch."""
    if (pull.get("pull_request") or {}).get("merged_at"):
        return "merged"
    if pull.get("state") != "open":
        return "closed"
    branch = head_branch(get, owner, repo, pull["number"])
    if branch is FORK:
        return "open from a fork"
    if branch is UNCARRIABLE:
        return "open on a branch the dispatch form cannot carry"
    return "open on " + branch


def labeled_items(get, owner, repo, label):
    """Return a dict per open issue or PR in owner/repo carrying `label`, by number."""
    query = urllib.parse.urlencode({"labels": label, "state": "open", "per_page": 100})
    url = "%s/repos/%s/%s/issues?%s" % (API_ROOT, owner, repo, query)
    items = []
    for item in _listing(get, url):
        is_pr = "pull_request" in item
        entry = {
            "number": item["number"],
            "kind": "pr" if is_pr else "issue",
            "title": item.get("title") or "",
            "labels": [label_entry["name"] for label_entry in item.get("labels") or []],
        }
        if is_pr:
            entry["branch"] = head_branch(get, owner, repo, item["number"])
            entry["linked"] = ["#%d" % n for n in closed_issues(item.get("body"), owner, repo)]
        else:
            entry["linked"] = [
                "#%d %s" % (n, state) for n, state in linked_prs(get, owner, repo, item["number"])
            ]
        items.append(entry)
    return sorted(items, key=lambda entry: entry["number"])


def format_item(item):
    """Return the tab-separated output line for one item."""
    fields = [
        "#%d" % item["number"],
        item["kind"],
        " ".join(item["title"].split()),
        "labels: " + (", ".join(item["labels"]) or "none"),
    ]
    if item["kind"] == "pr":
        branch = {FORK: "none (fork)", UNCARRIABLE: "none (name the dispatch form cannot carry)"}.get(
            item["branch"], item["branch"]
        )
        fields.append("branch: " + branch)
    linked_kind = "linked issues" if item["kind"] == "pr" else "linked PRs"
    fields.append("%s: %s" % (linked_kind, ", ".join(item["linked"]) or "none"))
    return "\t".join(fields)


def main(argv, get=None):
    if len(argv) != 3 or any(not arg for arg in argv) or "/" in argv[0] + argv[1]:
        sys.stderr.write(USAGE + "\n")
        return EXIT_FAILED
    owner, repo, label = argv
    if get is None:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            sys.stderr.write("list_labeled.py: GITHUB_TOKEN is not set\n")
            return EXIT_FAILED

        def get(url):
            return get_pages(url, token)

    try:
        items = labeled_items(get, owner, repo, label)
    except (urllib.error.URLError, OSError, ValueError) as error:
        sys.stderr.write("list_labeled.py: GitHub request failed: %s\n" % error)
        return EXIT_FAILED
    if not items:
        print("No open issue or PR in %s/%s carries the label %r." % (owner, repo, label))
    for item in items:
        print(format_item(item))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
