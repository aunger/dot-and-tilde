#!/usr/bin/env python3
"""Unit tests for _gh_rest.py, the code github-supplement's helpers share.

No test here touches the network: `_OPENER` or `api` is replaced by a fake.
Each helper's own tests cover only what that helper adds.
"""

import ast
import io
import json
import os
import stat
import sys
import time
import unittest
import urllib.error
from unittest.mock import patch

from gh_rest_fakes import BIN, IN_SESSION, FakeOpener, FakeResponse, http_error, outside_session

import _gh_rest as rest

OWNER = "aunger"
REPO = "gallery-button-for-pixel-camera"
_patcher = None


def setUpModule():
    global _patcher
    _patcher = outside_session()


def tearDownModule():
    _patcher.stop()


# ---------------------------------------------------------------------------
# Reference parsing
# ---------------------------------------------------------------------------


class TestParseRef(unittest.TestCase):
    def test_bare_number_inherits_the_subject_repository(self):
        self.assertEqual(rest.parse_ref("123", OWNER, REPO), (OWNER, REPO, 123))

    def test_hash_number_inherits_the_subject_repository(self):
        self.assertEqual(rest.parse_ref("#123", OWNER, REPO), (OWNER, REPO, 123))

    def test_qualified_reference_overrides_the_repository(self):
        self.assertEqual(rest.parse_ref("octo/other#7", OWNER, REPO), ("octo", "other", 7))

    def test_issue_url_is_accepted(self):
        self.assertEqual(
            rest.parse_ref("https://github.com/octo/other/issues/7", OWNER, REPO),
            ("octo", "other", 7),
        )

    def test_pull_request_url_is_accepted(self):
        self.assertEqual(
            rest.parse_ref("https://github.com/octo/other/pull/9", OWNER, REPO),
            ("octo", "other", 9),
        )

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(rest.parse_ref("  #8 ", OWNER, REPO), (OWNER, REPO, 8))

    def test_unparseable_reference_is_rejected(self):
        for ref in ("", "abc", "owner/repo", "#", "12a"):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    rest.parse_ref(ref, OWNER, REPO)

    def test_a_repository_name_may_not_swallow_a_slash(self):
        """`a/b/c#1` is not owner `a` and repo `b/c`; it addresses nothing."""
        with self.assertRaises(ValueError):
            rest.parse_ref("a/b/c#1", OWNER, REPO)

    def test_a_url_on_another_host_is_rejected(self):
        """API_ROOT is github.com, so another host's #7 is a different issue."""
        for ref in (
            "https://gitlab.example.com/octo/other/issues/7",
            "https://github.example.com/octo/other/issues/7",
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    rest.parse_ref(ref, OWNER, REPO)


# ---------------------------------------------------------------------------
# A Claude Code session, whose proxy supplies the credential
# ---------------------------------------------------------------------------


class TestSessionProxy(unittest.TestCase):
    def test_the_proxy_is_present_only_with_both_variables(self):
        cases = [
            ({"CLAUDE_CODE_REMOTE": "true", "HTTPS_PROXY": "http://p:1"}, True),
            ({"CLAUDE_CODE_REMOTE": "true", "https_proxy": "http://p:1"}, True),
            ({"CLAUDE_CODE_REMOTE": "true", "HTTPS_PROXY": ""}, False),
            ({"CLAUDE_CODE_REMOTE": "true"}, False),
            ({"CLAUDE_CODE_REMOTE": "1", "HTTPS_PROXY": "http://p:1"}, False),
            ({"HTTPS_PROXY": "http://p:1"}, False),
        ]
        for env, present in cases:
            with self.subTest(env=env), patch.dict(os.environ, env):
                self.assertIs(rest.session_proxy_present(), present)

    def test_without_a_token_no_authorization_header_is_sent(self):
        opener = FakeOpener(FakeResponse(200, '{"id": 1}'))
        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, IN_SESSION):
            rest.api("GET", "/repos/o/r/issues/1", "")
        self.assertIsNone(opener.requests[0].get_header("Authorization"))

    def test_a_token_is_still_sent_in_a_session(self):
        opener = FakeOpener(FakeResponse(200, '{"id": 1}'))
        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, IN_SESSION):
            rest.api("GET", "/repos/o/r/issues/1", "t0ken")
        self.assertEqual(opener.requests[0].get_header("Authorization"), "Bearer t0ken")


