#!/usr/bin/env python3
"""Unit tests for gh_label.py.

No test here touches the network: `_gh_rest.api` is replaced by a fake that
records each call. What the script shares with the other helpers (the token,
the 401, 403 and 500 handling, the session proxy, the reference parser) is
tested in test_gh_rest.py; these cover what the label script adds.
"""

import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import unittest
from unittest.mock import patch

from gh_rest_fakes import (  # noqa: F401 (setUpModule is found by unittest)
    BIN,
    IN_SESSION,
    FakeOpener,
    FakeResponse,
    http_error,
    run_main,
    settle,
    setUpModule,
)
from gh_rest_fakes import refused as refused_by

import _gh_rest as rest
import gh_label

OWNER = "aunger"
REPO = "dot-and-tilde"
ISSUE = f"{OWNER}/{REPO}#7"
BASE = f"/repos/{OWNER}/{REPO}/issues/7"


class FakeApi:
    """Records each call and answers from `answers`, keyed by (method, path).

    An answer is a (status, payload) pair, or an exception to raise. A call
    with no answer gets 200 and, for a GET, the labels in `labels`.
    """

    def __init__(self, labels=(), answers=None):
        self.labels = [{"name": name} for name in labels]
        self.answers = answers or {}
        self.calls = []

    def __call__(self, method, path, token, body=None, **options):
        self.calls.append((method, path, body))
        answer = self.answers.get((method, path.split("?")[0]))
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return settle(answer, **options)
        return 200, list(self.labels) if method == "GET" else []

    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]


def run(argv, fake, token="t0ken", env=None):
    return run_main(gh_label.main, argv, fake, token, env)


def refused(test, argv):
    return refused_by(test, gh_label.main, FakeApi(), argv)


