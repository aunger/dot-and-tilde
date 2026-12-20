#!/usr/bin/env python3
"""Unit tests for gh_issue_link.py.

No test here touches the network: `_gh_rest.api` is replaced by a fake that
records each call and answers from an in-memory model of the three link
families. Under test are the command line, id resolution, the inversion of
`--blocking` and `--parent` onto the other issue's endpoint, idempotence, the
guards, and the reporting. The REST plumbing and the reference parser the script shares with
the other helpers are tested in test_gh_rest.py.

GitHub serves no write for the `blocking` direction, so an inversion bug would
record a dependency backwards: right in the report, wrong in the sidebar.
"""

import contextlib
import io
import json
import os
import stat
import unittest
from unittest.mock import patch

from gh_rest_fakes import BIN, IN_SESSION, refusal, run_main, settle, setUpModule  # noqa: F401
from gh_rest_fakes import refused as refused_by

import _gh_rest as rest
import gh_issue_link as gil

OWNER = "aunger"
REPO = "gallery-button-for-pixel-camera"
NOT_ACCESSIBLE = "Resource not accessible by integration"


def issue_payload(number, id_=None, title=None, state="open", pull_request=False):
    payload = {
        "number": number,
        "id": id_ if id_ is not None else 1000 + number,
        "title": title or f"Issue {number}",
        "state": state,
    }
    if pull_request:
        payload["pull_request"] = {"url": "https://example.invalid"}
    return payload


class FakeApi:
    """A stand-in for `_gh_rest.api` backed by an in-memory link model.

    `links` is keyed by (family, owner, repo, number)--the holder of the
    link--and holds the set of linked issue ids, which is exactly the shape the
    real membership endpoints return.

    `errors` maps (method, path) to an exception to raise, or to a (status,
    payload) refusal, which is worded as `api` would word it for the options
    the caller passed.
    """

    def __init__(self, issues=None, links=None, errors=None, not_found=()):
        self.issues = issues or {}
        self.links = links or {}
        self.errors = errors or {}
        # (method, path) pairs the real API answers 404 for. `api` raises a
        # 404 unless its caller allows one, so these pin which callers do.
        self.not_found = set(not_found)
        self.calls = []

    def __call__(self, method, path, token, body=None, **options):
        self.calls.append((method, path, body))
        return settle(self._answer(method, path, body, options), **options)

    def _answer(self, method, path, body, options):
        """The (status, payload) the real endpoint would answer."""
        for (err_method, err_path), error in self.errors.items():
            if err_method == method and err_path == path:
                if isinstance(error, tuple):
                    raise refusal(*error, **options)
                raise error

        if (method, path.split("?")[0]) in self.not_found:
            return 404, {"message": "Not Found"}

        # GET /repos/{o}/{r}/issues/{n}
        parts = path.strip("/").split("/")
        if method == "GET" and len(parts) == 5 and parts[3] == "issues":
            key = (parts[1], parts[2], int(parts[4]))
            if key not in self.issues:
                return 404, {"message": "Not Found"}
            return 200, self.issues[key]

        # The two read-only views are derived from the same model, by looking
        # up the inverse of a stored link--which is exactly how GitHub
        # presents them, and keeps the `show` tests honest.
        inverse = self._inverse_view(method, path)
        if inverse is not None:
            return inverse

        related = self._related(method, path, body)
        if related is not None:
            return related

        family, holder, tail = self._route(method, path)
        if family is None:
            raise AssertionError(f"unexpected call: {method} {path}")

        members = self.links.setdefault((family,) + holder, set())
        if method == "GET":
            return 200, [self.issues[k] for k in self.issues if self.issues[k]["id"] in members]
        if method == "POST":
            if family == "dependency":
                members.add(body["issue_id"])
                return 201, {}
            return self._adopt(holder, members, body)
        if method == "DELETE":
            target = tail if tail is not None else body["sub_issue_id"]
            members.discard(target)
            return 204, None
        raise AssertionError(f"unexpected method {method}")

    def _adopt(self, holder, members, body):
        """POST .../sub_issues, enforcing GitHub's one-parent-per-issue rule.

        Without this the fake would accept a second parent that the real API
        refuses with 422, and the guard against silently moving a sub-issue
        would have nothing to fail against.
        """
        operand = body["sub_issue_id"]
        others = [
            key
            for key, ids in self.links.items()
            if key[0] == "sub-issue" and key[1:] != holder and operand in ids
        ]
        if others and not body.get("replace_parent"):
            raise rest.ApiError(
                422,
                "HTTP 422: An error occurred while adding the sub-issue to the parent issue. "
                "Sub issue may only have one parent",
            )
        for key in others:
            self.links[key].discard(operand)
        members.add(operand)
        return 201, {}

    def _issue_by_id(self, id_):
        for payload in self.issues.values():
            if payload["id"] == id_:
                return payload
        return None

    def _holders_linking(self, family, target_id):
        """Every holder whose link set contains `target_id`, as issue payloads."""
        found = []
        for (link_family, owner, repo, number), members in self.links.items():
            if link_family == family and target_id in members:
                payload = self.issues.get((owner, repo, number))
                if payload is not None:
                    found.append(payload)
        return found

    def _inverse_view(self, method, path):
        """Answer the two endpoints that have no write side."""
        parts = path.split("?")[0].strip("/").split("/")
        if method != "GET" or len(parts) < 6 or parts[3] != "issues":
            return None
        subject = self.issues.get((parts[1], parts[2], int(parts[4])))
        rest = parts[5:]
        if rest[:2] == ["dependencies", "blocking"]:
            if subject is None:
                return 404, {"message": "Not Found"}
            return 200, self._holders_linking("dependency", subject["id"])
        if rest == ["parent"]:
            parents = self._holders_linking("sub-issue", subject["id"]) if subject else []
            if not parents:
                return 404, {"message": "No parent issue found"}
            return 200, parents[0]
        return None

    def _related(self, method, path, body):
        """Answer `.../relates_to`, which reads and writes the same from both sides.

        A link is stored once, under the issue it was written to, and every
        read and delete looks on both sides, as GitHub does: a link written to
        #91 lists on #90 and can be removed from #90.
        """
        parts = path.split("?")[0].strip("/").split("/")
        if len(parts) < 6 or parts[3] != "issues" or parts[5] != "relates_to":
            return None
        holder = (parts[1], parts[2], int(parts[4]))
        subject = self.issues.get(holder)
        if subject is None:
            return 404, {"message": "Not Found"}

        def related_ids():
            """Every id linked to the subject, from whichever side it was written."""
            found = set()
            for (family, *key), ids in self.links.items():
                if family != "related":
                    continue
                holder_id = self.issues.get(tuple(key), {}).get("id")
                if holder_id == subject["id"]:
                    found |= ids
                elif subject["id"] in ids:
                    found.add(holder_id)
            return found

        if method == "GET":
            ids = related_ids()
            return 200, [p for p in self.issues.values() if p["id"] in ids]
        if method == "POST":
            if body["issue_id"] in related_ids():
                raise rest.ApiError(
                    422, "HTTP 422: Validation Failed (The relationship already exists.)"
                )
            self.links.setdefault(("related",) + holder, set()).add(body["issue_id"])
            return 201, {}
        if method == "DELETE":
            other_id = int(parts[6])
            if self._issue_by_id(other_id) is None:
                return 404, {"message": "Not Found"}
            for (family, *key), ids in self.links.items():
                if family != "related":
                    continue
                holder_id = self.issues.get(tuple(key), {}).get("id")
                if holder_id == subject["id"]:
                    ids.discard(other_id)
                elif holder_id == other_id:
                    ids.discard(subject["id"])
            # GitHub answers 200 whether or not the link was there.
            return 200, None
        raise AssertionError(f"unexpected method {method}")

    def _route(self, method, path):
        """Map a link endpoint onto (family, holder key, trailing id)."""
        parts = path.split("?")[0].strip("/").split("/")
        if len(parts) < 6 or parts[3] != "issues":
            return None, None, None
        holder = (parts[1], parts[2], int(parts[4]))
        rest = parts[5:]
        if rest[:2] == ["dependencies", "blocked_by"]:
            tail = int(rest[2]) if len(rest) > 2 else None
            return "dependency", holder, tail
        if rest[0] in ("sub_issues", "sub_issue"):
            return "sub-issue", holder, None
        return None, None, None


