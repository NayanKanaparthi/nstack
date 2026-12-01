"""Issue 34: every incident ends as a check or an honest label.

An incident is closed only with a rule id and that rule's status: a rule on the kit's rule list
(rules.json) brings its own status and tests, and a rule not on the list is on trust (red team 4,
item 10: only listed rules can be enforced). `factory rules audit` lists every rule on trust with the
last time it was broken, across the builds in the Factory home, from sealed lines only. `factory rules
verify` runs each named test of the enforced rules in its own process. Real commands, real files.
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
        self.assertIn("Checked by: test_G1_14", enforced.stdout)
        # red team 5: a named test is not a proof; people judge that by reading it
        self.assertNotIn("Proved by", enforced.stdout)
        help_text = self.factory("rules", "--help")
        self.assertNotRegex(help_text.stdout, r"\bproves?\b")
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
        rows = {row["id"]: row for row in json.loads(audit.stdout)["rules"]}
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


class Rt4Rules(RulesCase):
    """Red team 4, item 10: rule status and incident history are no longer self-asserted."""

    def test_rt4_10_a_rule_not_on_the_list_cannot_be_closed_as_enforced(self):
        """An unlisted rule claiming enforced with any test name is refused; it closes as on trust only."""
        before = len(self.lines())
        output = self.refused(self.factory(*INCIDENT, "--rule", "export-keeps-columns", "--rule-status", "enforced",
                                           "--rule-test", "test_export_keeps_columns"),
                              "cannot be called enforced", "Nothing was written")
        self.assertIn("rules.json", output)
        self.assertEqual(len(self.lines()), before)
        self.refused(self.factory(*INCIDENT, "--rule", "export-keeps-columns", "--rule-status", "on-trust",
                                  "--rule-test", "test_export_keeps_columns"), "--rule-test is not taken")
        ok = self.factory(*INCIDENT, "--rule", "export-keeps-columns", "--rule-status", "on-trust")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        line = self.lines()[-1]
        self.assertEqual((line["rule_status"], line["rule_tests"], line["rule_listed"]), ("on trust", [], False))

    def test_rt4_10_the_audit_reads_only_sealed_incident_lines(self):
        """A hand-typed incident line, newer than the real one, is not counted, and the audit says so."""
        result = self.factory(*INCIDENT, "--rule", "maker-checker-apart", env={"FACTORY_NOW": "2026-11-20T09:00:00Z"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        typed = {"v": 1, "span_id": "s900", "ts": "2026-11-29T09:00:00Z", "project": "toy", "feature": "two",
                 "kind": "incident", "status": "done", "rule_id": "maker-checker-apart", "rule_status": "on trust",
                 "start": "2026-11-29T09:00:00Z"}
        for name in ("one", "two"):
            with open(str(self.state / "runs" / "toy" / name / "trace.jsonl"), "a") as out:
                out.write(json.dumps(typed) + "\n")
        audit = self.factory("rules", "audit", "--json")
        self.assertEqual(audit.returncode, 0, audit.stdout + audit.stderr)
        data = json.loads(audit.stdout)
        row = {r["id"]: r for r in data["rules"]}["maker-checker-apart"]
        self.assertEqual((row["last"], row["build"], row["times"]), ("2026-11-20T09:00:00Z", "toy/one", 1))
        self.assertEqual(data["not_sealed"], {"toy/one": 1, "toy/two": 1})
        text = self.factory("rules", "audit").stdout
        self.assertIn("Not used: 1 incident or departure line in toy/two is not sealed or was changed.", text)
        self.assertIn("from the sealed lines of every build", text)

    def test_rt4_10_rules_verify_runs_each_named_test_in_its_own_process(self):
        """The name check passes a test that fails; verify runs it in its own process and names the failure."""
        import sys
        sys.path.insert(0, str(KIT_DIR / "scripts"))
        import rules
        kit = self.tmp / "kit"
        (kit / "tests").mkdir(parents=True)
        (kit / "tests" / "__init__.py").write_text("")
        (kit / "tests" / "test_fake_rules.py").write_text(
            "import unittest\n\n\nclass Fake(unittest.TestCase):\n"
            "    def test_holds(self):\n        self.assertEqual(1 + 1, 2)\n\n"
            "    def test_broken(self):\n        self.assertEqual(1 + 1, 3)\n\n"
            "    @unittest.skip('not today')\n    def test_skipped(self):\n        pass\n")
        data = {"rules": [{"id": "fake-holds", "status": "enforced", "text": "Holds.", "tests": ["test_holds"]},
                          {"id": "fake-broken", "status": "enforced", "text": "Broken.",
                           "tests": ["test_broken", "test_skipped", "test_missing"]}]}
        source = rules.test_sources(kit)
        for name in ("test_holds", "test_broken", "test_skipped"):
            self.assertRegex(source, r"def %s\(" % name, "the name check alone finds every one of these")
        rows = {row["test"]: row for row in rules.run_tests(data, kit_dir=kit)}
        self.assertTrue(rows["test_holds"]["ok"], rows["test_holds"])
        self.assertEqual(rows["test_holds"]["id"], "tests.test_fake_rules.Fake.test_holds")
        self.assertFalse(rows["test_broken"]["ok"])
        self.assertIn("it failed", rows["test_broken"]["why"])
        self.assertEqual((rows["test_skipped"]["ok"], rows["test_skipped"]["why"]), (False, "it was skipped"))
        self.assertIn("no test of that name", rows["test_missing"]["why"])

    def test_rt4_10_rules_verify_runs_the_real_tests_of_one_rule(self):
        """factory rules verify on a real enforced rule runs its named tests and they pass today."""
        result = self.factory("rules", "verify", "--rule", "owner-message-check", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = json.loads(result.stdout)
        self.assertTrue(rows)
        self.assertTrue(all(row["ok"] for row in rows), rows)
        self.assertTrue(all(row["id"].startswith("tests_v2.test_v3_") for row in rows), rows)
        self.refused(self.factory("rules", "verify", "--rule", "maker-checker-apart"), "not an enforced rule")


if __name__ == "__main__":
    unittest.main()
