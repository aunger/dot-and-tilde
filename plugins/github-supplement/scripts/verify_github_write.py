#!/usr/bin/env python3
"""verify_github_write.py: Read back a GitHub write and diff it against what was sent.

Text an agent posts to GitHub is sometimes different once it is stored, and
nothing reports the difference (issue #909).  Four alteration behaviors are
known and no two share a profile: middle dots injected into at-sign mentions,
angle-bracket constructs removed, an attribution footer appended that was never
sent, and back-ticks inserted where a Markdown link's label is shaped like an
owner/repo pair (issue #962).  The construct separates all four, and the write
path separates some; direction separates only the first three, since the fourth
adds as the footer does.  No pattern rule generalizes across them.

A comparison of sent text against stored text is indifferent to all four.  It
needs no prediction about which path alters what, and it catches a fifth
behavior nobody has characterized yet.  That is the whole of the design.

The fourth behavior is what that claim looks like when it comes true.  It was
found on PR #958 by reading a stored body back by hand and comparing it, which
is exactly the comparison this module automates, and no rule written for the
first three would have predicted it.  What that read-back pinned down is which
links were altered, not the shape of the alteration: #958 does not record
whether the inserted run enclosed the whole link or only its label, and its
first revision could not be recovered to settle it.  Nor was this behavior
probed for constancy, as mention dotting was; every post that carried the
construct there was altered, which is reproduction rather than a controlled
re-post.

This module is the checker behind the github-supplement plugin's `PostToolUse`
hook `scripts/post-tool-use-github-readback.sh`, registered in the plugin's
`hooks/hooks.json` with the matcher `mcp__github__.*`.  It reads the hook
payload on stdin and:

  - does nothing at all when the call was not a text write, or when the stored
    text matches what was sent (no output, no context, no tokens);
  - reports the delta, once, when they differ;
  - reports that it *could not* verify, once per session per tool, when the
    write is real but unreachable (an unrecognized tool, a pending review body
    that is not fetchable yet, an API error, a missing token).

The last one is the point of the whole exercise.  False assurance is the
expensive failure here: every path where the check cannot run has to say so,
because a checker that silently never runs converts absence of warnings into
false assurance.

An inline comment added to a pending review is the one write read back later
than it is made.  GitHub stores nothing addressable for it until the review is
submitted, so the text sent is recorded whole in the session log, and the
review's stored comments are compared with those records when this session
submits it (verify_pending_comments()).

A comment whose review is submitted or deleted any other way, from another
session or in GitHub's web interface, is never compared.  Its record lives on
until this session's next review call on that pull request.  One that opens a
review retires it and reports it as not compared, so the agent can read it
back.  If instead this session submits a pending review it did not open,
opened elsewhere after the first ended, the record is compared with that
review, which does not carry it: it is reported as not verified, or, when that
review holds an unrecorded comment on the same path, compared with that
comment.

Exit codes, which `post-tool-use-github-readback.sh` forwards:

    0   nothing to say
    2   a finding, on stderr, which Claude Code puts in front of the model
    1   a fault in the checker itself; the wrapper turns this into a warning

Standard library only, deliberately: a hook that fails on a missing dependency
is a hook that silently stops checking.

Usage (the hook does this; a human can too, to replay a payload):
    python3 scripts/verify_github_write.py < payload.json

Environment variables:
    GITHUB_TOKEN   Optional.  Without it the read-back falls back to an
                   unauthenticated request, which is rate limited to 60 per
                   hour per address; exhausting that is reported as "could not
                   verify", never as "no alteration found".
"""

import dataclasses
import difflib
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request

API_ROOT = "https://api.github.com"


# The three helpers below, and BYLINE_RE and strip_bylines() after them, are
# copies of code in aunger/vcs-automation's shared/ (github_headers.py,
# https_only.py and session_bylines.py).  The plugin stays a set of single files
# with no imports from outside it.  tests/test_helper_copies.py checks the three
# helpers against bin/link_gh_issues.py's copies.  vcs-automation's
# shared/test_plugin_copies.py checks all five against its own, at a commit of
# this repository it pins, so a change is made here first and lands there with
# a bump of that pin.  BYLINE_RE must keep matching the bylines vcs-automation's
# strip-session-bylines action removes, or this hook reports a mismatch for
# every byline stripped.


def github_headers(token: str) -> dict[str, str]:
    """Return the standard header set for an authenticated GitHub REST API call."""
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _after_https_scheme(url: str) -> str:
    """Return *url* without its `https://` prefix, refusing any other scheme."""
    scheme, separator, rest = url.partition("://")
    if not separator or scheme.lower() != "https" or not rest:
        raise ValueError(f"refusing to open {url!r}: only https URLs are allowed")
    return rest