def slug(number):
    """The full reference to an issue in the fixture repository."""
    return f"{OWNER}/{REPO}#{number}"


def run(argv, fake, token="t0ken"):
    return run_main(gil.main, argv, fake, token)


def two_issues():
    return {
        (OWNER, REPO, 42): issue_payload(42, id_=4200, title="Subject"),
        (OWNER, REPO, 17): issue_payload(17, id_=1700, title="Prerequisite"),
    }


def three_issues():
    """A subject and two candidate parents, for the one-parent-per-issue rule."""
    issues = two_issues()
    issues[(OWNER, REPO, 19)] = issue_payload(19, id_=1900, title="Other parent")
    return issues


# ---------------------------------------------------------------------------
# Adding links
# ---------------------------------------------------------------------------


class TestAdd(unittest.TestCase):
    def test_blocked_by_writes_to_the_subject_with_the_other_id(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            (
                "POST",
                f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by",
                {"issue_id": 1700},
            ),
            fake.calls,
        )
        self.assertIn("Linked:", out)
        self.assertIn("is blocked by", out)

    def test_blocks_is_inverted_onto_the_other_issue(self):
        """`A blocks B` has no endpoint of its own; it is `B blocked_by A`."""
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--blocking", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            (
                "POST",
                f"/repos/{OWNER}/{REPO}/issues/17/dependencies/blocked_by",
                {"issue_id": 4200},
            ),
            fake.calls,
        )
        # Reported from the subject's side, the way the caller asked for it.
        self.assertIn(f"{OWNER}/{REPO}#42 blocks {OWNER}/{REPO}#17", out)

    def test_parent_of_writes_the_child_id_to_the_subject(self):
        fake = FakeApi(two_issues())
        code, _, err = run([slug(42), "--sub_issues", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("POST", f"/repos/{OWNER}/{REPO}/issues/42/sub_issues", {"sub_issue_id": 1700}),
            fake.calls,
        )

    def test_child_of_is_inverted_onto_the_parent(self):
        fake = FakeApi(two_issues())
        code, _, err = run([slug(42), "--parent", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("POST", f"/repos/{OWNER}/{REPO}/issues/17/sub_issues", {"sub_issue_id": 4200}),
            fake.calls,
        )

    def test_several_links_in_one_call_all_apply(self):
        issues = two_issues()
        issues[(OWNER, REPO, 19)] = issue_payload(19, id_=1900)
        fake = FakeApi(issues)
        code, out, err = run([slug(42), "--blocked_by", "17", "--blocked_by", "19"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("Linked:"), 2)

    def test_cross_repository_reference_targets_the_other_repository(self):
        issues = two_issues()
        issues[("octo", "other", 7)] = issue_payload(7, id_=700)
        fake = FakeApi(issues)
        code, _, err = run([slug(42), "--blocked_by", "octo/other#7"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("POST", f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by", {"issue_id": 700}),
            fake.calls,
        )

    def test_an_existing_link_is_reported_and_not_rewritten(self):
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 42): {1700}})
        code, out, err = run([slug(42), "--blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Already linked:", out)
        self.assertFalse([c for c in fake.calls if c[0] == "POST"])

    def test_a_reference_used_twice_is_resolved_once(self):
        fake = FakeApi(two_issues())
        run([slug(42), "--blocked_by", "17", "--blocking", "17"], fake)
        lookups = [c for c in fake.calls if c == ("GET", f"/repos/{OWNER}/{REPO}/issues/17", None)]
        self.assertEqual(len(lookups), 1)


# ---------------------------------------------------------------------------
# Removing links
# ---------------------------------------------------------------------------


class TestRemove(unittest.TestCase):
    def test_dependency_removal_puts_the_id_in_the_path(self):
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 42): {1700}})
        code, out, err = run([slug(42), "--no-blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("DELETE", f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by/1700", None),
            fake.calls,
        )
        self.assertIn("Unlinked:", out)

    def test_sub_issue_removal_puts_the_id_in_the_body(self):
        """The two families disagree here: path parameter vs request body."""
        fake = FakeApi(two_issues(), links={("sub-issue", OWNER, REPO, 42): {1700}})
        code, _, err = run([slug(42), "--no-sub_issues", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("DELETE", f"/repos/{OWNER}/{REPO}/issues/42/sub_issue", {"sub_issue_id": 1700}),
            fake.calls,
        )

    def test_removing_an_absent_link_is_success(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--no-blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Already unlinked:", out)
        self.assertFalse([c for c in fake.calls if c[0] == "DELETE"])

    def test_remove_is_inverted_for_blocks_just_as_add_is(self):
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 17): {4200}})
        code, _, err = run([slug(42), "--no-blocking", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("DELETE", f"/repos/{OWNER}/{REPO}/issues/17/dependencies/blocked_by/4200", None),
            fake.calls,
        )

    def test_add_then_remove_returns_to_the_starting_state(self):
        fake = FakeApi(two_issues())
        run([slug(42), "--blocked_by", "17"], fake)
        run([slug(42), "--no-blocked_by", "17"], fake)
        self.assertEqual(fake.links[("dependency", OWNER, REPO, 42)], set())


# ---------------------------------------------------------------------------
# Guards and failures
# ---------------------------------------------------------------------------


class TestGuards(unittest.TestCase):
    def test_linking_an_issue_to_itself_is_refused(self):
        fake = FakeApi(two_issues())
        code, _, err = run([slug(42), "--blocked_by", "42"], fake)
        self.assertEqual(code, 1)
        self.assertIn("itself", err)
        self.assertFalse([c for c in fake.calls if c[0] == "POST"])

    def test_a_pull_request_is_refused_in_every_position_of_every_family(self):
        """GitHub takes issues only, on both sides of every link type.

        Every position answers 422, so the guard cannot be per-family.
        """
        cases = [
            ("--blocked_by", "17"),
            ("--blocking", "17"),
            ("--sub_issues", "17"),
            ("--parent", "17"),
            ("--relates_to", "17"),
        ]
        for flag, ref in cases:
            with self.subTest(flag=flag):
                issues = two_issues()
                issues[(OWNER, REPO, 17)] = issue_payload(17, id_=1700, pull_request=True)
                fake = FakeApi(issues)
                code, _, err = run([slug(42), flag, ref], fake)
                self.assertEqual(code, 1)
                self.assertIn("pull request", err)
                self.assertFalse([c for c in fake.calls if c[0] == "POST"])

    def test_a_pull_request_as_the_subject_is_refused_too(self):
        """The subject side matters: a PR cannot be blocked by anything."""
        issues = two_issues()
        issues[(OWNER, REPO, 42)] = issue_payload(42, id_=4200, pull_request=True)
        fake = FakeApi(issues)
        code, _, err = run([slug(42), "--blocked_by", "17"], fake)
        self.assertEqual(code, 1)
        self.assertIn("pull request", err)
        self.assertFalse([c for c in fake.calls if c[0] == "POST"])

    def test_the_pull_request_refusal_names_the_documented_route(self):
        """The Verification Planner links the issue the PR resolves,
        so the error points there rather than only at `Fixes #N`."""
        issues = two_issues()
        issues[(OWNER, REPO, 17)] = issue_payload(17, id_=1700, pull_request=True)
        code, _, err = run([slug(42), "--blocked_by", "17"], FakeApi(issues))
        self.assertEqual(code, 1)
        self.assertIn("Link the issue the pull request resolves", err)
        self.assertIn("Fixes #N", err)

    def test_no_flag_reads_every_relation_and_writes_nothing(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42)], fake)
        self.assertEqual(code, 0, err)
        for relation in gil.RELATIONS:
            self.assertIn(f"  {relation.name}", out)
        self.assertFalse([c for c in fake.calls if c[0] in ("POST", "DELETE")])

    def test_missing_token_is_reported_before_any_call(self):
        fake = FakeApi(two_issues())
        code, _, err = run([slug(42), "--blocked_by", "17"], fake, token="")
        self.assertEqual(code, 1)
        self.assertIn("GITHUB_TOKEN", err)
        self.assertEqual(fake.calls, [])

    def test_missing_token_is_still_an_error_with_no_proxy_variable(self):
        """CLAUDE_CODE_REMOTE alone does not say a proxy carries the calls."""
        fake = FakeApi(two_issues())
        with patch.dict(os.environ, {"CLAUDE_CODE_REMOTE": "true"}):
            code, _, err = run([slug(42), "--blocked_by", "17"], fake, token="")
        self.assertEqual(code, 1)
        self.assertIn("GITHUB_TOKEN", err)
        self.assertEqual(fake.calls, [])

    def test_an_unknown_issue_is_reported_and_fails(self):
        fake = FakeApi(two_issues())
        code, _, err = run([slug(42), "--blocked_by", "999"], fake)
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

    def test_one_bad_reference_does_not_stop_the_others(self):
        issues = two_issues()
        issues[(OWNER, REPO, 19)] = issue_payload(19, id_=1900)
        fake = FakeApi(issues)
        code, out, err = run([slug(42), "--blocked_by", "nonsense", "--blocked_by", "19"], fake)
        self.assertEqual(code, 1)
        self.assertIn("cannot parse", err)
        self.assertIn("Linked:", out)

    def test_dry_run_writes_nothing_but_reports_the_change(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--blocked_by", "17", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Would link:", out)
        self.assertFalse([c for c in fake.calls if c[0] in ("POST", "DELETE")])

    def test_a_403_on_a_delete_leads_with_the_missing_link_not_the_token(self):
        """GitHub answers 403 for a link that is not there, which reads as a
        permission problem and is not one. Getting this backwards sends the
        reader off to mint a token they already have, so the order is tested."""
        for flag, path, links in (
            (
                "--no-blocked_by",
                f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by/1700",
                {("dependency", OWNER, REPO, 42): {1700}},
            ),
            (
                "--no-sub_issues",
                f"/repos/{OWNER}/{REPO}/issues/42/sub_issue",
                {("sub-issue", OWNER, REPO, 42): {1700}},
            ),
        ):
            with self.subTest(flag=flag):
                fake = FakeApi(
                    two_issues(),
                    links=links,
                    errors={("DELETE", path): (403, {"message": NOT_ACCESSIBLE})},
                )
                code, _, err = run([slug(42), flag, "17"], fake)
                self.assertEqual(code, 1)
                self.assertIn("does not exist", err)
                self.assertIn("403 (not 404)", err)
                # The permission cause is still offered, but second.
                self.assertIn("issues: write", err)
                self.assertLess(err.index("does not exist"), err.index("issues: write"))

    def test_a_403_on_an_add_or_a_read_is_not_called_a_missing_link(self):
        """No POST or GET has been seen to answer this 403 for an absent operand,
        and the script has just read both issues, so the permission is named."""
        blocked_by = f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by"
        for argv, method in (
            ([slug(42), "--blocked_by", "17"], "POST"),
            ([slug(42), "--blocked_by"], "GET"),
        ):
            with self.subTest(method=method):
                path = blocked_by if method == "POST" else f"{blocked_by}?per_page=100&page=1"
                fake = FakeApi(
                    two_issues(), errors={(method, path): (403, {"message": NOT_ACCESSIBLE})}
                )
                code, _, err = run(argv, fake)
                self.assertEqual(code, 1)
                self.assertNotIn("does not exist", err)
                self.assertIn("lacks permission", err)

    def test_a_403_on_removing_a_related_link_is_not_called_a_missing_link(self):
        """That DELETE answers 200 for a link that is not there."""
        relates_to = f"/repos/{OWNER}/{REPO}/issues/42/relates_to/1700"
        fake = FakeApi(
            two_issues(),
            links={("related", OWNER, REPO, 42): {1700}},
            errors={("DELETE", relates_to): (403, {"message": NOT_ACCESSIBLE})},
        )
        code, _, err = run([slug(42), "--no-relates_to", "17"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("does not exist", err)
        self.assertIn("lacks permission", err)


# ---------------------------------------------------------------------------
# A Claude Code session, whose proxy supplies the credential
# ---------------------------------------------------------------------------


class TestSessionProxy(unittest.TestCase):
    def test_a_missing_token_is_not_an_error_in_a_session(self):
        for token_env in ({"GITHUB_TOKEN": ""}, {}):
            with self.subTest(token_env=token_env):
                fake = FakeApi(two_issues())
                out, err = io.StringIO(), io.StringIO()
                with patch.object(rest, "api", fake), patch.dict(os.environ, IN_SESSION):
                    os.environ.pop("GITHUB_TOKEN", None)
                    os.environ.update(token_env)
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        code = gil.main([slug(42), "--blocked_by", "17"])
                self.assertEqual(code, 0, err.getvalue())
                self.assertIn("Linked:", out.getvalue())


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


class TestRead(unittest.TestCase):
    """A call with no values reads, and the report is keyed by the relation names."""

    def _fake_with_a_dependency(self):
        """#42 blocked by #17, and deliberately no parent and no sub-issues."""
        issues = two_issues()
        fake = FakeApi(issues, links={("dependency", OWNER, REPO, 42): {1700}})
        return fake

    def test_show_lists_each_relation(self):
        code, out, err = run([slug(42)], self._fake_with_a_dependency())
        self.assertEqual(code, 0, err)
        self.assertIn("blocked_by (1):", out)
        self.assertIn(f"{OWNER}/{REPO}#42: Subject", out)
        self.assertIn("blocking: none", out)
        self.assertIn("sub_issues: none", out)
        self.assertIn("relates_to: none", out)

    def test_show_reports_a_parentless_issue_as_none(self):
        """GitHub answers `GET .../parent` with 404 when there is no parent."""
        code, out, err = run([slug(42)], self._fake_with_a_dependency())
        self.assertEqual(code, 0, err)
        self.assertIn("parent: none", out)

    def test_show_json_is_parseable_and_carries_every_relation(self):
        code, out, err = run([slug(42), "--json"], self._fake_with_a_dependency())
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["issue"], f"{OWNER}/{REPO}#42")
        self.assertEqual([i["number"] for i in payload["blocked_by"]], [17])
        self.assertIsNone(payload["parent"])
        self.assertEqual(payload["sub_issues"], [])
        self.assertEqual(payload["relates_to"], [])

    def test_show_reports_the_blocking_direction_from_the_stored_inverse(self):
        """#42 blocking #17 is stored as #17 blocked_by #42; show reads it back."""
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 17): {4200}})
        code, out, err = run([slug(42)], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("blocking (1):", out)
        self.assertIn("#17", out)
        self.assertIn("blocked_by: none", out)

    def test_show_names_the_parent_when_the_issue_is_a_sub_issue(self):
        fake = FakeApi(two_issues(), links={("sub-issue", OWNER, REPO, 17): {4200}})
        code, out, err = run([slug(42)], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("parent:", out)
        self.assertNotIn("parent (1):", out)
        self.assertIn("Prerequisite", out)

    def test_show_lists_sub_issues_of_a_parent(self):
        fake = FakeApi(two_issues(), links={("sub-issue", OWNER, REPO, 42): {1700}})
        code, out, err = run([slug(42)], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("sub_issues (1):", out)

    def test_show_lists_a_related_link_written_from_the_other_side(self):
        fake = FakeApi(two_issues(), links={("related", OWNER, REPO, 17): {4200}})
        code, out, err = run([slug(42)], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("relates_to (1):", out)
        self.assertIn("Prerequisite", out)

    def test_show_makes_no_write_call(self):
        fake = self._fake_with_a_dependency()
        run([slug(42)], fake)
        self.assertFalse([c for c in fake.calls if c[0] in ("POST", "DELETE", "PATCH")])

    def test_issue_line_names_the_repository_for_a_cross_repo_link(self):
        line = gil.issue_line(
            {"number": 7, "title": "Other", "state": "open", "repository": {"full_name": "o/r"}}
        )
        self.assertIn("o/r#7", line)

    def test_issue_line_truncates_a_long_title(self):
        line = gil.issue_line({"number": 7, "title": "x" * 200, "state": "open"})
        self.assertLess(len(line), 100)
        self.assertIn("...", line)


# ---------------------------------------------------------------------------
# The relation table, and the file itself
# ---------------------------------------------------------------------------


class TestWritesAreNotAssumed(unittest.TestCase):
    """`api` raises a 404 unless its caller allows one, so check which do.

    Getting this wrong prints `Linked:` and exits 0 for a write that never
    happened.
    """

    def test_a_post_that_404s_is_a_failure_not_a_link(self):
        fake = FakeApi(
            two_issues(),
            not_found=[("POST", f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by")],
        )
        code, out, err = run([slug(42), "--blocked_by", "17"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Linked:", out)
        self.assertIn("nothing was written", err)

    def test_a_delete_that_404s_still_reaches_the_goal_state(self):
        """The goal is the link being gone, and a 404 means it is."""
        fake = FakeApi(
            two_issues(),
            links={("dependency", OWNER, REPO, 42): {1700}},
            not_found=[("DELETE", f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by/1700")],
        )
        code, out, err = run([slug(42), "--no-blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Unlinked:", out)

    def test_an_unreadable_membership_endpoint_is_not_read_as_no_links(self):
        """Otherwise `remove` reports `Already unlinked` having checked nothing."""
        fake = FakeApi(
            two_issues(),
            not_found=[("GET", f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by")],
        )
        code, out, err = run([slug(42), "--no-blocked_by", "17"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Already unlinked", out)
        self.assertIn("links are unknown", err)

    def test_a_membership_read_that_is_not_a_list_is_not_read_as_no_links(self):
        """A 200 carrying an object reads as "no links" as blindly as a 404.

        `missing_ok` has to cover both, not only the status code.
        """

        def api(method, path, token, body=None, **options):
            head = path.split("?")[0]
            for number, id_ in ((42, 4200), (17, 1700)):
                if head.endswith(f"/issues/{number}"):
                    return 200, issue_payload(number, id_=id_)
            return 200, {"message": "unexpected object where a list belongs"}

        code, out, err = run([slug(42), "--no-blocked_by", "17"], api)
        self.assertEqual(code, 1)
        self.assertNotIn("Already unlinked", out)
        self.assertIn("links are unknown", err)

    def test_show_still_reads_a_404_membership_endpoint_as_none(self):
        """`show` keeps the lenient reading: there, none is a real answer."""
        fake = FakeApi(
            two_issues(),
            not_found=[("GET", f"/repos/{OWNER}/{REPO}/issues/42/sub_issues")],
        )
        code, out, err = run([slug(42)], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("sub_issues: none", out)

    def test_an_issue_payload_without_an_id_is_reported_not_raised(self):
        fake = FakeApi({(OWNER, REPO, 42): {"number": 42, "title": "No id"}})
        code, _, err = run([slug(42)], fake)
        self.assertEqual(code, 1)
        self.assertIn("no issue id", err)


class TestRelated(unittest.TestCase):
    """`--relates_to`, through `.../relates_to`, which has no direction."""

    RELATES_TO = f"/repos/{OWNER}/{REPO}/issues/42/relates_to"

    def writes(self, fake):
        return [c for c in fake.calls if c[0] in ("POST", "DELETE")]

    def test_add_writes_the_other_id_to_the_subject(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--relates_to", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.writes(fake), [("POST", self.RELATES_TO, {"issue_id": 1700})])
        self.assertIn(f"Linked: {OWNER}/{REPO}#42 is related to {OWNER}/{REPO}#17.", out)

    def test_a_link_written_from_the_other_side_is_already_linked(self):
        """GitHub answers 422 for a second write of the same link, from either
        side, so the pre-read has to see a link the other issue holds."""
        fake = FakeApi(two_issues(), links={("related", OWNER, REPO, 17): {4200}})
        code, out, err = run([slug(42), "--relates_to", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Already linked:", out)
        self.assertEqual(self.writes(fake), [])

    def test_remove_deletes_from_the_subject_whichever_side_wrote_it(self):
        fake = FakeApi(two_issues(), links={("related", OWNER, REPO, 17): {4200}})
        code, out, err = run([slug(42), "--no-relates_to", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.writes(fake), [("DELETE", f"{self.RELATES_TO}/1700", None)])
        self.assertIn("Unlinked:", out)
        self.assertEqual(fake.links[("related", OWNER, REPO, 17)], set())

    def test_removing_an_absent_link_is_success_without_a_call(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--no-relates_to", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Already unlinked:", out)
        self.assertEqual(self.writes(fake), [])

    def test_add_then_remove_returns_to_the_starting_state(self):
        fake = FakeApi(two_issues())
        run([slug(42), "--relates_to", "17"], fake)
        code, _, err = run([slug(17), "--no-relates_to", "42"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.links[("related", OWNER, REPO, 42)], set())

    def test_a_delete_that_404s_is_a_failure(self):
        """Unlike the other families' DELETE, this one answers 200 for an absent
        link, so a 404 means the id named no issue and the link may remain."""
        fake = FakeApi(
            two_issues(),
            links={("related", OWNER, REPO, 42): {1700}},
            not_found=[("DELETE", f"{self.RELATES_TO}/1700")],
        )
        code, out, err = run([slug(42), "--no-relates_to", "17"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Unlinked:", out)
        self.assertIn("the link may remain", err)

    def test_a_post_that_404s_is_a_failure(self):
        fake = FakeApi(two_issues(), not_found=[("POST", self.RELATES_TO)])
        code, out, err = run([slug(42), "--relates_to", "17"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Linked:", out)
        self.assertIn("nothing was written", err)

    def test_another_repository_of_the_same_owner_is_written_to_the_subject(self):
        issues = two_issues()
        issues[(OWNER, "other", 7)] = issue_payload(7, id_=700)
        fake = FakeApi(issues)
        code, _, err = run([slug(42), "--relates_to", f"{OWNER}/other#7"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.writes(fake), [("POST", self.RELATES_TO, {"issue_id": 700})])

    def refused_with_403(self, ref, path=None, payload=None):
        """Run `--relates_to ref` with a 403 carrying `payload` on `path`.

        `path` defaults to the `relates_to` POST; `octo/other#7` is the issue
        of another owner.
        """
        issues = two_issues()
        issues[("octo", "other", 7)] = issue_payload(7, id_=700)
        payload = payload or {"message": NOT_ACCESSIBLE}
        method_path = path or ("POST", self.RELATES_TO)
        fake = FakeApi(issues, errors={method_path: (403, payload)})
        return run([slug(42), "--relates_to", ref], fake)

    def test_a_403_for_another_owner_names_the_owner(self):
        """GitHub refused a related link to another owner's issue with this 403,
        so that is named ahead of the permission."""
        code, _, err = self.refused_with_403("octo/other#7")
        self.assertEqual(code, 1)
        self.assertIn(f"octo is not {OWNER}", err)
        self.assertLess(err.index("another owner"), err.index("issues: write"))
        self.assertNotIn("does not exist", err)

    def test_a_403_within_the_owner_carries_no_owner_note(self):
        code, _, err = self.refused_with_403("17")
        self.assertEqual(code, 1)
        self.assertIn("lacks permission", err)
        self.assertNotIn("does not exist", err)
        self.assertNotIn("another owner", err)

    def test_a_403_on_looking_up_the_other_issue_carries_no_owner_note(self):
        """No link was attempted, so the note about GitHub refusing one is wrong."""
        code, _, err = self.refused_with_403(
            "octo/other#7", path=("GET", "/repos/octo/other/issues/7")
        )
        self.assertEqual(code, 1)
        self.assertNotIn("another owner", err)

    def test_a_proxy_403_for_another_owner_carries_no_owner_note(self):
        """The note says GitHub refused the link; a proxy refusal is not GitHub's."""
        with patch.dict(os.environ, IN_SESSION):
            code, _, err = self.refused_with_403(
                "octo/other#7",
                payload={
                    "message": "This GitHub API path is not available",
                    "documentation_url": "https://docs.anthropic.com/en/docs/claude-code",
                },
            )
        self.assertEqual(code, 1)
        self.assertIn("session's proxy refused", err)
        self.assertNotIn("another owner", err)

    def test_dry_run_writes_nothing(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--relates_to", "17", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Would link:", out)
        self.assertEqual(self.writes(fake), [])


class TestRepeatedReference(unittest.TestCase):
    """The membership pre-read is cached, so it has to follow the writes.

    A stale cache re-sends the write for a reference named twice in one call,
    reporting the refusal as a failure after the goal state was reached.
    """

    def test_the_same_reference_added_twice_is_written_once(self):
        fake = FakeApi(two_issues())
        code, out, err = run([slug(42), "--blocked_by", "17", "--blocked_by", "#17"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(len([c for c in fake.calls if c[0] == "POST"]), 1)
        self.assertIn("Already linked:", out)

    def test_the_same_reference_removed_twice_is_deleted_once(self):
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 42): {1700}})
        code, out, err = run([slug(42), "--no-blocked_by", "17", "--no-blocked_by", "#17"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(len([c for c in fake.calls if c[0] == "DELETE"]), 1)
        self.assertIn("Already unlinked:", out)

    def test_a_reference_to_the_subject_does_not_refetch_it(self):
        fake = FakeApi(two_issues())
        code, _, _ = run([slug(42), "--blocked_by", "42"], fake)
        self.assertEqual(code, 1)
        lookups = [c for c in fake.calls if c == ("GET", f"/repos/{OWNER}/{REPO}/issues/42", None)]
        self.assertEqual(len(lookups), 1)


class TestOneParent(unittest.TestCase):
    """An issue gets one parent, so a sub-issue add can remove one.

    GitHub refuses the second parent with 422 unless the body carries
    `replace_parent`, so the move is the caller's to ask for.
    """

    def child_of_17(self):
        """#42 is already a sub-issue of #17."""
        return FakeApi(three_issues(), links={("sub-issue", OWNER, REPO, 17): {4200}})

    def posts(self, fake):
        return [c for c in fake.calls if c[0] == "POST"]

    def parent_calls(self, fake):
        """Every call the run made to an issue's `/parent`, as (method, path)."""
        return [c[:2] for c in fake.calls if c[1].split("?")[0].endswith("/parent")]

    def test_moving_a_sub_issue_is_refused_without_the_flag(self):
        fake = self.child_of_17()
        code, out, err = run([slug(42), "--parent", "19"], fake)
        self.assertEqual(code, 1)
        self.assertNotIn("Linked:", out)
        self.assertIn("--replace-parent", err)
        self.assertIn("one parent", err)

    def test_the_refusal_names_the_issue_about_to_lose_the_child(self):
        """GitHub's own 422 does not say which parent, which is the whole point
        of reading it first."""
        fake = self.child_of_17()
        code, _, err = run([slug(42), "--parent", "19"], fake)
        self.assertEqual(code, 1)
        self.assertIn(f"{OWNER}/{REPO}#17", err)

    def test_the_parent_slug_uses_the_repository_the_payload_names(self):
        """A parent in another repository must not be reported as a local one."""
        fake = self.child_of_17()
        fake.issues[(OWNER, REPO, 17)] = dict(
            fake.issues[(OWNER, REPO, 17)], repository={"full_name": "octo/other"}
        )
        code, _, err = run([slug(42), "--parent", "19"], fake)
        self.assertEqual(code, 1)
        self.assertIn("octo/other#17", err)

    def test_a_refused_move_writes_nothing(self):
        """The point of the pre-read is that the 422 never has to happen."""
        fake = self.child_of_17()
        run([slug(42), "--parent", "19"], fake)
        self.assertEqual(self.posts(fake), [])
        self.assertEqual(fake.links[("sub-issue", OWNER, REPO, 17)], {4200})

    def test_parent_of_is_guarded_from_the_uninverted_side_too(self):
        """`--sub_issues` puts the operand in the other position; same rule."""
        fake = self.child_of_17()
        code, _, err = run([slug(19), "--sub_issues", "42"], fake)
        self.assertEqual(code, 1)
        self.assertIn("--replace-parent", err)
        self.assertEqual(self.posts(fake), [])

    def test_replace_parent_moves_it_and_says_so(self):
        fake = self.child_of_17()
        code, out, err = run([slug(42), "--parent", "19", "--replace-parent"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Linked:", out)
        self.assertIn(f"replacing {OWNER}/{REPO}#17 as its parent", out)
        self.assertEqual(self.posts(fake)[0][2], {"sub_issue_id": 4200, "replace_parent": True})
        self.assertEqual(fake.links[("sub-issue", OWNER, REPO, 19)], {4200})
        self.assertEqual(fake.links[("sub-issue", OWNER, REPO, 17)], set())

    def test_a_parentless_operand_is_linked_without_asking_to_replace(self):
        """`replace_parent` is for the move; a plain adoption must not send it."""
        fake = FakeApi(three_issues())
        code, out, err = run([slug(42), "--parent", "19"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Linked:", out)
        self.assertNotIn("replacing", out)
        self.assertEqual(self.posts(fake)[0][2], {"sub_issue_id": 4200})

    def test_re_adding_the_parent_it_already_has_is_not_a_move(self):
        fake = self.child_of_17()
        code, out, err = run([slug(42), "--parent", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Already linked:", out)
        self.assertNotIn("replacing", out)
        self.assertEqual(self.posts(fake), [])

    def test_a_dependency_add_never_reads_the_parent(self):
        """Only the sub-issue family has the rule, so only it pays for the read."""
        fake = FakeApi(two_issues())
        code, _, err = run([slug(42), "--blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.parent_calls(fake), [])

    def unreadable_parent(self, payload):
        """A fake whose `/parent` answers 200 with something that is not an issue."""

        class Fake(FakeApi):
            def __call__(self, method, path, token, body=None, **options):
                if method == "GET" and path.split("?")[0].endswith("/issues/42/parent"):
                    self.calls.append((method, path, body))
                    return 200, payload
                return super().__call__(method, path, token, body, **options)

        return Fake(three_issues(), links={("sub-issue", OWNER, REPO, 17): {4200}})

    def test_an_unreadable_parent_is_not_read_as_no_parent(self):
        """The pre-read gates a write, so it must not invent an answer.

        Reporting "no parent" here writes without `replace_parent`, discarding
        the caller's `--replace-parent`.
        """
        for payload in (["not", "a", "dict"], {"number": 17}, {"id": 1700}, None):
            with self.subTest(payload=payload):
                fake = self.unreadable_parent(payload)
                code, out, err = run([slug(42), "--parent", "19", "--replace-parent"], fake)
                self.assertEqual(code, 1)
                self.assertIn("already has a parent is unknown", err)
                self.assertNotIn("Linked:", out)
                self.assertEqual(self.posts(fake), [])

    def test_a_404_parent_is_still_read_as_no_parent(self):
        """`get_issue` has already proved the operand exists and is visible, so
        the only cause left for a 404 is GitHub's own "No parent issue found",
        which is what the fake answers for #42, a fixture issue with no parent.

        The read is pinned along with what it is read as: the reporting
        assertions below hold just as well for a `parent_of` that never asks
        `/parent`, so on their own they would cover nothing."""
        fake = FakeApi(three_issues())
        code, out, err = run([slug(42), "--parent", "19", "--replace-parent"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            self.parent_calls(fake), [("GET", f"/repos/{OWNER}/{REPO}/issues/42/parent")]
        )
        self.assertIn("Linked:", out)
        self.assertNotIn("replacing", out)

    def test_the_flag_is_sent_exactly_when_a_parent_was_displaced(self):
        """Sending it whenever the flag is present would turn a pre-read that
        missed a parent into a silent move; the 422 is the safer failure."""
        moved = self.child_of_17()
        code, _, err = run([slug(42), "--parent", "19", "--replace-parent"], moved)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.posts(moved)[0][2].get("replace_parent"))

        fresh = FakeApi(three_issues())
        code, _, err = run([slug(42), "--parent", "19", "--replace-parent"], fresh)
        self.assertEqual(code, 0, err)
        self.assertNotIn("replace_parent", self.posts(fresh)[0][2])

    def test_the_parent_is_read_once_and_then_followed(self):
        """Two moves of one issue in a call: the second must see the first."""
        fake = self.child_of_17()
        code, _out, err = run(
            [slug(42), "--parent", "19", "--parent", "17", "--replace-parent"],
            fake,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.parent_calls(fake)), 1)
        self.assertEqual(len(self.posts(fake)), 2)
        # The second write moves it back, so it must ask to replace as well.
        self.assertTrue(all(c[2].get("replace_parent") for c in self.posts(fake)))
        self.assertEqual(fake.links[("sub-issue", OWNER, REPO, 17)], {4200})
        self.assertEqual(fake.links[("sub-issue", OWNER, REPO, 19)], set())

    def test_removing_a_parent_lets_the_next_add_proceed_without_the_flag(self):
        fake = self.child_of_17()
        code, out, err = run([slug(42), "--no-parent", "17"], fake)
        self.assertEqual(code, 0, err)
        code, out, err = run([slug(42), "--parent", "19"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Linked:", out)

    def test_dry_run_previews_the_move_without_writing(self):
        fake = self.child_of_17()
        code, out, err = run([slug(42), "--parent", "19", "--replace-parent", "--dry-run"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("Would link:", out)
        self.assertIn(f"replacing {OWNER}/{REPO}#17 as its parent", out)
        self.assertEqual(self.posts(fake), [])

    def test_dry_run_refuses_the_move_it_would_refuse_for_real(self):
        fake = self.child_of_17()
        code, _, err = run([slug(42), "--parent", "19", "--dry-run"], fake)
        self.assertEqual(code, 1)
        self.assertIn("--replace-parent", err)


class TestDryRunPreviewsTheRealRun(unittest.TestCase):
    """A preview that does not match the run it previews is worse than none."""

    def test_a_reference_named_twice_previews_as_it_would_run(self):
        fake = FakeApi(two_issues())
        code, out, err = run(
            [slug(42), "--blocked_by", "17", "--blocked_by", "#17", "--dry-run"],
            fake,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("Would link:"), 1)
        self.assertIn("Already linked:", out)
        self.assertFalse([c for c in fake.calls if c[0] in ("POST", "DELETE")])

    def test_a_reference_removed_twice_previews_as_it_would_run(self):
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 42): {1700}})
        code, out, err = run(
            [slug(42), "--no-blocked_by", "17", "--no-blocked_by", "17", "--dry-run"],
            fake,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("Would unlink:"), 1)
        self.assertIn("Already unlinked:", out)


class TestReportOrder(unittest.TestCase):
    def test_the_report_follows_the_order_the_flags_were_typed(self):
        """One list per flag would order the report by RELATIONS instead."""
        fake = FakeApi(three_issues())
        code, out, err = run([slug(42), "--sub_issues", "19", "--blocked_by", "17"], fake)
        self.assertEqual(code, 0, err)
        self.assertLess(out.index("#19"), out.index("#17"))

    def test_the_reverse_order_reports_in_reverse(self):
        fake = FakeApi(three_issues())
        code, out, err = run([slug(42), "--blocked_by", "17", "--sub_issues", "19"], fake)
        self.assertEqual(code, 0, err)
        self.assertLess(out.index("#17"), out.index("#19"))


class TestRedirect(unittest.TestCase):
    """urllib turns a redirected POST into a GET, so a write must refuse one."""

    def test_a_redirected_write_is_a_failure_not_a_link(self):
        """The refusal lands on the POST, which is the call a rename rewrites."""

        def api(method, path, token, body=None, **options):
            if method == "POST":
                raise rest.ApiError(301, rest._describe_failure(301, {"message": "Moved"}, ""))
            if path.endswith("/issues/42"):
                return 200, issue_payload(42, id_=4200)
            if path.endswith("/issues/17"):
                return 200, issue_payload(17, id_=1700)
            return 200, []

        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "api", api), patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = gil.main([slug(42), "--blocked_by", "17"])
        self.assertEqual(code, 1)
        self.assertNotIn("Linked:", out.getvalue())
        self.assertIn("renamed", err.getvalue())


class TestShowCounts(unittest.TestCase):
    """A count above the rows beneath it names links `show` never printed."""

    def test_an_entry_that_is_not_an_issue_is_not_counted(self):
        blocked_by = f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by"

        def api(method, path, token, body=None, **options):
            if path.endswith("/issues/42"):
                return 200, issue_payload(42, id_=4200)
            if path.startswith(blocked_by):
                return 200, [issue_payload(17, id_=1700), "not an issue"]
            if path.endswith("/parent"):
                return 404, {"message": "No parent issue found"}
            return 200, []

        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "api", api), patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = gil.main([slug(42)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("blocked_by (1):", out.getvalue())

    def test_a_list_of_only_unreadable_entries_is_not_reported_as_none(self):
        """`none` denies the link; entries that carried no issue do not."""
        blocked_by = f"/repos/{OWNER}/{REPO}/issues/42/dependencies/blocked_by"

        def api(method, path, token, body=None, **options):
            if path.endswith("/issues/42"):
                return 200, issue_payload(42, id_=4200)
            if path.startswith(blocked_by):
                return 200, ["not an issue"]
            if path.endswith("/parent"):
                return 404, {"message": "No parent issue found"}
            return 200, []

        out, err = io.StringIO(), io.StringIO()
        with patch.object(rest, "api", api), patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = gil.main([slug(42)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("blocked_by: 1 unreadable", out.getvalue())
        self.assertNotIn("blocked_by: none", out.getvalue())
        # The endpoints that really answered with nothing still say so.
        self.assertIn("blocking: none", out.getvalue())


class TestRelations(unittest.TestCase):
    def test_every_relation_is_reachable_by_its_own_flag(self):
        self.assertEqual(len(gil.RELATION_BY_NAME), len(gil.RELATIONS))
        parser = gil.build_parser()
        for relation in gil.RELATIONS:
            with self.subTest(flag=f"--{relation.name}"):
                self.assertIs(gil.RELATION_BY_NAME[relation.name], relation)
                args = parser.parse_args(["1", f"--{relation.name}"])
                self.assertEqual(args.ops, [rest.FlagOp(relation.name, False, ())])

    def test_each_relation_is_named_for_its_read_endpoint(self):
        """The flag, the report row and the --json key are all GitHub's name."""
        for relation in gil.RELATIONS:
            with self.subTest(relation=relation.name):
                self.assertEqual(relation.read_path.split("/")[-1], relation.name)

    def test_each_family_has_one_plain_and_one_inverted_direction(self):
        for family in ("dependency", "sub-issue"):
            directions = sorted(r.inverted for r in gil.RELATIONS if r.family == family)
            self.assertEqual(directions, [False, True], family)

    def test_the_related_family_has_one_plain_direction_only(self):
        """A related link reads the same from both sides, so an inverse flag
        would write the same link through another endpoint."""
        directions = [r.inverted for r in gil.RELATIONS if r.family == "related"]
        self.assertEqual(directions, [False])

    def test_members_path_differs_by_family(self):
        holder = gil.Issue(OWNER, REPO, 42, 4200, "t", False)
        self.assertTrue(gil.members_path("dependency", holder).endswith("/dependencies/blocked_by"))
        self.assertTrue(gil.members_path("sub-issue", holder).endswith("/sub_issues"))
        self.assertTrue(gil.members_path("related", holder).endswith("/relates_to"))

    def test_an_unknown_family_fails_rather_than_reaching_another_endpoint(self):
        holder = gil.Issue(OWNER, REPO, 42, 4200, "t", False)
        with self.assertRaises(KeyError):
            gil.members_path("relatd", holder)
        with patch.object(rest, "api", FakeApi(two_issues())), self.assertRaises(ValueError):
            gil.remove_link("relatd", holder, holder, "t")

    def test_script_is_executable(self):
        path = os.path.join(BIN, "gh_issue_link.py")
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)

    def test_docstring_records_which_relations_are_not_handled(self):
        """The 'why not' is the part a future reader is most likely to undo."""
        self.assertIn("Relations this script does not handle", gil.__doc__)
        self.assertIn("duplicate of", gil.__doc__)

    def test_the_help_epilog_agrees_with_the_docstring(self):
        """`--help` is prose too, and it drifted from the docstring once."""
        epilog = gil.build_parser().epilog
        self.assertIn("not handled here", epilog)
        self.assertNotIn("no API", epilog)

    def test_docstring_records_the_one_parent_rule(self):
        """Refusing the move is a deliberate difference from sub_issue_write,
        so the reason has to be where a reader will look for it."""
        self.assertIn("An issue gets exactly one parent", gil.__doc__)
        self.assertIn("--replace-parent", gil.__doc__)

    def test_usage_examples_keep_their_line_continuations(self):
        """A non-raw docstring would eat the trailing backslashes, and the
        multi-line examples would then be uncopyable."""
        self.assertIn("[--no-RELATION X...]... \\\n", gil.__doc__)


class TestCommandLine(unittest.TestCase):
    """The flags: what each spelling does, and what is refused before any call."""

    def parse(self, *argv):
        return gil.build_parser().parse_args(list(argv))

    def refused(self, *argv):
        return refused_by(self, gil.main, FakeApi(two_issues()), argv)

    def test_every_spelling_of_every_relation_is_accepted(self):
        for relation in gil.RELATIONS:
            spellings = {
                relation.name,
                relation.alias,
                relation.name.replace("_", ""),
                relation.name.replace("_", "-"),
            }
            for spelling in spellings:
                with self.subTest(spelling=spelling):
                    args = self.parse("1", f"--{spelling}", "2", f"--no-{spelling}", "3")
                    self.assertEqual(
                        args.ops,
                        [
                            rest.FlagOp(relation.name, False, ("2",)),
                            rest.FlagOp(relation.name, True, ("3",)),
                        ],
                    )

    def test_a_prefix_of_a_flag_is_refused(self):
        for flag in ("--sub_i", "--relates", "--blocked", "--no-sub_i", "--rep", "--dry"):
            with self.subTest(flag=flag):
                self.assertIn("unrecognized arguments", self.refused(slug(42), flag, "17"))

    def test_the_usage_shows_the_name_and_alias_only(self):
        """The other spellings are accepted but not offered."""
        text = gil.build_parser().format_help()
        self.assertIn("--relates_to, --rel", text)
        self.assertIn("--no-relates_to, --no-rel", text)
        self.assertNotIn("--relates-to", text)
        self.assertNotIn("--relatesto", text)

    def test_a_removal_with_no_values_is_an_error(self):
        for flag in ("--no-blocked_by", "--no-sub", "--no-parent"):
            with self.subTest(flag=flag):
                self.assertIn("expected", self.refused(slug(42), flag))

    def test_parent_takes_one_value(self):
        """An issue has one parent."""
        self.assertIn("unrecognized arguments", self.refused(slug(42), "--parent", "17", "19"))

    def test_json_is_refused_on_a_call_that_writes(self):
        self.assertIn("--json", self.refused(slug(42), "--blocked_by", "17", "--json"))

    def test_mixed_flags_run_in_the_order_typed(self):
        fake = FakeApi(three_issues(), links={("dependency", OWNER, REPO, 42): {1700}})
        code, out, err = run([slug(42), "--no-bby", "17", "--rel", "19", "--sub", "19"], fake)
        self.assertEqual(code, 0, err)
        unlinked = out.index(f"Unlinked: {slug(42)} is blocked by {slug(17)}")
        linked = out.index(f"Linked: {slug(42)} is related to {slug(19)}")
        parent_of = out.index(f"Linked: {slug(42)} is the parent of {slug(19)}")
        self.assertLess(unlinked, linked)
        self.assertLess(linked, parent_of)
        self.assertNotIn("Nothing was written", err)

    def test_a_flag_with_no_values_in_a_call_that_writes_is_refused(self):
        """`--sub_issues 2 --blocked_by #3`, the `#3` lost to the shell, must not
        link #2, read blocked_by and exit 0 with the blocker never written."""
        for argv in (
            [slug(42), "--sub_issues", "19", "--blocked_by"],
            [slug(42), "--bby", "--no-rel", "17"],
        ):
            with self.subTest(argv=argv):
                err = refused_by(self, gil.main, FakeApi(two_issues()), argv)
                self.assertIn("given no values in a call that writes", err)

    def test_each_relation_reads_only_its_own_endpoint(self):
        for relation in gil.RELATIONS:
            with self.subTest(relation=relation.name):
                fake = FakeApi(two_issues())
                code, out, err = run([slug(42), f"--{relation.name}"], fake)
                self.assertEqual(code, 0, err)
                reads = [c[1].split("?")[0] for c in fake.calls if c[0] == "GET"]
                self.assertEqual(
                    reads,
                    [
                        f"/repos/{OWNER}/{REPO}/issues/42",
                        f"/repos/{OWNER}/{REPO}/issues/42/{relation.read_path}",
                    ],
                )
                self.assertIn(f"  {relation.name}: none", out)
                self.assertFalse([c for c in fake.calls if c[0] != "GET"])

    def test_a_read_says_that_nothing_was_written(self):
        """A write whose values the shell dropped (`--sub #2`) reads instead."""
        for argv in ([slug(42)], [slug(42), "--sub"], [slug(42), "--bby", "--json"]):
            with self.subTest(argv=argv):
                code, _, err = run(argv, FakeApi(two_issues()))
                self.assertEqual(code, 0, err)
                self.assertIn("Nothing was written", err)

    def test_a_write_does_not_say_that_nothing_was_written(self):
        code, _, err = run([slug(42), "--bby", "17"], FakeApi(two_issues()))
        self.assertEqual(code, 0, err)
        self.assertNotIn("Nothing was written", err)

    def test_json_reads_only_the_relations_named(self):
        fake = FakeApi(two_issues(), links={("dependency", OWNER, REPO, 42): {1700}})
        code, out, err = run([slug(42), "--bby", "--rel", "--json"], fake)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(list(payload), ["issue", "title", "blocked_by", "relates_to"])
        self.assertEqual([i["number"] for i in payload["blocked_by"]], [17])

    def test_each_relation_adds_and_removes_through_its_endpoint(self):
        """`--blocking` and `--parent` write #17's collection, with #42 as operand."""
        base = f"/repos/{OWNER}/{REPO}/issues"
        cases = [
            (
                "--blocked_by",
                ("POST", f"{base}/42/dependencies/blocked_by", {"issue_id": 1700}),
                ("DELETE", f"{base}/42/dependencies/blocked_by/1700", None),
            ),
            (
                "--blocking",
                ("POST", f"{base}/17/dependencies/blocked_by", {"issue_id": 4200}),
                ("DELETE", f"{base}/17/dependencies/blocked_by/4200", None),
            ),
            (
                "--sub_issues",
                ("POST", f"{base}/42/sub_issues", {"sub_issue_id": 1700}),
                ("DELETE", f"{base}/42/sub_issue", {"sub_issue_id": 1700}),
            ),
            (
                "--parent",
                ("POST", f"{base}/17/sub_issues", {"sub_issue_id": 4200}),
                ("DELETE", f"{base}/17/sub_issue", {"sub_issue_id": 4200}),
            ),
            (
                "--relates_to",
                ("POST", f"{base}/42/relates_to", {"issue_id": 1700}),
                ("DELETE", f"{base}/42/relates_to/1700", None),
            ),
        ]
        for flag, post, delete in cases:
            with self.subTest(flag=flag):
                fake = FakeApi(two_issues())
                code, out, err = run([slug(42), flag, "17"], fake)
                self.assertEqual(code, 0, err)
                code, out, err = run([slug(42), "--no-" + flag[2:], "17"], fake)
                self.assertEqual(code, 0, err)
                self.assertIn("Unlinked:", out)
                writes = [c for c in fake.calls if c[0] in ("POST", "DELETE")]
                self.assertEqual(writes, [post, delete])

    def test_dry_run_writes_nothing_for_any_relation(self):
        for flag in ("--blocked_by", "--blocking", "--sub_issues", "--parent", "--relates_to"):
            with self.subTest(flag=flag):
                fake = FakeApi(two_issues())
                code, out, err = run([slug(42), flag, "17", "--dry-run"], fake)
                self.assertEqual(code, 0, err)
                self.assertIn("Would link:", out)
                self.assertFalse([c for c in fake.calls if c[0] in ("POST", "DELETE")])

    def test_a_bare_other_issue_is_in_the_subjects_repository(self):
        """`octo/other#5 --blocked_by 7` links octo/other#7, wherever it runs."""
        issues = {
            ("octo", "other", 5): issue_payload(5, id_=500),
            ("octo", "other", 7): issue_payload(7, id_=700),
        }
        fake = FakeApi(issues)
        code, out, err = run(["octo/other#5", "--blocked_by", "7"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("POST", "/repos/octo/other/issues/5/dependencies/blocked_by", {"issue_id": 700}),
            fake.calls,
        )
        self.assertIn("Linked: octo/other#5 is blocked by octo/other#7.", out)

    def test_a_bare_issue_resolves_against_the_origin_remote(self):
        with patch.object(rest, "origin_repo", return_value=(OWNER, REPO)):
            for bare in ("42", "#42"):
                with self.subTest(bare=bare):
                    fake = FakeApi(two_issues())
                    code, out, err = run([bare, "--blocked_by", "17"], fake)
                    self.assertEqual(code, 0, err)
                    self.assertIn(f"Linked: {slug(42)} is blocked by {slug(17)}.", out)

    def test_a_bare_issue_with_no_origin_is_refused_before_any_call(self):
        def no_origin(cwd=None):
            raise ValueError("the current directory is not in a git repository with an origin")

        fake = FakeApi(two_issues())
        with patch.object(rest, "origin_repo", no_origin):
            code, _, err = run(["42", "--blocked_by", "17"], fake)
        self.assertEqual(code, 1)
        self.assertIn("owner/repo#N", err)
        self.assertEqual(fake.calls, [])

    def test_a_comment_url_is_refused_as_an_issue(self):
        url = f"https://github.com/{OWNER}/{REPO}/issues/42#issuecomment-5"
        for argv in ([url], [slug(42), "--bby", url]):
            with self.subTest(argv=argv):
                fake = FakeApi(two_issues())
                code, _, err = run(argv, fake)
                self.assertEqual(code, 1)
                self.assertIn("comment", err)
                self.assertFalse([c for c in fake.calls if c[0] == "POST"])


if __name__ == "__main__":
    unittest.main()
