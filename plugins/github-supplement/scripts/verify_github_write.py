#!/usr/bin/env python3
"""verify_github_write.py: Read back a GitHub write and diff it against what was sent.

Text an agent posts to GitHub is sometimes different once it is stored, and
nothing reports the difference (issue #909).  Four alteration behaviors are
known and no two share a profile: middle dots injected into at-sign mentions,
angle-bracket constructs removed, an attribution footer appended that was never
sent, and back-ticks inserted where a Markdown link's label is shaped like an
owner/repo pair (issue #962) or its URL is long.  The construct separates all
four, and the write path separates some; direction separates only the first
three, since the fourth adds as the footer does.  No pattern rule generalizes
across them.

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
    write is real but unreachable (an unrecognized tool, a pending review
    the read cannot see, an API error, a missing token).

The last one is the point of the whole exercise.  False assurance is the
expensive failure here: every path where the check cannot run has to say so,
because a checker that silently never runs converts absence of warnings into
false assurance.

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
                   verify", never as "no alteration found".  In a Claude Code
                   cloud session (CLAUDE_CODE_REMOTE is "true" and HTTPS_PROXY
                   or https_proxy is set) the session's proxy supplies the
                   credential instead on calls for the session's
                   repositories, with or without a token.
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
import urllib.parse
import urllib.request

API_ROOT = "https://api.github.com"


# The three helpers below, and BYLINE_RE and strip_bylines() after them, are
# copies of code in aunger/vcs-automation's shared/ (github_headers.py,
# https_only.py and session_bylines.py).  The plugin imports nothing from
# outside it.  tests/test_helper_copies.py checks the three
# helpers against bin/_gh_rest.py's copies.  vcs-automation's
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


def _reviews_url(repo: str, number: str) -> str:
    """Return the API URL of a pull request's reviews, without a query."""
    return f"{API_ROOT}/repos/{repo}/pulls/{number}/reviews"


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


