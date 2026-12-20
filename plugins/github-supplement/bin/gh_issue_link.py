#!/usr/bin/env python3
r"""gh_issue_link.py: read and write the links between GitHub issues via the REST API.

GitHub models "blocked by" and "blocking" natively, but no tool an agent has can
write them: the GitHub MCP server has `sub_issue_write` for hierarchy and nothing
for `/dependencies/blocked_by` or `/relates_to`, and the `gh` subcommands that
read them are built on GraphQL, which a Claude Code cloud session refuses. This
script reads every relation and writes the native link, so it shows in the
issue sidebar; a blocking link also answers the `-is:blocked` search filters.

A plain REST call for environments with no `gh` CLI, standard library only. The
REST plumbing it shares with `gh_label.py` and `gh_comment.py` is in
`_gh_rest.py` beside it.

Usage
-----

    gh_issue_link.py ISSUE [--RELATION [X]...]... [--no-RELATION X...]... \
        [--replace-parent] [--dry-run] [--json]

With no flags it reads every relation of ISSUE. A relation flag followed by
values adds each one; the same flag with `--no-` in front removes each one; a
relation flag with no values reads that relation. Flags may be repeated and
mixed, and the operations run and are reported in the order typed. A call
that adds or removes may not also read: a relation flag with no values there
is refused as a command-line error, since its values may have been lost to
the shell (an unquoted `#3` is a comment).

For example, making #2 and #3 sub-issues of #1 and removing their related links
to #1:

    gh_issue_link.py 1 --sub_issues 2 3 --no-relates_to 2 3

Relations
---------

Each relation is named for its REST collection, from the point of view of
ISSUE:

    --blocked_by, --bby   ISSUE cannot proceed until X is done
    --blocking, --bkg     X cannot proceed until ISSUE is done
    --sub_issues, --sub   X is a sub-issue of ISSUE
    --parent, --par       ISSUE is a sub-issue of X (one X only)
    --relates_to, --rel   ISSUE and X are related

Each is also accepted with its underscore omitted or replaced by a hyphen
(`--relatesto`, `--relates-to`), and each spelling with `--no-` in front. No
other prefix of a flag is accepted.

GitHub serves one write direction per pair (`POST .../dependencies/blocked_by`
and `POST .../sub_issues`; there is no write on `.../dependencies/blocking` or
`.../parent`), so `--blocking` and `--parent` are applied by writing to X's
endpoint with ISSUE as the operand. `--no-parent P` names the parent, as every
other removal names both sides.

A related link has no direction: `GET .../relates_to` on either issue lists the
other, and `DELETE .../relates_to/{id}` removes it from either side. So
`--relates_to` is always written to ISSUE's endpoint.

All three endpoint families take a database id rather than an issue number, so
an X is resolved through a GET before the write.

A read reports only what it read, and says on stderr that nothing was written,
so a write whose values were lost before the script saw them (an unquoted `#2`,
which the shell drops as a comment, or an empty variable) does not read as a
success. `--json` prints the read relations as GitHub returned them, keyed by
the relation names above; it applies only to a call that writes nothing.

References
----------

ISSUE and X may be given as `123`, `#123`, `owner/repo#123`, or a github.com
issue URL. A bare X means an issue in ISSUE's repository. A bare ISSUE means an
issue in the repository the current directory's `origin` remote names, and no
other remote; outside a repository, with no `origin`, or with `origin` on
another host, the script refuses and asks for `owner/repo#N`. In a fork's
checkout `origin` is the fork, so an issue upstream is named in full. Every
write's report names the resolved `owner/repo#N`.

In a shell `#123` starts a comment unless quoted, so write `123` or `'#123'`.
Neither the owner nor the repository may contain a `/`, a URL on any other host
is refused rather than looked up on github.com, and so is a URL with anything
after the issue number.

An issue gets exactly one parent
--------------------------------

`--sub_issues` and `--parent` adds are the one place where an add can remove
something: giving an issue a second parent moves it, and the previous parent
loses the child. GitHub refuses the plain call with `422 Sub issue may only have
one parent` and accepts it only with `replace_parent`.

So the script reads the operand's current parent first, and refuses the move,
naming the issue about to lose the child, unless `--replace-parent` is given.

Pull requests are not linkable
------------------------------

GitHub takes issues only, on both sides of every link type; each position
answers 422. A pull request in any position of an add is refused before the
call. Link the issue the pull request resolves instead.

Relations this script does not handle
------------------------------------

"Closes" (a pull request closing an issue) and "duplicate of" both exist, and
both have an API. Neither has the shape the relations above share, so neither is
offered here.

Set "closes" with a closing keyword in the pull request description. Set
"duplicate of" by closing the issue with the duplicate state reason.

Adding a link that is already present, or removing one that is already absent, is
reported and treated as success: the goal state is what matters, matching
`gh_label.py`.

Exit codes:
    0   every requested read and link reached its goal state
    1   at least one did not (the failure is reported on stderr)
    2   the command line could not be parsed

Environment variables:
    GITHUB_TOKEN   Token with `issues: write` on every repository written to.
                   Read access alone is enough for a read.
                   Required outside a Claude Code cloud session. In one
                   (CLAUDE_CODE_REMOTE is "true" and HTTPS_PROXY or
                   https_proxy is set) it is optional: the session's proxy
                   supplies the credential, and without a token no
                   Authorization header is sent.
"""

