"""_gh_rest.py: the code github-supplement's helpers share.

`gh_issue_link.py`, `gh_label.py` and `gh_comment.py` import this module from
the directory they sit in, which each puts on `sys.path` itself, so the import
works however the script is run: by bare name from `PATH`, by path, or under
PYTHONSAFEPATH, `-P` or `-I`. The module is
not executable, so it is not a command.

It holds the REST plumbing (`api`, with its one retry, its refusal of
redirects, and its reading of a Claude Code session's proxy), the issue and
comment reference parsers, the lookup of the `origin` remote that a bare
reference resolves against, and the builder of the `--NAME` / `--no-NAME` flag
pairs the link and label helpers share. A module inside the plugin keeps the
rule that no script imports from outside its plugin.

Standard library only.
"""

import argparse
import dataclasses
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_ROOT = "https://api.github.com"


def github_headers(token: str) -> dict[str, str]:
    """Return the standard header set for an authenticated GitHub REST API call."""
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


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
    """Whether an error body is the session proxy's own refusal rather than GitHub's.

    The proxy answers some paths itself, before GitHub sees them, with a
    `documentation_url` on docs.anthropic.com instead of docs.github.com.
    """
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


def _after_https_scheme(url: str) -> str:
    """Return *url* without its `https://` prefix, refusing any other scheme.

    `urllib.request` opens `file:` and `ftp:` URLs as readily as `https:` ones,
    and the URLs here are built from caller arguments and API responses. The
    literal `"https://"` that `https_request` prepends is what ruff's S310
    recognizes as safe. The check is a copy of aunger/vcs-automation's, so that
    nothing is imported from outside the plugin.
    """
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
    """Return a `Request` for *url*, or raise ValueError if it is not https."""
    return urllib.request.Request(
        f"https://{_after_https_scheme(url)}", data=data, headers=headers or {}, method=method
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects rather than follow them.

    GitHub redirects a renamed owner or repository. urllib follows that by
    rewriting a redirected POST into a GET, which would return the membership
    list and let a write report success having written nothing.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)

REQUEST_TIMEOUT_SECONDS = 15

# A 5xx or a rate limit is worth one retry; a 4xx is a decision and
# is reported as-is. Only idempotent methods retry: a POST that reached GitHub
# and lost its response would be refused as a duplicate on the second attempt,
# reporting a link that was in fact created as a failure.
RETRY_DELAY_SECONDS = 2.0
# The one retry is worth taking only if it is soon. A wait longer than this is
# declined rather than slept through: sleeping minutes would hang the script,
# and waking early would land inside the same refusal.
MAX_RETRY_DELAY_SECONDS = 60.0
RETRYABLE_STATUSES = (429, 500, 502, 503, 504)
IDEMPOTENT_METHODS = ("GET", "DELETE")

EXIT_OK = 0
EXIT_FAILED = 1


# ---------------------------------------------------------------------------
# Issue and comment references
# ---------------------------------------------------------------------------


# `owner/repo#123`, `#123`, `123`, or a github.com issue/PR URL. The host is
# pinned because API_ROOT is: a GitLab or Enterprise URL parsed as a bare
# owner/repo would be looked up on github.com, against a different issue.
# The end is anchored, so `.../issues/5#event-1`, `.../issues/5?q` and
# `.../issues/5/` are refused rather than read as #5; the one suffix allowed is
# a conversation comment's `#issuecomment-NNN`, which only gh_comment.py takes.
#
# An owner or repository is limited to the characters GitHub allows in one
# (ASCII letters, digits, `-`, `_` and `.`), and is never `.` or `..`. Each is
# pasted into the REST path, where a `?` would start a query, a `#` a
# fragment, and a dot segment would climb the path: any of them would send
# the request to `/repos/{owner}/{repo}` itself, whose DELETE deletes the
# repository.
_NAME = r"(?!\.\.?(?:[/#]|$))[A-Za-z0-9_.-]+"
_REF_URL = re.compile(
    rf"^https?://(?i:(?:www\.)?github\.com)/(?P<owner>{_NAME})/(?P<repo>{_NAME})"
    r"/(?:issues|pull)/(?P<number>\d+)(?:#issuecomment-(?P<comment>\d+))?$"
)
_REF_QUALIFIED = re.compile(rf"^(?P<owner>{_NAME})/(?P<repo>{_NAME})#(?P<number>\d+)$")
_REF_BARE = re.compile(r"^#?(?P<number>\d+)$")
_COMMENT_BARE = re.compile(r"^(?P<comment>\d+)$")
# A pull request review comment, the kind anchored to a line of the diff. It
# lives under /pulls/comments/{id}, not /issues/comments/{id}, and no helper
# here handles it.
_REVIEW_COMMENT = re.compile(r"#discussion_r\d+$|/files#r\d+$|/pulls/comments/\d+")


