"""_gh_rest.py: the code github-supplement's helpers share.

`link_gh_issues.py` imports this module from the directory it sits in: Python
puts a script's own directory on `sys.path`, so the import works when the
script runs by bare name from `PATH`. The module is not executable, so it is
not a command.

It holds the REST plumbing (`api`, with its one retry, its refusal of
redirects, and its reading of a Claude Code session's proxy) and the issue
reference parser. A module inside the plugin keeps the rule that no script
imports from outside its plugin.

Standard library only.
"""

import json
import os
import re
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

# A 5xx or a secondary rate limit is worth one retry; a 4xx is a decision and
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
# Issue references
# ---------------------------------------------------------------------------


# `owner/repo#123`, `#123`, `123`, or a github.com issue/PR URL. The host is
# pinned because API_ROOT is: a GitLab or Enterprise URL parsed as a bare
# owner/repo would be looked up on github.com, against a different issue.
_REF_URL = re.compile(
    r"^https?://(?:www\.)?github\.com/(?P<owner>[^/\s]+)/(?P<repo>[^/\s]+)"
    r"/(?:issues|pull)/(?P<number>\d+)"
)
# Neither group may hold a `/`: `a/b/c#1` is not `a` + `b/c`, it is unparseable.
_REF_QUALIFIED = re.compile(r"^(?P<owner>[^/#\s]+)/(?P<repo>[^/#\s]+)#(?P<number>\d+)$")
_REF_BARE = re.compile(r"^#?(?P<number>\d+)$")


def parse_ref(ref: str, default_owner: str, default_repo: str) -> tuple[str, str, int]:
    """Resolve a user-written issue reference to (owner, repo, number).

    A bare number inherits the subject's repository, which is what makes the
    common same-repo call short.
    """
    ref = ref.strip()
    for pattern in (_REF_URL, _REF_QUALIFIED):
        match = pattern.match(ref)
        if match:
            return match["owner"], match["repo"], int(match["number"])
    match = _REF_BARE.match(ref)
    if match:
        return default_owner, default_repo, int(match["number"])
    raise ValueError(
        f"cannot parse issue reference {ref!r}; expected 123, #123, owner/repo#123, or an issue URL"
    )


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


def _describe_failure(status: int, payload: object, raw: str, fallback: str = "") -> str:
    """Turn an error response into one line that says what to do about it.

    `fallback` names the failure when the response carried no body to quote;
    without one the line would render the bare `HTTP {status}` default and read
    as "HTTP 404: HTTP 404".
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
    in_session = status in (401, 403) and session_proxy_present()
    if in_session and refused_by_session_proxy(payload):
        message += f"--{session_refusal(payload)}."
    # GitHub returns this one wording for two unrelated causes and distinguishes
    # neither. Naming the likelier one first matters: reading it as a permission
    # verdict sends the reader off to mint a token they already have.
    elif status in (401, 403) and "not accessible by integration" in message.lower():
        if in_session:
            credential, then = "credential", f". If it does, {session_refusal(payload)}."
        else:
            credential, then = "token", ", then check that GITHUB_TOKEN has 'issues: write' here."
        message += (
            "--this usually means the link or issue the request names does not exist, "
            f"not that the {credential} lacks permission: GitHub answers 403 (not 404) when asked "
            f"to remove a link that is not there. Check the link exists{then}"
        )
    elif status in (301, 302, 303, 307, 308):
        message += (
            "--the owner or repository was redirected, which usually means it was renamed. "
            "Nothing was written; re-run with the current owner and repository."
        )
    elif in_session:
        message += f"--{session_refusal(payload)}."
    elif status == 401:
        message += "--check that GITHUB_TOKEN is set and valid."
    return f"HTTP {status}: {message}"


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


def api(method: str, path: str, token: str, body: dict | None = None) -> tuple[int, object]:
    """Call the GitHub REST API and return (status, parsed body).

    Raises ApiError on any status the caller did not ask to see. 404 is
    returned rather than raised, because for these endpoints it is a legitimate
    answer ("no parent", "that link is already gone") as often as it is a fault.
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
            rate_limited = error.code == 403 and (
                "secondary rate limit" in raw.lower() or _quota_spent(error.headers)
            )
            if (error.code in RETRYABLE_STATUSES or rate_limited) and attempt < attempts - 1:
                delay = _retry_delay(error.headers)
                if delay is not None:
                    time.sleep(delay)
                    continue
            if error.code == 404:
                return 404, payload
            raise ApiError(
                error.code, _describe_failure(error.code, payload, raw), payload
            ) from error
        except urllib.error.URLError as error:
            if attempt < attempts - 1:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            raise ApiError(0, f"could not reach {API_ROOT}: {error.reason}") from error
    raise AssertionError("unreachable")


def paged(path: str, token: str, missing_ok: bool = True) -> list:
    """Read every page of a list endpoint.

    `missing_ok` is what separates the two readers. For `show`, a 404 is an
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
    """
    items: list = []
    page = 1
    while True:
        status, payload = api("GET", f"{path}?per_page=100&page={page}", token)
        if status == 404 or not isinstance(payload, list):
            if page > 1 or not missing_ok:
                raise ApiError(
                    status,
                    f"HTTP {status}: {path} page {page} could not be read, "
                    "so the links are unknown",
                )
            break
        items.extend(payload)
        if len(payload) < 100:
            break
        page += 1
    return items
