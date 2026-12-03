#!/usr/bin/env python3
"""Unit tests for list_labeled.py.

No test reaches GitHub: each passes `main` a `get` that serves canned pages by
URL, so the fixtures state the API shapes under test.
"""

import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import list_labeled as ll

REPO_URL = "https://api.github.com/repos/o/r"


def issue(
    number, title="t", labels=("orchestrate",), body=None, pr=False, repo_url=REPO_URL,
    state="open", merged=False,
):
    item = {
        "number": number,
        "title": title,
        "labels": [{"name": name} for name in labels],
        "body": body,
        "repository_url": repo_url,
        "state": state,
    }
    if pr:
        item["pull_request"] = {"url": "x", "merged_at": "2026-12-01T00:00:00Z" if merged else None}
    return item


def pull(number, ref, head_repo="o/r"):
    """The `pulls/{number}` page for a PR whose head is `ref` in `head_repo`."""
    return {REPO_URL + "/pulls/%d" % number: [{"head": {"ref": ref, "repo": {"full_name": head_repo}}}]}


def cross_reference(source):
    return {"event": "cross-referenced", "source": {"type": "issue", "issue": source}}


class FakeGitHub:
    """Serve the pages listed for a URL, or for a prefix ending in `?` or `timeline`.

    Every URL asked for is recorded.
    """

    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        for key, pages in self.pages.items():
            if url == key or (key.endswith(("?", "timeline")) and url.startswith(key)):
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
                        cross_reference(issue(40, body="Fixes #48", pr=True, state="closed", merged=True)),
                        cross_reference(issue(41, body="Fixes #48", pr=True, state="closed")),
                        cross_reference(issue(62, body="Fixes #48", pr=True)),
                        cross_reference(issue(63, body="Fixes #48", pr=True)),
                        cross_reference(issue(54, body="Fixes #48")),
                        cross_reference(
                            issue(9, body="Fixes o/r#48", pr=True, repo_url="https://api.github.com/repos/o/x")
                        ),
                    ],
                    [cross_reference(issue(61, body="resolves #48", pr=True))],
                ],
                **pull(60, "feature/issue-48-a"),
                **pull(53, "fix/issue-48-b"),
                **pull(61, "fix/issue-48-c"),
                **pull(62, "main", head_repo="someone/r"),
                **pull(63, "dependabot/npm_and_yarn/@types/node-20.11.0"),
            }
        )
        code, out, err = run(["o", "r", "orchestrate"], get)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out.splitlines(),
            [
                "#48\tissue\tAn issue\tlabels: orchestrate\tlinked PRs: #40 merged, #41 closed, "
                "#53 open on fix/issue-48-b, #61 open on fix/issue-48-c, #62 open from a fork, "
                "#63 open on a branch the dispatch form cannot carry",
                "#60\tpr\tA PR\tlabels: orchestrate, bug\tbranch: feature/issue-48-a"
                "\tlinked issues: #12, #48",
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
                **pull(60, "b"),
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

    def test_a_pr_from_a_fork_has_no_branch(self):
        get = FakeGitHub(
            {REPO_URL + "/issues?": [[issue(7, pr=True, labels=())]], **pull(7, "main", head_repo="x/r")}
        )
        _, out, _ = run(["o", "r", "x"], get)
        self.assertEqual(out, "#7\tpr\tt\tlabels: none\tbranch: none (fork)\tlinked issues: none\n")

    def test_a_pr_branch_the_form_cannot_carry_is_not_printed(self):
        for ref in ("a" * 65, "deps/@types/node", "feature/caf\u00e9", "x..y"):
            get = FakeGitHub({REPO_URL + "/issues?": [[issue(7, pr=True, labels=())]], **pull(7, ref)})
            _, out, _ = run(["o", "r", "x"], get)
            self.assertEqual(
                out,
                "#7\tpr\tt\tlabels: none\tbranch: none (name the dispatch form cannot carry)"
                "\tlinked issues: none\n",
                ref,
            )

    def test_branches_named_like_the_sentinels_are_printed(self):
        for ref in ("fork", "uncarriable", "a" * 64):
            get = FakeGitHub({REPO_URL + "/issues?": [[issue(7, pr=True, labels=())]], **pull(7, ref)})
            _, out, _ = run(["o", "r", "x"], get)
            self.assertIn("\tbranch: %s\t" % ref, out)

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

    def test_pagination_follows_the_next_link(self):
        responses = {
            "https://api.github.com/a": ([1], '<https://api.github.com/b>; rel="next", <x>; rel="last"'),
            "https://api.github.com/b": ([2], '<https://api.github.com/a>; rel="prev"'),
        }
        seen = []

        class Response(io.BytesIO):
            def __init__(self, url):
                body, link = responses[url]
                super().__init__(json.dumps(body).encode())
                self.headers = {"Link": link}

        def urlopen(request, timeout):
            seen.append((request.full_url, request.get_header("Authorization")))
            return Response(request.full_url)

        with mock.patch.object(ll.urllib.request, "urlopen", urlopen):
            pages = list(ll.get_pages("https://api.github.com/a", "t"))
        self.assertEqual(pages, [[1], [2]])
        self.assertEqual(
            seen, [("https://api.github.com/a", "Bearer t"), ("https://api.github.com/b", "Bearer t")]
        )

    def test_pagination_stays_on_the_api(self):
        with self.assertRaises(ValueError):
            next(ll.get_pages("https://example.com/repos/o/r/issues", "t"))


if __name__ == "__main__":
    unittest.main()