PROXY_DOCS = "https://docs.anthropic.com/en/docs/claude-code"
GITHUB_DOCS = "https://docs.github.com/rest"
PROXY_REFUSED = "session's proxy refused the request, so no change to GITHUB_TOKEN helps"
GITHUB_REFUSED = "GitHub refused the request with the credential the Claude Code session's proxy"
SKILL = "github-supplement:github-api-in-session"



class TestSessionRefusals(unittest.TestCase):
    """A 401 or 403 in a session is not about GITHUB_TOKEN, and must not say it is."""

    def describe(self, status, message, documentation_url, env=IN_SESSION):
        payload = {"message": message, "documentation_url": documentation_url}
        with patch.dict(os.environ, env):
            return rest._describe_failure(status, payload, "")

    def test_a_proxy_refusal_says_no_token_change_helps(self):
        for status in (401, 403):
            with self.subTest(status=status):
                line = self.describe(status, "sessions are bound to their repositories", PROXY_DOCS)
                self.assertIn(PROXY_REFUSED, line)
                self.assertNotIn("check that GITHUB_TOKEN", line)

    def test_a_proxy_refusal_is_not_read_as_a_missing_link(self):
        line = self.describe(403, "Resource not accessible by integration", PROXY_DOCS)
        self.assertIn(PROXY_REFUSED, line)
        self.assertNotIn("does not exist", line)

    def test_a_github_refusal_names_the_proxy_credential_and_the_skill(self):
        for status in (401, 403):
            with self.subTest(status=status):
                line = self.describe(status, "Bad credentials", GITHUB_DOCS)
                self.assertIn(GITHUB_REFUSED, line)
                self.assertIn(SKILL, line)
                self.assertNotIn("set and valid", line)

    def test_the_relationship_403_still_leads_with_the_missing_link(self):
        line = self.describe(403, "Resource not accessible by integration", GITHUB_DOCS)
        self.assertIn("does not exist", line)
        self.assertIn("403 (not 404)", line)
        self.assertIn(GITHUB_REFUSED, line)
        self.assertLess(line.index("does not exist"), line.index(GITHUB_REFUSED))
        self.assertNotIn("issues: write", line)
        self.assertNotIn("token lacks permission", line)

    def test_outside_a_session_the_token_wording_stays(self):
        line = self.describe(401, "Bad credentials", PROXY_DOCS, env={})
        self.assertIn("check that GITHUB_TOKEN is set and valid", line)
        self.assertNotIn("proxy", line)
        line = self.describe(403, "Resource not accessible by integration", GITHUB_DOCS, env={})
        self.assertIn("issues: write", line)
        self.assertNotIn("proxy", line)

    def test_a_refusal_reaches_the_report_through_api(self):
        body = json.dumps({"message": "Not permitted", "documentation_url": PROXY_DOCS})
        opener = FakeOpener(http_error(403, body))
        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, IN_SESSION):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("POST", "/repos/o/r/issues/1/dependencies/blocked_by", "", {"issue_id": 2})
        self.assertIn(PROXY_REFUSED, caught.exception.message)


# ---------------------------------------------------------------------------
# Retries, redirects, pagination and failure lines
# ---------------------------------------------------------------------------