def _default_repo(ref: str, default_owner: str | None, default_repo: str | None) -> tuple[str, str]:
    """The repository a bare reference names: the one given, or else `origin`'s."""
    if default_owner and default_repo:
        return default_owner, default_repo
    try:
        return origin_repo()
    except ValueError as error:
        raise ValueError(
            f"{ref!r} names no repository, and {error}; name it in full, as owner/repo#N "
            "or a github.com URL"
        ) from None


def parse_ref(
    ref: str, default_owner: str | None = None, default_repo: str | None = None
) -> tuple[str, str, int]:
    """Resolve a user-written issue reference to (owner, repo, number).

    A bare number inherits the default repository, which is what makes the
    common same-repo call short. With no default given, it is the repository
    the current directory's `origin` remote names.
    """
    ref = ref.strip()
    match = _REF_URL.match(ref)
    if match and match["comment"]:
        raise ValueError(
            f"{ref!r} is a comment's URL, not an issue's; drop its #issuecomment-... suffix"
        )
    if not match:
        match = _REF_QUALIFIED.match(ref)
    if match:
        return match["owner"], match["repo"], int(match["number"])
    match = _REF_BARE.match(ref)
    if match:
        return (*_default_repo(ref, default_owner, default_repo), int(match["number"]))
    raise ValueError(
        f"cannot parse issue reference {ref!r}; expected 123, #123, owner/repo#123, or an issue URL"
    )


def parse_comment_ref(ref: str) -> tuple[str, str, int]:
    """Resolve a user-written issue comment reference to (owner, repo, comment id).

    A comment is named by its id, which means a comment in the repository the
    `origin` remote names, or by its URL, which ends `#issuecomment-NNN` on an
    issue or pull request.
    """
    ref = ref.strip()
    if _REVIEW_COMMENT.search(ref):
        raise ValueError(
            f"{ref!r} is a pull request review comment, anchored to a line of the diff; "
            "only issue and pull request conversation comments are handled here"
        )
    match = _REF_URL.match(ref)
    if match and match["comment"]:
        return match["owner"], match["repo"], int(match["comment"])
    if match:
        raise ValueError(
            f"{ref!r} is an issue's URL, not a comment's; a comment's URL ends #issuecomment-NNN"
        )
    match = _COMMENT_BARE.match(ref)
    if match:
        return (*_default_repo(ref, None, None), int(match["comment"]))
    raise ValueError(
        f"cannot parse comment reference {ref!r}; expected a comment id or a comment's URL "
        "(ending #issuecomment-NNN)"
    )


# The forms an `origin` on github.com takes. The last is a Claude Code cloud
# session's git proxy, on the loopback interface, whose path ends
# /git/OWNER/REPO. Any other remote is refused rather than guessed at: a
# guessed repository can be the wrong one, and a write there reports success.
# git keeps a remote as typed, so the host may be in any case, carry a port
# (GitHub serves ssh on ssh.github.com:443 too), and the path a trailing `/`.
_REMOTE_TAIL = rf"(?P<owner>{_NAME})/(?P<repo>{_NAME}?)(?:\.git)?/?$"
_GITHUB_HOST = r"(?i:github\.com)(?::\d+)?"
_REMOTE_URLS = (
    re.compile(r"^https://(?:[^@/\s]+@)?" + _GITHUB_HOST + "/" + _REMOTE_TAIL),
    re.compile(r"^[A-Za-z0-9_.-]+@(?i:github\.com):" + _REMOTE_TAIL),
    re.compile(
        r"^ssh://[A-Za-z0-9_.-]+@(?i:(?:ssh\.)?github\.com)(?::\d+)?/" + _REMOTE_TAIL
    ),
    re.compile(
        r"^https?://(?:[^@/\s]+@)?(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?"
        r"(?:/[^\s]*)?/git/" + _REMOTE_TAIL
    ),
)
GIT_TIMEOUT_SECONDS = 15