import argparse
import dataclasses
import json
import os
import sys

# _gh_rest.py sits beside this script. Python puts the script's directory on
# sys.path only by default: PYTHONSAFEPATH, -P and -I leave it off.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import _gh_rest as rest  # noqa: E402
from _gh_rest import EXIT_FAILED, EXIT_OK, ApiError, FlagOp, parse_ref  # noqa: E402


# ---------------------------------------------------------------------------
# Issue references
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Issue:
    """An issue located on GitHub, carrying the id the link endpoints want.

    The write endpoints take a *database id*, never an issue number, so every
    reference has to be resolved through a GET before it can be linked. The
    number is kept alongside it purely so reports can name the issue the way a
    human wrote it.
    """

    owner: str
    repo: str
    number: int
    id: int
    title: str
    is_pull_request: bool

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"

    @property
    def path(self) -> str:
        """The issue's REST path, which every link endpoint extends."""
        return f"/repos/{self.owner}/{self.repo}/issues/{self.number}"


def get_issue(owner: str, repo: str, number: int, token: str) -> Issue:
    """Look up one issue, mainly to learn the database id the writes need."""
    status, payload = rest.api(
        "GET", f"/repos/{owner}/{repo}/issues/{number}", token, missing_ok=True
    )
    if status == 404 or not isinstance(payload, dict):
        raise ApiError(404, f"{owner}/{repo}#{number} not found (or the token cannot see it)")
    if "number" not in payload or "id" not in payload:
        # Without the database id there is nothing to write, so say that rather
        # than raising KeyError past main()'s ApiError handler as a traceback.
        raise ApiError(0, f"{owner}/{repo}#{number}: response carried no issue id; cannot link it")
    return Issue(
        owner=owner,
        repo=repo,
        number=int(payload["number"]),
        id=int(payload["id"]),
        title=str(payload.get("title") or ""),
        is_pull_request="pull_request" in payload,
    )


# ---------------------------------------------------------------------------
# The relations
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Relation:
    """One relation: its REST name, and how it maps onto the endpoints.

    `name` is the REST collection the relation is read from, and is the flag,
    the report's row and its `--json` key. GitHub writes each pair of relations
    from one side only, so `inverted` records whether a write calls the
    endpoint on ISSUE or on the other issue. Everything else about a write
    follows from `family`, which keeps the flags from needing a hand-written
    code path each.
    """

    name: str
    alias: str
    family: str  # "dependency", "sub-issue" or "related"
    inverted: bool
    # Rendered as "<subject> <phrase> <other>" in reports.
    phrase: str
    # The read endpoint, under /repos/{owner}/{repo}/issues/{number}/.
    read_path: str
    # Whether the relation holds one issue (`parent`) rather than a list.
    single: bool = False


RELATIONS = (
    Relation("blocked_by", "bby", "dependency", False, "is blocked by", "dependencies/blocked_by"),
    Relation("blocking", "bkg", "dependency", True, "blocks", "dependencies/blocking"),
    Relation("sub_issues", "sub", "sub-issue", False, "is the parent of", "sub_issues"),
    Relation("parent", "par", "sub-issue", True, "is a sub-issue of", "parent", single=True),
    # Undirected, so it needs no inverted twin; see the module docstring.
    Relation("relates_to", "rel", "related", False, "is related to", "relates_to"),
)