def https_request(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> urllib.request.Request:
    """Return a `Request` for *url*, or raise ValueError if it is not https.

    `urllib.request` opens `file:` and `ftp:` URLs as readily as `https:` ones;
    building the request from a literal `"https://"` refuses every other scheme
    before anything is opened.
    """
    return urllib.request.Request(
        f"https://{_after_https_scheme(url)}", data=data, headers=headers or {}, method=method
    )


# Every occurrence of a Claude session-URL byline: a bare session URL on its
# own line, or the Markdown-link footer (optionally after a "---" line), whose
# URL may end at "code" or carry a "/session_<token>" suffix.
BYLINE_RE = re.compile(
    r"\n(?:---\n)?_Generated by \[Claude Code\]\(https://claude\.ai/code(?:/session_\S+)?\)_"
    r"|"
    r"\nhttps://claude\.ai/code/session_\S+"
)


def strip_bylines(text: str) -> str:
    """Return *text* with all Claude session-URL bylines removed."""
    return BYLINE_RE.sub("", text)

# Only tools from the GitHub MCP server are considered.
TOOL_PREFIX = "mcp__github__"

# The fields whose text is worth verifying.  A read tool carries neither, so
# testing for them is a serviceable write detector that does not depend on a
# hardcoded list of write tools being complete.
TEXT_FIELDS = ("title", "body")

# Bounds on what a single finding may print.  A full-body diff would be the
# context-hungry version of this and is not acceptable.
MAX_REGIONS_PER_FIELD = 5
# Counted across both sides of the delta together, not per side.
MAX_CHARS_PER_FIELD = 800

# Above this much differing text, the diff is reported as one coarse region
# rather than opcode by opcode.  It bounds both the output and the time spent
# in difflib on a long body.
MAX_FINE_DIFF_CHARS = 10000

# One retry absorbs read-after-create lag, where the object exists but is not
# yet served by the read replica that answers the GET.
FETCH_TIMEOUT_SECONDS = 10
RETRY_DELAY_SECONDS = 1.5

MIDDLE_DOT = "·"
BACK_TICK = "`"

EXIT_CLEAN = 0
EXIT_INTERNAL_ERROR = 1
EXIT_FINDING = 2


# ---------------------------------------------------------------------------
# Locating the stored object
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Target:
    """Where to read back a written object, and how to name it in a report."""

    api_url: str
    description: str
    # Some objects are not addressable on their own.  A submitted review is
    # fetched out of the pull request's reviews listing, so the target carries
    # the function that picks it out of what came back.  None means the
    # response is the object.
    select: object = None

    def stored_object(self, fetched: object) -> dict:
        """Return the written object out of what the read-back endpoint returned.

        Raises:
            Unverifiable: when the object is not in the response after all.
        """
        if self.select is not None:
            return self.select(fetched)
        if isinstance(fetched, dict):
            return fetched
        raise Unverifiable(f"GET {self.api_url} did not return an object")


class Unverifiable(Exception):
    """The call wrote text, but the stored text cannot be read back."""


def _response_object(tool_response: object) -> dict:
    """Return the written object out of an MCP tool result, or an empty dict.

    MCP results reach a hook in more than one shape: the object itself, a
    JSON-encoded string, or a list of content blocks each carrying `text`.
    Rather than depend on which, this walks whatever arrived and returns the
    first mapping that looks like a GitHub object.  Guessing the shape wrong
    would mean creates are never verified, and the point of this module is
    that an unverified write is reported rather than assumed clean.
    """
    seen_lists = 0
    queue: list[object] = [tool_response]
    while queue and seen_lists < 100:
        item = queue.pop(0)
        if isinstance(item, str):
            stripped = item.strip()
            if stripped.startswith(("{", "[")):
                try:
                    queue.append(json.loads(stripped))
                except ValueError:
                    continue
            continue
        if isinstance(item, list):
            seen_lists += 1
            queue.extend(item)
            continue
        if isinstance(item, dict):
            if any(key in item for key in ("number", "id", "html_url")):
                return item
            queue.extend(item.values())
    return {}


# A created object's number is not always a field of the result.  The GitHub
# MCP server answers `create_pull_request` with an `id` and a `url` and no
# `number` at all, where the `id` is the pull request's database id rather than
# the number the REST API addresses it by, so the number has to come out of the
# URL.  Observed, not assumed: this is what the tool returned when this
# checker's own pull request was opened.
_URL_NUMBER_RE = re.compile(r"/(?:pull|pulls|issues)/(\d+)")


def _number_from_response(response: dict) -> object:
    """Return the issue or pull request number carried by an MCP result, if any."""
    number = response.get("number")
    if number:
        return number
    for key in ("html_url", "url"):
        value = response.get(key)
        if isinstance(value, str):
            match = _URL_NUMBER_RE.search(value)
            if match:
                return match.group(1)
    return None


def _require(value: object, what: str) -> str:
    """Return *value* as a string, or raise Unverifiable naming what is missing."""
    if value in (None, ""):
        raise Unverifiable(f"the {what} of the written object is not in the tool input or result")
    return str(value)


def _repo(tool_input: dict) -> str:
    owner = _require(tool_input.get("owner"), "owner")
    repo = _require(tool_input.get("repo"), "repo")
    return f"{owner}/{repo}"


def _locate_issue_write(tool_input: dict, response: dict) -> Target:
    repo = _repo(tool_input)
    number = tool_input.get("issue_number") or _number_from_response(response)
    number = _require(number, "issue number")
    return Target(f"{API_ROOT}/repos/{repo}/issues/{number}", f"issue {repo}#{number}")


def _locate_issue_comment(tool_input: dict, response: dict) -> Target:
    repo = _repo(tool_input)
    comment_id = _require(response.get("id"), "comment id")
    return Target(
        f"{API_ROOT}/repos/{repo}/issues/comments/{comment_id}",
        f"comment {comment_id} on {repo}#{tool_input.get('issue_number')}",
    )


def _locate_issue_comment_update(tool_input: dict, response: dict) -> Target:
    """Locate an edited issue or pull request conversation comment.

    The edited comment already exists, so its id is in the input: the tool's
    schema requires `comment_id` and carries no `issue_number`, which is why
    the description names only the repository.
    """
    del response
    repo = _repo(tool_input)
    comment_id = _require(tool_input.get("comment_id"), "comment id")
    return Target(
        f"{API_ROOT}/repos/{repo}/issues/comments/{comment_id}",
        f"comment {comment_id} on {repo}",
    )


def _locate_create_pull_request(tool_input: dict, response: dict) -> Target:
    repo = _repo(tool_input)
    number = _require(_number_from_response(response), "pull request number")
    return Target(f"{API_ROOT}/repos/{repo}/pulls/{number}", f"pull request {repo}#{number}")


def _locate_update_pull_request(tool_input: dict, response: dict) -> Target:
    repo = _repo(tool_input)
    number = tool_input.get("pullNumber") or _number_from_response(response)
    number = _require(number, "pull request number")
    return Target(f"{API_ROOT}/repos/{repo}/pulls/{number}", f"pull request {repo}#{number}")


# The reviews listing is returned oldest first, so the review a call just
# submitted is on the last page.  A pull request with more than this many
# reviews is reported as unverified rather than guessed at.
REVIEWS_PAGE_SIZE = 100


def _newest_submitted_review(fetched: object) -> dict:
    """Return the most recently submitted review in a reviews listing.

    The GitHub MCP server answers a submitted review with the plain string
    "pull request review submitted successfully": no id, no url, nothing to
    address the review by.  Observed, not assumed: that is what came back when
    the first review of this checker's own pull request was submitted.  So the
    review is found by listing the pull request's reviews and taking the newest
    submitted one, which is the one the call just created.

    Raises:
        Unverifiable: when the listing cannot be trusted to contain it.
    """
    if not isinstance(fetched, list):
        raise Unverifiable("the reviews listing did not come back as a list")
    if len(fetched) >= REVIEWS_PAGE_SIZE:
        raise Unverifiable(
            f"this pull request has at least {REVIEWS_PAGE_SIZE} reviews, so the newest one "
            "may be on a page this checker did not fetch"
        )
    submitted = [
        review
        for review in fetched
        if isinstance(review, dict) and review.get("state") != "PENDING"
    ]
    if not submitted:
        raise Unverifiable("the pull request has no submitted review to compare against")
    return max(
        submitted, key=lambda review: (review.get("submitted_at") or "", review.get("id") or 0)
    )


def _submits_review(tool_input: dict) -> bool:
    """Return True when a `pull_request_review_write` call submits a review.

    Method "create" with no `event` opens a *pending* review, and GitHub
    stores nothing fetchable for it.  With an `event`, the same method submits
    immediately, as "submit_pending" does.
    """
    method = tool_input.get("method")
    return method == "submit_pending" or (method == "create" and bool(tool_input.get("event")))


def _reviews_url(repo: str, number: str) -> str:
    """Return the REST URL of a pull request's reviews listing."""
    return f"{API_ROOT}/repos/{repo}/pulls/{number}/reviews?per_page={REVIEWS_PAGE_SIZE}"


def _locate_review_write(tool_input: dict, response: dict) -> Target:
    """Locate a review body, which is fetchable only once the review is submitted.

    The body is verified on the call that submits the review, and not before.
    """
    del response  # A submitted review's result carries no identifier at all.
    if not _submits_review(tool_input):
        raise Unverifiable(
            f"a review written with method '{tool_input.get('method')}' and no submit event "
            "is pending, and stores nothing fetchable until it is submitted"
        )
    repo = _repo(tool_input)
    number = _require(tool_input.get("pullNumber"), "pull request number")
    return Target(
        _reviews_url(repo, number),
        f"the review just submitted on pull request {repo}#{number}",
        _newest_submitted_review,
    )


def _locate_review_comment_reply(tool_input: dict, response: dict) -> Target:
    repo = _repo(tool_input)
    comment_id = _require(response.get("id"), "review comment id")
    return Target(
        f"{API_ROOT}/repos/{repo}/pulls/comments/{comment_id}",
        f"review comment {comment_id} on {repo}",
    )


# Tool name (without the mcp__github__ prefix) to the function that says where
# the stored object lives.  A tool that carries text and is not in this table
# is reported as an unverified write rather than skipped silently.
# add_comment_to_pending_review is the exception: check() records its text to
# compare once the review is submitted, and never asks where it is stored.
LOCATORS = {
    "issue_write": _locate_issue_write,
    "add_issue_comment": _locate_issue_comment,
    "update_issue_comment": _locate_issue_comment_update,
    "create_pull_request": _locate_create_pull_request,
    "update_pull_request": _locate_update_pull_request,
    "pull_request_review_write": _locate_review_write,
    "add_reply_to_pull_request_comment": _locate_review_comment_reply,
}


def sent_texts(tool_input: dict) -> dict:
    """Return the non-empty text fields being written, keyed by field name."""
    return {
        field: tool_input[field]
        for field in TEXT_FIELDS
        if isinstance(tool_input.get(field), str) and tool_input[field] != ""
    }


def is_text_write(tool_name: str, tool_input: object) -> bool:
    """Return True when this call is a GitHub MCP call that carries text."""
    if not tool_name.startswith(TOOL_PREFIX):
        return False
    if not isinstance(tool_input, dict):
        return False
    return bool(sent_texts(tool_input))


def locate(tool_name: str, tool_input: dict, tool_response: object) -> Target:
    """Return where to read the written object back from.

    Raises:
        Unverifiable: when the object cannot be addressed, with the reason.
    """
    short_name = tool_name[len(TOOL_PREFIX) :]
    locator = LOCATORS.get(short_name)
    if locator is None:
        raise Unverifiable(
            f"'{tool_name}' writes text but is not in this checker's table of "
            "read-back endpoints, so nothing was compared"
        )
    return locator(tool_input, _response_object(tool_response))


# ---------------------------------------------------------------------------
# Fetching and normalizing
# ---------------------------------------------------------------------------


def _fetch_headers() -> dict:
    """Return the request headers, authenticated when a token is available."""
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        headers = github_headers(token)
    else:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    headers["User-Agent"] = "github-supplement-verify-github-write"
    return headers


def _get_json(api_url: str, headers: dict, opener) -> object:
    """GET *api_url* and return the decoded body.  Exceptions propagate."""
    request = https_request(api_url, headers=headers)
    with opener(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _unverifiable(api_url: str, exc: Exception) -> Unverifiable:
    """Return the Unverifiable to raise for a failed read-back."""
    if isinstance(exc, urllib.error.HTTPError):
        suffix = ""
        if not os.environ.get("GITHUB_TOKEN", ""):
            suffix = " (no GITHUB_TOKEN, so the read was unauthenticated)"
        return Unverifiable(f"GET {api_url} returned HTTP {exc.code}{suffix}")
    return Unverifiable(f"GET {api_url} failed: {type(exc).__name__}: {exc}")


def fetch_stored(api_url: str, opener=urllib.request.urlopen) -> object:
    """GET *api_url* and return the decoded response.

    A 404 is retried once, which absorbs read-after-create lag, where the
    object exists but is not yet served by the replica that answers the GET.

    Args:
        api_url: The REST endpoint that returns the stored object.
        opener: The urlopen to call.  Injected by the tests, which is the only
            way the retry, the header choice, and the failure wording are
            asserted rather than read.

    Raises:
        Unverifiable: on any failure, so the caller reports "could not verify"
            rather than treating an unreachable object as unaltered.
    """
    headers = _fetch_headers()
    try:
        return _get_json(api_url, headers, opener)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise _unverifiable(api_url, exc) from exc
    except Exception as exc:
        raise _unverifiable(api_url, exc) from exc

    time.sleep(RETRY_DELAY_SECONDS)
    try:
        return _get_json(api_url, headers, opener)
    except Exception as exc:
        raise _unverifiable(api_url, exc) from exc


def normalize(text: str) -> str:
    """Return *text* with benign systematic differences removed.

    Three of them, and each one matters more than it looks.  A difference the
    hook reports but cannot act on fires on every single write, and a checker
    that cries wolf every time is a checker nobody reads, which is the same end
    state as having none.

      - CRLF becomes LF.
      - Trailing newlines are dropped from both sides rather than predicted on
        one.  GitHub is known to append one to a body that does not end in a
        newline; dropping them symmetrically holds whether or not it still
        does, which a prediction would not.
      - Claude session bylines are removed, from both sides.  The repository
        already strips those within seconds of the write, by the
        strip-session-bylines workflow, so reporting one would be reporting a
        difference that repairs itself.  Removing them from the sent text too
        means an agent that mistakenly sent a byline gets no phantom "text was
        removed" finding for it.
    """
    return strip_bylines(text.replace("\r\n", "\n")).rstrip("\n")


# ---------------------------------------------------------------------------
# Diffing, escaping, and classifying
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Region:
    """One contiguous difference between sent and stored text."""

    position: int
    sent: str
    stored: str

    @property
    def classification(self) -> str:
        """Name the alteration behavior this region looks like."""
        if MIDDLE_DOT in self.stored and MIDDLE_DOT not in self.sent:
            return "mention dotting"
        # A special case of addition, so it has to be tested before it.  ADVICE
        # and the module docstring list the behaviors in the order they were
        # characterized; this order is a necessity rather than a disagreement.
        if not self.sent and set(self.stored) == {BACK_TICK}:
            return "back-tick insertion"
        if self.sent and not self.stored:
            return "removal"
        if self.stored and not self.sent:
            return "addition"
        return "other"


def _trim_common(sent: str, stored: str) -> tuple[int, str, str]:
    """Return the common prefix length and the differing middles.

    Most alterations touch a few characters of a long body, so trimming the
    matching ends first keeps difflib's work proportional to the damage rather
    than to the size of the artifact.
    """
    head = 0
    limit = min(len(sent), len(stored))
    while head < limit and sent[head] == stored[head]:
        head += 1
    tail = 0
    while tail < limit - head and sent[-1 - tail] == stored[-1 - tail]:
        tail += 1
    return head, sent[head : len(sent) - tail], stored[head : len(stored) - tail]


def diff_regions(sent: str, stored: str) -> tuple[list, int]:
    """Return up to MAX_REGIONS_PER_FIELD differing regions, and how many were omitted."""
    if sent == stored:
        return [], 0

    offset, sent_middle, stored_middle = _trim_common(sent, stored)

    if max(len(sent_middle), len(stored_middle)) > MAX_FINE_DIFF_CHARS:
        # Too much differs to itemize usefully, and itemizing it would cost more
        # than it tells anyone.
        return [Region(offset, sent_middle, stored_middle)], 0

    # autojunk=False keeps one region per alteration in prose.  With difflib's
    # default, once the stored middle's length n reaches 200, any character
    # occurring more than n // 100 + 1 times in it is never used to anchor a
    # match, and in prose that is nearly every letter.  A stretch between two alterations holding no
    # rarer character then cannot be matched, and comes back merged with the
    # alterations on either side as one region, which no longer shows the
    # reader which mentions were dotted.  A few repeated mentions in a
    # paragraph are enough to cross that line.
    matcher = difflib.SequenceMatcher(None, sent_middle, stored_middle, autojunk=False)
    regions = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        regions.append(Region(offset + i1, sent_middle[i1:i2], stored_middle[j1:j2]))

    omitted = max(0, len(regions) - MAX_REGIONS_PER_FIELD)
    return regions[:MAX_REGIONS_PER_FIELD], omitted


def escape(text: str) -> str:
    """Return *text* with every character a reader could miss made visible.

    A middle dot reported literally is a difference the reader cannot see, and
    the whole failure this checker exists for is one that survives review by
    looking right.  What escaping buys is that: an invisible or non-ASCII
    character becomes something a reader can see and a later write cannot alter
    again without the difference showing.

    It does not make the delta safe to quote into a GitHub comment.  Printable
    ASCII passes through untouched, deliberately, because the delta has to be
    readable as the text it came from, so an at-sign token the agent sent is
    still an at-sign token in the report.  Quoting a delta into a comment can
    therefore have the evidence altered in the same way the artifact was.
    Whether that matters depends on what was sent, which only the agent knows.
    """
    out = []
    for char in text:
        if char == "\n":
            out.append("\\n")
        elif char == "\t":
            out.append("\\t")
        elif char == "\\":
            out.append("\\\\")
        elif " " <= char <= "~":
            out.append(char)
        else:
            name = unicodedata.name(char, "")
            escaped = "\\u%04x" % ord(char) if ord(char) <= 0xFFFF else "\\U%08x" % ord(char)
            out.append(f"{escaped}[{name}]" if name else escaped)
    return "".join(out)


def _clip(text: str, budget: int) -> str:
    """Return *text* escaped, clipped to *budget* characters, saying how much was cut."""
    escaped = escape(text)
    if len(escaped) <= budget:
        return escaped
    return escaped[:budget] + f"... ({len(escaped) - budget} more characters)"


def render_field(field: str, regions: list, omitted: int) -> str:
    """Return the human-readable delta for one field, within the output bounds."""
    lines = [f'  field "{field}": {len(regions) + omitted} changed region(s)']
    # The budget covers the field, and every region spends it twice, once for
    # the sent side and once for the stored side.
    share = max(60, MAX_CHARS_PER_FIELD // max(1, 2 * len(regions)))
    for region in regions:
        lines.append(
            f"    at character {region.position} [{region.classification}]"
            f"\n      sent:   {_clip(region.sent, share)}"
            f"\n      stored: {_clip(region.stored, share)}"
        )
    if omitted:
        lines.append(f"    ... and {omitted} further changed region(s) not shown")
    return "\n".join(lines)


ADVICE = {
    "mention dotting": (
        "A dotted mention notifies nobody and reaches no bot command surface, so a "
        "dependabot rebase command sent this way did nothing and reported no error. "
        "The behavior is external to this repository and it is not constant: writes have "
        "been observed storing a mention intact, so neither outcome can be assumed. What "
        "you cannot do is assume this one worked, because it did not. Prefer a mechanism "
        "that needs no mention, such as re-running the workflow or a tool call. If the "
        "mention is genuinely required, one retry is reasonable, and this checker will "
        "tell you whether it arrived; if it is dotted again, ask a human to post it and "
        "say why you cannot."
    ),
    "removal": (
        "Text you sent is absent from the stored object. Angle-bracket constructs are "
        "known to be dropped on some write paths, and back-ticks do not protect them. "
        "The stored text still reads as plausible prose, which is why this has survived "
        "review before. Rewrite the passage to name the construct in words instead of "
        "showing it, then edit the stored object."
    ),
    "addition": (
        "Text you did not send is in the stored object. Read it before deciding what to "
        "do: if the project's instructions prohibit attribution footers, remove an "
        "appended one by editing the object."
    ),
    "back-tick insertion": (
        "Storage inserted back-ticks you did not send. Back-ticks are markup, so what the "
        "stored object renders as is not what you wrote: read it rather than assuming "
        "which way it broke, because the same insertion can leave a link working with a "
        "code-styled label or replace it with its own source. The one trigger "
        "characterized so far is a Markdown link whose label is shaped like an owner/repo "
        "pair. On PR #958 two such links came back with back-ticks inserted while the four "
        "links in the same body whose labels held no slash stored intact, on the REST path "
        "and on the MCP path alike, so changing write path will not avoid it. Whether a "
        "retry fares better is not known: this behavior has never been probed for "
        "constancy, and every post that carried the construct on #958 was altered. Keep "
        "the link. A citation that no longer resolves is a worse artifact than one whose "
        "label renders oddly, so do not fall back to plain text: edit the stored object, "
        "keep the target, and move the label out of the shape that triggers this."
    ),
    "other": (
        "The stored text differs from what was sent in a way this checker has not seen "
        "before. Read the delta and decide whether the stored artifact still says what "
        "you meant."
    ),
}


def build_report(
    tool_name: str, target: Target, deltas: dict, repeated: bool, html_url: str = ""
) -> str:
    """Return the full finding message for a write whose stored text differs."""
    classes = []
    for regions, _ in deltas.values():
        for region in regions:
            if region.classification not in classes:
                classes.append(region.classification)

    lines = [
        (
            f"GitHub write altered in storage: {tool_name} wrote {target.description}, "
            "and the stored text is not the text that was sent."
        ),
        f"  object: {target.api_url}",
    ]
    if html_url:
        lines.append(f"  as stored: {html_url}")
    for field, (regions, omitted) in sorted(deltas.items()):
        lines.append(render_field(field, regions, omitted))
    for name in classes:
        lines.append(f"  {name}: {ADVICE[name]}")
    if repeated:
        lines.append(
            "  This object has been reported for the same alteration before in this "
            "session. Editing it again will not help: stop re-posting this construct and "
            "change approach."
        )
    else:
        lines.append(
            "  The stored object is wrong as it stands. Edit it, or say plainly that you "
            "could not post what you meant to."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The session log
# ---------------------------------------------------------------------------

MAX_LOG_LINE_CHARS = 2000
MAX_LOG_BYTES = 256 * 1024
MAX_LOG_VALUE_CHARS = 500
LOG_FULL_MARKER = "log full"


def log_path(session_id: str) -> str:
    """Return the session-scoped log file path for *session_id*."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")[:64]
    return os.path.join(tempfile.gettempdir(), f"github-supplement-writes-{safe}.jsonl")


def read_log(session_id: str) -> list:
    """Return the entries logged so far this session, oldest first."""
    entries = []
    try:
        with open(log_path(session_id), encoding="utf-8") as handle:
            for line in handle:
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return entries


def append_log(
    session_id: str, entry: dict, keep_whole: str = "", past_limit: bool = False
) -> bool:
    """Append one line to the session log, capping the entry rather than the line.

    This is what makes "did the check actually run" answerable, which matters
    more here than usual: a checker that silently never runs converts absence
    of warnings into false assurance.  So the two caps here are written to
    lose detail rather than to lose entries.  Truncating the JSON text would
    produce a line that cannot be parsed, and an unparseable line is an entry
    that vanishes; long values are shortened instead.  A log that has reached
    its size limit says so once, rather than going quiet.

    Args:
        keep_whole: The one key whose value is written whole, uncapped.  A
            pending review comment's text is recorded this way, because it is
            compared with the stored comment later and a shortened copy would
            report its own truncation as a removal.  The line cap is skipped
            for such an entry; the log's size limit still applies.
        past_limit: Write the entry even when the log has reached its size
            limit.  Only for a short entry that later entries' meaning depends
            on: the marker that retires a pending review's records, without
            which they would be compared again with a later review.

    Returns:
        True when the entry was written as given, False when it was not: the
        log was full, or could not be written.
    """
    path = log_path(session_id)
    capped = {
        key: (
            value[:MAX_LOG_VALUE_CHARS] if isinstance(value, str) and key != keep_whole else value
        )
        for key, value in entry.items()
    }
    written = True
    try:
        if not past_limit and os.path.exists(path) and os.path.getsize(path) > MAX_LOG_BYTES:
            if _log_is_marked_full(path):
                return False
            capped = {"status": LOG_FULL_MARKER, "key": LOG_FULL_MARKER}
            keep_whole = ""
            written = False
        line = json.dumps(capped, ensure_ascii=True)
        if not keep_whole:
            line = line[:MAX_LOG_LINE_CHARS]
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        return False
    return written


def _log_is_marked_full(path: str) -> bool:
    """Return True when the log already carries its "log full" marker."""
    try:
        with open(path, encoding="utf-8") as handle:
            return any(
                json.loads(line or "{}").get("status") == LOG_FULL_MARKER
                for line in handle
                if line.strip().startswith("{")
            )
    except (OSError, ValueError):
        return False


def already_reported(entries: list, status: str, key: str) -> bool:
    """Return True when this session already reported *status* for *key*."""
    return any(entry.get("status") == status and entry.get("key") == key for entry in entries)


# ---------------------------------------------------------------------------
# Inline comments on a pending review
# ---------------------------------------------------------------------------

PENDING_COMMENT_TOOL = TOOL_PREFIX + "add_comment_to_pending_review"
REVIEW_WRITE_TOOL = TOOL_PREFIX + "pull_request_review_write"
PENDING_RECORDED = "pending-comment"
PENDING_CLEARED = "pending-cleared"

# A review carrying this many comments may have more on a page this checker
# did not fetch, and is reported as unverified rather than guessed at.
REVIEW_COMMENTS_PAGE_SIZE = 100


def _pull_request_key(tool_input: dict) -> str:
    """Return the session-log key of the pull request a review call writes to."""
    repo = _repo(tool_input)
    number = _require(tool_input.get("pullNumber"), "pull request number")
    return f"{repo}#{number}".lower()


def record_pending_comment(session_id: str, tool_name: str, tool_input: dict) -> None:
    """Record the text of an inline comment added to a pending review.

    GitHub stores nothing addressable for the comment until the review is
    submitted, so there is nothing to read back yet.  What a read-back needs
    is the text that was sent, which only the writer has, so it goes into the
    session log whole, and verify_pending_comments() compares it with the
    stored comment when this session submits the review.

    Raises:
        Unverifiable: when the text cannot be recorded, so it will never be
            compared and the gap has to be reported now.
    """
    entry = {
        "tool": tool_name,
        "status": PENDING_RECORDED,
        "key": _pull_request_key(tool_input),
        "path": str(tool_input.get("path") or ""),
        "body": tool_input["body"],
    }
    if not append_log(session_id, entry, keep_whole="body"):
        raise Unverifiable(
            "a comment on a pending review stores nothing fetchable until the review is "
            "submitted, and its text could not be recorded in the session log to be "
            "compared then"
        )


def pending_records(entries: list, key: str) -> list:
    """Return the comments recorded for the pending review on *key*, oldest first.

    Only the records after the last clearing marker count: see
    verify_pending_comments() for the calls that write one.
    """
    records = []
    for entry in entries:
        if entry.get("key") != key:
            continue
        if entry.get("status") == PENDING_CLEARED:
            records = []
        elif entry.get("status") == PENDING_RECORDED and isinstance(entry.get("body"), str):
            records.append(entry)
    return records


def pair_comments(records: list, stored: list) -> tuple[list, list]:
    """Pair each recorded text with the stored comment it became.

    A stored comment carries no reference to the call that wrote it, so a
    record is paired with an unpaired stored comment on the same path: one
    whose text matches first, then the earliest remaining.  Matching first
    keeps a retried or repeated comment from being paired with its neighbor.

    Returns:
        The (record, stored comment) pairs, and the records left unpaired.
    """
    remaining = sorted(
        (
            comment
            for comment in stored
            if isinstance(comment, dict) and isinstance(comment.get("body"), str)
        ),
        key=lambda comment: comment.get("id") or 0,
    )
    pairs = []
    for exact in (True, False):
        left = []
        for record in records:
            comment = next(
                (
                    comment
                    for comment in remaining
                    if comment.get("path") == record.get("path")
                    and (not exact or normalize(comment["body"]) == normalize(record["body"]))
                ),
                None,
            )
            if comment is None:
                left.append(record)
                continue
            remaining.remove(comment)
            pairs.append((record, comment))
        records = left
    return pairs, records


def verify_pending_comments(
    session_id: str, entries: list, tool_name: str, tool_input: dict
) -> tuple[int, str]:
    """Compare the inline comments recorded for a pending review with the review submitted.

    Each `pull_request_review_write` method ends the records made so far on
    its pull request, and writes a clearing marker that says so:

      - "submit_pending" submits the pending review they were added to, and
        compares them with the stored comments of the review just submitted.
      - "delete_pending" discards that review, and them with it.  Its
        comments never became public, so there is nothing to report.
      - "create" opens a new review, pending or submitted at once.  GitHub
        holds one pending review per user per pull request, so a create that
        succeeded had none to add to: any records left belong to a review
        submitted or deleted elsewhere, and none of them is in this one.
        They are reported as not compared, because they may have been posted
        with that review, and because the hook cannot tell a create GitHub
        refused, for a review still pending, from one it accepted.

    A record nothing ends would be compared with the next review submitted
    on the pull request, which does not carry it.  So the marker is written
    past the log's size limit, and when it cannot be written at all the
    records are not compared now either, rather than be compared again later.
    """
    method = tool_input.get("method")
    if method not in ("create", "submit_pending", "delete_pending"):
        return EXIT_CLEAN, ""
    try:
        key = _pull_request_key(tool_input)
    except Unverifiable:
        # No pull request to look records up by.  The GitHub MCP server
        # requires all three fields, so this is a call it refused, which
        # submitted nothing.
        return EXIT_CLEAN, ""
    records = pending_records(entries, key)
    cleared = append_log(
        session_id,
        {"tool": tool_name, "status": PENDING_CLEARED, "key": key},
        past_limit=True,
    )
    if not records or method == "delete_pending":
        return EXIT_CLEAN, ""
    repo = _repo(tool_input)
    number = str(tool_input["pullNumber"])
    if method == "create":
        return EXIT_FINDING, report_uncompared(
            session_id,
            tool_name,
            f"{key}:retired",
            records,
            f"sent to an earlier pending review on {repo}#{number} were retired by this create",
            "A create that succeeds had no pending review to add to, so the one carrying "
            "them was submitted or deleted outside this session: read back any of them that "
            "were posted. If that review is still pending, this create was refused instead: "
            "submit the review with submit_pending, and read its comments back yourself, "
            "since their records are gone.",
        )
    if not cleared:
        return report_unverified(
            session_id,
            entries,
            tool_name,
            f"{tool_name} inline comments",
            "the session log could not record that this review ended, so its "
            f"{len(records)} recorded inline comment(s) were not compared, rather than "
            "be compared again with a later review",
        )

    try:
        review = _newest_submitted_review(fetch_stored(_reviews_url(repo, number)))
        review_id = _require(review.get("id"), "review id")
        stored = fetch_stored(
            f"{API_ROOT}/repos/{repo}/pulls/{number}/reviews/{review_id}/comments"
            f"?per_page={REVIEW_COMMENTS_PAGE_SIZE}"
        )
        if not isinstance(stored, list):
            raise Unverifiable("the review's comments did not come back as a list")
        if len(stored) >= REVIEW_COMMENTS_PAGE_SIZE:
            raise Unverifiable(
                f"the review has at least {REVIEW_COMMENTS_PAGE_SIZE} comments, so some "
                "may be on a page this checker did not fetch"
            )
    except Unverifiable as exc:
        return report_unverified(
            session_id,
            entries,
            tool_name,
            f"{tool_name} inline comments",
            f"{exc}, so the {len(records)} inline comment(s) sent to the pending review "
            "were not compared",
        )

    pairs, unpaired = pair_comments(records, stored)
    reports = []
    for record, comment in pairs:
        target = Target(
            f"{API_ROOT}/repos/{repo}/pulls/comments/{comment.get('id')}",
            f"inline comment {comment.get('id')} on {record.get('path')} in the review "
            f"just submitted on pull request {repo}#{number}",
        )
        regions, omitted = diff_regions(normalize(record["body"]), normalize(comment["body"]))
        if not regions:
            append_log(
                session_id,
                {"tool": tool_name, "status": "clean", "key": target.api_url, "fields": ["body"]},
            )
            continue
        reports.append(
            report_finding(
                session_id,
                entries,
                tool_name,
                target,
                {"body": (regions, omitted)},
                comment,
                {"compared": ["body"], "uncompared": []},
            )
        )
    if unpaired:
        reports.append(
            report_uncompared(
                session_id,
                tool_name,
                f"{key}:unpaired",
                unpaired,
                f"sent to the pending review on {repo}#{number} have no stored comment on "
                "the same path in the review just submitted",
                "Read the submitted review yourself. A comment it does not carry may never "
                "have been posted, or may have gone out with an earlier review submitted "
                "outside this session.",
            )
        )
    return (EXIT_FINDING if reports else EXIT_CLEAN), "\n".join(reports)


def report_uncompared(
    session_id: str, tool_name: str, key: str, records: list, what: str, advice: str
) -> str:
    """Log recorded inline comments that were not compared, and return their report.

    Args:
        what: Which comments these are and why they were not compared, read
            after "N inline comment(s)".
        advice: What the agent should do about it.
    """
    paths = sorted({str(record.get("path")) for record in records})
    append_log(
        session_id,
        {"tool": tool_name, "status": "unverified", "key": key, "paths": paths},
    )
    return (
        f"GitHub write NOT verified: {len(records)} inline comment(s) {what} "
        f"({', '.join(paths)}), so they were not compared with anything.\n  {advice}"
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def report_unverified(
    session_id: str, entries: list, tool_name: str, key: str, reason: object
) -> tuple[int, str]:
    """Report, once per session for *key*, that text was written and not read back."""
    # Once per session per key: the point is that the gap is visible, not that
    # it is repeated on every call.
    if already_reported(entries, "unverified", key):
        append_log(session_id, {"tool": tool_name, "status": "unverified-repeat", "key": key})
        return EXIT_CLEAN, ""
    append_log(session_id, {"tool": tool_name, "status": "unverified", "key": key})
    return EXIT_FINDING, (
        f"GitHub write NOT verified: {tool_name} wrote text and the stored text could "
        f"not be read back, because {reason}.\n"
        "  This is not a clean result. Text posted by an agent is sometimes altered in "
        "storage, silently (issue #909), and this write was not checked. Read it back "
        "yourself if it carries an at-sign mention, an angle-bracket construct, or "
        "anything a reader would act on.\n"
        f"  Reported once per session for {key}."
    )


def report_finding(
    session_id: str,
    entries: list,
    tool_name: str,
    target: Target,
    deltas: dict,
    stored: dict,
    log_fields: dict,
) -> str:
    """Log a stored text that differs from what was sent, and return its report."""
    classes = sorted(
        {region.classification for regions, _ in deltas.values() for region in regions}
    )
    key = target.api_url + "|" + ",".join(classes)
    repeated = already_reported(entries, "finding", key)
    append_log(
        session_id,
        {
            "tool": tool_name,
            "status": "finding",
            "key": key,
            "url": target.api_url,
            "classes": classes,
            **log_fields,
        },
    )
    html_url = stored.get("html_url") if isinstance(stored.get("html_url"), str) else ""
    return build_report(tool_name, target, deltas, repeated, html_url)


def check(payload: dict) -> tuple[int, str]:
    """Run the check for one hook payload.  Returns (exit code, message)."""
    tool_name = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input")
    session_id = payload.get("session_id") or ""

    # Only these calls read the session log, which holds whole comment texts.
    text_write = is_text_write(tool_name, tool_input)
    if not isinstance(tool_input, dict) or not (text_write or tool_name == REVIEW_WRITE_TOOL):
        return EXIT_CLEAN, ""

    entries = read_log(session_id)
    results = []
    if text_write:
        if tool_name == PENDING_COMMENT_TOOL and "body" in sent_texts(tool_input):
            try:
                record_pending_comment(session_id, tool_name, tool_input)
            except Unverifiable as exc:
                return report_unverified(session_id, entries, tool_name, tool_name, exc)
            return EXIT_CLEAN, ""
        results.append(check_text_write(payload, entries))
    # A review call ends the pending review's records whether or not it carries
    # text of its own, and a submit compares them.
    if tool_name == REVIEW_WRITE_TOOL:
        results.append(verify_pending_comments(session_id, entries, tool_name, tool_input))

    status = max((status for status, _ in results), default=EXIT_CLEAN)
    return status, "\n".join(message for _, message in results if message)


def check_text_write(payload: dict, entries: list) -> tuple[int, str]:
    """Read back the text one call wrote and compare it with what was sent."""
    tool_name = payload["tool_name"]
    tool_input = payload["tool_input"]
    session_id = payload.get("session_id") or ""
    texts = sent_texts(tool_input)

    try:
        target = locate(tool_name, tool_input, payload.get("tool_response"))
        stored = target.stored_object(fetch_stored(target.api_url))
    except Unverifiable as exc:
        return report_unverified(session_id, entries, tool_name, tool_name, exc)

    deltas = {}
    compared = []
    missing = []
    for field, sent in texts.items():
        value = stored.get(field)
        if not isinstance(value, str):
            missing.append(field)
            continue
        compared.append(field)
        regions, omitted = diff_regions(normalize(sent), normalize(value))
        if regions:
            deltas[field] = (regions, omitted)

    # A field the stored object does not carry was not compared, whether or not
    # the other fields were.  Reporting the call clean because the fields that
    # could be compared matched is the false-assurance shape this checker
    # exists to prevent, and it would put the uncompared field in the log as
    # one that was checked.
    uncompared = ""
    if missing:
        uncompared = (
            f"  NOT compared: {tool_name} sent {', '.join(sorted(missing))}, and the object "
            f"at {target.api_url} carries no such field."
        )

    if deltas:
        report = report_finding(
            session_id,
            entries,
            tool_name,
            target,
            deltas,
            stored,
            {"compared": sorted(compared), "uncompared": sorted(missing)},
        )
        return EXIT_FINDING, report + ("\n" + uncompared if uncompared else "")

    if missing:
        key = f"{tool_name}:fields:{','.join(sorted(missing))}"
        already = already_reported(entries, "unverified", key)
        append_log(
            session_id,
            {
                "tool": tool_name,
                "status": "unverified-repeat" if already else "unverified",
                "key": key,
                "compared": sorted(compared),
                "uncompared": sorted(missing),
            },
        )
        if already:
            return EXIT_CLEAN, ""
        matched = (
            f" The field(s) that could be compared ({', '.join(sorted(compared))}) matched, "
            "which says nothing about the one(s) that could not."
            if compared
            else ""
        )
        return EXIT_FINDING, (
            f"GitHub write NOT verified:\n{uncompared}\n"
            f" So that text was not compared with anything.{matched}\n"
            f"  Reported once per session for {tool_name} and these field(s)."
        )

    append_log(
        session_id,
        {"tool": tool_name, "status": "clean", "key": target.api_url, "fields": sorted(compared)},
    )
    return EXIT_CLEAN, ""


def main(argv: list[str] | None = None) -> int:
    del argv  # The payload arrives on stdin; there are no arguments.
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError as exc:
        print(f"verify_github_write: unreadable hook payload: {exc}", file=sys.stderr)
        return EXIT_INTERNAL_ERROR
    if not isinstance(payload, dict):
        print("verify_github_write: hook payload was not an object", file=sys.stderr)
        return EXIT_INTERNAL_ERROR

    try:
        status, message = check(payload)
    except Exception as exc:  # noqa: BLE001
        # A fault in the checker is the wrapper's business, not the model's:
        # exit 1 and let it print a warning rather than spending context on a
        # traceback the agent cannot act on.
        print(f"verify_github_write: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_INTERNAL_ERROR

    if message:
        print(message, file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
