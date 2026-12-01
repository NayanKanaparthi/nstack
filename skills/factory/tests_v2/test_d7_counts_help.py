"""D7.5 check and conform count the same calls, with one plain line; D7.6 help lists only installed commands.

The newcomer saw "Expected 8" from `factory check` and "expected 6" from `factory conform` for one
build: the driver's own calls named <piece>.builder.<n> were added to the expected list next to the
plan's <piece>.maker.<n>, and only conform treated them as one call.
"""

import json
import re
import unittest

from tests_v2.test_d7_summaries import SummaryCase, stamp


class SameCounts(SummaryCase):
    def write_build(self):
        (self.build / "expected.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [
            {"call": "A.maker.1", "node": "A", "role": "maker", "try": 1, "added_by": "graph"},
            {"call": "A.checker.1", "node": "A", "role": "checker", "try": 1, "added_by": "graph"},
            {"call": "A.test-writer.1", "node": "A", "role": "test-writer", "try": 1, "added_by": "run"},
            {"call": "A.builder.1", "node": "A", "role": "maker", "try": 1, "added_by": "run"}]))
        rows = []
        for index, (call, actor) in enumerate([("A.test-writer.1", "test-writer"), ("A.builder.1", "maker"),
                                               ("A.checker.1", "checker"), ("plain.s001.1", "summaries")], 1):
            row = {"span_id": "s%03d" % index, "ts": stamp(0), "kind": "agent_call", "actor": actor,
                   "call": call, "status": "done", "start": "2026-11-29T11:59:00Z",
                   "end": "2026-11-29T12:00:00Z", "duration_s": 60}
            if actor != "summaries":
                row["node"] = "A"
            rows.append(row)
        self.write_trace(rows)

    def test_D7_5_check_and_conform_give_the_same_counts_and_say_what_is_counted(self):
        """D7.5 the same expected, logged and matched counts from both, and one line saying what counts."""
        self.write_build()
        check = self.factory("check", "--json")
        conform = self.factory("conform", "--json")
        checked = json.loads(check.stdout)["counts"]
        conformed = json.loads(conform.stdout)["counts"]
        for key in ("expected", "logged", "matched", "missing", "unplanned"):
            self.assertEqual(checked[key], conformed[key], "%s: check %s, conform %s" % (
                key, checked, conformed))
        self.assertEqual(checked["expected"], 3)
        self.assertEqual(checked["logged"], 3)
        line = ("Counted: the agent calls the plan expects (builder, checker, test writer and the other roles, "
                "one per try). Summary writers and other kit helpers are not counted.")
        text_check = self.factory("check").stdout
        text_conform = self.factory("conform").stdout
        self.assertIn("Expected 3, logged 3, matched 3", text_check)
        self.assertIn("expected 3, logged 3, matched 3", text_conform)
        self.assertIn(line, text_check)
        self.assertIn(line, text_conform)


class HelpListsInstalled(SummaryCase):
    def test_D7_6_help_lists_only_installed_commands(self):
        """D7.6 guard and notice are not installed: help does not list them as commands. The rule list
        (issue 34) is installed now, so rules is listed."""
        result = self.factory("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = set(re.findall(r"^  ([a-z][a-z0-9-]*)\s", result.stdout, re.M))
        for name in ("guard", "notice"):
            self.assertNotIn(name, listed)
        self.assertIn("Planned, not installed yet: notice, guard.", result.stdout)
        for name in ("drive", "reopen", "conform", "roles", "finish", "plain", "rules", "report", "lock"):
            self.assertIn(name, listed)
        refused = self.factory("guard")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("is not installed", refused.stderr)


if __name__ == "__main__":
    unittest.main()
