#!/usr/bin/env python3
"""The label tables the workflows pass to vcs-automation's actions agree.

Several of aunger/vcs-automation's label actions read the same table, and each
workflow passes its own copy as a `with:` input (vcs-automation's README,
"Label actions"), but for the snooze pair, which take the defaults of
vcs-automation's reusable workflows. These tests fail when two copies differ, when a plugin in
.claude-plugin/marketplace.json has no "plugin: <name>" any-file rule in
label-by-files.yml, when the any-file labels of label-by-files.yml are not
kept out of the other tables, when the orchestrate label protocol's labels
are not where vcs-automation's README section "The merge gate and
orchestrate's labels" puts them, when the vcs-automation pins differ, or when
.claude/orchestrate.json does not match the merge gate and the check names
test.yml and codeql.yml produce.

Standard library only: a table is read as the JSON of a `key: |` block scalar,
the one form these workflows write their tables in, rather than by parsing the
YAML. Only the block of the key a test asks for is parsed, so other block
scalars, such as `run: |` steps, need not be JSON.
"""

import json
import os
import re
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
MARKETPLACE = os.path.join(ROOT, ".claude-plugin", "marketplace.json")
CONFIG = os.path.join(ROOT, ".claude", "orchestrate.json")
CHECK_CONFIG_DIR = os.path.join(ROOT, "plugins", "orchestrate", "scripts")

PROTOCOL_LABELS = {
    "orchestrate",
    "orchestrating",
    "verification needed",
    "verified",
    "changes requested",
    "changes done",
}
BLOCKING_LABELS = {"orchestrating", "verification needed", "changes requested", "changes done"}
PROTOCOL_SETS = [
    {"orchestrate", "orchestrating"},
    {"verification needed", "verified"},
    {"changes requested", "changes done"},
]
PROTOCOL_PREFIXES = {"model-author-", "model-reviewer-", "effort-author-", "effort-reviewer-"}
# The default snooze ladder of vcs-automation's reusable snooze workflows, which
# snooze-issues.yml and wake-snoozed-issues.yml call without overriding it. It
# is not in this repository's files, so this copy is what the merge gate's sets
# are checked against; a vcs-automation release that changes it says so.
SNOOZE_LADDER = {
    "snooze 3 days",
    "snooze 7 days",
    "snooze 14 days",
    "snooze 30 days",
    "snooze 90 days",
    "snooze 180 days",
}
SNOOZE_WORKFLOWS = ("snooze-issues.yml", "wake-snoozed-issues.yml")
GATE_JOB_NAME = "Administrative merge holds (not failure)"


def read(name):
    with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as handle:
        return handle.read()


def table(name, key):
    """Parse the `key: |` block scalar in workflow *name* as JSON."""
    return parse_table(read(name), name, key)


def parse_table(text, name, key):
    """Parse the `key: |` block scalar in *text*, the workflow *name*, as JSON.

    Only *key*'s block is parsed; a block scalar under any other key, such as
    a `run: |` step, is skipped over.
    """
    lines = text.splitlines()
    bodies = []
    i = 0
    while i < len(lines):
        # A key may start a sequence entry (`- run: |`); its block is then
        # indented past the key's column, which the `- ` counts toward.
        match = re.fullmatch(r"( *(?:- +)*)([\w-]+): \|", lines[i])
        i += 1
        if not match:
            continue
        indent = len(match.group(1))
        body = []
        while i < len(lines) and (
            not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip(" ")) > indent
        ):
            body.append(lines[i])
            i += 1
        if match.group(2) == key:
            bodies.append(body)
    if not bodies:
        raise AssertionError("%s passes no %s block" % (name, key))
    if len(bodies) > 1:
        raise AssertionError("%s passes %s twice" % (name, key))
    try:
        return json.loads("\n".join(bodies[0]))
    except ValueError as error:
        raise AssertionError("%s: %s is not JSON: %s" % (name, key, error)) from error