def repo_from_remote_url(url: str) -> tuple[str, str] | None:
    """The (owner, repo) a github.com remote URL names, or None for any other URL."""
    for pattern in _REMOTE_URLS:
        match = pattern.match(url.strip())
        if match:
            # `_NAME`'s lookahead cannot see a dot segment that a `.git`
            # suffix follows (`o/..git`), so the stripped names are checked.
            if {match["owner"], match["repo"]} & {".", ".."}:
                return None
            return match["owner"], match["repo"]
    return None


def _without_credentials(url: str) -> str:
    """`url` with any `user:password@` removed, so that a refusal can quote it.

    A remote URL can carry a token, and the refusal lands on stderr, which an
    agent's transcript keeps.
    """
    parts = urllib.parse.urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def origin_repo(cwd: str | None = None) -> tuple[str, str]:
    """The (owner, repo) of the `origin` remote of the repository at `cwd`.

    Only `origin` is read, never another remote: in a fork's checkout that is
    the fork, so an issue upstream has to be named in full. Raises ValueError,
    saying why, when there is no such remote or it is not on github.com.
    """
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"git could not be run to read the origin remote ({error})") from None
    url = result.stdout.strip()
    if result.returncode != 0:
        # git's own reason, such as no origin remote, no repository, or a
        # checkout it refuses as owned by another user, with its fix.
        reasons = [line.strip() for line in result.stderr.splitlines() if line.strip()]
        reason = reasons[0] if reasons else f"git exited {result.returncode}"
        raise ValueError(f"git could not read the origin remote ({reason})")
    if not url:
        raise ValueError("the origin remote has no URL")
    found = repo_from_remote_url(url)
    if found is None:
        raise ValueError(
            f"the origin remote, {_without_credentials(url)}, is not a github.com repository"
        )
    return found


# ---------------------------------------------------------------------------
# REST plumbing
# ---------------------------------------------------------------------------


class ApiError(Exception):
    """A GitHub response that the caller has to report rather than absorb."""

    def __init__(self, status: int, message: str, payload: object = None):
        super().__init__(message)
        self.status = status
        self.message = message
        # The parsed error body, when there was one, so a caller can tell the
        # session proxy's refusal from GitHub's.
        self.payload = payload


def _header(headers: object, name: str) -> str | None:
    """One response header, or None. A hand-built error may carry no mapping at all."""
    return headers.get(name) if hasattr(headers, "get") else None


def _quota_spent(headers: object) -> bool:
    """Whether GitHub says the quota is gone, which is what makes its reset a wait."""
    return _header(headers, "X-RateLimit-Remaining") == "0"


def _rate_limited(status: int, headers: object, payload: object, raw: str) -> bool:
    """Whether a refusal is GitHub's rate limit, which decides both the retry and the wording.

    GitHub answers 429, or 403 for either kind of limit: a spent quota says so
    in its headers, and a secondary limit, which leaves the quota alone, only
    in its message. A refusal by a session's proxy is not GitHub's limit,
    whatever its message says.
    """
    if status not in (403, 429) or refused_by_session_proxy(payload):
        return False
    return status == 429 or _quota_spent(headers) or "rate limit" in raw.lower()


def _retry_delay(headers: object) -> float | None:
    """How long to wait before the one retry, or None to report instead.

    GitHub says when to retry with `Retry-After` (delta seconds) on a 429 or a
    secondary limit, and with `X-RateLimit-Reset` (a Unix timestamp) on a
    primary one. A wait past the cap is not worth taking, since the retry would
    be refused again; the caller is told instead.

    `X-RateLimit-Reset` rides on every response, not only a refused one, and it
    sits as much as an hour out. Reading it on a 500 would decline the one
    retry a 5xx exists to get, so it counts only once the quota is spent.
    """
    candidates = [(_header(headers, "Retry-After"), False)]
    if _quota_spent(headers):
        candidates.append((_header(headers, "X-RateLimit-Reset"), True))
    for value, is_timestamp in candidates:
        try:
            seconds = float(value) - (time.time() if is_timestamp else 0.0)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if seconds > MAX_RETRY_DELAY_SECONDS:
            return None
        return max(RETRY_DELAY_SECONDS, seconds)
    return RETRY_DELAY_SECONDS


