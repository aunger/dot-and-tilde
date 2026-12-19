#!/usr/bin/env python3
"""Unit tests for the orchestrate plugin's hook scripts in this directory.

The two hooks are also driven end to end, as Claude Code drives them: a JSON
payload on stdin, the verdict in the exit code, the reason on stderr.
"""

import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import check_dispatch  # noqa: E402
import dispatch_form  # noqa: E402
import hook_state  # noqa: E402
import orchestrator_guard  # noqa: E402
import protect_state  # noqa: E402

# How long an /orch-hooks setting lasts, as every result line states it.
# Spelled out rather than imported, so the test pins the wording users see.
LASTS = " until the session ends or /orch-hooks changes it, even across a later /orchestrate"
# Every hook /orch-hooks can name, as the state file spells them.
BOTH = ("dispatch", "guard")
USAGE = (
    "Usage: /orch-hooks disengage [hook] | engage [hook] | status,"
    " where hook is dispatch or guard (both when omitted)"
)


def status_line(session_id, dispatch, guard):
    """The status line for a session, given each hook's state."""
    each = "dispatch %s, guard %s" % (dispatch, guard)
    return "orchestrate hooks for session %s: %s, each%s" % (session_id, each, LASTS)


FORM = (
    "Repository: aunger/gallery-button-for-pixel-camera\n"
    "Issue: #164\n"
    "PR: None\n"
    "Branch: feature/issue-164-orchestrate-plugin\n"
    "Verification plan comment: None\n"
)


