#!/usr/bin/env python3
"""Unit tests for gh_comment.py.

No test here touches the network: `_gh_rest.api` is replaced by a fake that
records each call. What the script shares with the other helpers (the token,
the 401, 403 and 500 handling, the session proxy, the reference parser) is
tested in test_gh_rest.py; these cover what the comment script adds.
"""

import contextlib
import io
import json
import os
import stat
import unittest
from unittest.mock import patch

from gh_rest_fakes import (  # noqa: F401 (setUpModule is found by unittest)
    BIN,
    IN_SESSION,
    FakeOpener,
    FakeResponse,
    http_error,
    refused,
    run_main,
    settle,
    setUpModule,
)

import _gh_rest as rest
import gh_comment

OWNER = "aunger"
REPO = "dot-and-tilde"
URL = f"https://github.com/{OWNER}/{REPO}/issues/45#issuecomment-123"
PATH = f"/repos/{OWNER}/{REPO}/issues/comments/123"
COMMENT = {
    "id": 123,
    "body": "A throwaway comment.",
    "html_url": URL,
    "issue_url": f"https://api.github.com/repos/{OWNER}/{REPO}/issues/45",
    "user": {"login": "octocat"},
    "created_at": "2026-12-18T00:00:00Z",
}


class FakeApi:
    """Records each call; a GET answers the comment, a DELETE 204, unless `answers` says."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def __call__(self, method, path, token, body=None, **options):
        self.calls.append((method, path))
        answer = self.answers.get((method, path))
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return settle(answer, **options)
        if method == "GET":
            # The comment the path names, as GitHub answers with its own id.
            return 200, dict(COMMENT, id=int(path.rsplit("/", 1)[1]))
        return 204, None


def run(argv, fake, token="t0ken", env=None):
    return run_main(gh_comment.main, argv, fake, token, env)


class TestRead(unittest.TestCase):
    def test_no_flags_reads_and_never_deletes(self):
        fake = FakeApi()
        code, out, err = run([URL], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [("GET", PATH)])
        self.assertIn(f"Comment 123 on {OWNER}/{REPO}#45, by octocat", out)
        self.assertIn("A throwaway comment.", out)
        self.assertIn("Nothing was deleted", err)

    def test_json_prints_the_comment_as_github_returned_it(self):
        code, out, err = run([URL, "--json"], FakeApi())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), COMMENT)

    def test_a_missing_comment_is_a_failure(self):
        fake = FakeApi(answers={("GET", PATH): (404, {"message": "Not Found"})})
        code, _, err = run([URL], fake)
        self.assertEqual(code, 1)
        self.assertIn("comment 123 not found", err)


class TestDelete(unittest.TestCase):
    def test_delete_reads_the_comment_then_deletes_it(self):
        fake = FakeApi()
        code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [("GET", PATH), ("DELETE", PATH)])
        self.assertIn(f"Deleted comment 123 on {OWNER}/{REPO}#45, by octocat", out)
        self.assertNotIn("already gone", out)

    def test_a_comment_the_read_cannot_find_is_a_failure_and_not_deleted(self):
        """A wrong id or repository fails, rather than passing for a delete."""
        fake = FakeApi(answers={("GET", PATH): (404, {"message": "Not Found"})})
        code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Deleted", out)
        self.assertIn("not found", err)
        self.assertEqual(fake.calls, [("GET", PATH)])

    def test_a_read_that_returns_another_object_is_a_failure_and_not_deleted(self):
        """Only the comment itself licenses the delete, not any object at the path."""
        repository = {"id": 1444590488, "full_name": f"{OWNER}/{REPO}"}
        fake = FakeApi(answers={("GET", PATH): (200, repository)})
        code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Deleted", out)
        self.assertEqual(fake.calls, [("GET", PATH)])

    def test_a_404_on_the_delete_is_success_once_a_second_read_finds_it_gone(self):
        """The comment existed a moment ago and is gone now: the goal state."""

        class GoneAfterDelete(FakeApi):
            def __call__(self, method, path, token, body=None, **options):
                if method == "GET" and ("DELETE", PATH) in self.calls:
                    self.calls.append((method, path))
                    return settle((404, {"message": "Not Found"}), **options)
                return super().__call__(method, path, token, body, **options)

        fake = GoneAfterDelete(answers={("DELETE", PATH): (404, {"message": "Not Found"})})
        code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [("GET", PATH), ("DELETE", PATH), ("GET", PATH)])
        self.assertIn("Deleted comment 123", out)
        self.assertIn("already gone", out)

    def test_a_404_on_the_delete_of_a_comment_still_there_is_a_failure(self):
        """GitHub can answer 404 for a write it refuses; the comment then remains."""
        fake = FakeApi(answers={("DELETE", PATH): (404, {"message": "Not Found"})})
        with patch("time.sleep") as slept:
            code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Deleted", out)
        self.assertIn("not deleted", err)
        # Read once more after a pause before calling the delete refused.
        self.assertEqual(
            fake.calls, [("GET", PATH), ("DELETE", PATH), ("GET", PATH), ("GET", PATH)]
        )
        slept.assert_called_once_with(rest.RETRY_DELAY_SECONDS)

    def test_a_stale_read_after_the_delete_does_not_fail_a_delete_that_worked(self):
        """A read served just after the delete can still find the comment."""

        class StaleOnce(FakeApi):
            """The first read after the delete still finds the comment; the next does not."""

            def __call__(self, method, path, token, body=None, **options):
                if method == "GET" and self.calls.count(("GET", PATH)) >= 2:
                    self.calls.append((method, path))
                    return settle((404, {"message": "Not Found"}), **options)
                return super().__call__(method, path, token, body, **options)

        fake = StaleOnce(answers={("DELETE", PATH): (404, {"message": "Not Found"})})
        with patch("time.sleep"):
            code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("already gone", out)

    def test_a_failed_check_after_a_delete_404_says_the_delete_answered_404(self):
        """The reader must learn the comment is probably gone, not only that a read failed."""

        class CheckFails(FakeApi):
            def __call__(self, method, path, token, body=None, **options):
                if method == "GET" and ("DELETE", PATH) in self.calls:
                    self.calls.append((method, path))
                    raise rest.ApiError(502, "HTTP 502: Server Error")
                return super().__call__(method, path, token, body, **options)

        fake = CheckFails(answers={("DELETE", PATH): (404, {"message": "Not Found"})})
        code, out, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Deleted", out)
        self.assertIn("answered 404, so it is probably gone", err)
        self.assertIn("HTTP 502: Server Error", err)

    def test_a_retried_delete_whose_first_response_was_lost_is_success(self):
        """`api` retries a DELETE once after a 502; the comment the first
        attempt deleted then answers 404, which must not read as a failure."""
        opener = FakeOpener(
            FakeResponse(200, json.dumps(COMMENT)),
            http_error(502),
            http_error(404, "{}"),
            http_error(404, "{}"),
        )
        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = gh_comment.main([URL, "--delete"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(
            [method for method, _ in opener.calls], ["GET", "DELETE", "DELETE", "GET"]
        )
        self.assertIn("Deleted comment 123", out.getvalue())

    def test_a_delete_whose_response_times_out_is_retried(self):
        """The lost response the retry exists for is as often a timeout as a 502."""
        opener = FakeOpener(
            FakeResponse(200, json.dumps(COMMENT)),
            TimeoutError("timed out"),
            http_error(404, "{}"),
            http_error(404, "{}"),
        )
        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = gh_comment.main([URL, "--delete"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(
            [method for method, _ in opener.calls], ["GET", "DELETE", "DELETE", "GET"]
        )

    def test_a_delete_that_keeps_failing_with_5xx_is_a_failure(self):
        """Through the real `api`: two 500s are an error, not a deleted comment."""
        body = '{"message": "Server Error"}'
        opener = FakeOpener(
            FakeResponse(200, json.dumps(COMMENT)), http_error(500, body), http_error(500, body)
        )
        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = gh_comment.main([URL, "--delete"])
        self.assertEqual(code, 1)
        self.assertNotIn("Deleted", out.getvalue())
        self.assertIn("HTTP 500: Server Error", err.getvalue())

    def test_a_refused_delete_is_reported(self):
        fake = FakeApi(answers={("DELETE", PATH): rest.ApiError(403, "HTTP 403: Forbidden")})
        code, _, err = run([URL, "--delete"], fake)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 403", err)

    def test_dry_run_reads_and_says_what_would_be_deleted(self):
        fake = FakeApi()
        code, out, err = run([URL, "--delete", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [("GET", PATH)])
        self.assertIn(f"Would delete comment 123 on {OWNER}/{REPO}#45, by octocat", out)

    def test_json_is_refused_with_delete(self):
        refused(self, gh_comment.main, FakeApi(), [URL, "--delete", "--json"])


class TestReferences(unittest.TestCase):
    def test_a_comment_url_gives_the_comment_id_and_repository(self):
        fake = FakeApi()
        url = "https://github.com/octo/other/pull/9#issuecomment-77"
        code, _, err = run([url, "--delete"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            fake.calls,
            [
                ("GET", "/repos/octo/other/issues/comments/77"),
                ("DELETE", "/repos/octo/other/issues/comments/77"),
            ],
        )

    def test_a_bare_id_resolves_against_the_origin_remote(self):
        fake = FakeApi()
        with patch.object(rest, "origin_repo", return_value=(OWNER, REPO)):
            code, _, err = run(["123"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [("GET", PATH)])

    def test_refused_references_make_no_call(self):
        for ref in (
            f"https://github.com/{OWNER}/{REPO}/pull/45#discussion_r123",
            f"https://github.com/{OWNER}/{REPO}/issues/45",
            f"{URL}/",
            "#123",
        ):
            with self.subTest(ref=ref):
                fake = FakeApi()
                code, _, err = run([ref, "--delete"], fake)
                self.assertEqual(code, 1)
                self.assertIn("Error:", err)
                self.assertEqual(fake.calls, [])

    def test_a_missing_token_is_reported_before_any_call(self):
        fake = FakeApi()
        code, _, err = run([URL, "--delete"], fake, token="")
        self.assertEqual(code, 1)
        self.assertIn("GITHUB_TOKEN", err)
        self.assertEqual(fake.calls, [])

    def test_a_missing_token_is_not_an_error_in_a_session(self):
        code, _, err = run([URL], FakeApi(), token="", env=IN_SESSION)
        self.assertEqual(code, 0, err)

    def test_script_is_executable(self):
        self.assertTrue(os.stat(os.path.join(BIN, "gh_comment.py")).st_mode & stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
