#!/usr/bin/env python3
"""Unit tests for _gh_rest.py, the code github-supplement's helpers share.

No test here touches the network: `_OPENER` or `api` is replaced by a fake.
Each helper's own tests cover only what that helper adds.
"""

import argparse
import ast
import http.client
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

from gh_rest_fakes import (  # noqa: F401 (setUpModule is found by unittest)
    BIN,
    IN_SESSION,
    FakeOpener,
    FakeResponse,
    http_error,
    setUpModule,
)

import _gh_rest as rest

OWNER = "aunger"
REPO = "gallery-button-for-pixel-camera"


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

    def test_a_name_github_does_not_allow_is_refused(self):
        """Pasted into the path, `?`, `#` or a dot segment would address
        `/repos/{owner}/{repo}` itself, whose DELETE deletes the repository."""
        for ref in (
            "o/r?#5",
            "o?x/r#5",
            "https://github.com/o/r#/issues/5",
            "https://github.com/o/r?x/issues/5",
            "https://github.com/o/r%3F/issues/5",
            "o/..#5",
            "../r#5",
            "https://github.com/o/./issues/5",
            "ówner/r#5",
            "o/r r#5",
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    rest.parse_ref(ref, OWNER, REPO)
        with self.assertRaises(ValueError):
            rest.parse_comment_ref("https://github.com/o/r?x/issues/5#issuecomment-1")

    def test_a_name_with_dots_dashes_and_underscores_is_accepted(self):
        self.assertEqual(rest.parse_ref("my-org/my_repo.js#3"), ("my-org", "my_repo.js", 3))
        self.assertEqual(rest.parse_ref("o/.github#3"), ("o", ".github", 3))

    def test_a_repository_name_may_not_swallow_a_slash(self):
        """`a/b/c#1` is not owner `a` and repo `b/c`; it addresses nothing."""
        with self.assertRaises(ValueError):
            rest.parse_ref("a/b/c#1", OWNER, REPO)

    def test_the_host_of_a_url_is_matched_in_any_case(self):
        self.assertEqual(
            rest.parse_ref("https://GitHub.com/octo/other/issues/7"), ("octo", "other", 7)
        )

    def test_a_url_on_another_host_is_rejected(self):
        """API_ROOT is github.com, so another host's #7 is a different issue."""
        for ref in (
            "https://gitlab.example.com/octo/other/issues/7",
            "https://github.example.com/octo/other/issues/7",
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    rest.parse_ref(ref, OWNER, REPO)

    def test_a_url_with_anything_after_the_number_is_refused(self):
        """Unanchored, `.../issues/5#event-1` would be read as #5."""
        for suffix in ("/", "?q=1", "#event-123", "/files", "#issuecomment-"):
            ref = f"https://github.com/octo/other/issues/5{suffix}"
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    rest.parse_ref(ref, OWNER, REPO)

    def test_a_comment_url_is_not_an_issue(self):
        for ref in (
            "https://github.com/octo/other/issues/5#issuecomment-123",
            "https://github.com/octo/other/pull/5#issuecomment-123",
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError) as caught:
                    rest.parse_ref(ref, OWNER, REPO)
                self.assertIn("comment", str(caught.exception))

    def test_a_bare_number_with_no_default_resolves_against_origin(self):
        with patch.object(rest, "origin_repo", return_value=("octo", "other")) as origin:
            self.assertEqual(rest.parse_ref("#8"), ("octo", "other", 8))
        origin.assert_called_once_with()

    def test_a_full_reference_never_reads_origin(self):
        with patch.object(rest, "origin_repo", side_effect=AssertionError("read")):
            self.assertEqual(rest.parse_ref("octo/other#8"), ("octo", "other", 8))

    def test_a_bare_number_with_no_origin_asks_for_a_full_reference(self):
        with patch.object(rest, "origin_repo", side_effect=ValueError("no origin here")):
            with self.assertRaises(ValueError) as caught:
                rest.parse_ref("8")
        self.assertIn("no origin here", str(caught.exception))
        self.assertIn("owner/repo#N", str(caught.exception))


class TestParseCommentRef(unittest.TestCase):
    def test_a_comment_url_gives_the_comment_id(self):
        for kind in ("issues", "pull"):
            ref = f"https://github.com/octo/other/{kind}/5#issuecomment-123"
            with self.subTest(ref=ref):
                self.assertEqual(rest.parse_comment_ref(ref), ("octo", "other", 123))

    def test_a_bare_id_is_stripped_of_whitespace(self):
        with patch.object(rest, "origin_repo", return_value=(OWNER, REPO)):
            self.assertEqual(rest.parse_comment_ref(" 123 "), (OWNER, REPO, 123))

    def test_a_bare_id_with_no_default_resolves_against_origin(self):
        with patch.object(rest, "origin_repo", return_value=("octo", "other")):
            self.assertEqual(rest.parse_comment_ref("123"), ("octo", "other", 123))

    def test_a_review_comment_is_refused(self):
        """Those live under /pulls/comments/{id}, which no helper here handles."""
        for ref in (
            "https://github.com/octo/other/pull/5#discussion_r123",
            "https://github.com/octo/other/pull/5/files#r123",
            "https://api.github.com/repos/octo/other/pulls/comments/123",
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError) as caught:
                    rest.parse_comment_ref(ref)
                self.assertIn("review comment", str(caught.exception))

    def test_an_issue_url_without_a_comment_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            rest.parse_comment_ref("https://github.com/octo/other/issues/5")
        self.assertIn("#issuecomment-", str(caught.exception))

    def test_anything_else_is_refused(self):
        for ref in (
            "",
            "#123",
            "octo/other#5",
            "https://github.com/octo/other/issues/5#issuecomment-123/",
            "https://github.com/octo/other/issues/5#issuecomment-123?x",
            "https://example.com/octo/other/issues/5#issuecomment-123",
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    rest.parse_comment_ref(ref)


# ---------------------------------------------------------------------------
# The origin remote
# ---------------------------------------------------------------------------


ACCEPTED_REMOTES = (
    "https://github.com/octo/other",
    "https://github.com/octo/other.git",
    "https://x-access-token:secret@github.com/octo/other.git",
    "git@github.com:octo/other",
    "git@github.com:octo/other.git",
    "ssh://git@github.com/octo/other",
    "ssh://git@github.com/octo/other.git",
    "http://local_proxy@127.0.0.1:41297/git/octo/other",
    "http://127.0.0.1:41297/git/octo/other.git",
    "http://localhost:8080/git/octo/other",
    "https://github.com/octo/other/",
    "https://github.com/octo/other.git/",
    "https://GitHub.com/octo/other.git",
    "git@github.com:octo/other/",
    "org-123@github.com:octo/other.git",
    "ssh://git@github.com:22/octo/other.git",
    "ssh://git@ssh.github.com:443/octo/other.git",
)
REFUSED_REMOTES = (
    "https://github.com/octo/other?x",
    "https://github.com/octo/other#x",
    "https://github.com/octo/..",
    "https://github.com/octo/..git",
    "https://github.com/octo/...git",
    "git@github.com:octo/..git/",
    "ssh://git@github.com/../other.git",
    "https://gitlab.com/octo/other.git",
    "https://github.example.com/octo/other.git",
    "git@gitlab.com:octo/other.git",
    "https://github.com/octo/other/extra",
    "https://github.com/octo",
    "http://proxy.example.com/git/octo/other",
    "/srv/git/octo/other.git",
)


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class TestOriginRemote(unittest.TestCase):
    def test_each_accepted_remote_url_names_its_repository(self):
        for url in ACCEPTED_REMOTES:
            with self.subTest(url=url):
                self.assertEqual(rest.repo_from_remote_url(url), ("octo", "other"))

    def test_any_other_remote_url_is_refused(self):
        for url in REFUSED_REMOTES:
            with self.subTest(url=url):
                self.assertIsNone(rest.repo_from_remote_url(url))

    def test_origin_is_read_from_the_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            git(directory, "init", "-q")
            git(directory, "remote", "add", "origin", "https://example.invalid/x")
            for url in ACCEPTED_REMOTES:
                with self.subTest(url=url):
                    git(directory, "remote", "set-url", "origin", url)
                    self.assertEqual(rest.origin_repo(directory), ("octo", "other"))

    def test_origin_on_another_host_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            git(directory, "init", "-q")
            git(directory, "remote", "add", "origin", "https://gitlab.com/octo/other.git")
            with self.assertRaises(ValueError) as caught:
                rest.origin_repo(directory)
        self.assertIn("not a github.com repository", str(caught.exception))

    def test_a_refused_origin_is_quoted_without_its_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            git(directory, "init", "-q")
            git(directory, "remote", "add", "origin", "https://example.invalid/x")
            for url, shown in (
                (
                    "https://oauth2:glpat-FAKESECRET@gitlab.example.com/g/p.git",
                    "https://gitlab.example.com/g/p.git",
                ),
                ("https://ghs_FAKESECRET@gitlab.example.com/g/p", "https://gitlab.example.com/g/p"),
            ):
                with self.subTest(url=url):
                    git(directory, "remote", "set-url", "origin", url)
                    with self.assertRaises(ValueError) as caught:
                        rest.origin_repo(directory)
                    self.assertNotIn("FAKESECRET", str(caught.exception))
                    self.assertIn(shown, str(caught.exception))

    def test_a_repository_with_no_origin_is_refused_even_with_another_remote(self):
        """Another remote is not guessed at: it can be the wrong repository."""
        with tempfile.TemporaryDirectory() as directory:
            git(directory, "init", "-q")
            git(directory, "remote", "add", "upstream", "https://github.com/octo/other.git")
            with self.assertRaises(ValueError) as caught:
                rest.origin_repo(directory)
        self.assertIn("origin", str(caught.exception))

    def test_outside_a_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": os.path.dirname(directory)}):
                with self.assertRaises(ValueError) as caught:
                    rest.origin_repo(directory)
        self.assertIn("not a git repository", str(caught.exception))

    def test_gits_own_reason_is_reported(self):
        """git refuses a checkout another user owns, and says how to allow it;
        that reason, not a guess, is what the reader needs."""
        refused = subprocess.CompletedProcess(
            ["git"],
            128,
            stdout="",
            stderr="fatal: detected dubious ownership in repository at '/w'\n"
            "To add an exception for this directory, call:\n",
        )
        with patch.object(rest.subprocess, "run", return_value=refused):
            with self.assertRaises(ValueError) as caught:
                rest.origin_repo("/w")
        self.assertIn("detected dubious ownership", str(caught.exception))
        self.assertNotIn("not in a git repository", str(caught.exception))


# ---------------------------------------------------------------------------
# Flag pairs
# ---------------------------------------------------------------------------


def pair_parser(**overrides):
    parser = argparse.ArgumentParser(prog="t", allow_abbrev=False)
    parser.add_argument("issue")
    options = dict(dest="ops", metavar="X", add_help="add", remove_help="remove")
    options.update(overrides)
    rest.add_flag_pair(parser, "relates_to", "rel", **options)
    rest.add_flag_pair(parser, "labels", "label", **options)
    return parser


class TestFlagPair(unittest.TestCase):
    def test_flags_are_recorded_in_the_order_typed(self):
        args = pair_parser().parse_args(
            ["1", "--labels", "a", "--no-rel", "2", "--label", "--relates-to", "3"]
        )
        self.assertEqual(
            args.ops,
            [
                rest.FlagOp("labels", False, ("a",)),
                rest.FlagOp("relates_to", True, ("2",)),
                rest.FlagOp("labels", False, ()),
                rest.FlagOp("relates_to", False, ("3",)),
            ],
        )
        self.assertEqual([op.reads for op in args.ops], [False, False, True, False])

    def test_no_flags_records_nothing(self):
        self.assertIsNone(pair_parser().parse_args(["1"]).ops)

    def test_a_value_starting_with_a_dash_is_given_with_an_equals_sign(self):
        args = pair_parser().parse_args(["1", "--labels=-foo", "--no-labels=-bar"])
        self.assertEqual(
            args.ops,
            [rest.FlagOp("labels", False, ("-foo",)), rest.FlagOp("labels", True, ("-bar",))],
        )

    def test_spellings_drop_or_hyphenate_the_underscore(self):
        self.assertEqual(rest.spellings("relates_to"), ["relates_to", "relatesto", "relates-to"])
        self.assertEqual(rest.spellings("labels"), ["labels"])

    def test_a_parser_that_accepts_prefixes_is_refused(self):
        with self.assertRaises(ValueError):
            rest.add_flag_pair(
                argparse.ArgumentParser(),
                "labels",
                "label",
                dest="ops",
                metavar="X",
                add_help="",
                remove_help="",
            )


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
NOT_ACCESSIBLE = "Resource not accessible by integration"
HINT = "GitHub answers 403 (not 404) for a link that is not there, so it likely does not exist"
RELATIONSHIP = "/repos/o/r/issues/1/dependencies/blocked_by"
# Paths the helpers call that are not relationship endpoints: a label removal,
# the label add, and a comment.
NOT_RELATIONSHIPS = (
    "/repos/o/r/issues/1/labels/x",
    "/repos/o/r/issues/1/labels",
    "/repos/o/r/issues/comments/5",
)


class TestSessionRefusals(unittest.TestCase):
    """A 401 or 403 in a session is not about GITHUB_TOKEN, and must not say it is."""

    def describe(self, status, message, documentation_url, env=IN_SESSION, hint=""):
        payload = {"message": message, "documentation_url": documentation_url}
        with patch.dict(os.environ, env):
            return rest._describe_failure(status, payload, "", forbidden_hint=hint)

    def test_a_proxy_refusal_says_no_token_change_helps(self):
        for status in (401, 403):
            with self.subTest(status=status):
                line = self.describe(status, "sessions are bound to their repositories", PROXY_DOCS)
                self.assertIn(PROXY_REFUSED, line)
                self.assertNotIn("check that GITHUB_TOKEN", line)

    def test_a_proxy_refusal_is_not_read_as_a_missing_link(self):
        line = self.describe(403, NOT_ACCESSIBLE, PROXY_DOCS, hint=HINT)
        self.assertIn(PROXY_REFUSED, line)
        self.assertNotIn("does not exist", line)

    def test_a_github_refusal_names_the_proxy_credential_and_the_skill(self):
        for status in (401, 403):
            with self.subTest(status=status):
                line = self.describe(status, "Bad credentials", GITHUB_DOCS)
                self.assertIn(GITHUB_REFUSED, line)
                self.assertIn(SKILL, line)
                self.assertNotIn("set and valid", line)

    def test_a_hint_leads_ahead_of_the_session_credential(self):
        line = self.describe(403, NOT_ACCESSIBLE, GITHUB_DOCS, hint=HINT)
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
        line = self.describe(403, NOT_ACCESSIBLE, GITHUB_DOCS, env={}, hint=HINT)
        self.assertLess(line.index("does not exist"), line.index("issues: write"))
        self.assertNotIn("proxy", line)

    def test_a_hint_explains_the_403_whichever_credential_drew_it(self):
        """A GitHub App's token reads "...by integration", a fine-grained
        personal access token's "...by personal access token"."""
        for message in (NOT_ACCESSIBLE, "Resource not accessible by personal access token"):
            with self.subTest(message=message):
                line = self.describe(403, message, GITHUB_DOCS, env={}, hint=HINT)
                self.assertLess(line.index("does not exist"), line.index("issues: write"))

    def test_a_hint_explains_only_githubs_ambiguous_403(self):
        """Another 403 message, or another status, is not what the hint is about."""
        for status, message in ((403, "Must have admin rights to Repository."), (404, "Not Found")):
            with self.subTest(status=status):
                line = self.describe(status, message, GITHUB_DOCS, env={}, hint=HINT)
                self.assertNotIn("does not exist", line)

    def test_without_a_hint_a_403_is_a_permission_not_a_missing_link(self):
        """A missing label answers 404, and no add has been seen to answer this
        403 for an absent operand; without the caller's hint it is the permission."""
        outside = self.describe(403, NOT_ACCESSIBLE, GITHUB_DOCS, env={})
        self.assertNotIn("does not exist", outside)
        self.assertNotIn("link", outside)
        self.assertIn("token lacks permission", outside)
        inside = self.describe(403, NOT_ACCESSIBLE, GITHUB_DOCS)
        self.assertNotIn("does not exist", inside)
        self.assertNotIn("lacks permission", inside)
        self.assertIn(GITHUB_REFUSED, inside)

    def test_a_rate_limit_403_is_a_wait_not_a_permission_or_a_missing_link(self):
        """GitHub answers 403 for both kinds of rate limit, on every path.

        Through `api`, which decides what is a rate limit; a POST, so that the
        one refusal is what is reported.
        """
        for message in (
            "API rate limit exceeded for user ID 1.",
            "You have exceeded a secondary rate limit. Please wait a few minutes.",
        ):
            body = json.dumps({"message": message, "documentation_url": GITHUB_DOCS})
            for path in (RELATIONSHIP, *NOT_RELATIONSHIPS):
                for env in ({}, IN_SESSION):
                    with self.subTest(message=message, path=path, in_session=bool(env)):
                        opener = FakeOpener(http_error(403, body))
                        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, env):
                            with self.assertRaises(rest.ApiError) as caught:
                                rest.api("POST", path, "t")
                        line = caught.exception.message
                        self.assertIn("rate-limiting", line)
                        self.assertIn("not a permission problem", line)
                        self.assertNotIn("lacks permission", line)
                        self.assertNotIn("does not exist", line)
                        self.assertNotIn("GITHUB_TOKEN", line)
                        self.assertNotIn(GITHUB_REFUSED, line)

    def test_a_proxy_refusal_mentioning_a_rate_limit_stays_a_proxy_refusal(self):
        """Neither described as GitHub's limit nor retried as one."""
        body = json.dumps({"message": "rate limit on this session", "documentation_url": PROXY_DOCS})
        opener = FakeOpener(http_error(403, body))
        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, IN_SESSION):
            with patch("time.sleep") as slept, self.assertRaises(rest.ApiError) as caught:
                rest.api("GET", "/repos/o/r/issues/1", "")
        self.assertIn(PROXY_REFUSED, caught.exception.message)
        self.assertNotIn("rate-limiting", caught.exception.message)
        self.assertEqual(len(opener.calls), 1)
        slept.assert_not_called()

    def test_api_passes_its_hint_to_the_wording(self):
        body = json.dumps({"message": NOT_ACCESSIBLE})
        for hint, missing_link in ((HINT, True), ("", False)):
            with self.subTest(hint=hint):
                opener = FakeOpener(http_error(403, body))
                with patch.object(rest, "_OPENER", opener):
                    with self.assertRaises(rest.ApiError) as caught:
                        rest.api("DELETE", RELATIONSHIP, "t", forbidden_hint=hint)
                self.assertEqual("does not exist" in caught.exception.message, missing_link)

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
                rest.api(
                    "POST", "/repos/o/r/issues/1/dependencies/blocked_by", "t", {"issue_id": 2}
                )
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

    def test_a_5xx_that_persists_after_its_retry_raises(self):
        """Returning the status instead would let every removal report success."""
        for method in ("GET", "DELETE"):
            with self.subTest(method=method):
                body = '{"message": "Server Error"}'
                opener = FakeOpener(http_error(500, body), http_error(500, body))
                with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
                    with self.assertRaises(rest.ApiError) as caught:
                        rest.api(method, "/repos/o/r/issues/1/labels/x", "t")
                self.assertEqual(caught.exception.status, 500)
                self.assertIn("Server Error", caught.exception.message)
                self.assertEqual(len(opener.calls), 2)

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
        self.assertIn("rate-limiting", caught.exception.message)
        self.assertNotIn("lacks permission", caught.exception.message)

    def test_a_spent_quota_is_a_rate_limit_whatever_the_message_says(self):
        """The headers decide when the body does not name the limit."""
        headers = {
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": str(int(time.time()) + 3600),
        }
        opener = FakeOpener(http_error(403, '{"message": "Forbidden"}', headers))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("DELETE", "/repos/o/r/issues/1/labels/x", "t")
        self.assertIn("rate-limiting", caught.exception.message)
        self.assertNotIn("lacks permission", caught.exception.message)

    def test_a_secondary_limit_refused_again_after_its_retry_is_reported_as_one(self):
        body = '{"message": "You have exceeded a secondary rate limit."}'
        opener = FakeOpener(
            http_error(403, body, {"Retry-After": "1"}), http_error(403, body, {"Retry-After": "1"})
        )
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("GET", "/repos/o/r/issues/1/labels", "t")
        self.assertEqual(len(opener.calls), 2)
        self.assertIn("rate-limiting", caught.exception.message)
        self.assertNotIn("lacks permission", caught.exception.message)

    def test_a_429_from_the_session_proxy_is_the_proxys_not_githubs(self):
        body = json.dumps({"message": "Too many requests", "documentation_url": PROXY_DOCS})
        opener = FakeOpener(http_error(429, body), http_error(429, body))
        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, IN_SESSION):
            with patch("time.sleep"), self.assertRaises(rest.ApiError) as caught:
                rest.api("GET", "/repos/o/r/issues/1", "")
        self.assertIn(PROXY_REFUSED, caught.exception.message)
        self.assertNotIn("GitHub is rate-limiting", caught.exception.message)

    def test_a_rate_limit_named_only_in_the_message_is_retried_and_reported_as_one(self):
        """The retry and the wording come from one verdict, so they cannot disagree."""
        body = '{"message": "API rate limit exceeded for user ID 1."}'
        opener = FakeOpener(http_error(403, body), FakeResponse(200, '{"id": 1}'))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            self.assertEqual(rest.api("GET", "/repos/o/r/issues/1", "t"), (200, {"id": 1}))
        self.assertEqual(len(opener.calls), 2)
        opener = FakeOpener(http_error(403, body), http_error(403, body))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("GET", "/repos/o/r/issues/1", "t")
        self.assertIn("rate-limiting", caught.exception.message)

    def test_a_429_after_its_retry_is_reported_as_a_rate_limit(self):
        opener = FakeOpener(http_error(429, ""), http_error(429, ""))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("GET", "/repos/o/r/issues/1", "t")
        self.assertIn("rate-limiting", caught.exception.message)


