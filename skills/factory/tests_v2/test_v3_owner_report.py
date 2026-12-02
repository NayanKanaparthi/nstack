"""Issue 30: messages to the owner come from the record.

`factory report --for owner` prints the facts computed from the sealed record. `factory report
--check-message <file>` refuses a draft whose numbers do not name a field and match it, whose model
names are not in those facts, or that says "independent", "all tests pass", "proven", "verified",
"done" or their synonyms when the record does not support it. A checked draft is never saved: only
the message Factory writes with `--for owner --message` reaches the build's outbox (red team 4,
item 6; its own tests are in test_v3_rt4_owner.py). Real commands, real files.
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


class ReportCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-report-")
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        (self.tmp / "home").mkdir()
        self.state.mkdir()
        self.project.mkdir()
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.tmp / "home"), "FACTORY_HOME": str(self.state),
                         "FACTORY_BUILD": "toy/report", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                         "PYTHONDONTWRITEBYTECODE": "1", "FACTORY_NOW": "2026-11-28T12:00:00Z"})
        self.env.pop("FACTORY_DEBUG", None)
        (self.project / "factory.json").write_text(json.dumps({
            "project": "toy", "vendors": {"required": [], "optional": []}, "notify": {"channels": []},
            "tests": {"fast": {"cmd": "%s -c \"print('4 tests ok')\"" % PYTHON, "timeout_s": 20}},
            "timers": {"default_cmd_timeout_s": 20, "kill_grace_s": 0.1, "poll_s": 0.01}}) + "\n")
        folder = self.state / "runs" / "toy" / "report"
        (folder / "messages").mkdir(parents=True)
        (folder / "build.json").write_text(json.dumps({"project": "toy", "id": "report", "title": "report"}) + "\n")
        (folder / "trace.jsonl").write_text("")
        self.build = folder
        # The record: 4 agent calls. Two builder tries and a checker on the builder's company, and a
        # test writer from another company. One passing run of the fast tests.
        self.call("maker", "N1.maker.1", "claude", "claude-opus-5-5")
        self.call("test-writer", "N1.test-writer.0", "codex", "gpt-5.1-codex")
        self.call("maker", "N1.maker.2", "claude", "claude-opus-5-5")
        self.call("checker", "N1.checker.2", "claude", "claude-fable-5-2")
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

    def draft(self, text, name="draft.md"):
        path = self.tmp / name
        path.write_text(text)
        return str(path)

    def outbox(self):
        folder = self.build / "outbox"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def check(self, text):
        return self.factory("report", "--check-message", self.draft(text))


class OwnerFacts(ReportCase):
    def test_the_facts_for_the_owner_come_from_the_record(self):
        """factory report --for owner prints counts, models by role, review companies, tests, goals, departures."""
        data = json.loads(self.ok("report", "--for", "owner", "--json").stdout)
        self.assertEqual(data["counts"]["agent calls"], 4)
        self.assertEqual(data["counts"]["reviews"], 2)
        self.assertEqual(data["models_by_role"]["maker"]["models"], ["claude-opus-5-5"])
        self.assertEqual(data["models_by_role"]["test-writer"]["companies"], ["openai"])
        self.assertEqual(data["builder_companies"], ["anthropic"])
        same = {item["role"]: item["same_company_as_builder"] for item in data["reviews"]}
        self.assertEqual(same, {"test-writer": False, "checker": True})
        self.assertEqual(data["tests"], [{"step": "tests.fast", "passed": True, "exit_code": 0}])
        self.assertEqual(data["flags"], {"independent_reviews": False, "all_tests_pass": True,
                                         "all_goals_passed": False, "finished": False, "works": False,
                                         "ready_to_ship": False, "secure": False})
        text = self.ok("report", "--for", "owner").stdout
        self.assertIn("agent calls 4;", text)
        self.assertIn("checker, piece N1: anthropic, the builder's company or not known", text)
        self.assertIn("Flags: independent reviews no; all tests pass yes;", text)


class MessageCheck(ReportCase):
    def test_a_draft_that_says_9_runs_when_the_facts_say_4_fails_and_names_the_number(self):
        """Issue 30 test: a draft says "9 runs" and the facts say 4: the check fails and names the number."""
        result = self.check("The builders made 9 agent calls on the export piece.\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("The number 9 is given for agent calls, but the facts say 4.", result.stdout)
        self.assertIn("Nothing was put in the outbox.", result.stdout)
        self.assertEqual(self.outbox(), [])
        words = self.check("The builders made nine calls.\n")
        self.assertEqual(words.returncode, 1, words.stdout)
        self.assertIn("\"nine\" (9)", words.stdout)
        runs = self.check("The builders made 9 runs on the export piece.\n")
        self.assertEqual(runs.returncode, 1, runs.stdout)
        self.assertIn("The number 9 does not say what it counts", runs.stdout)
        good = self.check("The agents made 4 calls on the export piece.\n")
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)

    def test_independent_fails_when_reviewer_and_maker_share_a_company(self):
        """Issue 30 test: "independent" when a reviewer and the maker share a company fails."""
        result = self.check("An independent checker approved the export piece.\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("The words \"independent\" (independent) are not allowed here", result.stdout)
        self.assertEqual(self.outbox(), [])
        model = self.check("The work was checked by gpt-7-turbo.\n")
        self.assertEqual(model.returncode, 1, model.stdout)
        self.assertIn("The model name \"gpt-7-turbo\" is not in the facts", model.stdout)
        self.assertEqual(self.check("The tests were written with gpt-5.1-codex.\n").returncode, 0)
        # The same words pass once every review comes from another company than the builder.
        self.call("checker", "N1.checker.3", "codex", "gpt-5.1-codex")
        lines = [json.loads(l) for l in (self.build / "trace.jsonl").read_text().splitlines() if l.strip()]
        self.assertTrue(any(l.get("model") == "claude-fable-5-2" for l in lines))
        independent = self.factory("report", "--for", "owner", "--json")
        self.assertFalse(json.loads(independent.stdout)["flags"]["independent_reviews"],
                         "one review from the builder's company is enough to refuse the word")

    def test_independent_passes_when_every_review_is_from_another_company(self):
        """The guarded word is allowed when the computed flag supports it."""
        other = self.tmp / "factory-home-2"
        self.env["FACTORY_HOME"] = str(other)
        folder = other / "runs" / "toy" / "report"
        (folder / "messages").mkdir(parents=True)
        (folder / "build.json").write_text(json.dumps({"project": "toy", "id": "report"}) + "\n")
        (folder / "trace.jsonl").write_text("")
        self.build = folder
        self.call("maker", "N1.maker.1", "claude", "claude-opus-5-5")
        self.call("checker", "N1.checker.1", "codex", "gpt-5.1-codex")
        result = self.check("An independent checker approved the piece.\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_message_that_matches_the_facts_goes_to_the_outbox(self):
        """Only the message Factory writes from the facts reaches the outbox, with its fingerprint on the record.

        A draft is checked and never saved, whether it passes or not."""
        self.assertEqual(self.check("All tests pass and the work is done.\n").returncode, 1)
        self.assertEqual(self.outbox(), [])
        self.assertEqual(self.check("Every goal was proven.\n").returncode, 1)
        text = "All tests pass after 4 agent calls, 2 of them reviews.\n"
        result = self.check(text)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("It was not saved", result.stdout)
        self.assertEqual(self.outbox(), [])
        dry = self.factory("report", "--check-message", self.draft(text), "--dry-run")
        self.assertEqual(dry.returncode, 2, dry.stdout + dry.stderr)
        made = self.ok("report", "--for", "owner", "--message")
        self.assertEqual(self.outbox(), ["001.md"])
        saved_text = (self.build / "outbox" / "001.md").read_text()
        self.assertIn("written by Factory from its sealed record", saved_text)
        self.assertIn(saved_text.splitlines()[0], made.stdout)
        lines = [json.loads(l) for l in (self.build / "trace.jsonl").read_text().splitlines() if l.strip()]
        saved = [l for l in lines if l.get("kind") == "owner_message"]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["file"], "outbox/001.md")
        typed = self.factory("log", "event", "--kind", "owner_message", "--actor", "orchestrator")
        self.assertNotEqual(typed.returncode, 0, "an outbox line cannot be typed by hand")
        self.ok("finish")
        self.assertEqual(self.check("The build is done.\n").returncode, 0)
        self.ok("report", "--for", "owner", "--message")
        self.assertEqual(self.outbox(), ["001.md", "002.md"])
        self.assertNotIn("The build is not closed yet.", (self.build / "outbox" / "002.md").read_text())


if __name__ == "__main__":
    unittest.main()
