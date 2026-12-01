"""Issue 34: every incident ends as a check or an honest label.

An incident is closed only with a rule id and that rule's status: a rule on the kit's rule list
(rules.json) brings its own status and tests, a new rule must say on-trust, or enforced with the
test that proves it. `factory rules audit` lists every rule on trust with the last time it was
broken, across the builds in the Factory home. Real commands, real files.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
PYTHON = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else shutil.which("python3")
INCIDENT = ("log", "event", "--kind", "incident", "--actor", "orchestrator", "--expected", "a separate checker",
            "--actual", "the maker judged its own work", "--decided-by", "orchestrator",
            "--reason", "the checker session was reused", "--owner-told", "yes", "--approved-by", "owner")


class RulesCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-rules-")
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        (self.tmp / "home").mkdir()
        self.state.mkdir()
        self.project.mkdir()
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.tmp / "home"), "FACTORY_HOME": str(self.state),
                         "FACTORY_BUILD": "toy/one", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_NOW": "2026-11-28T12:00:00Z"})
        self.env.pop("FACTORY_DEBUG", None)
        (self.project / "factory.json").write_text(json.dumps({
            "project": "toy", "vendors": {"required": [], "optional": []}, "notify": {"channels": []}}) + "\n")
        for name in ("one", "two"):
            self.make_build("toy", name)

    def tearDown(self):
        self._tmp.cleanup()

    def make_build(self, project, name):
        folder = self.state / "runs" / project / name
        (folder / "messages").mkdir(parents=True)
        (folder / "build.json").write_text(json.dumps({"project": project, "id": name, "title": name}) + "\n")
        (folder / "trace.jsonl").write_text("")
        return folder

    def factory(self, *args, env=None):
        child = dict(self.env)
        child.update(env or {})
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=child,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def lines(self, name="one"):
        text = (self.state / "runs" / "toy" / name / "trace.jsonl").read_text()
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def refused(self, result, *words):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertNotIn("Traceback", output)
        for word in words:
            self.assertIn(word, output)
        return output


class IncidentsNeedARule(RulesCase):
    def test_closing_an_incident_with_no_rule_id_is_refused_with_a_plain_message(self):
        """Issue 34 test: closing an incident with no rule id is refused with a plain message."""
        output = self.refused(self.factory(*INCIDENT), "rule id", "Nothing was written")
        self.assertIn("factory rules list", output)
        self.refused(self.factory(*INCIDENT, "--rule", "the checker must be separate"), "rule id")
        self.assertEqual([l for l in self.lines() if l.get("kind") == "incident"], [])
        opened = self.factory("log", "start", "--kind", "incident", "--actor", "orchestrator")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        span = opened.stdout.strip().splitlines()[-1]
        self.refused(self.factory("log", "end", span), "rule id", "Nothing was written")
        self.assertEqual([l for l in self.lines() if l.get("status") == "done"], [])
        closed = self.factory("log", "end", span, "--rule", "maker-checker-apart")
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)
        last = self.lines()[-1]
        self.assertEqual((last["rule_id"], last["rule_status"], last["status"]),
                         ("maker-checker-apart", "on trust", "done"))
        self.refused(self.factory("log", "end", span, "--rule", "maker-checker-apart"), "already closed")

    def test_an_incident_takes_its_status_from_the_rule_list_or_must_say_it(self):
        """A listed rule brings its status and tests; a new rule must say on trust, or enforced with a test."""
        ok = self.factory(*INCIDENT, "--rule", "maker-checker-apart")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual(self.lines()[-1]["rule_status"], "on trust")
        ok = self.factory(*INCIDENT, "--rule", "locked-tests")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        line = self.lines()[-1]
        self.assertEqual(line["rule_status"], "enforced")
        self.assertIn("test_hand_lock_one_changed_byte_stops_tests_fast_before_anything_runs", line["rule_tests"])
        self.refused(self.factory(*INCIDENT, "--rule", "maker-checker-apart", "--rule-status", "enforced"),
                     "is on trust on the rule list")
        self.refused(self.factory(*INCIDENT, "--rule", "export-keeps-columns"), "not on the rule list",
                     "--rule-status")
        self.refused(self.factory(*INCIDENT, "--rule", "export-keeps-columns", "--rule-status", "enforced"),
                     "--rule-test")
        ok = self.factory(*INCIDENT, "--rule", "export-keeps-columns", "--rule-status", "enforced",
                          "--rule-test", "test_export_keeps_columns")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        line = self.lines()[-1]
        self.assertEqual((line["rule_status"], line["rule_tests"], line["rule_listed"]),
                         ("enforced", ["test_export_keeps_columns"], False))
        ok = self.factory(*INCIDENT, "--rule", "export-is-small", "--rule-status", "on-trust")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual(self.lines()[-1]["rule_status"], "on trust")


class RulesAudit(RulesCase):
    def test_rules_audit_lists_on_trust_rules_with_when_each_was_last_broken(self):
        """`factory rules audit` lists every on-trust rule with the date it was last broken."""
        listed = self.factory("rules", "list", "--status", "on-trust")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn("maker-checker-apart  [on trust]", listed.stdout)
        self.assertNotIn("[enforced by code]", listed.stdout)
        enforced = self.factory("rules", "list", "--status", "enforced")
        self.assertIn("locked-tests  [enforced by code]", enforced.stdout)
        self.assertIn("Proved by: test_G1_14", enforced.stdout)
        for build, when in (("one", "2026-11-20T09:00:00Z"), ("two", "2026-11-28T15:30:00Z"),
                            ("one", "2026-11-25T10:00:00Z")):
            result = self.factory(*INCIDENT, "--rule", "maker-checker-apart", "--build", "toy/" + build,
                                  env={"FACTORY_NOW": when})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.factory(*INCIDENT, "--rule", "export-is-small", "--rule-status", "on-trust",
                              env={"FACTORY_NOW": "2026-11-21T08:00:00Z"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        audit = self.factory("rules", "audit", "--json")
        self.assertEqual(audit.returncode, 0, audit.stdout + audit.stderr)
        rows = {row["id"]: row for row in json.loads(audit.stdout)}
        self.assertEqual((rows["maker-checker-apart"]["last"], rows["maker-checker-apart"]["build"],
                          rows["maker-checker-apart"]["times"]), ("2026-11-28T15:30:00Z", "toy/two", 3))
        self.assertIsNone(rows["wait-timer"]["last"])
        self.assertEqual(rows["export-is-small"]["last"], "2026-11-21T08:00:00Z")
        self.assertFalse(rows["export-is-small"]["listed"])
        self.assertNotIn("locked-tests", rows, "the audit lists rules on trust only")
        text = self.factory("rules", "audit")
        self.assertIn("maker-checker-apart: last broken 2026-11-28T15:30:00Z in toy/two (3 times on the record)",
                      text.stdout)
        self.assertIn("wait-timer: never broken on the record", text.stdout)


if __name__ == "__main__":
    unittest.main()