def check_names(text):
    """The check names the jobs of workflow *text* report to GitHub.

    A job reports its `name:` where one is set and its id otherwise. A name
    that interpolates one `matrix.<key>` is expanded once per `- <key>: value`
    entry of the job's `matrix: include:` list; any other expression in a name
    is refused, since this reading cannot evaluate it.
    """
    jobs = text.split("\njobs:\n", 1)[1]
    names = []
    for match in re.finditer(r"^  ([\w-]+):\n((?:(?:    .*)?\n)*)", jobs + "\n", re.M):
        job, body = match.groups()
        named = re.search(r"^    name: (.+)$", body, re.M)
        name = named.group(1).strip() if named else job
        expression = re.fullmatch(r"(.*)\$\{\{ matrix\.([\w-]+) \}\}(.*)", name)
        if expression:
            before, key, after = expression.groups()
            values = re.findall(r"^ +- %s: (\S+)$" % re.escape(key), body, re.M)
        else:
            before, after, values = name, "", [""]
        if "${{" in before + after or not values:
            raise AssertionError("cannot expand the check name %r of job %s" % (name, job))
        names.extend(before + value + after for value in values)
    if not names:
        raise AssertionError("no jobs found")
    return names


def lowered(labels):
    return {label.lower() for label in labels}


def label_sets(sets):
    return sorted(sorted(lowered(s)) for s in sets)


class ParseTableTest(unittest.TestCase):
    TEXT = """\
steps:
  - run: |
      cat <<EOF
      wanted: |
        not JSON
      EOF
  - with:
      wanted: |
        {"a": [1, 2]}
      other: |
        also not JSON
"""

    def test_reads_only_the_key_asked_for(self):
        self.assertEqual(parse_table(self.TEXT, "w.yml", "wanted"), {"a": [1, 2]})

    def test_names_the_key_that_is_not_json(self):
        with self.assertRaisesRegex(AssertionError, r"\Aw\.yml: other is not JSON"):
            parse_table(self.TEXT, "w.yml", "other")

    def test_a_missing_key_fails(self):
        with self.assertRaisesRegex(AssertionError, r"\Aw\.yml passes no missing block\Z"):
            parse_table(self.TEXT, "w.yml", "missing")

    def test_a_repeated_key_fails(self):
        text = self.TEXT + "  - with:\n      wanted: |\n        []\n"
        with self.assertRaisesRegex(AssertionError, r"\Aw\.yml passes wanted twice\Z"):
            parse_table(text, "w.yml", "wanted")

    def test_a_key_inside_another_block_is_not_read(self):
        text = "run: |\n  wanted: |\n    oops\n"
        with self.assertRaisesRegex(AssertionError, r"\Aw\.yml passes no wanted block\Z"):
            parse_table(text, "w.yml", "wanted")

    def test_a_key_is_not_matched_as_a_suffix(self):
        text = "with:\n  not-wanted: |\n    oops\n"
        with self.assertRaisesRegex(AssertionError, r"\Aw\.yml passes no wanted block\Z"):
            parse_table(text, "w.yml", "wanted")


class SharedTablesTest(unittest.TestCase):
    def test_exclusive_tables_are_the_merge_gates(self):
        gate = "administrative-merge-holds.yml"
        for name in ("propagate-issue-labels.yml", "reconcile-issue-labels.yml"):
            with self.subTest(workflow=name):
                self.assertEqual(
                    label_sets(table(name, "exclusive-sets")),
                    label_sets(table(gate, "exclusive-sets")),
                )
                self.assertEqual(
                    lowered(table(name, "exclusive-prefixes")),
                    lowered(table(gate, "exclusive-prefixes")),
                )

    def test_excluded_labels_agree(self):
        self.assertEqual(
            lowered(table("propagate-issue-labels.yml", "excluded-labels")),
            lowered(table("reconcile-issue-labels.yml", "excluded-labels")),
        )

    def test_snooze_ladder_is_the_shared_default_and_exclusive(self):
        for name in SNOOZE_WORKFLOWS:
            with self.subTest(workflow=name):
                self.assertNotRegex(read(name), r"(?m)^ *with:", "it overrides a shared table")
        gate_sets = label_sets(table("administrative-merge-holds.yml", "exclusive-sets"))
        self.assertIn(sorted(SNOOZE_LADDER), gate_sets)

    def test_every_plugin_has_an_any_file_label(self):
        with open(MARKETPLACE, encoding="utf-8") as handle:
            plugins = json.load(handle)["plugins"]
        rules = table("label-by-files.yml", "rules")
        rules = {label.lower(): rule for label, rule in rules.items()}
        for plugin in plugins:
            with self.subTest(plugin=plugin["name"]):
                directory = os.path.normpath(plugin["source"]).replace(os.sep, "/")
                self.assertEqual(
                    rules.get("plugin: " + plugin["name"].lower()),
                    {"mode": "any-file", "paths": [directory + "/**"]},
                )

    def test_any_file_labels_are_kept_out_of_the_other_tables(self):
        rules = table("label-by-files.yml", "rules")
        any_file = lowered(label for label, rule in rules.items() if rule["mode"] == "any-file")
        self.assertTrue(any_file)
        self.assertEqual(lowered(table("label-by-title.yml", "skip-on-pull-requests")), any_file)
        excluded = lowered(table("propagate-issue-labels.yml", "excluded-labels"))
        self.assertLessEqual(any_file, excluded)


