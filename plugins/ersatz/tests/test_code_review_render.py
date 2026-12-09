#!/usr/bin/env python3
"""The code-review skill's render.py prints what Claude Code's /code-review sends.

code_review_cases.json lists runs of the built-in /code-review in Claude Code
2.1.340: the arguments typed, what else the prompt depended on, and the
SHA-256 of the prompt it sent (PROVENANCE.md in the plugin root says how they
were captured). The first test renders each one and compares hashes, so a
change to render.py or to a file in parts/ that alters any captured prompt
fails here. The hashes stand in for the prompts so that the text is kept once,
in parts/.

The other tests cover what the cases cannot: reading the repository in the
current directory, and the command line.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(HERE, "..", "skills", "code-review")

_spec = importlib.util.spec_from_file_location("render", os.path.join(SKILL, "render.py"))
render = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render)

with open(os.path.join(HERE, "code_review_cases.json"), encoding="utf-8") as _f:
    CASES = json.load(_f)


def rendered(case):
    options = dict(case["options"])
    if isinstance(options.get("review_md"), list):
        options["review_md"] = tuple(options["review_md"])
    return render.render(case["arguments"].split(), **options)


class CapturedPrompts(unittest.TestCase):
    def test_every_captured_prompt_is_reproduced(self):
        for case in CASES:
            with self.subTest(arguments=case["arguments"], options=case["options"]):
                digest = hashlib.sha256(rendered(case).encode("utf-8")).hexdigest()
                self.assertEqual(digest, case["sha256"])

    def test_no_fill_in_is_left_unfilled(self):
        for case in CASES:
            with self.subTest(arguments=case["arguments"], options=case["options"]):
                self.assertNotIn("{{", rendered(case))

    def test_every_part_is_used(self):
        used = set()
        real_part = render.part

        def recording_part(name, **values):
            used.add(name + ".md")
            return real_part(name, **values)

        render.part = recording_part
        try:
            for case in CASES:
                rendered(case)
        finally:
            render.part = real_part
        self.assertEqual(used, set(os.listdir(render.PARTS)))


class Repository(unittest.TestCase):
    def setUp(self):
        # Keep the developer's git settings, such as commit signing or hooks,
        # out of the scratch repositories.
        environment = mock.patch.dict(
            os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        environment.start()
        self.addCleanup(environment.stop)
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.repo = os.path.join(self._dir.name, "repo")
        os.mkdir(self.repo)
        self._cwd = os.getcwd()
        self.addCleanup(os.chdir, self._cwd)
        os.chdir(self.repo)
        self.git("init", "-q", "-b", "main")
        self.commit("a.txt", "a\n")

    def git(self, *args):
        subprocess.run(
            ("git", "-c", "user.name=t", "-c", "user.email=t@example.com") + args,
            check=True, capture_output=True)

    def commit(self, name, text):
        with open(name, "w", encoding="utf-8") as f:
            f.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)

    def with_default_branch(self):
        """Give the repository an origin whose default branch git knows."""
        origin = os.path.join(self._dir.name, "origin.git")
        self.git("clone", "-q", "--bare", self.repo, origin)
        self.git("remote", "add", "origin", origin)
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "main")

    def test_no_remote_and_no_review_md(self):
        self.assertEqual(render.inspect_repository(), (False, None))

    def test_gitlab_com_origin_over_https_and_ssh(self):
        for url in ("https://gitlab.com/a/b.git", "git@gitlab.com:a/b.git",
                    "https://user:token@gitlab.com/a/b.git", "ssh://gitlab.com/a/b.git",
                    "ssh://user@gitlab.com/a/b.git", "ssh://git@gitlab.com:22/a/b.git",
                    "https://gitlab.com:443/a/b.git", "git://gitlab.com/a/b.git",
                    "http://gitlab.com/a/b", "https://GitLab.com/a/b.git",
                    "https://www.gitlab.com/a/b.git", "git@GitLab.com:a/b.git",
                    "git@www.gitlab.com:a/b.git", "https://u@www.GITLAB.COM:8443/a/b"):
            with self.subTest(url=url):
                self.git("remote", "add", "origin", url)
                self.assertTrue(render.inspect_repository()[0])
                self.git("remote", "remove", "origin")

    def test_other_hosts_are_not_gitlab(self):
        for url in ("https://github.com/a/b.git", "https://gitlab.example.com/a/b.git",
                    "ssh://git@gitlab.corp.io:2222/a/b.git", "gl@gitlab.com:a/b.git",
                    "Git@gitlab.com:a/b.git", "gitlab.com:a/b.git", "HTTPS://gitlab.com/a/b.git",
                    "https://notgitlab.com/a/b.git", "https://gitlab.com.evil.com/a/b.git"):
            with self.subTest(url=url):
                self.git("remote", "add", "origin", url)
                self.assertFalse(render.inspect_repository()[0])
                self.git("remote", "remove", "origin")

    def test_origin_decides_over_another_remote(self):
        self.git("remote", "add", "upstream", "https://gitlab.com/a/b.git")
        self.assertTrue(render.inspect_repository()[0])
        self.git("remote", "add", "origin", "https://github.com/a/b.git")
        self.assertFalse(render.inspect_repository()[0])

    def test_review_md_on_the_default_branch_is_followed(self):
        self.commit("ReView.md", "rules\n")
        self.with_default_branch()
        commit = subprocess.run(
            ("git", "rev-parse", "origin/HEAD"), check=True, capture_output=True, text=True
        ).stdout.strip()
        self.assertEqual(render.inspect_repository(), (False, (commit, "ReView.md")))

    def test_review_md_off_the_default_branch_is_left_out(self):
        self.with_default_branch()
        self.commit("REVIEW.md", "rules\n")
        self.assertEqual(render.inspect_repository(), (False, None))

    def test_review_md_below_the_root_is_left_out(self):
        os.mkdir(".github")
        self.commit(os.path.join(".github", "REVIEW.md"), "rules\n")
        self.with_default_branch()
        self.assertEqual(render.inspect_repository(), (False, None))

    def test_review_md_is_read_from_the_root_in_a_subdirectory(self):
        os.mkdir("sub")
        self.commit(os.path.join("sub", "review.md"), "rules\n")
        self.commit("REVIEW.md", "rules\n")
        self.with_default_branch()
        os.chdir("sub")
        self.assertEqual(render.inspect_repository()[1][1], "REVIEW.md")

    def test_review_md_in_a_subdirectory_only_is_left_out(self):
        os.mkdir("sub")
        self.commit(os.path.join("sub", "REVIEW.md"), "rules\n")
        os.chdir("sub")
        self.assertEqual(render.inspect_repository(), (False, None))
        self.with_default_branch()
        self.assertEqual(render.inspect_repository(), (False, None))

    def test_committed_review_md_without_a_known_default_branch(self):
        self.commit("REVIEW.md", "rules\n")
        self.assertEqual(render.inspect_repository(), (False, "not followed"))

    def test_untracked_review_md_without_a_known_default_branch(self):
        with open("REVIEW.md", "w", encoding="utf-8") as f:
            f.write("rules\n")
        self.assertEqual(render.inspect_repository(), (False, None))

    def test_outside_a_repository(self):
        os.chdir(self._dir.name)
        self.assertEqual(render.inspect_repository(), (False, None))


class CommandLine(unittest.TestCase):
    def run_main(self, *argv, effort=None):
        saved = os.environ.pop("CLAUDE_EFFORT", None)
        if effort:
            os.environ["CLAUDE_EFFORT"] = effort
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                render.main(list(argv))
        finally:
            os.environ.pop("CLAUDE_EFFORT", None)
            if saved is not None:
                os.environ["CLAUDE_EFFORT"] = saved
        return out.getvalue()

    def test_arguments_as_one_string_or_several(self):
        want = render.render(["low", "--fix", "a.py"])
        self.assertEqual(self.run_main("--no-git", "--", "low --fix a.py"), want)
        self.assertEqual(self.run_main("--no-git", "--", "low", "--fix", "a.py"), want)

    def test_options(self):
        self.assertEqual(
            self.run_main("--no-git", "--no-agent", "--session-effort=xhigh",
                          "--last-level", "max", "--last-max-findings", "all"),
            render.render([], agent=False, session_effort="xhigh",
                          last_level="max", last_max_findings="all"))

    def test_session_effort_from_the_environment_or_empty(self):
        self.assertEqual(self.run_main("--no-git", effort="low"),
                         render.render([], session_effort="low"))
        self.assertEqual(self.run_main("--no-git", "--session-effort="), render.render([]))


if __name__ == "__main__":
    unittest.main()