def _describe_failure(
    status: int,
    payload: object,
    raw: str,
    fallback: str = "",
    rate_limited: bool = False,
    forbidden_hint: str = "",
    missing_hint: str = "",
) -> str:
    """Turn an error response into one line that says what to do about it.

    `fallback` names the failure when the response carried no body to quote;
    without one the line would render the bare `HTTP {status}` default and read
    as "HTTP 404: HTTP 404".

    `forbidden_hint` is the caller's likelier cause for GitHub's 403 "Resource
    not accessible by integration" (or "... by personal access token", for a
    fine-grained token), which GitHub also answers for causes that
    are not a permission: a DELETE of a blocking link or sub-issue that is not
    there, or a related link to another owner's issue. Only the caller knows
    which request it made, so with no hint the 403 is a refused permission.

    `missing_hint` is what a 404 means for the caller's request, such as that
    nothing was written.

    `rate_limited` is `_rate_limited`'s verdict, the one api() also retries
    on: such a refusal is explained as a wait rather than as a missing
    permission.
    """
    message = ""
    if isinstance(payload, dict):
        message = str(payload.get("message") or "")
        errors = payload.get("errors")
        if isinstance(errors, list):
            details = [
                str(detail)
                for detail in (
                    e.get("message") or e.get("code") for e in errors if isinstance(e, dict)
                )
                if detail
            ]
            if details:
                message = f"{message} ({'; '.join(details)})" if message else "; ".join(details)
    if not message:
        message = raw.strip()[:200] or fallback or f"HTTP {status}"

    # In a Claude Code session the proxy, not GITHUB_TOKEN, supplied the
    # credential, so a refusal there must not send the reader to the token.
    in_session = status in (401, 403, 429) and session_proxy_present()
    if in_session and refused_by_session_proxy(payload):
        message += f"--{session_refusal(payload)}."
    elif rate_limited:
        message += (
            "--GitHub is rate-limiting these requests; this is not a permission problem. "
            "Wait for the limit to reset, then re-run."
        )
    # GitHub returns this one wording for unrelated causes and distinguishes
    # none. Naming the likelier one first matters: reading it as a permission
    # verdict sends the reader off to mint a token they already have.
    elif (
        status in (401, 403)
        and forbidden_hint
        and "resource not accessible by" in message.lower()
    ):
        if in_session:
            check = f"note that {session_refusal(payload)}"
        else:
            check = "check that GITHUB_TOKEN has 'issues: write' here"
        message += (
            f"--{forbidden_hint}. That is likelier than a missing permission; if it is not "
            f"the cause, {check}."
        )
    elif status == 404 and missing_hint:
        message += f"--{missing_hint}."
    elif status in (301, 302, 303, 307, 308):
        message += (
            "--the owner or repository was redirected, which usually means it was renamed. "
            "Nothing was written; re-run with the current owner and repository."
        )
    elif in_session:
        message += f"--{session_refusal(payload)}."
    elif status == 401:
        message += "--check that GITHUB_TOKEN is set and valid."
    elif status == 403:
        message += (
            "--the token lacks permission for this request; check GITHUB_TOKEN's access here."
        )
    return f"HTTP {status}: {message}"


def _refusal(
    status: int,
    payload: object,
    raw: str,
    *,
    rate_limited: bool = False,
    forbidden_hint: str = "",
    missing_hint: str = "",
) -> ApiError:
    """The ApiError for a response the caller did not ask to see."""
    return ApiError(
        status,
        _describe_failure(
            status,
            payload,
            raw,
            fallback="the endpoint answered 404" if status == 404 else "",
            rate_limited=rate_limited,
            forbidden_hint=forbidden_hint,
            missing_hint=missing_hint,
        ),
        payload,
    )


def _parse(raw: str, status: int) -> object:
    """Parse a success body, reporting a non-JSON one rather than raising past main."""
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise ApiError(
            status, f"HTTP {status}: response was not JSON: {raw.strip()[:120]}"
        ) from None