class ProtocolLabelsTest(unittest.TestCase):
    def test_gate_blocks_on_the_protocols_labels(self):
        gate = table("administrative-merge-holds.yml", "blocking-labels")
        self.assertEqual(lowered(gate), BLOCKING_LABELS)

    def test_protocol_pairs_are_separate_sets(self):
        gate_sets = label_sets(table("administrative-merge-holds.yml", "exclusive-sets"))
        for pair in PROTOCOL_SETS:
            with self.subTest(pair=sorted(pair)):
                self.assertIn(sorted(pair), gate_sets)
        prefixes = lowered(table("administrative-merge-holds.yml", "exclusive-prefixes"))
        self.assertLessEqual(PROTOCOL_PREFIXES, prefixes)

    def test_protocol_labels_are_never_propagated(self):
        excluded = lowered(table("propagate-issue-labels.yml", "excluded-labels"))
        self.assertLessEqual(PROTOCOL_LABELS, excluded)


class PinsTest(unittest.TestCase):
    def test_every_vcs_automation_use_is_pinned_to_one_release(self):
        uses = re.compile(r"uses: aunger/vcs-automation/[\w./-]+@(\S+)(.*)")
        pins = set()
        for name in sorted(os.listdir(WORKFLOWS)):
            if not name.endswith(".yml"):
                continue
            for match in uses.finditer(read(name)):
                with self.subTest(workflow=name, pin=match.group(0)):
                    self.assertRegex(match.group(1), r"\A[0-9a-f]{40}\Z")
                    self.assertRegex(match.group(2), r"\A # v\d+\.\d+\.\d+\Z")
                pins.add((match.group(1), match.group(2)))
        self.assertEqual(len(pins), 1, sorted(pins))


class OrchestrateConfigTest(unittest.TestCase):
    def setUp(self):
        with open(CONFIG, encoding="utf-8") as handle:
            self.config = json.load(handle)

    def test_config_passes_the_plugins_check(self):
        sys.path.insert(0, CHECK_CONFIG_DIR)
        try:
            import check_config
        finally:
            sys.path.remove(CHECK_CONFIG_DIR)
        errors, _ = check_config.problems(self.config)
        self.assertEqual(errors, [])

    def test_ignored_check_regex_matches_the_gate_job(self):
        names = re.findall(r"^    name: (.+)$", read("administrative-merge-holds.yml"), re.M)
        self.assertEqual(names, [GATE_JOB_NAME])
        self.assertRegex(GATE_JOB_NAME, self.config["ignored_check_regex"])
        self.assertNotIn(GATE_JOB_NAME, self.config["named_checks"])

    def test_named_checks_are_the_check_names_of_test_and_codeql(self):
        produced = check_names(read("test.yml")) + check_names(read("codeql.yml"))
        self.assertCountEqual(self.config["named_checks"], produced)


class CheckNamesTest(unittest.TestCase):
    def test_job_without_a_name_reports_its_id(self):
        self.assertEqual(check_names("on: push\njobs:\n  build:\n    runs-on: x\n"), ["build"])

    def test_name_overrides_the_id(self):
        text = "on: push\njobs:\n  build:\n    name: Build it\n    runs-on: x\n"
        self.assertEqual(check_names(text), ["Build it"])

    def test_matrix_include_expands_the_name(self):
        text = (
            "on: push\n"
            "jobs:\n"
            "  analyze:\n"
            "    name: Analyze (${{ matrix.language }})\n"
            "    strategy:\n"
            "      matrix:\n"
            "        include:\n"
            "          - language: actions\n"
            "            build-mode: none\n"
            "\n"
            "          - language: python\n"
            "    steps:\n"
            "      - name: Checkout\n"
            "  next:\n"
            "    runs-on: x\n"
        )
        self.assertEqual(
            check_names(text), ["Analyze (actions)", "Analyze (python)", "next"]
        )

    def test_an_unexpandable_name_is_refused(self):
        text = "on: push\njobs:\n  build:\n    name: Build ${{ github.ref }}\n"
        with self.assertRaises(AssertionError):
            check_names(text)


if __name__ == "__main__":
    unittest.main()
