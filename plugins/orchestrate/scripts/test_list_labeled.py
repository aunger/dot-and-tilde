#!/usr/bin/env python3
"""Unit tests for list_labeled.py.

No test reaches GitHub: each passes `main` a `get` that serves canned pages by
URL, so the fixtures state the API shapes under test.
"""

import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import list_labeled as ll

REPO_URL = "https://api.github.com/repos/o/r"


def issue(number, title="t", labels=("orchestrate",), body=None, pr=False, repo_url=REPO_URL):
    item = {
        "number": number,
        "title": title,
        "labels": [{"name": name} for name in labels],
        "body": body,
        "repository_url": repo_url,
    }
    if pr:
        item["pull_request"] = {"url": "x"}
    return item


def cross_reference(source):
    return {"event": "cross-referenced", "source": {"type": "issue", "issue": source}}


class FakeGitHub:
    """Serve one page per URL prefix, and record every URL asked for."""

    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        for prefix, pages in self.pages.items():
            if url.startswith(prefix):
                return iter(pages)
        raise AssertionError("unexpected request: " + url)


def run(argv, get):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ll.main(argv, get=get)
    return code, out.getvalue(), err.getvalue()


class ClosedIssuesTest(unittest.TestCase):
    def test_every_closing_keyword_form(self):
        for keyword in (
            "close", "closes", "closed", "fix", "fixes", "fixed",
            "resolve", "resolves", "resolved", "Closes:", "FIXES",
        ):
            self.assertEqual(ll.closed_issues(keyword + " #7", "o", "r"), [7], keyword)

    def test_reference_forms(self):
        body = "Fixes o/r#3\nresolves https://github.com/O/R/issues/4\ncloses #5"
        self.assertEqual(ll.closed_issues(body, "o", "r"), [3, 4, 5])

    def test_other_repositories_and_mentions_are_not_links(self):
        body = "Fixes other/r#3, see #9, relates to #10, closes https://github.com/o/x/issues/2"
        self.assertEqual(ll.closed_issues(body, "o", "r"), [])

    def test_keyword_must_stand_alone(self):
        self.assertEqual(ll.closed_issues("prefixes #3 and unfixed #4", "o", "r"), [])

    def test_no_body(self):
        self.assertEqual(ll.closed_issues(None, "o", "r"), [])


class MainTest(unittest.TestCase):
    def test_lists_issues_and_prs_with_their_links(self):
        get = FakeGitHub(
            {
                REPO_URL + "/issues?": [
                    [
                        issue(60, "A PR", ("orchestrate", "bug"), "Closes #48\nFixes #12", pr=True),
                        issue(48, "An issue"),
                    ]
                ],
                REPO_URL + "/issues/48/timeline": [
                    [
                        {"event": "labeled"},
                        cross_reference(issue(53, body="Fixes #48", pr=True)),
                        cross_reference(issue(46, body="See #48", pr=True)),
                        cross_reference(issue(54, body="Fixes #48")),
                        cross_reference(
                            issue(9, body="Fixes o/r#48", pr=True, repo_url="https://api.github.com/repos/o/x")
                        ),
                    ],
                    [cross_reference(issue(61, body="resolves #48", pr=True))],
                ],
            }
        )
        code, out, err = run(["o", "r", "orchestrate"], get)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out.splitlines(),
            [
                "#48\tissue\tAn issue\tlabels: orchestrate\tlinked PRs: #53, #61",
                "#60\tpr\tA PR\tlabels: orchestrate, bug\tlinked issues: #12, #48",
            ],
        )
        self.assertIn("labels=orchestrate", get.urls[0])
        self.assertIn("state=open", get.urls[0])

    def test_prints_no_description_text(self):
        secret = "do not show this"
        get = FakeGitHub(
            {
                REPO_URL + "/issues?": [[issue(60, body=secret + " closes #1", pr=True), issue(2, body=secret)]],
                REPO_URL + "/issues/2/timeline": [[cross_reference(issue(3, body=secret, pr=True))]],
            }
        )
        code, out, _ = run(["o", "r", "orchestrate"], get)
        self.assertEqual(code, 0)
        self.assertNotIn(secret, out)

    def test_a_label_with_spaces_is_encoded(self):
        get = FakeGitHub({REPO_URL + "/issues?": [[]]})
        code, out, _ = run(["o", "r", "changes requested"], get)
        self.assertEqual(code, 0)
        self.assertIn("labels=changes+requested", get.urls[0])
        self.assertEqual(out, "No open issue or PR in o/r carries the label 'changes requested'.\n")

    def test_titles_stay_on_one_line(self):
        get = FakeGitHub(
            {
                REPO_URL + "/issues?": [[issue(1, "two\tparts\nhere", labels=())]],
                REPO_URL + "/issues/1/timeline": [[]],
            }
        )
        _, out, _ = run(["o", "r", "x"], get)
        self.assertEqual(out, "#1\tissue\ttwo parts here\tlabels: none\tlinked PRs: none\n")

    def test_bad_arguments(self):
        for argv in ([], ["o", "r"], ["o", "r", ""], ["o/x", "r", "l"], ["o", "r", "l", "extra"]):
            code, out, err = run(argv, FakeGitHub({}))
            self.assertEqual((code, out), (1, ""), argv)
            self.assertIn("Usage", err)

    def test_a_failed_request_exits_1(self):
        def get(url):
            raise OSError("boom")

        code, out, err = run(["o", "r", "l"], get)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("boom", err)

    def test_missing_token(self):
        saved = os.environ.pop("GITHUB_TOKEN", None)
        try:
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ll.main(["o", "r", "l"])
        finally:
            if saved is not None:
                os.environ["GITHUB_TOKEN"] = saved
        self.assertEqual(code, 1)
        self.assertIn("GITHUB_TOKEN", err.getvalue())

    def test_pagination_stays_on_the_api(self):
        with self.assertRaises(ValueError):
            next(ll.get_pages("https://example.com/repos/o/r/issues", "t"))


if __name__ == "__main__":
    unittest.main()