class TestRetryDelay(unittest.TestCase):
    """Retrying on a flat delay while GitHub asks for longer earns the next 429."""

    def test_retry_after_is_honored(self):
        self.assertEqual(rest._retry_delay({"Retry-After": "30"}), 30.0)

    def test_a_missing_or_unparseable_header_falls_back_to_the_default(self):
        for headers in ({}, None, {"Retry-After": "in a bit"}):
            with self.subTest(headers=headers):
                self.assertEqual(rest._retry_delay(headers), rest.RETRY_DELAY_SECONDS)

    def test_a_shorter_retry_after_does_not_shorten_the_default(self):
        self.assertEqual(rest._retry_delay({"Retry-After": "0"}), rest.RETRY_DELAY_SECONDS)

    def test_a_wait_past_the_cap_declines_the_retry(self):
        """Sleeping the cap and retrying anyway just earns the same refusal."""
        self.assertIsNone(rest._retry_delay({"Retry-After": "3600"}))

    def test_a_primary_limit_reset_is_read_as_a_timestamp(self):
        """A reset is absolute, so the wait is its distance from now."""
        soon = str(int(time.time()) + 10)
        delay = rest._retry_delay({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": soon})
        self.assertIsNotNone(delay)
        self.assertGreater(delay, rest.RETRY_DELAY_SECONDS)
        self.assertLessEqual(delay, 10.0)

    def test_a_distant_reset_declines_the_retry(self):
        far = str(int(time.time()) + 3600)
        self.assertIsNone(
            rest._retry_delay({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": far})
        )

    def test_a_reset_with_quota_left_is_not_a_wait(self):
        """The reset rides on every response; only a spent quota makes it one."""
        headers = {
            "X-RateLimit-Remaining": "4999",
            "X-RateLimit-Reset": str(int(time.time()) + 3600),
        }
        self.assertEqual(rest._retry_delay(headers), rest.RETRY_DELAY_SECONDS)


class TestRedirect(unittest.TestCase):
    """urllib turns a redirected POST into a GET, so a write must refuse one."""
    def test_the_opener_refuses_to_follow(self):
        handler = rest._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 301, "", {}, "http://x/"))

    def test_the_installed_handler_raises_rather_than_returning_the_redirect(self):
        """Returning None from `redirect_request` has to end as an error.

        The refusal is only worth anything if urllib turns it into an
        HTTPError; were the 301 handed back instead, `api` would read it as a
        response and a write would report success having written nothing.
        """
        self.assertTrue(any(isinstance(h, rest._NoRedirect) for h in rest._OPENER.handlers))
        request = rest.https_request(f"{rest.API_ROOT}/repos/o/r/issues/1")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            rest._OPENER.error(
                "http",
                request,
                io.BytesIO(b""),
                301,
                "Moved Permanently",
                {"location": f"{rest.API_ROOT}/repos/new/name/issues/1"},
            )
        self.assertEqual(caught.exception.code, 301)

    def test_api_calls_through_the_opener_and_reports_the_rename(self):
        """`urlopen` would follow the redirect; only `_OPENER` refuses it."""
        opener = FakeOpener(http_error(301, '{"message": "Moved Permanently"}'))
        with patch.object(rest, "_OPENER", opener):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("POST", "/repos/o/r/issues/1/dependencies/blocked_by", "t", {"issue_id": 2})
        self.assertEqual([method for method, _ in opener.calls], ["POST"])
        self.assertEqual(caught.exception.status, 301)
        self.assertIn("renamed", caught.exception.message)


class TestRetryLoop(unittest.TestCase):
    """What `api` does with the one retry a 5xx and a rate limit are worth."""

    def test_a_500_carrying_a_distant_reset_is_still_retried(self):
        """`X-RateLimit-Reset` is on every response, so it must not cancel this."""
        headers = {
            "X-RateLimit-Remaining": "4999",
            "X-RateLimit-Reset": str(int(time.time()) + 3600),
        }
        opener = FakeOpener(http_error(500, "", headers), FakeResponse(200, '{"id": 1}'))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep") as slept:
            self.assertEqual(rest.api("GET", "/repos/o/r/issues/1", "t"), (200, {"id": 1}))
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual(slept.call_args[0][0], rest.RETRY_DELAY_SECONDS)

    def test_a_spent_quota_resetting_in_an_hour_is_not_slept_through(self):
        headers = {
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": str(int(time.time()) + 3600),
        }
        opener = FakeOpener(http_error(403, '{"message": "rate limit exceeded"}', headers))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep") as slept:
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("GET", "/repos/o/r/issues/1", "t")
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(len(opener.calls), 1)
        slept.assert_not_called()


class TestRetriedMethods(unittest.TestCase):
    def test_a_post_is_never_retried(self):
        """A POST that reached GitHub and lost its response would come back a
        duplicate, turning a link that was created into a reported failure."""
        self.assertNotIn("POST", rest.IDEMPOTENT_METHODS)
        self.assertEqual(sorted(rest.IDEMPOTENT_METHODS), ["DELETE", "GET"])


class TestPagination(unittest.TestCase):
    """`paged` walks pages, and a later page it cannot read is truncation."""

    def _api(self, pages):
        seen = []

        def api(method, path, token, body=None):
            page = int(path.split("&page=")[1])
            seen.append(page)
            return pages[page - 1] if page <= len(pages) else (200, [])

        return api, seen

    def test_every_page_is_walked_until_a_short_one(self):
        full = [{"id": n} for n in range(100)]
        api, seen = self._api([(200, full), (200, [{"id": 999}])])
        with patch.object(rest, "api", api):
            items = rest.paged("/p", "t")
        self.assertEqual(len(items), 101)
        self.assertEqual(seen, [1, 2])

    def test_an_unreadable_later_page_raises_rather_than_truncating(self):
        full = [{"id": n} for n in range(100)]
        api, _ = self._api([(200, full), (404, None)])
        with patch.object(rest, "api", api):
            with self.assertRaises(rest.ApiError) as caught:
                rest.paged("/p", "t")
        self.assertIn("page 2", caught.exception.message)


class TestFailureLines(unittest.TestCase):
    def test_a_response_with_no_body_does_not_render_the_status_twice(self):
        line = rest._describe_failure(404, None, "", fallback="the endpoint answered 404")
        self.assertEqual(line, "HTTP 404: the endpoint answered 404")

    def test_the_status_is_still_the_last_resort_when_no_fallback_is_given(self):
        self.assertEqual(rest._describe_failure(500, None, ""), "HTTP 500: HTTP 500")

    def test_a_body_still_wins_over_the_fallback(self):
        line = rest._describe_failure(404, {"message": "Not Found"}, "", fallback="unused")
        self.assertEqual(line, "HTTP 404: Not Found")


class TestStandardLibraryOnly(unittest.TestCase):
    """The helpers promise standard library only; nothing else enforced it.

    Each script may import `_gh_rest`, the module beside it, and nothing else
    that is not in the standard library.
    """

    ALLOWED_NON_STDLIB = frozenset({"_gh_rest"})

    def test_no_third_party_imports(self):
        scripts = sorted(name for name in os.listdir(BIN) if name.endswith(".py"))
        self.assertIn("_gh_rest.py", scripts)
        for script in scripts:
            with self.subTest(script=script):
                with open(os.path.join(BIN, script), encoding="utf-8") as handle:
                    source = handle.read()
                names = set()
                for node in ast.walk(ast.parse(source)):
                    if isinstance(node, ast.Import):
                        names.update(alias.name.split(".")[0] for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                        names.add(node.module.split(".")[0])
                third_party = {
                    name
                    for name in names - self.ALLOWED_NON_STDLIB
                    if name not in sys.stdlib_module_names
                }
                self.assertEqual(third_party, set())

    def test_the_module_is_not_a_command(self):
        """Executable, it would be offered on PATH as a command of its own."""
        path = os.path.join(BIN, "_gh_rest.py")
        self.assertFalse(os.stat(path).st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))

if __name__ == "__main__":
    unittest.main()