def api(
    method: str,
    path: str,
    token: str,
    body: dict | None = None,
    *,
    missing_ok: bool = False,
    missing_hint: str = "",
    forbidden_hint: str = "",
) -> tuple[int, object]:
    """Call the GitHub REST API and return (status, parsed body).

    Raises ApiError on any status the caller did not ask to see. A 404 is
    raised too unless `missing_ok`: for a read it can be an answer ("no
    parent"), and for a removal the goal ("that link is already gone"), but for
    a write it means nothing was written, and a caller that forgot to check
    would report success. So a caller that reads 404 as an answer says so.

    `missing_hint` is what a raised 404 means for this request, and
    `forbidden_hint` what a 403 "Resource not accessible by integration" most
    likely means; see `_describe_failure`.
    """
    url = f"{API_ROOT}{path}"
    data = json.dumps(body).encode() if body is not None else None
    headers = github_headers(token)
    if not token:
        # Only reachable in a session, whose proxy supplies the credential.
        del headers["Authorization"]
    if data is not None:
        headers["Content-Type"] = "application/json"

    attempts = 2 if method in IDEMPOTENT_METHODS else 1
    for attempt in range(attempts):
        request = https_request(url, data=data, headers=headers, method=method)
        try:
            with _OPENER.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                raw = response.read().decode("utf-8", "replace")
                return response.status, _parse(raw, response.status)
        except urllib.error.HTTPError as error:
            raw = error.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw.strip() else None
            except json.JSONDecodeError:
                payload = None
            rate_limited = _rate_limited(error.code, error.headers, payload, raw)
            if (error.code in RETRYABLE_STATUSES or rate_limited) and attempt < attempts - 1:
                delay = _retry_delay(error.headers)
                if delay is not None:
                    time.sleep(delay)
                    continue
            if error.code == 404 and missing_ok:
                return 404, payload
            raise _refusal(
                error.code,
                payload,
                raw,
                rate_limited=rate_limited,
                forbidden_hint=forbidden_hint,
                missing_hint=missing_hint,
            ) from error
        except urllib.error.URLError as error:
            # Raised before the request was sent, so it took no effect.
            if attempt < attempts - 1:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            raise ApiError(0, f"could not reach {API_ROOT}: {error.reason}") from error
        except (http.client.HTTPException, OSError) as error:
            # Raised once the request was sent, while awaiting or reading the
            # response: a timeout, a dropped connection, a short body. urllib
            # wraps none of these in URLError. The request may have taken
            # effect, which is why a DELETE's retry can find its target gone.
            if attempt < attempts - 1:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            unknown = "" if method in IDEMPOTENT_METHODS else "; whether it took effect is unknown"
            raise ApiError(
                0,
                f"the response from {API_ROOT} was lost ({type(error).__name__}: {error}){unknown}",
            ) from error
    raise AssertionError("unreachable")


def paged(path: str, token: str, missing_ok: bool = True, listing: str = "links") -> list:
    """Read every page of a list endpoint.

    `missing_ok` is what separates the two readers. For a read of links, a 404 is an
    answer ("nothing is linked") and an empty list is right. For the pre-read
    that decides whether a link is already there, it is not: reading "no links"
    off an endpoint that was never reached would report `Already unlinked` for
    a link that may well exist, and call that success.

    A 404 is not the only way to read nothing, so a payload that is not a list
    is refused on the same terms. Otherwise a 200 carrying an error object
    would land in the same silent empty list `missing_ok` exists to prevent.

    `missing_ok` covers the first page only. A later page that cannot be read
    is not "nothing is linked": the earlier pages proved otherwise, so
    returning what was collected would truncate the list without saying so.

    `listing` names what the endpoint lists, for the message that says it is
    unknown.
    """
    items: list = []
    page = 1
    while True:
        status, payload = api("GET", f"{path}?per_page=100&page={page}", token, missing_ok=True)
        if status == 404 or not isinstance(payload, list):
            if page > 1 or not missing_ok:
                raise ApiError(
                    status,
                    f"HTTP {status}: {path} page {page} could not be read, "
                    f"so the {listing} are unknown",
                )
            break
        items.extend(payload)
        if len(payload) < 100:
            break
        page += 1
    return items


# ---------------------------------------------------------------------------
# Command lines
# ---------------------------------------------------------------------------


def token_from_env() -> str | None:
    """GITHUB_TOKEN, or None after saying why a call cannot be made without it.

    Outside a Claude Code session the token is required. In one, the proxy
    supplies the credential, so an empty string is returned and `api` sends no
    Authorization header.
    """
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token and not session_proxy_present():
        print("Error: GITHUB_TOKEN env var is not set.", file=sys.stderr)
        return None
    return token