class TestLostResponses(unittest.TestCase):
    """A timeout or dropped connection after sending is not a URLError, and
    must be retried and reported like one rather than escape as a traceback."""

    LOST = (
        lambda: TimeoutError("timed out"),
        lambda: http.client.RemoteDisconnected("Remote end closed connection without response"),
        lambda: ConnectionResetError(104, "Connection reset by peer"),
    )

    def test_a_lost_response_to_a_get_or_delete_is_retried(self):
        for lost in self.LOST:
            for method in ("GET", "DELETE"):
                with self.subTest(error=type(lost()).__name__, method=method):
                    opener = FakeOpener(lost(), FakeResponse(200, '{"id": 1}'))
                    with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
                        self.assertEqual(
                            rest.api(method, "/repos/o/r/issues/1", "t"), (200, {"id": 1})
                        )
                    self.assertEqual(len(opener.calls), 2)

    def test_a_response_lost_twice_is_reported_not_raised_raw(self):
        for lost in self.LOST:
            with self.subTest(error=type(lost()).__name__):
                opener = FakeOpener(lost(), lost())
                with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
                    with self.assertRaises(rest.ApiError) as caught:
                        rest.api("DELETE", "/repos/o/r/issues/comments/1", "t")
                self.assertEqual(caught.exception.status, 0)
                self.assertIn("was lost", caught.exception.message)
                self.assertNotIn("unknown", caught.exception.message)

    def test_a_lost_response_to_a_post_is_not_retried_and_says_the_outcome_is_unknown(self):
        opener = FakeOpener(TimeoutError("timed out"))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("POST", "/repos/o/r/issues/1/labels", "t", {"labels": ["x"]})
        self.assertEqual(len(opener.calls), 1)
        self.assertIn("whether it took effect is unknown", caught.exception.message)

    def test_a_body_cut_short_is_retried(self):
        class ShortBody(FakeResponse):
            def read(self):
                raise http.client.IncompleteRead(b"{", 10)

        opener = FakeOpener(ShortBody(200), FakeResponse(200, '{"id": 1}'))
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            self.assertEqual(rest.api("GET", "/repos/o/r/issues/1", "t"), (200, {"id": 1}))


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

        def api(method, path, token, body=None, **options):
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