RELATION_BY_NAME = {relation.name: relation for relation in RELATIONS}

# Each family is written through the endpoint its non-inverted relation is read
# from, so that relation's `read_path` lists what is already linked.
WRITTEN_RELATION = {relation.family: relation for relation in RELATIONS if not relation.inverted}


def members_path(family: str, holder: Issue) -> str:
    """The endpoint listing what is already linked to `holder` in `family`."""
    # No default: a family missing here should fail, not reach another endpoint.
    return f"{holder.path}/{WRITTEN_RELATION[family].read_path}"


def parent_of(issue: Issue, token: str) -> tuple[int, str] | None:
    """The issue's one parent as (id, slug), or None if it has none.

    This gates a write, so the two ways of reading nothing are held apart.

    **A 404 is read as "no parent", deliberately.** This runs only after
    `get_issue` has fetched the operand, so by here the issue is known to exist
    and to be visible, and the remaining cause of a 404 is the one GitHub names
    in the body: `No parent issue found` (checked 2026-09-01 against a
    parentless issue, where a generic absence would have answered `Not Found`).
    The two causes are not confusable in this position, which is why this reads
    404 leniently where `paged` does not.

    **Anything else unreadable raises.** A payload that is not an issue object,
    or one missing the `id` or `number` this returns, is not evidence of
    anything and must not be reported as "no parent": the caller would then
    write without `replace_parent`, silently discarding a `--replace-parent` it
    was given, and get GitHub's bare 422 back instead of the line this guard
    exists to provide. That is the line `paged` draws for the membership
    pre-read, for the same reason.

    The slug is carried along because the caller has to name the parent it is
    about to displace, and re-fetching the issue to learn its number would be a
    second call for something this payload already holds.
    """
    path = f"{issue.path}/parent"
    status, payload = rest.api("GET", path, token, missing_ok=True)
    if status == 404:
        return None
    if not isinstance(payload, dict) or "id" not in payload or "number" not in payload:
        raise ApiError(
            status,
            f"HTTP {status}: {path} did not answer with an issue, so whether {issue.slug} "
            "already has a parent is unknown",
        )
    where = (payload.get("repository") or {}).get("full_name") or f"{issue.owner}/{issue.repo}"
    return int(payload["id"]), f"{where}#{payload['number']}"


def add_link(
    family: str, holder: Issue, other: Issue, token: str, replace_parent: bool = False
) -> None:
    """Create the link, writing to `holder`'s endpoint with `other` as operand.

    A 404 here means nothing was created, so `api` raises it.

    `replace_parent` is meaningful only for the sub-issue family, which is the
    only one with a one-per-issue rule to break; see `Linker.change`.
    """
    key = "sub_issue_id" if family == "sub-issue" else "issue_id"
    body: dict[str, object] = {key: other.id}
    if replace_parent and family == "sub-issue":
        body["replace_parent"] = True
    hint = ""
    if family == "related" and other.owner.lower() != holder.owner.lower():
        # GitHub, not the session proxy, refused such a link with this 403
        # (aunger/dot-and-tilde#104, 2026-12-13).
        hint = (
            f"{other.owner} is not {holder.owner}, and GitHub has refused related links to "
            "another owner's issue with this 403"
        )
    rest.api(
        "POST",
        members_path(family, holder),
        token,
        body,
        missing_hint=f"nothing was written; check that {holder.slug} exists and is visible",
        forbidden_hint=hint,
    )


# What a 403 "Resource not accessible by integration" most likely means on the
# DELETE of a blocking link or sub-issue. Recorded for `.../sub_issue` in
# aunger/dot-and-tilde#90 (see the github-api-in-session skill's evidence.md);
# `.../dependencies/blocked_by` is assumed to answer alike. No POST drawing
# this 403 has been probed, so an add gets no hint.
MISSING_LINK_HINT = (
    "GitHub answers 403 (not 404) when asked to remove a link that is not there, so the "
    "link likely does not exist"
)