def agent_call(subagent_type, prompt, **extra):
    tool_input = {"subagent_type": subagent_type, "prompt": prompt, "description": "dispatch"}
    tool_input.update(extra)
    return {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": tool_input}


def run_hook(script, payload):
    """Run a hook script as Claude Code would; return (exit code, stderr)."""
    completed = subprocess.run(
        [sys.executable, os.path.join(HERE, script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, completed.stderr


class TestFormErrors(unittest.TestCase):
    def test_the_form_passes(self):
        self.assertEqual(dispatch_form.form_errors(FORM), [])

    def test_surrounding_blank_lines_and_trailing_spaces_are_tolerated(self):
        padded = "\n\n" + FORM.replace("\n", "   \n") + "\n\n"
        self.assertEqual(dispatch_form.form_errors(padded), [])

    def test_every_none_value_passes(self):
        text = (
            "Repository: o/r\nIssue: None\nPR: None\nBranch: None\n"
            "Verification plan comment: None\n"
        )
        self.assertEqual(dispatch_form.form_errors(text), [])

    def test_numbers_pass(self):
        text = "Repository: o/r\nIssue: #1\nPR: #22\nBranch: fix/issue-1-x\nVerification plan comment: 3344\n"
        self.assertEqual(dispatch_form.form_errors(text), [])

    def test_a_sixth_line_is_an_error(self):
        errors = dispatch_form.form_errors(FORM + "Please focus on the tests.\n")
        self.assertTrue(any("line 6 is not part of the form" in e for e in errors), errors)

    def test_a_preamble_is_an_error(self):
        errors = dispatch_form.form_errors("You are a Programmer.\n" + FORM)
        self.assertTrue(any("line 1 must begin with 'Repository: '" in e for e in errors), errors)

    def test_a_missing_line_is_an_error(self):
        errors = dispatch_form.form_errors("\n".join(FORM.splitlines()[:4]))
        self.assertTrue(any("line 5 is missing" in e for e in errors), errors)

    def test_order_matters(self):
        lines = FORM.splitlines()
        swapped = "\n".join([lines[1], lines[0]] + lines[2:])
        self.assertNotEqual(dispatch_form.form_errors(swapped), [])

    def test_a_bare_number_is_not_an_issue(self):
        errors = dispatch_form.form_errors(FORM.replace("Issue: #164", "Issue: 164"))
        self.assertTrue(any("not a valid Issue value" in e for e in errors), errors)

    def test_a_comment_id_is_bare_digits_not_a_url(self):
        bad = FORM.replace(
            "Verification plan comment: None",
            "Verification plan comment: https://github.com/o/r/pull/1#issuecomment-5",
        )
        self.assertNotEqual(dispatch_form.form_errors(bad), [])

    def test_a_repository_needs_owner_and_name(self):
        self.assertNotEqual(dispatch_form.form_errors(FORM.replace("aunger/", "")), [])

    def test_branch_names(self):
        def branch_ok(value):
            return (
                dispatch_form.form_errors(
                    FORM.replace("feature/issue-164-orchestrate-plugin", value)
                )
                == []
            )

        for value in (
            "None",
            "main",
            "fix/issue-7-null-check",
            "claude/deep-planner-requester-comment-ncpws6",
            "release/v1.2.3",
            "a" * dispatch_form.BRANCH_MAX_LENGTH,
        ):
            self.assertTrue(branch_ok(value), value)
        for value in (
            "fix/issue-12-NOTE:the-null-check-in-CameraOverlay.kt:88-is-the-bug",
            "a" * (dispatch_form.BRANCH_MAX_LENGTH + 1),
            "fix/../main",
            "-x",
            "/x",
            "x/",
            "x//y",
            ".hidden",
            "x/.y",
            "x.lock",
            "x~1",
            "x^2",
            "focus,on,tests",
            "a'b",
        ):
            self.assertFalse(branch_ok(value), value)

    def test_a_branch_with_a_space_is_an_error(self):
        self.assertNotEqual(
            dispatch_form.form_errors(FORM.replace("Branch: feature", "Branch: my feature")), []
        )

    def test_non_text_is_an_error(self):
        self.assertEqual(dispatch_form.form_errors(None), ["the prompt is not text"])

    def test_the_refusal_names_the_errors_and_shows_the_form(self):
        message = dispatch_form.refusal("the prompt", ["line 6 is not part of the form: 'x'"])
        self.assertIn("refused: the prompt is not the dispatch form", message)
        self.assertIn("- line 6 is not part of the form", message)
        self.assertIn("Verification plan comment: {numeric comment id} or None", message)


class TestCheckDispatch(unittest.TestCase):
    def test_plugin_agent_with_the_form_passes(self):
        for name in dispatch_form.AGENT_NAMES:
            code, _ = check_dispatch.decide(agent_call("orchestrate:" + name, FORM))
            self.assertEqual(code, 0, name)

    def test_plugin_agent_with_prose_is_refused(self):
        code, message = check_dispatch.decide(
            agent_call("orchestrate:reviewer", "Review PR #12 carefully.\n" + FORM)
        )
        self.assertEqual(code, 2)
        self.assertIn("orchestrate:reviewer dispatch", message)

    def test_other_agents_pass_through(self):
        for subagent_type in ("general-purpose", "Explore", "deep-planner", "other:reviewer"):
            code, message = check_dispatch.decide(agent_call(subagent_type, "Do anything."))
            self.assertEqual((code, message), (0, ""), subagent_type)

    def test_other_tools_pass_through(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
        self.assertEqual(check_dispatch.decide(payload), (0, ""))

    def test_malformed_payloads_pass_through(self):
        for payload in ({}, [], {"tool_name": "Agent"}, {"tool_name": "Agent", "tool_input": "x"}):
            self.assertEqual(check_dispatch.decide(payload), (0, ""), payload)

    def test_end_to_end_refusal(self):
        code, stderr = run_hook(
            "check_dispatch.py", agent_call("orchestrate:programmer", "Fix the bug in Foo.kt.")
        )
        self.assertEqual(code, 2)
        self.assertIn("[orchestrate] refused", stderr)

    def test_end_to_end_pass(self):
        code, stderr = run_hook("check_dispatch.py", agent_call("orchestrate:programmer", FORM))
        self.assertEqual((code, stderr), (0, ""))

    def test_unreadable_input_never_blocks(self):
        completed = subprocess.run(
            [sys.executable, os.path.join(HERE, "check_dispatch.py")],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("could not read its input", completed.stderr)


def main_call(tool_name, **tool_input):
    return {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input}


class TestOrchestratorGuard(unittest.TestCase):
    # Where an installed plugin lives: under a `.claude` directory that is not the project's.
    # Fixed here, with the project directory, so that no verdict turns on where the checkout
    # running the tests lives (an agent worktree is under `.claude/worktrees/`), on the cwd,
    # or on a CLAUDE_PROJECT_DIR the test run inherits.
    PLUGIN_ROOT = "/home/u/.claude/plugins/cache/dot-and-tilde/orchestrate/1.0.0"

    def setUp(self):
        for patcher in (
            patch.object(orchestrator_guard, "PLUGIN_ROOT", self.PLUGIN_ROOT),
            patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": "/repo"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        # The guard resolves a relative path against the cwd, so run from an empty directory.
        cwd = tempfile.TemporaryDirectory()
        self.addCleanup(cwd.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd.name)

    def test_edits_are_refused_in_the_main_session(self):
        for tool in ("Edit", "Write", "NotebookEdit"):
            code, message = orchestrator_guard.decide(main_call(tool, file_path="app/Foo.kt"))
            self.assertEqual(code, 2, tool)
            self.assertIn("does not edit or write files", message)

    def test_a_sub_agent_may_edit(self):
        payload = main_call("Edit", file_path="app/Foo.kt")
        payload["agent_id"] = "agent-123"
        self.assertEqual(orchestrator_guard.decide(payload), (0, ""))

    def test_reading_markdown_and_dot_claude_files_is_allowed(self):
        for path in (
            "AGENTS.md",
            "/repo/agents/code_edit.md",
            "/repo/.claude/orchestrate.json",
            "/repo/.claude/skills/orchestrate/reference/ci-monitor-loop.md",
            os.path.join(self.PLUGIN_ROOT, "hooks", "hooks.json"),
        ):
            self.assertEqual(
                orchestrator_guard.decide(main_call("Read", file_path=path)), (0, ""), path
            )

    def test_a_dot_claude_directory_outside_the_project_is_not_readable(self):
        for path in (
            "/root/.claude/projects/-repo/session/subagents/agent-x.jsonl",
            "/elsewhere/.claude/settings.json",
            "/repo/app/.claude/x.json",
        ):
            code, _ = orchestrator_guard.decide(main_call("Read", file_path=path))
            self.assertEqual(code, 2, path)

    def test_a_plugin_root_under_a_worktree_is_not_readable(self):
        root = "/repo/.claude/worktrees/agent-x/plugins/orchestrate"
        with patch.object(orchestrator_guard, "PLUGIN_ROOT", root):
            code, message = orchestrator_guard.decide(
                main_call("Read", file_path=os.path.join(root, "hooks", "hooks.json"))
            )
        self.assertEqual(code, 2)
        self.assertIn(".claude/worktrees/", message)

    def test_dot_segments_do_not_get_past_the_worktree_rule(self):
        for path in (
            "/repo/.claude/./worktrees/agent-x/app/Foo.kt",
            "/repo/.claude/x/../worktrees/agent-x/app/Foo.kt",
            "/repo/.claude/./worktrees/agent-x/README.md",
        ):
            code, message = orchestrator_guard.decide(main_call("Read", file_path=path))
            self.assertEqual(code, 2, path)
            self.assertIn(".claude/worktrees/", message)
            for grep in ({"path": path}, {"path": path, "glob": "*.md"}):
                code, _ = orchestrator_guard.decide(main_call("Grep", pattern="x", **grep))
                self.assertEqual(code, 2, grep)

    def test_case_variants_do_not_get_past_the_worktree_rule(self):
        # On a case-insensitive filesystem these name the worktree itself; the rule ignores
        # case everywhere, so the test holds on a case-sensitive one too.
        for path in (
            "/repo/.claude/Worktrees/agent-x/app/Foo.kt",
            "/repo/.Claude/worktrees/agent-x/app/Foo.kt",
            "/repo/.CLAUDE/WORKTREES/agent-x/README.md",
            "C:\\repo\\.Claude\\Worktrees\\agent-x\\Foo.kt",
            # U+017F LONG S: str.lower() keeps it, but it case-folds to "s", as APFS folds it.
            "/repo/.claude/worktree\u017f/agent-x/app/Foo.kt",
        ):
            code, message = orchestrator_guard.decide(main_call("Read", file_path=path))
            self.assertEqual(code, 2, path)
            self.assertIn(".claude/worktrees/", message)
            for grep in ({"path": path}, {"path": path, "glob": "*.md"}):
                code, _ = orchestrator_guard.decide(main_call("Grep", pattern="x", **grep))
                self.assertEqual(code, 2, grep)

    def test_a_grep_whose_search_would_reach_the_worktrees_is_refused(self):
        for tool_input in (
            {"path": "/repo/.claude"},
            {"path": "/repo/.claude/"},
            {"path": "/repo/.claude/skills/.."},
            {"path": "/repo/.claude", "glob": "*.md"},
            {"path": "/repo/.Claude", "glob": "*.md"},
            {"path": "/repo/.claude/worktree\u017f", "glob": "*.md"},
            {"path": "/repo/.claude/worktree\u017f/agent-x"},
            {"path": "/repo", "glob": "*.md"},
            {"path": "/REPO", "glob": "**/*.md"},
            {"path": "/", "glob": "*.md"},
            {"path": "/elsewhere/.claude", "glob": "*.md"},
        ):
            code, message = orchestrator_guard.decide(main_call("Grep", pattern="x", **tool_input))
            self.assertEqual(code, 2, tool_input)
            self.assertIn("cannot reach .claude/worktrees/", message)
        for tool_input in (
            {"path": "/repo/.claude/skills"},
            {"path": "/repo/.claude/orchestrate.json"},
            {"path": "/repo/docs", "glob": "*.md"},
            {"path": "/repo/AGENTS.md"},
        ):
            self.assertEqual(
                orchestrator_guard.decide(main_call("Grep", pattern="x", **tool_input)),
                (0, ""),
                tool_input,
            )

    def test_a_markdown_glob_must_match_only_markdown(self):
        for glob in (
            "!*.md",
            "*.kt *.md",
            "*.kt,*.md",
            "*.kt\t*.md",
            "{*.kt,*.md}",
            "*.md !README.md",
            "*.md,!x.markdown",
            "{*.kt,*.md",
            "*.kt},*.md",
            "",
            " , ",
        ):
            grep = main_call("Grep", pattern="x", path="/repo/src", glob=glob)
            self.assertEqual(orchestrator_guard.decide(grep)[0], 2, glob)
        for glob in (
            "*.md",
            "**/*.MD",
            "*.md *.markdown",
            "*.md,docs/*.markdown",
            "**/{docs,notes}/*.md",
            "{a,b}.md",
        ):
            grep = main_call("Grep", pattern="x", path="/repo/src", glob=glob)
            self.assertEqual(orchestrator_guard.decide(grep), (0, ""), glob)

    def test_a_grep_with_no_path_is_refused_from_the_project_root(self):
        # The search then starts at the cwd, which is the project root here.
        project = os.path.realpath(os.getcwd())
        os.makedirs(os.path.join(project, ".claude", "skills"))
        os.environ["CLAUDE_PROJECT_DIR"] = project
        for tool_input in ({"glob": "**/*.md"}, {"path": ".", "glob": "*.md"}, {"path": ".claude"}):
            code, _ = orchestrator_guard.decide(main_call("Grep", pattern="x", **tool_input))
            self.assertEqual(code, 2, tool_input)
        self.assertEqual(
            orchestrator_guard.decide(main_call("Grep", pattern="x", path=".claude/skills"))[0], 0
        )
        os.chdir(os.path.join(project, ".claude", "skills"))
        grep = main_call("Grep", pattern="x", glob="*.md")
        self.assertEqual(orchestrator_guard.decide(grep)[0], 0)
        self.assertEqual(orchestrator_guard.decide(main_call("Grep", pattern="x", path="."))[0], 0)

    def test_a_grep_with_no_path_searches_the_payloads_cwd(self):
        # The Grep tool searches the session's cwd, which the payload reports; the hook
        # process's own cwd (an empty directory here) does not decide.
        payload = main_call("Grep", pattern="x", glob="*.md")
        payload["cwd"] = "/repo"
        self.assertEqual(orchestrator_guard.decide(payload)[0], 2)
        payload["cwd"] = "/repo/docs"
        self.assertEqual(orchestrator_guard.decide(payload), (0, ""))

    def test_a_symlink_to_the_dot_claude_directory_is_refused_as_a_grep_root(self):
        project = os.path.realpath(os.getcwd())
        os.makedirs(os.path.join(project, ".claude", "worktrees", "agent-x"))
        os.symlink(os.path.join(project, ".claude"), os.path.join(project, "link"))
        os.environ["CLAUDE_PROJECT_DIR"] = project
        grep = main_call("Grep", pattern="x", path=os.path.join(project, "link"), glob="*.md")
        self.assertEqual(orchestrator_guard.decide(grep)[0], 2)

    def test_symlinks_do_not_get_past_the_worktree_rule(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = os.path.realpath(tmp.name)
        claude = os.path.join(project, ".claude")
        worktree = os.path.join(claude, "worktrees", "agent-x")
        os.makedirs(worktree)
        for name in ("Foo.kt", "README.md"):
            open(os.path.join(worktree, name), "w").close()
        open(os.path.join(claude, "orchestrate.json"), "w").close()
        os.symlink(worktree, os.path.join(claude, "link"))
        os.symlink(worktree, os.path.join(project, "link"))
        os.environ["CLAUDE_PROJECT_DIR"] = project

        def read(path):
            return orchestrator_guard.decide(main_call("Read", file_path=path))[0]

        self.assertEqual(read(os.path.join(claude, "orchestrate.json")), 0)
        for path in (
            os.path.join(claude, "link", "Foo.kt"),
            os.path.join(project, "link", "README.md"),
        ):
            self.assertEqual(read(path), 2, path)
            grep = main_call("Grep", pattern="x", path=os.path.dirname(path), glob="*.md")
            self.assertEqual(orchestrator_guard.decide(grep)[0], 2, path)
        # A worktrees directory that is itself a symlink is refused by its written path.
        elsewhere = os.path.join(project, "elsewhere")
        os.makedirs(os.path.join(elsewhere, "agent-y"))
        os.rename(os.path.join(claude, "worktrees"), os.path.join(elsewhere, "moved"))
        os.symlink(elsewhere, os.path.join(claude, "worktrees"))
        self.assertEqual(read(os.path.join(claude, "worktrees", "agent-y", "README.md")), 2)

    def test_a_relative_path_resolves_against_the_cwd(self):
        project = os.path.realpath(os.getcwd())
        worktree = os.path.join(project, ".claude", "worktrees", "agent-x")
        os.makedirs(worktree)
        os.environ["CLAUDE_PROJECT_DIR"] = project
        os.chdir(worktree)
        self.assertEqual(orchestrator_guard.decide(main_call("Read", file_path="README.md"))[0], 2)
        self.assertEqual(orchestrator_guard.decide(main_call("Grep", pattern="x", path="."))[0], 2)

    def test_a_path_that_cannot_be_resolved_is_refused(self):
        code, _ = orchestrator_guard.decide(main_call("Read", file_path="/repo/x\x00.md"))
        self.assertEqual(code, 2)

    def test_without_a_project_dir_the_payload_cwd_stands_in(self):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        with patch.dict(os.environ, env, clear=True):
            payload = main_call("Read", file_path="/repo/.claude/orchestrate.json")
            payload["cwd"] = "/repo"
            self.assertEqual(orchestrator_guard.decide(payload), (0, ""))
            payload["cwd"] = "/other"
            self.assertEqual(orchestrator_guard.decide(payload)[0], 2)

    def test_reading_source_is_refused(self):
        for path in ("app/src/main/java/Foo.kt", "scripts/ci/x.py", "build.gradle.kts", ""):
            code, message = orchestrator_guard.decide(main_call("Read", file_path=path))
            self.assertEqual(code, 2, path)
            self.assertIn("does not read source files", message)

    def test_send_message_must_be_the_form(self):
        self.assertEqual(
            orchestrator_guard.decide(main_call("SendMessage", to="agent-1", message=FORM)), (0, "")
        )
        code, message = orchestrator_guard.decide(
            main_call("SendMessage", to="agent-1", message="Please also fix the tests.")
        )
        self.assertEqual(code, 2)
        self.assertIn("this SendMessage is not the dispatch form", message)

    def test_other_tools_pass_through(self):
        self.assertEqual(orchestrator_guard.decide(main_call("Bash", command="date -u")), (0, ""))
        self.assertEqual(orchestrator_guard.decide({}), (0, ""))

    def test_end_to_end(self):
        code, stderr = run_hook("orchestrator_guard.py", main_call("Write", file_path="x.py"))
        self.assertEqual(code, 2)
        self.assertIn("Orchestrator mode", stderr)
        self.assertIn("/orch-hooks disengage guard", stderr)
        code, stderr = run_hook("orchestrator_guard.py", main_call("Read", file_path="README.md"))
        self.assertEqual((code, stderr), (0, ""))


class TestHookState(unittest.TestCase):
    """hook_state.py: the switch both hooks consult first."""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, ".state", "disengaged-sessions")

    def tearDown(self):
        self.tmp.cleanup()

    def hooks_off(self, session_id, environ=None):
        """Return the hooks disengaged for a session, in hook_state.HOOKS order."""
        return tuple(
            hook
            for hook in hook_state.HOOKS
            if hook_state.hook_disengaged(hook, session_id, self.state, environ or {})
        )

    def test_fresh_state_is_engaged(self):
        self.assertEqual(self.hooks_off("s1"), ())
        self.assertEqual(self.hooks_off(None), ())

    def test_disengage_then_engage_one_session(self):
        hook_state.disengage("s1", self.state)
        self.assertEqual(self.hooks_off("s1"), BOTH)
        self.assertEqual(self.hooks_off("s2"), ())
        hook_state.disengage("s1", self.state)
        self.assertEqual(list(hook_state.read_state(self.state)), ["s1"])
        hook_state.engage("s1", self.state)
        self.assertEqual(self.hooks_off("s1"), ())
        self.assertEqual(list(hook_state.read_state(self.state)), [])

    def write_file(self, text):
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        with open(self.state, "w", encoding="utf-8") as handle:
            handle.write(text)

    def read_file(self):
        with open(self.state, encoding="utf-8") as handle:
            return handle.read()

    def test_a_file_of_bare_ids_still_disengages_both_hooks(self):
        # The format every earlier version wrote: one session id per line.
        self.write_file("s1\n  s2  \n\ns1\n")
        self.assertEqual(self.hooks_off("s1"), BOTH)
        self.assertEqual(self.hooks_off("s2"), BOTH)
        self.assertEqual(self.hooks_off("s3"), ())

    def test_a_line_naming_a_hook_disengages_that_hook_alone(self):
        self.write_file("s1 guard\ns2 dispatch\ns3 dispatch\ns3 guard\n")
        self.assertEqual(self.hooks_off("s1"), ("guard",))
        self.assertEqual(self.hooks_off("s2"), ("dispatch",))
        self.assertEqual(self.hooks_off("s3"), BOTH)

    def test_lines_this_version_cannot_read_are_skipped(self):
        self.write_file("s1 other\ns2 guard extra\ns3 guard\n")
        self.assertEqual(self.hooks_off("s1"), ())
        self.assertEqual(self.hooks_off("s2"), ())
        self.assertEqual(self.hooks_off("s3"), ("guard",))

    def test_the_writer_keeps_a_session_with_both_hooks_off_as_a_bare_id(self):
        hook_state.write_state(
            {"s1": {"guard"}, "s2": set(BOTH), "s3": {"dispatch"}, "s4": set()}, self.state
        )
        self.assertEqual(self.read_file(), "s1 guard\ns2\ns3 dispatch\n")

    def test_environment_variable_disengages_every_session(self):
        for value in ("1", "yes", "disengaged"):
            self.assertEqual(self.hooks_off("s1", {hook_state.ENV_VAR: value}), BOTH, value)
            self.assertEqual(self.hooks_off(None, {hook_state.ENV_VAR: value}), BOTH, value)
        for value in ("", "0", "false", "False"):
            self.assertEqual(self.hooks_off("s1", {hook_state.ENV_VAR: value}), (), value)

    def test_status_lines(self):
        self.assertEqual(
            hook_state.status("s1", self.state, environ={}),
            status_line("s1", "engaged", "engaged"),
        )
        hook_state.disengage("s1", self.state, hook="guard")
        self.assertEqual(
            hook_state.status("s1", self.state, environ={}),
            status_line("s1", "engaged", "disengaged"),
        )
        hook_state.disengage("s1", self.state)
        self.assertEqual(
            hook_state.status("s1", self.state, environ={}),
            status_line("s1", "disengaged", "disengaged"),
        )
        self.assertEqual(
            hook_state.status("s1", self.state, {hook_state.ENV_VAR: "1"}),
            "orchestrate hooks disengaged for every session by ORCHESTRATE_HOOKS_DISENGAGED"
            " while Claude Code's environment sets it;"
            " /orch-hooks and /orchestrate do not change it",
        )
        self.assertEqual(
            hook_state.status(None, self.state, environ={}),
            (
                "orchestrate hooks engaged unless a session is listed in %s;"
                " a listed session stays disengaged for the hooks listed" % self.state
            )
            + LASTS,
        )

    def test_engage_and_disengage_under_the_variable_say_it_governs(self):
        environ = {hook_state.ENV_VAR: "1"}
        env_line = (
            "orch-hooks result: orchestrate hooks disengaged for every session by"
            " ORCHESTRATE_HOOKS_DISENGAGED while Claude Code's environment sets it;"
            " /orch-hooks and /orchestrate do not change it."
        )
        cases = (("disengage", "disengaged", ["s1"]), ("engage", "engaged", []))
        for command, state, listed in cases:
            self.assertEqual(
                self.context_of(self.expansion(command, environ=environ)),
                env_line + " /orch-hooks recorded session s1 as %s, which applies once"
                " Claude Code runs without the variable and lasts" % state + LASTS,
                command,
            )
            self.assertEqual(list(hook_state.read_state(self.state)), listed, command)
            self.assertEqual(self.hooks_off("s1", environ), BOTH, command)

    def expansion(
        self, command_args, command_name="orchestrate:orch-hooks", session_id="s1", environ=None
    ):
        payload = {
            "hook_event_name": "UserPromptExpansion",
            "expansion_type": "slash_command",
            "command_name": command_name,
            "command_args": command_args,
            "command_source": "plugin",
            "session_id": session_id,
        }
        return hook_state.expansion_output(payload, self.state, environ=environ or {})

    def context_of(self, output):
        return output["hookSpecificOutput"]["additionalContext"]

    def test_the_expansion_hook_applies_each_command(self):
        self.assertEqual(
            self.context_of(self.expansion("disengage")),
            "orch-hooks result: orchestrate hooks disengaged for session s1" + LASTS,
        )
        self.assertEqual(self.hooks_off("s1"), BOTH)
        self.assertEqual(
            self.context_of(self.expansion("status")),
            "orch-hooks result: " + status_line("s1", "disengaged", "disengaged"),
        )
        self.assertEqual(
            self.context_of(self.expansion(" engage ")),
            "orch-hooks result: orchestrate hooks engaged for session s1" + LASTS,
        )
        self.assertEqual(self.hooks_off("s1"), ())

    def test_disengage_and_engage_can_name_one_hook(self):
        self.assertEqual(
            self.context_of(self.expansion("disengage guard")),
            "orch-hooks result: orchestrate guard hook disengaged for session s1" + LASTS,
        )
        self.assertEqual(self.hooks_off("s1"), ("guard",))
        self.assertEqual(self.read_file(), "s1 guard\n")
        self.assertEqual(
            self.context_of(self.expansion("disengage dispatch")),
            "orch-hooks result: orchestrate dispatch hook disengaged for session s1" + LASTS,
        )
        self.assertEqual(self.hooks_off("s1"), BOTH)
        self.assertEqual(self.read_file(), "s1\n")
        self.assertEqual(
            self.context_of(self.expansion("engage dispatch")),
            "orch-hooks result: orchestrate dispatch hook engaged for session s1" + LASTS,
        )
        self.assertEqual(self.hooks_off("s1"), ("guard",))
        self.assertEqual(
            self.context_of(self.expansion("status")),
            "orch-hooks result: " + status_line("s1", "engaged", "disengaged"),
        )
        self.expansion("engage guard")
        self.assertEqual(self.hooks_off("s1"), ())
        self.assertEqual(self.read_file(), "")

    def test_engaging_one_hook_of_a_bare_listed_session_leaves_the_other_off(self):
        self.write_file("s1\ns2\n")
        self.expansion("engage guard")
        self.assertEqual(self.hooks_off("s1"), ("dispatch",))
        self.assertEqual(self.hooks_off("s2"), BOTH)
        self.assertEqual(self.read_file(), "s1 dispatch\ns2\n")

    def test_a_hook_change_under_the_variable_names_the_hook(self):
        self.assertEqual(
            self.context_of(self.expansion("disengage guard", environ={hook_state.ENV_VAR: "1"})),
            "orch-hooks result: orchestrate hooks disengaged for every session by"
            " ORCHESTRATE_HOOKS_DISENGAGED while Claude Code's environment sets it;"
            " /orch-hooks and /orchestrate do not change it. /orch-hooks recorded the guard"
            " hook of session s1 as disengaged, which applies once Claude Code runs without"
            " the variable and lasts" + LASTS,
        )
        self.assertEqual(self.hooks_off("s1"), ("guard",))

    def test_the_bare_command_name_counts_too(self):
        self.assertIn("disengaged", self.context_of(self.expansion("disengage", "orch-hooks")))

    def test_other_commands_are_left_alone(self):
        for name in ("orchestrate:orchestrate", "orchestrate", "other:orch-hooks-x", "", None):
            self.assertIsNone(self.expansion("disengage", name), name)
        self.assertEqual(list(hook_state.read_state(self.state)), [])

    def test_no_arguments_report_status_and_usage_and_change_nothing(self):
        for args in ("", "  ", None):
            self.assertEqual(
                self.context_of(self.expansion(args)),
                "orch-hooks result: " + status_line("s1", "engaged", "engaged") + ". " + USAGE,
                args,
            )
        self.assertEqual(list(hook_state.read_state(self.state)), [])
        hook_state.disengage("s1", self.state)
        self.assertEqual(
            self.context_of(self.expansion(None)),
            "orch-hooks result: " + status_line("s1", "disengaged", "disengaged") + ". " + USAGE,
        )
        self.assertEqual(list(hook_state.read_state(self.state)), ["s1"])

    def test_no_arguments_without_a_session_id_block(self):
        self.assertEqual(self.expansion("", session_id="")["decision"], "block")

    def test_bad_arguments_block_the_expansion_and_change_nothing(self):
        bad = ("off", "disengage now", "guard", "status guard", "engage guard dispatch")
        for args in bad:
            output = self.expansion(args)
            self.assertEqual(output["decision"], "block", args)
            self.assertEqual(
                output["reason"],
                USAGE + ". A disengage or engage lasts" + LASTS + ".",
                args,
            )
        self.assertEqual(list(hook_state.read_state(self.state)), [])

    def test_no_session_id_blocks(self):
        self.assertEqual(self.expansion("disengage", session_id="")["decision"], "block")
        self.assertEqual(list(hook_state.read_state(self.state)), [])

    def test_the_script_has_no_command_line_that_changes_state(self):
        completed = subprocess.run(
            [sys.executable, os.path.join(HERE, "hook_state.py"), "disengage", "--session", "x"],
            input="",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("could not read its input", completed.stderr)
        self.assertEqual(completed.stdout, "")

    def test_the_hook_end_to_end_prints_json(self):
        payload = {
            "hook_event_name": "UserPromptExpansion",
            "command_name": "orchestrate:orch-hooks",
            "command_args": "status",
            "session_id": "end-to-end-session-that-is-never-listed",
        }
        completed = subprocess.run(
            [sys.executable, os.path.join(HERE, "hook_state.py")],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        context = json.loads(completed.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("orch-hooks result: orchestrate hooks "), context)

    def test_a_disengaged_session_passes_both_hooks(self):
        hook_state.disengage("s1", self.state)
        with (
            patch.object(hook_state, "STATE_FILE", self.state),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop(hook_state.ENV_VAR, None)
            bad_dispatch = agent_call("orchestrate:programmer", "Fix the bug.")
            bad_dispatch["session_id"] = "s1"
            self.assertEqual(check_dispatch.decide(bad_dispatch), (0, ""))
            bad_dispatch["session_id"] = "s2"
            self.assertEqual(check_dispatch.decide(bad_dispatch)[0], 2)
            edit = main_call("Edit", file_path="app/Foo.kt")
            edit["session_id"] = "s1"
            self.assertEqual(orchestrator_guard.decide(edit), (0, ""))
            edit["session_id"] = "s2"
            self.assertEqual(orchestrator_guard.decide(edit)[0], 2)

    def test_each_hook_reads_its_own_line(self):
        self.write_file("s1 guard\ns2 dispatch\n")
        with (
            patch.object(hook_state, "STATE_FILE", self.state),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop(hook_state.ENV_VAR, None)
            bad_dispatch = agent_call("orchestrate:programmer", "Fix the bug.")
            edit = main_call("Edit", file_path="app/Foo.kt")
            for session, dispatch_code, edit_code in (("s1", 2, 0), ("s2", 0, 2)):
                bad_dispatch["session_id"] = edit["session_id"] = session
                self.assertEqual(check_dispatch.decide(bad_dispatch)[0], dispatch_code, session)
                self.assertEqual(orchestrator_guard.decide(edit)[0], edit_code, session)

    def test_the_hooks_read_the_state_file_under_the_plugin_root(self):
        # The guard is a skill hook, whose process Claude Code gives no
        # $CLAUDE_PLUGIN_DATA, so every reader and the writer derive the file
        # from the plugin root; a data directory in the environment is ignored.
        plugin_root = os.path.dirname(os.path.dirname(HERE))
        with patch.dict(os.environ, {"CLAUDE_PLUGIN_DATA": "/data/orchestrate"}):
            reloaded = importlib.reload(hook_state)
        self.assertEqual(
            reloaded.STATE_FILE, os.path.join(plugin_root, ".state", hook_state.STATE_FILE_NAME)
        )


class TestOrchestratorGuardCoverage(unittest.TestCase):
    """The worktree, Grep, Bash and Monitor rules of orchestrator_guard.py."""

    ROOT = orchestrator_guard.PLUGIN_ROOT

    def decide(self, tool, **tool_input):
        return orchestrator_guard.decide(main_call(tool, **tool_input))

    def test_nothing_under_a_worktree_may_be_read(self):
        for path in (
            "/repo/.claude/worktrees/agent-x/app/src/main/java/Foo.kt",
            "/repo/.claude/worktrees/agent-x/README.md",
            "/repo/.claude/worktrees/agent-x/.claude/orchestrate.json",
            "C:\\repo\\.claude\\worktrees\\agent-x\\Foo.kt",
        ):
            code, message = self.decide("Read", file_path=path)
            self.assertEqual(code, 2, path)
            self.assertIn(".claude/worktrees/", message)

    def test_a_directory_merely_named_worktrees_is_not_special(self):
        self.assertEqual(self.decide("Read", file_path="/repo/docs/worktrees/notes.md"), (0, ""))

    def test_grep(self):
        os.environ["CLAUDE_PROJECT_DIR"] = "/repo"
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        # A Grep with no path searches the cwd, so run from an empty directory: the checkout
        # running the tests may be under `.claude/worktrees/`, where that search is refused.
        cwd = tempfile.TemporaryDirectory()
        self.addCleanup(cwd.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd.name)
        self.assertEqual(self.decide("Grep", pattern="x", path="/repo/AGENTS.md"), (0, ""))
        self.assertEqual(self.decide("Grep", pattern="x", path="/repo/.claude/skills"), (0, ""))
        self.assertEqual(self.decide("Grep", pattern="x", glob="**/*.md"), (0, ""))
        for tool_input in (
            {"pattern": "x"},
            {"pattern": "x", "path": "/repo/app/src"},
            {"pattern": "x", "path": "/repo/.claude/worktrees/agent-x"},
            {"pattern": "x", "path": "/repo/.claude/worktrees/agent-x", "glob": "*.md"},
            {"pattern": "x", "glob": "*.kt"},
        ):
            self.assertEqual(self.decide("Grep", **tool_input)[0], 2, tool_input)

    def test_allowed_commands(self):
        for command in (
            "date -u",
            "date",
            "date -u +%Y-%m-%dT%H:%M:%SZ",
            "sleep 300",
            "git branch feature/issue-7-x origin/main",
            "git branch",
            "git fetch origin main",
            "git status --short",
            "git rev-parse HEAD",
            "git ls-remote origin",
            "gh_label.py o/r#7 --no-labels orchestrate --labels orchestrating",
            'gh_label.py o/r#7 --labels "changes requested"',
            "gh_label.py o/r#7 --no-labels 'changes requested' --labels 'changes done'",
            "gh_label.py o/r#7",
            "python3 "
            + self.ROOT
            + "/scripts/ci_monitor/ci_monitor.py --pr 7 --repo o/r --config /p/.claude/orchestrate.json",
            "python3 " + self.ROOT + "/scripts/check_config.py /p/.claude/orchestrate.json",
            "python3 " + self.ROOT + "/scripts/dispatch_cost.py --json",
            "python3 " + self.ROOT + "/scripts/list_labeled.py o r orchestrate",
            "python3 " + self.ROOT + '/scripts/list_labeled.py o r "changes requested"',
        ):
            self.assertTrue(orchestrator_guard.command_allowed(command), command)
            self.assertEqual(self.decide("Bash", command=command), (0, ""), command)

    def test_refused_commands(self):
        for command in (
            "cat app/src/main/java/Foo.kt",
            "grep -r TODO app",
            "sed -i s/a/b/ Foo.kt",
            "python3 -c 'print(1)'",
            "date -s 2020-01-01",
            "sleep 1m",
            "git log -p",
            "git diff origin/main",
            "git show HEAD",
            "git checkout main",
            "git branch -D feature/x",
            "git branch --move a b",
            "git -C /elsewhere status",
            "date -u; cat Foo.kt",
            "date -u && cat Foo.kt",
            "date -u | tee x",
            "date -u > x",
            "echo $(cat Foo.kt)",
            "sleep 300 &",
            "python3 " + self.ROOT + "/scripts/hooks/hook_state.py disengage --session s",
            "python3 " + self.ROOT + "/scripts/gh_issue_link.py o/r#1 --blocked_by 2",
            "gh_issue_link.py o/r#1 --blocked_by 2",
            "python3 gh_label.py o/r#7 --labels verified",
            "/elsewhere/gh_label.py o/r#7 --labels verified",
            "./gh_label.py o/r#7 --labels verified",
            "gh_label.py o/r#7; cat Foo.kt",
            "python3 " + self.ROOT + "/scripts/../../../../app/x.py",
            "python3 " + self.ROOT + "/scripts/list_labeled.py o r orchestrate | cat",
            "python3 /elsewhere/scripts/ci_monitor/ci_monitor.py --pr 7",
            "python3",
            "'unterminated",
            "",
        ):
            self.assertFalse(orchestrator_guard.command_allowed(command), command)
            code, message = self.decide("Bash", command=command)
            self.assertEqual(code, 2, command)
            self.assertIn("runs only these commands", message)

    def test_a_relative_plugin_script_path_resolves_against_cwd(self):
        project = os.path.dirname(os.path.dirname(self.ROOT))
        relative = os.path.relpath(self.ROOT, project) + "/scripts/check_config.py x.json"
        self.assertTrue(orchestrator_guard.command_allowed("python3 " + relative, cwd=project))
        self.assertFalse(orchestrator_guard.command_allowed("python3 " + relative, cwd="/"))

    def test_monitor_follows_the_bash_rules(self):
        ok = "python3 " + self.ROOT + "/scripts/ci_monitor/ci_monitor.py --pr 7"
        self.assertEqual(self.decide("Monitor", command=ok), (0, ""))
        self.assertEqual(self.decide("Monitor", command="tail -F app.log")[0], 2)
        self.assertEqual(self.decide("Monitor", url="wss://example.invalid"), (0, ""))

    def test_a_sub_agent_may_run_anything(self):
        payload = main_call("Bash", command="cat app/src/main/java/Foo.kt")
        payload["agent_id"] = "agent-1"
        self.assertEqual(orchestrator_guard.decide(payload), (0, ""))


class TestProtectState(unittest.TestCase):
    def test_calls_naming_the_state_file_are_refused(self):
        for tool, tool_input in (
            (
                "Bash",
                {"command": "echo s1 >> .claude/skills/orchestrate/.state/disengaged-sessions"},
            ),
            ("Bash", {"command": "rm /p/.state/disengaged-sessions"}),
            ("Write", {"file_path": "/p/.state/disengaged-sessions", "content": "s1"}),
            ("Edit", {"file_path": "/p/.state/disengaged-sessions"}),
            ("NotebookEdit", {"notebook_path": "/p/.state/disengaged-sessions"}),
            ("Monitor", {"command": "tail -F /p/.state/disengaged-sessions"}),
        ):
            payload = {"tool_name": tool, "tool_input": tool_input}
            code, message = protect_state.decide(payload)
            self.assertEqual(code, 2, tool_input)
            self.assertIn("/orch-hooks", message)
            payload["agent_id"] = "agent-1"
            self.assertEqual(protect_state.decide(payload)[0], 2, "sub-agents too")

    def test_other_calls_pass(self):
        for payload in (
            {"tool_name": "Bash", "tool_input": {"command": "date -u"}},
            {"tool_name": "Write", "tool_input": {"file_path": "/p/notes.md"}},
            {"tool_name": "Bash", "tool_input": "not a dict"},
            {},
            [],
        ):
            self.assertEqual(protect_state.decide(payload), (0, ""), payload)

    def test_end_to_end(self):
        code, stderr = run_hook(
            "protect_state.py",
            {"tool_name": "Bash", "tool_input": {"command": "cat x/.state/disengaged-sessions"}},
        )
        self.assertEqual(code, 2)
        self.assertIn("refused", stderr)


class TestFaultsNeverBlock(unittest.TestCase):
    """A payload of an unexpected shape passes, and a crash exits 0 with a warning."""

    def test_odd_shapes_pass(self):
        for payload in (
            {"tool_name": "Agent", "tool_input": {"subagent_type": ["orchestrate:reviewer"]}},
            {"tool_name": "Agent", "tool_input": {"subagent_type": {"a": 1}, "prompt": "x"}},
            {"tool_name": ["Edit"], "tool_input": {}},
            {"tool_name": {"x": 1}},
        ):
            self.assertEqual(check_dispatch.decide(payload), (0, ""), payload)
            self.assertEqual(orchestrator_guard.decide(payload), (0, ""), payload)

    def test_a_crash_exits_zero_with_a_warning(self):
        for module, script in (
            (check_dispatch, "check_dispatch.py"),
            (orchestrator_guard, "orchestrator_guard.py"),
        ):
            with (
                patch.object(module, "decide", side_effect=RuntimeError("boom")),
                patch("sys.stdin", new=io.StringIO("{}")),
                patch("sys.stderr", new=io.StringIO()) as err,
            ):
                self.assertEqual(module.main(), 0, script)
            self.assertIn(script + " failed: RuntimeError('boom')", err.getvalue())

    def test_an_unhashable_type_end_to_end(self):
        code, stderr = run_hook(
            "check_dispatch.py",
            {"tool_name": "Agent", "tool_input": {"subagent_type": ["x"], "prompt": "y"}},
        )
        self.assertEqual((code, stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