class TestRemove(unittest.TestCase):
    def test_a_label_name_is_percent_encoded_in_the_delete_path(self):
        fake = FakeApi()
        code, out, err = run([ISSUE, "--no-labels", "changes requested", "a/b"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            fake.writes(),
            [
                ("DELETE", f"{BASE}/labels/changes%20requested", None),
                ("DELETE", f"{BASE}/labels/a%2Fb", None),
            ],
        )
        self.assertIn(f"Removed label 'changes requested' from {ISSUE}.", out)

    def test_a_removal_on_an_issue_that_does_not_exist_is_a_failure(self):
        """A DELETE's 404 is also GitHub's answer for a missing issue or repository."""
        fake = FakeApi(answers={("GET", f"{BASE}/labels"): (404, {"message": "Not Found"})})
        code, out, err = run([ISSUE, "--no-labels", "blocked"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("already absent", out)
        self.assertEqual(fake.writes(), [])
        self.assertIn("labels are unknown", err)

    def test_a_404_on_removal_counts_as_already_absent(self):
        fake = FakeApi(answers={("DELETE", f"{BASE}/labels/gone"): (404, {"message": "x"})})
        code, out, err = run([ISSUE, "--no-labels", "gone"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Label 'gone' already absent from {ISSUE}.", out)

    def test_a_refused_removal_fails_and_the_add_still_runs(self):
        error = rest.ApiError(403, "HTTP 403: Forbidden")
        fake = FakeApi(answers={("DELETE", f"{BASE}/labels/x"): error})
        code, out, err = run([ISSUE, "--no-labels", "x", "--labels", "y"], fake)
        self.assertEqual(code, 1)
        self.assertIn("removing label 'x'", err)
        self.assertIn("HTTP 403", err)
        self.assertIn(("POST", f"{BASE}/labels", {"labels": ["y"]}), fake.calls)

    def test_a_removal_that_keeps_failing_with_5xx_is_a_failure(self):
        """Through the real `api`: two 500s are an error, not a removed label."""
        body = '{"message": "Server Error"}'
        opener = FakeOpener(
            FakeResponse(200, '[{"name": "x"}]'), http_error(500, body), http_error(500, body)
        )
        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "_OPENER", opener), patch("time.sleep"):
            with patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = gh_label.main([ISSUE, "--no-labels", "x"])
        self.assertEqual(code, 1)
        self.assertNotIn("Removed", out.getvalue())
        self.assertIn("HTTP 500: Server Error", err.getvalue())

    def test_a_refused_removal_is_reported_as_a_permission_not_a_missing_link(self):
        """GitHub answers 404 for a missing label, so a 403 here is the permission.

        This runs through the real `api`, which names the permission for a 403
        unless the caller gives another likelier cause, and this one gives none.
        """
        body = json.dumps({"message": "Resource not accessible by integration"})
        opener = FakeOpener(FakeResponse(200, '[{"name": "x"}]'), http_error(403, body))
        err = io.StringIO()
        with patch.object(rest, "_OPENER", opener), patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = gh_label.main([ISSUE, "--no-labels", "x"])
        self.assertEqual(code, 1)
        self.assertIn("token lacks permission", err.getvalue())
        self.assertNotIn("link", err.getvalue())


class TestAdd(unittest.TestCase):
    def test_every_label_is_added_in_one_post(self):
        fake = FakeApi()
        code, out, err = run([ISSUE, "--labels", "a", "b", "--labels", "c", "a"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.writes(), [("POST", f"{BASE}/labels", {"labels": ["a", "b", "c"]})])
        self.assertIn(f"Added labels 'a', 'b', 'c' to {ISSUE}.", out)

    def test_removes_run_before_the_single_add_whatever_the_order_typed(self):
        fake = FakeApi()
        code, _, err = run(
            [ISSUE, "--labels", "orchestrating", "--no-labels", "orchestrate", "p2"], fake
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [call[:2] for call in fake.writes()],
            [
                ("DELETE", f"{BASE}/labels/orchestrate"),
                ("DELETE", f"{BASE}/labels/p2"),
                ("POST", f"{BASE}/labels"),
            ],
        )

    def test_a_404_on_the_add_is_a_failure(self):
        fake = FakeApi(answers={("POST", f"{BASE}/labels"): (404, {"message": "Not Found"})})
        code, out, err = run([ISSUE, "--labels", "a"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Added", out)
        self.assertIn("not found", err)

    def test_a_label_the_repository_does_not_define_is_refused_before_any_write(self):
        """GitHub would create it, so `--labels changes requested` unquoted, split in
        two, would apply 'changes' and 'requested' in place of the label meant."""
        undefined = (404, {"message": "Not Found"})
        fake = FakeApi(
            answers={
                ("GET", f"/repos/{OWNER}/{REPO}/labels/changes"): undefined,
                ("GET", f"/repos/{OWNER}/{REPO}/labels/requested"): undefined,
            }
        )
        code, _, err = run([ISSUE, "--no-labels", "x", "--labels", "changes", "requested"], fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.writes(), [])
        self.assertIn("label 'changes', 'requested' is not defined", err)

    def test_a_defined_label_is_looked_up_by_its_encoded_name(self):
        fake = FakeApi()
        code, _, err = run([ISSUE, "--labels", "changes done"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(("GET", f"/repos/{OWNER}/{REPO}/labels/changes%20done", None), fake.calls)

    def test_an_empty_blank_or_dot_label_is_refused_before_any_call(self):
        """Each would address the labels collection: a removal of `.` collapses to
        GitHub's "remove all labels", and its lookup to the repository's list."""
        for label in ("", " ", ".", ".."):
            for flag in ("--labels", "--no-labels"):
                with self.subTest(flag=flag, label=label):
                    fake = FakeApi(labels=["bug"])
                    code, _, err = run([ISSUE, f"{flag}={label}"], fake)
                    self.assertEqual(code, 1)
                    self.assertEqual(fake.calls, [])
                    self.assertIn("may not be empty, blank, '.' or '..'", err)

    def test_a_label_both_added_and_removed_is_refused_before_any_call(self):
        fake = FakeApi()
        code, _, err = run([ISSUE, "--labels", "a", "b", "--no-labels", "b"], fake)
        self.assertEqual(code, 1)
        self.assertIn("'b' cannot be both added and removed", err)
        self.assertEqual(fake.calls, [])

    def test_a_label_starting_with_a_dash_is_given_with_an_equals_sign(self):
        fake = FakeApi()
        code, _, err = run([ISSUE, "--labels=-foo"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.writes(), [("POST", f"{BASE}/labels", {"labels": ["-foo"]})])


class TestCommandLine(unittest.TestCase):
    def test_label_and_no_label_are_aliases(self):
        fake = FakeApi()
        code, _, err = run([ISSUE, "--no-label", "x", "--label", "y"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            fake.writes(),
            [("DELETE", f"{BASE}/labels/x", None), ("POST", f"{BASE}/labels", {"labels": ["y"]})],
        )

    def test_a_prefix_of_a_flag_is_refused(self):
        for flag in ("--lab", "--no-lab", "--dry", "--js"):
            with self.subTest(flag=flag):
                self.assertIn("unrecognized arguments", refused(self, [ISSUE, flag, "x"]))

    def test_a_removal_with_no_labels_is_an_error(self):
        self.assertIn("expected", refused(self, [ISSUE, "--no-labels"]))

    def test_json_is_refused_on_a_call_that_writes(self):
        self.assertIn("--json", refused(self, [ISSUE, "--labels", "a", "--json"]))

    def test_a_bare_issue_resolves_against_the_origin_remote(self):
        with patch.object(rest, "origin_repo", return_value=(OWNER, REPO)):
            fake = FakeApi()
            code, out, err = run(["7", "--labels", "a"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.writes(), [("POST", f"{BASE}/labels", {"labels": ["a"]})])
        self.assertIn(ISSUE, out)

    def test_a_pull_request_url_is_accepted(self):
        fake = FakeApi()
        code, _, err = run([f"https://github.com/{OWNER}/{REPO}/pull/7", "--labels", "a"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.writes(), [("POST", f"{BASE}/labels", {"labels": ["a"]})])

    def test_a_comment_url_is_refused(self):
        fake = FakeApi()
        url = f"https://github.com/{OWNER}/{REPO}/issues/7#issuecomment-5"
        code, _, err = run([url, "--labels", "a"], fake)
        self.assertEqual(code, 1)
        self.assertIn("comment", err)
        self.assertEqual(fake.calls, [])

    def test_a_missing_token_is_reported_before_any_call(self):
        fake = FakeApi()
        code, _, err = run([ISSUE, "--labels", "a"], fake, token="")
        self.assertEqual(code, 1)
        self.assertIn("GITHUB_TOKEN", err)
        self.assertEqual(fake.calls, [])

    def test_a_missing_token_is_not_an_error_in_a_session(self):
        fake = FakeApi()
        code, _, err = run([ISSUE, "--labels", "a"], fake, token="", env=IN_SESSION)
        self.assertEqual(code, 0, err)

    def test_script_is_executable(self):
        self.assertTrue(os.stat(os.path.join(BIN, "gh_label.py")).st_mode & stat.S_IXUSR)


class TestRead(unittest.TestCase):
    def test_no_flags_reads_the_labels_and_writes_nothing(self):
        for argv in ([ISSUE], [ISSUE, "--labels"], [ISSUE, "--label"]):
            with self.subTest(argv=argv):
                fake = FakeApi(labels=["bug", "p2"])
                code, out, err = run(argv, fake)
                self.assertEqual(code, 0, err)
                self.assertEqual(fake.writes(), [])
                self.assertEqual([call[1].split("?")[0] for call in fake.calls], [f"{BASE}/labels"])
                self.assertIn(f"{ISSUE} labels (2):", out)
                self.assertIn("    p2", out)
                self.assertIn("Nothing was written", err)

    def test_an_issue_without_labels_reads_as_none(self):
        code, out, err = run([ISSUE], FakeApi())
        self.assertEqual(code, 0, err)
        self.assertIn(f"{ISSUE} labels: none", out)

    def test_a_404_read_is_a_failure_not_none(self):
        fake = FakeApi(answers={("GET", f"{BASE}/labels"): (404, {"message": "Not Found"})})
        code, out, err = run([ISSUE], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("none", out)
        self.assertIn("labels are unknown", err)

    def test_a_flag_with_no_values_in_a_call_that_writes_is_refused(self):
        """`--no-labels orchestrate --labels` with its label lost must not remove
        `orchestrate`, read, and exit 0."""
        for argv in (
            [ISSUE, "--no-labels", "orchestrate", "--labels"],
            [ISSUE, "--labels", "--labels", "a"],
        ):
            with self.subTest(argv=argv):
                err = refused(self, argv)
                self.assertIn("--labels was given no values in a call that writes", err)

    def test_json_prints_the_labels_as_github_returned_them(self):
        code, out, err = run([ISSUE, "--json"], FakeApi(labels=["bug"]))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"issue": ISSUE, "labels": [{"name": "bug"}]})
        self.assertIn("Nothing was written", err)


class TestUnencodableOutput(unittest.TestCase):
    def test_a_label_the_console_cannot_encode_does_not_fail_the_write(self):
        """On a cp1252 stdout an emoji label is escaped, not raised after the POST."""
        program = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "import _gh_rest as rest, gh_label;"
            "rest.api = lambda *a, **k: (200, []);"
            "sys.exit(gh_label.main(['o/r#7', '--labels', '\\U0001f41b bug']))"
        )
        done = subprocess.run(
            [sys.executable, "-c", program, BIN],
            env={**os.environ, "PYTHONIOENCODING": "cp1252", "GITHUB_TOKEN": "t"},
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(b"Added labels", done.stdout)


class TestDryRun(unittest.TestCase):
    def test_dry_run_writes_nothing_but_reports_each_change(self):
        fake = FakeApi(labels=["x"])
        code, out, err = run([ISSUE, "--no-labels", "x", "--labels", "y", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.writes(), [])
        self.assertIn(f"Would remove label 'x' from {ISSUE}.", out)
        self.assertIn(f"Would add labels 'y' to {ISSUE}.", out)

    def test_dry_run_previews_an_absent_label_as_the_real_run_reports_it(self):
        fake = FakeApi(labels=["bug"])
        code, out, err = run([ISSUE, "--no-labels", "x", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Label 'x' already absent from {ISSUE}.", out)
        self.assertNotIn("Would remove", out)

    def test_dry_run_matches_a_label_in_any_case_as_github_does(self):
        fake = FakeApi(labels=["bug"])
        code, out, err = run([ISSUE, "--no-labels", "Bug", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Would remove label 'Bug' from {ISSUE}.", out)

    def test_dry_run_on_an_issue_that_cannot_be_read_fails_as_the_real_run_does(self):
        fake = FakeApi(answers={("GET", f"{BASE}/labels"): (404, {"message": "Not Found"})})
        code, out, err = run([ISSUE, "--no-labels", "x", "--labels", "y", "--dry-run"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Would", out)
        self.assertEqual(fake.writes(), [])
        self.assertIn("labels are unknown", err)


if __name__ == "__main__":
    unittest.main()