def remove_link(family: str, holder: Issue, other: Issue, token: str) -> None:
    """Delete the link. The families disagree on where the operand goes.

    For blocking links and sub-issues a 404 is accepted here, unlike in
    `add_link`: the goal state is the link being absent, and a delete that 404s
    has reached it. That is how `gh_label.py` reads 404 on its own
    remove.

    A related link is the exception. Its DELETE answers 200 when the link is
    already absent (aunger/dot-and-tilde#90, section 4), and 404 when
    `issue_id` names no issue, leaving the link in place
    (aunger/dot-and-tilde#104), so there a 404 is a failure.
    """
    base = holder.path
    if family == "sub-issue":
        rest.api(
            "DELETE",
            f"{base}/sub_issue",
            token,
            {"sub_issue_id": other.id},
            missing_ok=True,
            forbidden_hint=MISSING_LINK_HINT,
        )
        return
    if family == "dependency":
        rest.api(
            "DELETE",
            f"{base}/dependencies/blocked_by/{other.id}",
            token,
            missing_ok=True,
            forbidden_hint=MISSING_LINK_HINT,
        )
        return
    if family != "related":
        raise ValueError(f"unknown link family {family!r}")
    rest.api(
        "DELETE",
        f"{base}/relates_to/{other.id}",
        token,
        missing_hint=f"the link may remain; check that {holder.slug} and {other.slug} exist",
    )


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def issue_line(item: dict) -> str:
    """One line describing a linked issue, as a read prints it."""
    number = item.get("number")
    title = (item.get("title") or "").strip()
    state = item.get("state") or "?"
    repo = item.get("repository") or {}
    where = repo.get("full_name")
    ref = f"{where}#{number}" if where else f"#{number}"
    if len(title) > 72:
        title = title[:69] + "..."
    return f"    {ref}  [{state}]  {title}"


def read_relation(relation: Relation, subject: Issue, token: str) -> object:
    """Read one relation of `subject`: a list, or for `parent` an issue or None.

    A 404 is read as "nothing is linked". No write is gated on this read, and
    GitHub answers a parentless issue's `.../parent` with 404.
    """
    path = f"{subject.path}/{relation.read_path}"
    if relation.single:
        status, payload = rest.api("GET", path, token, missing_ok=True)
        return payload if status != 404 and isinstance(payload, dict) else None
    return rest.paged(path, token)


def print_relation(relation: Relation, payload: object) -> None:
    """Print one relation's row, and a line per linked issue beneath it."""
    if relation.single:
        items = [payload] if payload else []
    else:
        items = payload if isinstance(payload, list) else []
    # Count what is about to be printed. An entry that is not an issue object
    # has no line to print, and counting it names more links than the rows
    # beneath the count.
    rows = [item for item in items if isinstance(item, dict)]
    if not rows:
        # `none` is a claim about the link state, so it is reserved for an
        # endpoint that really returned nothing. Entries carrying no issue
        # object are links that could not be read, not links that are absent,
        # and reporting them as nothing would deny a link that the endpoint
        # just reported.
        print(
            f"  {relation.name}: none"
            if not items
            else f"  {relation.name}: {len(items)} unreadable"
        )
        return
    # An issue has at most one parent, so counting that row would print
    # "parent (1)" and invite the reader to wonder when it says 2.
    print(f"  {relation.name}:" if relation.single else f"  {relation.name} ({len(rows)}):")
    for row in rows:
        print(issue_line(row))


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