def _locate_review_write(tool_input: dict, response: dict) -> Target:
    """Locate a review body, pending or just submitted.

    `pull_request_review_write` with method "create" and no `event` opens a
    *pending* review, whose body is read back through the pending-review
    lookup, since GitHub serves a pending review to its author before it is
    submitted (this repository's issue #17).  With an `event`, the same method submits
    immediately, as "submit_pending" does, and the body is read back from the
    newest submitted review.
    """
    # A submitted review's result carries no identifier at all, so neither
    # path relies on the result.
    del response
    method = tool_input.get("method")
    if method not in ("create", "submit_pending"):
        raise Unverifiable(
            "this checker reads back a review body written with method 'create' or "
            f"'submit_pending', not '{method}'"
        )
    repo = _repo(tool_input)
    number = _require(tool_input.get("pullNumber"), "pull request number")
    if method == "create" and not tool_input.get("event"):
        review_url, review = _find_pending_review(repo, number)
        return Target(review_url, f"pending review {review['id']} on pull request {repo}#{number}")
    return Target(
        f"{_reviews_url(repo, number)}?per_page={REVIEWS_PAGE_SIZE}",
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


def _pending_review(fetched: object) -> dict:
    """Return the pending review in a reviews listing.

    GitHub lists a pending review only to its author, and holds at most one per
    author per pull request.  So a listing that shows none was most likely read
    as someone else, and that is said rather than guessed around.

    Raises:
        Unverifiable: when the listing cannot be trusted to contain it.
    """
    if not isinstance(fetched, list):
        raise Unverifiable("the reviews listing did not come back as a list")
    pending = [
        review
        for review in fetched
        if isinstance(review, dict) and review.get("state") == "PENDING" and review.get("id")
    ]
    if pending:
        return max(pending, key=lambda review: review["id"])
    if len(fetched) >= REVIEWS_PAGE_SIZE:
        raise Unverifiable(
            f"this pull request has at least {REVIEWS_PAGE_SIZE} reviews, so the pending one "
            "may be on a page this checker did not fetch"
        )
    if session_proxy_present():
        reader = "as the account of the credential the Claude Code session's proxy supplied"
    else:
        reader = "as GITHUB_TOKEN's account, or unauthenticated when it is unset"
    raise Unverifiable(
        "the pull request's reviews listing shows no pending review.  GitHub shows a pending "
        f"review only to its author, so this read ({reader}) may not have been made as the "
        "account the GitHub MCP server wrote as"
    )


def _find_pending_review(repo: str, number: str) -> tuple[str, dict]:
    """Read a pull request's reviews listing and return its pending review.

    A call that writes to a pending review names no review id, so the review
    is found by reading the listing.  Returns the review's API URL, without a
    query, and the review as listed.

    Raises:
        Unverifiable: as _pending_review() does, or when the read fails.
    """
    reviews_url = _reviews_url(repo, number)
    review = _pending_review(fetch_stored(f"{reviews_url}?per_page={REVIEWS_PAGE_SIZE}"))
    return f"{reviews_url}/{review['id']}", review


# Where an inline comment is anchored: the tool's input field, and the field
# of the stored REST comment that holds the same thing.
ANCHOR_FIELDS = (
    ("path", "path"),
    ("line", "line"),
    ("side", "side"),
    ("startLine", "start_line"),
    ("startSide", "start_side"),
)

# The least share of text a stored comment must have in common with the sent
# text to be compared with it when the two are not equal.  Every alteration
# characterized so far changes a few characters or one construct, which
# leaves most of the text in place; two different comments usually share far
# less.
MIN_SHARED_FRACTION = 0.5


def _shared_fraction(sent: str, stored: str) -> float:
    """Return the share of the two texts that is common to both, from 0 to 1.

    It is difflib's ratio in effect, computed on the differing middles only, as
    diff_regions() does, so that a long body costs no more than its damage.
    Middles too long to diff finely count as sharing nothing.
    """
    total = len(sent) + len(stored)
    if not total:
        return 1.0
    _, sent_middle, stored_middle = _trim_common(sent, stored)
    common = len(sent) - len(sent_middle)
    if sent_middle and max(len(sent_middle), len(stored_middle)) <= MAX_FINE_DIFF_CHARS:
        matcher = difflib.SequenceMatcher(None, sent_middle, stored_middle, autojunk=False)
        common += sum(block.size for block in matcher.get_matching_blocks())
    return 2 * common / total


def _on_anchor(comment: dict, tool_input: dict) -> bool:
    """Return True unless *comment* is anchored somewhere the call did not write to.

    A field missing on either side is not compared, so a stored comment that
    leaves a field out, as a comment on a whole file has no line, is still
    considered.
    """
    for input_field, stored_field in ANCHOR_FIELDS:
        sent, stored = tool_input.get(input_field), comment.get(stored_field)
        if sent is not None and stored is not None and str(sent) != str(stored):
            return False
    return True


def _comment_just_added(tool_input: dict, sent: str):
    """Return a function that picks the comment just added out of a review's comments.

    The call names no comment id, and a stored comment carries no reference
    to the call that wrote it, so the comment is picked by where it is
    anchored and what it holds.  A comment on the same anchor whose text
    matches is the one, and the call is clean.  Otherwise the comment on that
    anchor most like the sent text is compared with it, provided they share
    at least MIN_SHARED_FRACTION of their text.

    That floor is what keeps another comment from being reported as this one
    altered.  The comment just added can be missing from the listing while
    others on its anchor are present: a listing that lags answers 200 without
    the new entry, and a read made as another account finds that account's
    own pending review.  Either way no comment sharing most of the sent text
    is found, and the call is reported as not verified.
    """
    path = tool_input.get("path")

    def select(fetched: object) -> dict:
        if not isinstance(fetched, list):
            raise Unverifiable("the pending review's comments did not come back as a list")
        candidates = [
            comment
            for comment in fetched
            if isinstance(comment, dict)
            and isinstance(comment.get("body"), str)
            and _on_anchor(comment, tool_input)
        ]
        wanted = normalize(sent)
        for comment in candidates:
            if normalize(comment["body"]) == wanted:
                return comment
        if len(fetched) >= REVIEWS_PAGE_SIZE:
            raise Unverifiable(
                f"the pending review has at least {REVIEWS_PAGE_SIZE} comments, so the one "
                "just added may be on a page this checker did not fetch"
            )
        scored = [
            (_shared_fraction(wanted, normalize(comment["body"])), comment.get("id") or 0, comment)
            for comment in candidates
        ]
        best = max(scored, key=lambda entry: entry[:2], default=None)
        if best is None or best[0] < MIN_SHARED_FRACTION:
            raise Unverifiable(
                f"no comment on {path} where the call anchored it, in the pending review read, "
                "matches the text sent or shares most of it.  The comment may not be listed "
                "yet, or that pending review may not be the one written to"
            )
        return best[2]

    return select


def _locate_pending_review_comment(tool_input: dict, response: dict) -> Target:
    """Locate a comment just added to the caller's pending review.

    A pending review is readable before it is submitted, but only by its
    author, and only through the review: the pull request's comments listing
    omits its comments and fetching one by id answers 404.  The call names no
    review id, so the review is found through _find_pending_review().
    """
    del response
    repo = _repo(tool_input)
    number = _require(tool_input.get("pullNumber"), "pull request number")
    path = _require(tool_input.get("path"), "file path")
    review_url, review = _find_pending_review(repo, number)
    return Target(
        f"{review_url}/comments?per_page={REVIEWS_PAGE_SIZE}",
        f"a comment on {path} in pending review {review['id']} on pull request {repo}#{number}",
        _comment_just_added(tool_input, _require(tool_input.get("body"), "comment text")),
    )


# Tool name (without the mcp__github__ prefix) to the function that says where
# the stored object lives.  A tool that carries text and is not in this table
# is reported as an unverified write rather than skipped silently.
LOCATORS = {
    "issue_write": _locate_issue_write,
    "add_issue_comment": _locate_issue_comment,
    "update_issue_comment": _locate_issue_comment_update,
    "create_pull_request": _locate_create_pull_request,
    "update_pull_request": _locate_update_pull_request,
    "pull_request_review_write": _locate_review_write,
    "add_reply_to_pull_request_comment": _locate_review_comment_reply,
    "add_comment_to_pending_review": _locate_pending_review_comment,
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


# The three functions below are copies of bin/_gh_rest.py's, which
# tests/test_helper_copies.py checks them against.


def session_proxy_present() -> bool:
    """Whether this runs in a Claude Code cloud session, behind the session's proxy.

    That proxy supplies its own credential on api.github.com calls for the
    session's repositories, so there GITHUB_TOKEN is optional and is not what
    GitHub judged a refused call by.
    """
    return os.environ.get("CLAUDE_CODE_REMOTE") == "true" and bool(
        os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    )


def refused_by_session_proxy(payload: object) -> bool:
    """Whether an error body is the session proxy's own refusal rather than GitHub's."""
    url = payload.get("documentation_url") if isinstance(payload, dict) else None
    return isinstance(url, str) and urllib.parse.urlsplit(url).hostname == "docs.anthropic.com"


def session_refusal(payload: object) -> str:
    """Say who refused a 401 or 403 that the session's proxy carried, and what helps."""
    if refused_by_session_proxy(payload):
        return (
            "the Claude Code session's proxy refused the request, so no change to "
            "GITHUB_TOKEN helps"
        )
    return (
        "GitHub refused the request with the credential the Claude Code session's proxy "
        "supplied, not GITHUB_TOKEN; see the github-supplement:github-api-in-session skill"
    )


def _error_payload(exc: urllib.error.HTTPError) -> object:
    """Return an error response's decoded body, or None when it is not JSON."""
    try:
        return json.loads(exc.read().decode("utf-8"))
    except Exception:
        return None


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
        if session_proxy_present():
            # The proxy supplied the credential, token or not.
            if exc.code in (401, 403):
                suffix = f" ({session_refusal(_error_payload(exc))})"
        elif not os.environ.get("GITHUB_TOKEN", ""):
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
        "code-styled label or replace it with its own source. Two triggers have been "
        "seen. One is a long URL: as of 2027-01-01, links of 148 characters and more sent "
        "through gh api have been stored with back-ticks around the URL, which breaks the "
        "link, and shorter ones have not. That limit is inferred, not documented, and "
        "whether the MCP path has it is not known. Shorten a commit SHA in the URL to 7 "
        "characters; if that is not enough, drop the line anchor and name the line in the "
        "text, or tell the user. Do not encode, split or redirect the URL to get it under "
        "the limit, which may be deliberate. The other trigger is a Markdown link whose "
        "label is shaped like an owner/repo pair. On PR #958 two such links came back with "
        "back-ticks inserted while the four "
        "links in the same body whose labels held no slash stored intact, on the REST path "
        "and on the MCP path alike, so changing write path will not avoid it. Whether a "
        "retry fares better is not known: this behavior has never been probed for "
        "constancy, and every post that carried the construct on #958 was altered. Keep "
        "the link. A citation that no longer resolves is a worse artifact than one whose "
        "label renders oddly, so do not fall back to plain text: edit the stored object, "
        "keep the target, and if it was the label that triggered this, move the label out "
        "of that shape."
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


def append_log(session_id: str, entry: dict) -> None:
    """Append one line to the session log, capping the entry rather than the line.

    This is what makes "did the check actually run" answerable, which matters
    more here than usual: a checker that silently never runs converts absence
    of warnings into false assurance.  So the two caps here are written to
    lose detail rather than to lose entries.  Truncating the JSON text would
    produce a line that cannot be parsed, and an unparseable line is an entry
    that vanishes; long values are shortened instead.  A log that has reached
    its size limit says so once, rather than going quiet.
    """
    path = log_path(session_id)
    capped = {
        key: (value[:MAX_LOG_VALUE_CHARS] if isinstance(value, str) else value)
        for key, value in entry.items()
    }
    try:
        if os.path.exists(path) and os.path.getsize(path) > MAX_LOG_BYTES:
            if _log_is_marked_full(path):
                return
            capped = {"status": LOG_FULL_MARKER, "key": LOG_FULL_MARKER}
        line = json.dumps(capped, ensure_ascii=True)[:MAX_LOG_LINE_CHARS]
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        return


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
# Entry point
# ---------------------------------------------------------------------------


def check(payload: dict) -> tuple[int, str]:
    """Run the check for one hook payload.  Returns (exit code, message)."""
    tool_name = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input")
    session_id = payload.get("session_id") or ""

    if not is_text_write(tool_name, tool_input):
        return EXIT_CLEAN, ""

    entries = read_log(session_id)
    texts = sent_texts(tool_input)

    try:
        target = locate(tool_name, tool_input, payload.get("tool_response"))
        stored = target.stored_object(fetch_stored(target.api_url))
    except Unverifiable as exc:
        # Once per session per tool: the point is that the gap is visible, not
        # that it is repeated on every call.
        if already_reported(entries, "unverified", tool_name):
            append_log(
                session_id, {"tool": tool_name, "status": "unverified-repeat", "key": tool_name}
            )
            return EXIT_CLEAN, ""
        append_log(session_id, {"tool": tool_name, "status": "unverified", "key": tool_name})
        return EXIT_FINDING, (
            f"GitHub write NOT verified: {tool_name} wrote text and the stored text could "
            f"not be read back, because {exc}.\n"
            "  This is not a clean result. Text posted by an agent is sometimes altered in "
            "storage, silently (issue #909), and this write was not checked. Read it back "
            "yourself if it carries an at-sign mention, an angle-bracket construct, or "
            "anything a reader would act on.\n"
            f"  Reported once per session for {tool_name}."
        )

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
                "compared": sorted(compared),
                "uncompared": sorted(missing),
            },
        )
        html_url = stored.get("html_url") if isinstance(stored.get("html_url"), str) else ""
        report = build_report(tool_name, target, deltas, repeated, html_url)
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
