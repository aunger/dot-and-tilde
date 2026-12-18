"""Fakes shared by the github-supplement helpers' tests.

Not a test module itself: the per-directory test discovery puts this directory
on `sys.path`, so each test module imports these by bare name.
"""

import contextlib
import io
import os
import sys
import unittest
import urllib.error
from unittest.mock import patch

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin")
sys.path.insert(0, BIN)
import _gh_rest as rest  # noqa: E402

# The variables that mark a Claude Code session, whose proxy supplies the
# credential. Every test runs outside a session unless it patches these in,
# whatever session the tests themselves run in.
SESSION_VARIABLES = ("CLAUDE_CODE_REMOTE", "HTTPS_PROXY", "https_proxy")
IN_SESSION = {"CLAUDE_CODE_REMOTE": "true", "HTTPS_PROXY": "http://proxy.invalid:3128"}


def outside_session():
    """Start, and return, a patch that clears the session variables."""
    patcher = patch.dict(os.environ)
    patcher.start()
    for name in SESSION_VARIABLES:
        os.environ.pop(name, None)
    return patcher


def setUpModule():
    """Run a test module outside a session; each test module imports this by name."""
    unittest.addModuleCleanup(outside_session().stop)


def refusal(status, payload, **options):
    """The ApiError `api` raises for this answer, worded with the caller's options."""
    return rest._refusal(
        status,
        payload,
        "",
        forbidden_hint=options.get("forbidden_hint", ""),
        missing_hint=options.get("missing_hint", ""),
    )


def settle(answer, **options):
    """What `api` makes of a fake's (status, payload) answer, given the caller's options.

    A 404 the caller did not allow with `missing_ok` is raised, as `api` raises it.
    """
    status, payload = answer
    if status == 404 and not options.get("missing_ok"):
        raise refusal(status, payload, **options)
    return answer


def run_main(main, argv, fake, token="t0ken", env=None):
    """Run a helper's main() with `fake` as `api`, returning (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    variables = {"GITHUB_TOKEN": token, **(env or {})}
    with patch.object(rest, "api", fake), patch.dict(os.environ, variables):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


def refused(test, main, fake, argv):
    """Run a command line argparse refuses; assert exit 2 and no call, and return stderr."""
    err = io.StringIO()
    with patch.object(rest, "api", fake), contextlib.redirect_stderr(err):
        with test.assertRaises(SystemExit) as caught:
            main(list(argv))
    test.assertEqual(caught.exception.code, 2)
    test.assertEqual(fake.calls, [])
    return err.getvalue()


class FakeResponse:
    """The context manager `_OPENER.open` returns, over a fixed body."""

    def __init__(self, status, body=""):
        self.status = status
        self._body = body.encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """A `_OPENER` stand-in that replays a script of answers and records the calls.

    Patching this rather than `urllib.request.urlopen` is the point: a change
    that went back to `urlopen` would follow the redirect these tests refuse.
    """

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.requests = []

    def open(self, request, timeout=None):
        self.calls.append((request.get_method(), request.full_url))
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def http_error(code, body="", headers=None):
    """The HTTPError urllib raises for a non-2xx, built for the tests."""
    return urllib.error.HTTPError(
        f"{rest.API_ROOT}/x",
        code,
        "",
        headers if headers is not None else {},
        io.BytesIO(body.encode()),
    )