class Linker:
    """Apply link and unlink operations for one subject, sharing what they read.

    The caches live as long as the call, so an issue named twice is fetched
    once and the membership and parent pre-reads follow each write.
    """

    def __init__(self, subject: Issue, token: str, replace_parent: bool, dry_run: bool):
        self.subject = subject
        self.token = token
        self.replace_parent = replace_parent
        self.dry_run = dry_run
        # The subject is seeded so that a reference back to it costs no fetch
        # before the self-link guard below rejects it.
        self.resolved: dict[tuple[str, str, int], Issue] = {
            (subject.owner.lower(), subject.repo.lower(), subject.number): subject
        }
        # The membership read is per (family, holder), not per link.
        self.members: dict[tuple[str, str, str, int], set[int]] = {}
        # Each issue's current parent as (id, slug), read lazily and only for
        # sub-issue adds. `None` is a real answer here ("no parent"), so
        # membership in the dict is what says whether it has been read.
        self.parents: dict[int, tuple[int, str] | None] = {}

    def change(self, relation: Relation, ref: str, adding: bool) -> bool:
        """Add or remove one link, reporting one line. Returns whether it succeeded."""
        subject = self.subject
        try:
            owner, repo, number = parse_ref(ref, subject.owner, subject.repo)
        except ValueError as error:
            print(f"Error: {error}", file=sys.stderr)
            return False

        try:
            key = (owner.lower(), repo.lower(), number)
            if key not in self.resolved:
                self.resolved[key] = get_issue(owner, repo, number, self.token)
            other = self.resolved[key]

            # Which issue the endpoint is called on, and which is the operand.
            holder, operand = (other, subject) if relation.inverted else (subject, other)
            # Every phrase is written from the subject's side, so the report
            # reads the same way the caller's flag did, inverted or not.
            described = f"{subject.slug} {relation.phrase} {other.slug}"

            if holder.id == operand.id:
                print(f"Error: cannot link {subject.slug} to itself.", file=sys.stderr)
                return False
            # No family takes a pull request in either position; GitHub
            # answers each with a 422. Refusing here turns that into one
            # line naming the fallback. Only on an add: an issue converted to a
            # pull request after being linked leaves a link to delete, and the
            # advice below would make no sense for a removal.
            if adding and (holder.is_pull_request or operand.is_pull_request):
                pull = holder if holder.is_pull_request else operand
                print(
                    f"Error: {described}: {pull.slug} is a pull request, and GitHub links "
                    "of this kind join issues only. Link the issue the pull request "
                    "resolves instead; to record that a pull request closes an issue, put "
                    "`Fixes #N` in its description.",
                    file=sys.stderr,
                )
                return False

            member_key = (relation.family, holder.owner.lower(), holder.repo.lower(), holder.number)
            if member_key not in self.members:
                self.members[member_key] = {
                    item.get("id")
                    for item in rest.paged(
                        members_path(relation.family, holder), self.token, missing_ok=False
                    )
                    if isinstance(item, dict)
                }
            present = operand.id in self.members[member_key]

            # The goal state, not the call, is what counts as success--so a
            # link already in place and one already gone are both reported and
            # left alone, exactly as gh_label.py treats a label.
            if adding and present:
                print(f"Already linked: {described}.")
                return True
            if not adding and not present:
                print(f"Already unlinked: {described}.")
                return True

            # An issue gets exactly one parent, so an add that would give it a
            # second is a move: the previous parent loses the child. GitHub
            # refuses without `replace_parent`, so the choice is the caller's.
            # Naming the current parent is what GitHub's message omits.
            displaced = None
            if adding and relation.family == "sub-issue":
                if operand.id not in self.parents:
                    self.parents[operand.id] = parent_of(operand, self.token)
                current = self.parents[operand.id]
                if current is not None and current[0] != holder.id:
                    if not self.replace_parent:
                        print(
                            f"Error: {described}: {operand.slug} is already a sub-issue of "
                            f"{current[1]}, and GitHub gives an issue one parent, so this "
                            f"would move it out of {current[1]}. Pass --replace-parent to "
                            f"move it, or remove the existing parent link first.",
                            file=sys.stderr,
                        )
                        return False
                    displaced = current

            moved = f" (replacing {displaced[1]} as its parent)" if displaced else ""
            # The caches follow the write, or a reference repeated in one call
            # is re-sent against a link that is now present (or gone) and the
            # refusal is reported as a failure after the goal state was reached.
            # A dry run updates them too, so its preview matches the real run.
            if self.dry_run:
                verb = "Would link" if adding else "Would unlink"
                print(f"{verb}: {described}{moved}.")
            elif adding:
                add_link(
                    relation.family,
                    holder,
                    operand,
                    self.token,
                    replace_parent=displaced is not None,
                )
                print(f"Linked: {described}{moved}.")
            else:
                remove_link(relation.family, holder, operand, self.token)
                print(f"Unlinked: {described}.")

            if adding:
                if relation.family == "sub-issue":
                    # The operand has exactly one parent now, so any other
                    # cached sub-issue set that still lists it is stale.
                    for cached_key, ids in self.members.items():
                        if cached_key[0] == "sub-issue":
                            ids.discard(operand.id)
                    self.parents[operand.id] = (holder.id, holder.slug)
                self.members[member_key].add(operand.id)
            else:
                self.members[member_key].discard(operand.id)
                if relation.family == "sub-issue":
                    self.parents[operand.id] = None
            return True
        except ApiError as error:
            print(f"Error: {ref}: {error.message}", file=sys.stderr)
            return False


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run(args, subject: Issue, token: str, writes: bool) -> int:
    """Run every operation in the order typed; with none, read every relation.

    `writes` says whether any operation adds or removes a link.
    """
    ops: list[FlagOp] = args.ops or []
    if not ops:
        ops = [FlagOp(relation.name, False, ()) for relation in RELATIONS]

    linker = Linker(subject, token, args.replace_parent, args.dry_run)
    exit_code = EXIT_OK
    read: dict[str, object] = {}
    header_printed = False
    for op in ops:
        relation = RELATION_BY_NAME[op.key]
        if not op.reads:
            for ref in op.values:
                if not linker.change(relation, ref, adding=not op.remove):
                    exit_code = EXIT_FAILED
            continue
        try:
            read[relation.name] = read_relation(relation, subject, token)
        except ApiError as error:
            print(f"Error: {relation.name}: {error.message}", file=sys.stderr)
            exit_code = EXIT_FAILED
            continue
        if args.json:
            continue
        if not header_printed:
            print(f"{subject.slug}: {subject.title}")
            header_printed = True
        print_relation(relation, read[relation.name])

    if args.json:
        print(json.dumps({"issue": subject.slug, "title": subject.title, **read}, indent=2))
    if not writes:
        print(
            "Nothing was written: no relation flag was given values, so this only read. "
            "If you meant to add or remove links, check that the values reached the script: "
            "an unquoted #2 is a shell comment.",
            file=sys.stderr,
        )
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gh_issue_link.py",
        allow_abbrev=False,
        description=(
            "Read and write the links between GitHub issues: blocking links, sub-issues "
            "and related links. With no flags, read every relation of ISSUE."
        ),
        epilog=(
            "ISSUE and X are 123, #123, owner/repo#123, or a github.com issue URL; a bare X "
            "means ISSUE's repository, and a bare ISSUE the repository of the origin remote. "
            "Each relation is also accepted with its underscore omitted or replaced by a "
            "hyphen. The 'closes' and 'duplicate of' relations are not handled here; see the "
            "module docstring."
        ),
    )
    parser.add_argument("issue", metavar="ISSUE", help="the issue whose links are read or written")
    for relation in RELATIONS:
        rest.add_flag_pair(
            parser,
            relation.name,
            relation.alias,
            # One destination for every relation, so the operations run in
            # the order typed.
            dest="ops",
            metavar="X",
            add_help=(
                f"with values, add: ISSUE {relation.phrase} X; with none, read {relation.name}"
            ),
            remove_help=f"remove: ISSUE {relation.phrase} X",
            # An issue has one parent, so `--parent` adds one at a time.
            add_nargs="?" if relation.single else "*",
            remove_nargs=1 if relation.single else "+",
        )
    parser.add_argument(
        "--replace-parent",
        action="store_true",
        help=(
            "allow a --sub_issues or --parent add to move a sub-issue that already has a "
            "different parent; without this such a move is refused"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would change without writing anything",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print what was read as GitHub returned it; only for a call that writes nothing",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    rest.tolerate_unencodable_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    writes = any(not op.reads for op in args.ops or [])
    if args.json and writes:
        parser.error("--json applies only to a call that writes nothing")
    # `--sub_issues 2 --blocked_by #3` with `#3` unquoted would otherwise link
    # #2, read blocked_by, and exit 0; see `refuse_a_read_in_a_write`.
    rest.refuse_a_read_in_a_write(parser, args.ops or [])

    started = rest.token_and_ref(args.issue, parse_ref)
    if started is None:
        return EXIT_FAILED
    token, (owner, repo, number) = started

    try:
        subject = get_issue(owner, repo, number, token)
        return run(args, subject, token, writes)
    except ApiError as error:
        print(f"Error: {error.message}", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