class TestNotFound(unittest.TestCase):
    """A 404 is raised unless the caller reads it as an answer."""

    def test_a_404_is_raised_with_the_callers_hint_by_default(self):
        opener = FakeOpener(http_error(404, '{"message": "Not Found"}'))
        with patch.object(rest, "_OPENER", opener):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("POST", "/repos/o/r/issues/1/labels", "t", missing_hint="nothing was added")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.message, "HTTP 404: Not Found--nothing was added.")

    def test_a_404_with_no_body_names_the_endpoint(self):
        opener = FakeOpener(http_error(404, ""))
        with patch.object(rest, "_OPENER", opener):
            with self.assertRaises(rest.ApiError) as caught:
                rest.api("POST", "/repos/o/r/issues/1/labels", "t")
        self.assertEqual(caught.exception.message, "HTTP 404: the endpoint answered 404")

    def test_missing_ok_returns_the_404(self):
        opener = FakeOpener(http_error(404, '{"message": "No parent issue found"}'))
        with patch.object(rest, "_OPENER", opener):
            answer = rest.api("GET", "/repos/o/r/issues/1/parent", "t", missing_ok=True)
        self.assertEqual(answer, (404, {"message": "No parent issue found"}))


class TestFailureLines(unittest.TestCase):
    def test_a_response_with_no_body_does_not_render_the_status_twice(self):
        line = rest._describe_failure(404, None, "", fallback="the endpoint answered 404")
        self.assertEqual(line, "HTTP 404: the endpoint answered 404")

    def test_the_status_is_still_the_last_resort_when_no_fallback_is_given(self):
        self.assertEqual(rest._describe_failure(500, None, ""), "HTTP 500: HTTP 500")

    def test_a_body_still_wins_over_the_fallback(self):
        line = rest._describe_failure(404, {"message": "Not Found"}, "", fallback="unused")
        self.assertEqual(line, "HTTP 404: Not Found")


class TestImportFromAnywhere(unittest.TestCase):
    """Each helper finds `_gh_rest` beside it even when Python leaves the
    script's directory off `sys.path`."""

    def test_each_helper_starts_under_safe_path_and_isolated_mode(self):
        for script in ("gh_issue_link.py", "gh_label.py", "gh_comment.py"):
            path = os.path.join(BIN, script)
            for command, env in (
                ([sys.executable, path, "--help"], {"PYTHONSAFEPATH": "1"}),
                ([sys.executable, "-I", path, "--help"], {}),
            ):
                with self.subTest(script=script, command=command[1]):
                    done = subprocess.run(
                        command,
                        cwd=tempfile.gettempdir(),
                        env={**os.environ, **env},
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(done.returncode, 0, done.stderr)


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