def tolerate_unencodable_output() -> None:
    """Escape what the console cannot encode, rather than raise mid-run.

    A label, title or comment body can hold an emoji, which a cp1252 console
    (a Windows pipe before Python 3.15) cannot encode; raising there would
    report a write that landed, or stop one half-done, as a failure.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def token_and_ref(ref: str, parse) -> tuple[str, tuple[str, str, int]] | None:
    """The token and `parse(ref)`, or None after saying why either is missing.

    The start every helper's `main` makes: `parse` is `parse_ref` or
    `parse_comment_ref`.
    """
    token = token_from_env()
    if token is None:
        return None
    try:
        return token, parse(ref)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return None


@dataclasses.dataclass(frozen=True)
class FlagOp:
    """One flag as typed: a read, or the values to add or remove.

    A flag with values adds them, and its `--no-` form removes them. The add
    form with no values reads.
    """

    key: str
    remove: bool
    values: tuple[str, ...]

    @property
    def reads(self) -> bool:
        return not self.remove and not self.values


def refuse_a_read_in_a_write(parser: argparse.ArgumentParser, ops: list[FlagOp]) -> None:
    """Refuse, as a command-line error, a flag with no values in a call that writes.

    A flag with no values reads, and a read says on stderr that nothing was
    written, so a value the shell dropped does not pass for a write. But
    that note is only true of a call that writes nothing. In a call that also
    writes, an emptied flag would read silently and exit 0:

        gh_issue_link.py o/r#1 --sub_issues 2 --blocked_by #3

    reaches the script as `o/r#1 --sub_issues 2 --blocked_by`, since an
    unquoted `#3` starts a shell comment; it would link #2, print
    `blocked_by: none`, and exit 0 with the blocked-by link never written.
    So a call that writes may not also read: read in a call of its own.
    """
    if not any(not op.reads for op in ops):
        return
    empty = list(dict.fromkeys(f"--{op.key}" for op in ops if op.reads))
    if empty:
        parser.error(
            f"{', '.join(empty)} was given no values in a call that writes; its values may "
            "have been lost before reaching the script (an unquoted #N is a shell comment). "
            "Quote them, or read in a separate call"
        )


class _FlagOpAction(argparse.Action):
    """Record a `FlagOp` in the order typed, across every flag sharing a dest.

    `action="append"` would give one list per flag, recoverable only in the
    order the flags were declared, not the order they were typed.
    """

    def __init__(self, option_strings, dest, key, remove, **kwargs):
        super().__init__(option_strings, dest, **kwargs)
        self.key = key
        self.remove = remove

    def __call__(self, parser, namespace, values, option_string=None):
        if values is None:
            values = []
        elif isinstance(values, str):
            values = [values]
        ops = getattr(namespace, self.dest, None)
        if ops is None:
            ops = []
            setattr(namespace, self.dest, ops)
        ops.append(FlagOp(self.key, self.remove, tuple(values)))


def spellings(name: str) -> list[str]:
    """`name` as written, without its underscores, and with hyphens for them."""
    return list(dict.fromkeys([name, name.replace("_", ""), name.replace("_", "-")]))


def add_flag_pair(
    parser: argparse.ArgumentParser,
    name: str,
    alias: str,
    *,
    dest: str,
    metavar: str,
    add_help: str,
    remove_help: str,
    add_nargs: str = "*",
    remove_nargs: str | int = "+",
) -> None:
    """Add `--NAME` and `--no-NAME`, which record `FlagOp`s keyed by `name` on `dest`.

    `--NAME X...` adds, `--no-NAME X...` removes, and `--NAME` alone reads.
    Each is also accepted under `alias`, and with `name`'s underscores omitted
    or replaced by hyphens; the usage text shows `name` and `alias` only. The
    parser has to be built with `allow_abbrev=False`, or every prefix of every
    spelling would be accepted as well.
    """
    if parser.allow_abbrev:
        raise ValueError("add_flag_pair needs a parser built with allow_abbrev=False")
    shown = [name, alias]
    hidden = [spelling for spelling in spellings(name) if spelling not in shown]
    for remove, nargs, help_text in (
        (False, add_nargs, add_help),
        (True, remove_nargs, remove_help),
    ):
        prefix = "--no-" if remove else "--"
        options = {"dest": dest, "action": _FlagOpAction, "key": name, "remove": remove}
        options.update(nargs=nargs, metavar=metavar, default=None)
        parser.add_argument(*(prefix + s for s in shown), help=help_text, **options)
        if hidden:
            parser.add_argument(*(prefix + s for s in hidden), help=argparse.SUPPRESS, **options)
