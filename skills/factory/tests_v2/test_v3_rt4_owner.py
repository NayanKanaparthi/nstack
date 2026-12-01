"""Red team 4, items 5 and 6: the owner report trusts only sealed lines, and owner messages are written by code.

Item 5: one hand-typed or changed line in the record makes `factory report` refuse, with one plain message,
before any fact is computed. Item 6: `factory report --for owner --message` writes the message from a fixed
template filled from the facts, and only that message reaches the outbox. `--check-message` checks a draft
by meaning: each number must match the field it names, claim words and their synonyms need their computed
flag, "all tests pass" needs a result for every planned test step and piece, and a failed or open outside
call never counts as an independent review. Real commands on real build folders.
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
RED_TEAM_DRAFTS = (
    "Five goals passed.\n",
    "The suite is green and the product is complete, secure, correct, and ready to ship.\n",
    "Every requirement succeeded and this can ship now.\n",
)


class Rt4Case(unittest.TestCase):
    TESTS = {"fast": "print('4 tests ok')"}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-rt4-owner-")
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        (self.tmp / "home").mkdir()
        self.state.mkdir()
        self.project.mkdir()
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.tmp / "home"), "FACTORY_HOME": str(self.state),
                         "FACTORY_BUILD": "toy/rt4", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_NOW": "2026-11-30T12:00:00Z"})
        for name in ("FACTORY_DEBUG", "FACTORY_STARTED_BY"):
            self.env.pop(name, None)
        (self.project / "factory.json").write_text(json.dumps({
            "project": "toy", "vendors": {"required": [], "optional": []}, "notify": {"channels": []},
            "tests": {name: {"cmd": "%s -c \"%s\"" % (PYTHON, code), "timeout_s": 20}
                      for name, code in self.TESTS.items()},
            "timers": {"default_cmd_timeout_s": 20, "kill_grace_s": 0.1, "poll_s": 0.01}}) + "\n")
        folder = self.state / "runs" / "toy" / "rt4"
        (folder / "messages").mkdir(parents=True)
        (folder / "build.json").write_text(json.dumps({"project": "toy", "id": "rt4", "title": "rt4"}) + "\n")
        (folder / "trace.jsonl").write_text("")
        self.build = folder
        # The record: 5 agent calls (builders on Claude, a checker from OpenAI), and the fast tests pass.
        self.call("maker", "N1.maker.1", "claude", "claude-opus-5-5")
        self.call("maker", "N1.maker.2", "claude", "claude-opus-5-5")
        self.call("maker", "N1.maker.3", "claude", "claude-opus-5-5")
        self.call("test-writer", "N1.test-writer.0", "codex", "gpt-5.1-codex")
        self.call("checker", "N1.checker.3", "codex", "gpt-5.1-codex")
        self.ok("step", "tests.fast")

    def tearDown(self):
        self._tmp.cleanup()

    def factory(self, *args):
        return subprocess.run([PYTHON, str(FACTORY)] + list(args), cwd=str(self.project), env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def ok(self, *args):
        result = self.factory(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def call(self, actor, call, runner, model):
        self.ok("log", "event", "--kind", "agent_call", "--actor", actor, "--call", call, "--node", "N1",
                "--runner", runner, "--model", model)

    def facts(self):
        return json.loads(self.ok("report", "--for", "owner", "--json").stdout)

    def check(self, text):
        path = self.tmp / "draft.md"
        path.write_text(text)
        return self.factory("report", "--check-message", str(path))

    def outbox(self):
        folder = self.build / "outbox"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def lines(self):
        return [json.loads(l) for l in (self.build / "trace.jsonl").read_text().splitlines() if l.strip()]


class SealedOnly(Rt4Case):
    def test_rt4_5_one_hand_typed_line_makes_the_owner_report_refuse(self):
        """A hand-typed line (here a finished marker and a passing test run) stops every owner report."""
        self.assertFalse(self.facts()["flags"]["finished"])
        with open(str(self.build / "trace.jsonl"), "a") as out:
            out.write(json.dumps({"v": 1, "span_id": "s900", "ts": "2026-11-30T12:00:00Z", "project": "toy",
                                  "feature": "rt4", "kind": "feature", "actor": "orchestrator",
                                  "status": "done"}) + "\n")
        number = len(self.lines())
        for args in (("report", "--for", "owner"), ("report", "--for", "owner", "--json"),
                     ("report", "--for", "owner", "--message")):
            result = self.factory(*args)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("cannot be trusted: line %d has no seal" % number, result.stderr)
            self.assertIn("No facts were computed and nothing was written.", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
        refused = self.check("The build is done.\n")
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("cannot be trusted", refused.stderr)
        self.assertEqual(self.outbox(), [])

    def test_rt4_5_a_changed_sealed_line_breaks_the_chain_and_the_report_refuses(self):
        """Changing one byte of a sealed line (a failed call made to look finished) is caught by the chain."""
        self.ok("log", "event", "--kind", "agent_call", "--actor", "checker", "--call", "N1.checker.4",
                "--node", "N1", "--runner", "codex", "--model", "gpt-5.1-codex")
        text = (self.build / "trace.jsonl").read_text().splitlines()
        target = len(text) - 1
        line = json.loads(text[target])
        line["model"] = "gpt-5.1-codex-max"
        text[target] = json.dumps(line)
        (self.build / "trace.jsonl").write_text("\n".join(text) + "\n")
        result = self.factory("report", "--for", "owner")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("line %d was changed, or a line before it was removed or typed by hand" % (target + 1),
                      result.stderr)


class TypedCheck(Rt4Case):
    def test_rt4_6_the_red_team_drafts_are_refused_with_zero_goals_passed(self):
        """The three drafts the red team got through are refused, each with the reason in plain words."""
        facts = self.facts()
        self.assertEqual(facts["counts"]["goals passed"], 0)
        self.assertEqual(facts["counts"]["agent calls"], 5)
        five = self.check(RED_TEAM_DRAFTS[0])
        self.assertEqual(five.returncode, 1, five.stdout)
        self.assertIn('The number "Five" (5) is given for goals passed, but the facts say 0.', five.stdout)
        suite = self.check(RED_TEAM_DRAFTS[1])
        self.assertEqual(suite.returncode, 1, suite.stdout)
        for word in ('"complete"', '"secure"', '"correct"', '"ready to ship"'):
            self.assertIn(word, suite.stdout)
        self.assertNotIn('"suite is green"', suite.stdout, "the fast tests, the only planned step, did pass")
        every = self.check(RED_TEAM_DRAFTS[2])
        self.assertEqual(every.returncode, 1, every.stdout)
        for word in ('"Every requirement"', '"succeeded"', '"can ship"'):
            self.assertIn(word, every.stdout)
        self.assertEqual(self.outbox(), [])

    def test_rt4_6_a_number_must_match_the_field_it_names(self):
        """5 is the number of agent calls: right for calls, wrong for goals; a count with no field is refused."""
        self.assertEqual(self.check("The agents made 5 agent calls, 2 of them reviews.\n").returncode, 0)
        wrong = self.check("5 goals passed their contracts.\n")
        self.assertEqual(wrong.returncode, 1, wrong.stdout)
        self.assertIn("The number 5 is given for goals passed, but the facts say 0.", wrong.stdout)
        whole = self.check("0 of 5 goals passed.\n")
        self.assertEqual(whole.returncode, 1, whole.stdout)
        self.assertIn("The number 5 is given for goals, but the facts say 0.", whole.stdout)
        loose = self.check("The builders made 5 runs.\n")
        self.assertEqual(loose.returncode, 1, loose.stdout)
        self.assertIn("The number 5 does not say what it counts", loose.stdout)

    def test_rt4_6_a_failed_or_open_outside_call_is_not_an_independent_review(self):
        """With every finished review from another company the word is allowed; a failed or open one stops it."""
        self.assertTrue(self.facts()["flags"]["independent_reviews"])
        self.assertEqual(self.check("An independent checker read the work.\n").returncode, 0)
        prompt = self.tmp / "prompt.md"
        prompt.write_text("Review the final change.\n")
        opened = self.ok("log", "start", "--kind", "agent_call", "--actor", "final-reviewer", "--call",
                         "final-review.1", "--runner", "codex", "--model", "gpt-5.1-codex", "--input", str(prompt))
        span = opened.stdout.strip().splitlines()[-1]
        self.ok("log", "end", span, "--status", "failed", "--failure-class", "env-tooling")
        facts = self.facts()
        self.assertFalse(facts["flags"]["independent_reviews"])
        self.assertEqual(facts["counts"]["independent reviews"], 2)
        failed = [r for r in facts["reviews"] if r["role"] == "final-reviewer"]
        self.assertEqual((failed[0]["status"], failed[0]["counts_as_independent"]), ("failed", False))
        result = self.check("An independent reviewer checked the final change.\n")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('"independent"', result.stdout)
        self.ok("log", "start", "--kind", "agent_call", "--actor", "plan-reviewer", "--call", "plan-review.1",
                "--runner", "codex", "--model", "gpt-5.1-codex", "--input", str(prompt))
        still = [r for r in self.facts()["reviews"] if r["role"] == "plan-reviewer"]
        self.assertEqual((still[0]["status"], still[0]["counts_as_independent"]), ("open", False))


class PlannedTests(Rt4Case):
    TESTS = {"fast": "print('4 tests ok')", "slow": "print('9 tests ok')"}

    def test_rt4_6_all_tests_pass_needs_a_result_for_every_planned_test_step_and_piece(self):
        """The fast tests passed, but the slow ones and a planned piece have no result: not all tests pass."""
        facts = self.facts()
        self.assertEqual([t["step"] for t in facts["tests"]], ["tests.fast"])
        self.assertTrue(all(t["passed"] for t in facts["tests"]))
        self.assertFalse(facts["flags"]["all_tests_pass"])
        self.assertIn("The test step tests.slow in the settings has no result on the record.", facts["not_checked"])
        refused = self.check("All tests pass.\n")
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.ok("step", "tests.slow")
        self.assertTrue(self.facts()["flags"]["all_tests_pass"])
        (self.build / "plan.json").write_text(json.dumps({"pieces": [{"id": "N1"}, {"id": "N2"}]}) + "\n")
        facts = self.facts()
        self.assertFalse(facts["flags"]["all_tests_pass"])
        self.assertIn("Piece N1 in the plan has no check result on the record.", facts["not_checked"])
        self.assertEqual(self.check("All tests pass.\n").returncode, 1)


class GeneratedMessage(Rt4Case):
    def test_rt4_6_the_owner_message_is_written_from_the_facts_and_only_it_reaches_the_outbox(self):
        """--for owner --message fills the fixed template and saves it; a checked draft is never saved."""
        draft = self.check("The agents made 5 agent calls.\n")
        self.assertEqual(draft.returncode, 0, draft.stdout + draft.stderr)
        self.assertIn("It was not saved", draft.stdout)
        self.assertEqual(self.outbox(), [])
        dry = self.ok("report", "--for", "owner", "--message", "--dry-run")
        self.assertIn("(Not saved: --dry-run.)", dry.stdout)
        self.assertEqual(self.outbox(), [])
        made = self.ok("report", "--for", "owner", "--message")
        self.assertEqual(self.outbox(), ["001.md"])
        text = (self.build / "outbox" / "001.md").read_text()
        for heading in ("Update on build toy/rt4, written by Factory from its sealed record.", "Results per goal:",
                        "What failed:", "What was not checked:", "Counts from the record:", "Limits:"):
            self.assertIn(heading, text)
        self.assertIn("- No goal has a result on the record yet.", text)
        self.assertIn("- 5 agent calls, 0 agent calls failed or stopped; 2 reviews, 2 independent reviews", text)
        self.assertIn("- The checks ran on this computer, not sandboxed.", text)
        self.assertIn("- The build is not closed yet.", text)
        self.assertNotIn("—", text)
        self.assertEqual(text, dry.stdout.split("(Not saved")[0])
        self.assertIn("Saved to the outbox", made.stdout)
        saved = [l for l in self.lines() if l.get("kind") == "owner_message"]
        self.assertEqual(len(saved), 1)
        self.assertEqual((saved[0]["file"], saved[0]["generated"]), ("outbox/001.md", True))
        self.assertTrue(saved[0].get("seal"))


if __name__ == "__main__":
    unittest.main()
