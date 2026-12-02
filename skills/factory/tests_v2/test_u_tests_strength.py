"""Strong tests from the test writer: told up front, sent back automatically when Factory's breaks survive.

End to end through the REAL driver: a real git project in /tmp with real Python code and a real unittest check
that writes JUnit XML, a real build (`factory new --from-graph`), the owner's real approval, and `factory drive`.
The driver, the goal loop, the contract gate, Factory's breaks, the locks and the sealed record all run for real.
The only stand-in is tests_v2/fakes/u_tests_agent.py, which plays the AI models (no paid model in a test; the
weak and the strong test must be exact): the test writer first writes a weak test, then a strong one when it is
given the surviving breaks (or stays weak, for the limit).
"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3b_support as sup
from tests_v2.test_e2_loop import E2Case, FakeLoopHooks

AGENT = Path(__file__).resolve().parent / "fakes" / "u_tests_agent.py"
TEST_FILE = "checks/test_price.py"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class StrongTestsCase(unittest.TestCase):
    def project(self, stay_weak=False, builder_edits_tests=False, limit=None):
        project = sup.Project("fx-u-tests-", pieces=("price",))
        self.addCleanup(project.close)
        # the test writer writes the test in the piece's copy; the project starts without it
        sup.git(project.repo, "rm", "-q", TEST_FILE)
        (project.fixture / "weak_test.py").write_text(sup.TEST_PRICE_WEAK)
        (project.fixture / "strong_test.py").write_text(sup.TEST_PRICE_STRONG)
        if stay_weak:
            (project.fixture / "stay-weak").write_text("yes\n")
        if builder_edits_tests:
            (project.fixture / "builder-edits-tests").write_text("yes\n")
        cfg = json.loads((project.repo / "factory.json").read_text())
        cfg["runners"]["fixture"]["cmd"] = [sys.executable, str(AGENT), str(project.fixture)]
        cfg["roles"]["test-writer"] = {"runner": "fixture", "model": "writer-model", "effort": "low"}
        cfg["models"].append({"name": "writer-model", "runner": "fixture", "company": "Fixture Writers",
                              "level": 1, "free": False, "keeps_data": False})
        if limit is not None:
            cfg["limits"]["strengthen_rounds"] = limit
        (project.repo / "factory.json").write_text(json.dumps(cfg, indent=2) + "\n")
        graph = (project.repo / "plan" / "GRAPH.yaml").read_text()
        (project.repo / "plan" / "GRAPH.yaml").write_text(graph + "    tests_by: test-writer\n")
        sup.git(project.repo, "commit", "-qam", "a test writer writes the tests")
        project.new_build()
        approved = project.approve()
        self.assertEqual(approved.returncode, 0, approved.stdout + approved.stderr)
        return project

    def prompts(self, project, role):
        return [e["prompt"] for e in project.events() if e["role"] == role]

    def positions(self, lines, test):
        return [i for i, line in enumerate(lines) if test(line)]


class WeakTestsGoBackToTheTestWriter(StrongTestsCase):
    def test_a_weak_test_is_strengthened_by_the_test_writer_relocked_on_the_record_and_the_goal_passes(self):
        project = self.project()
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = project.lines()

        # the test writer was told up front how its tests are judged
        first = self.prompts(project, "tests-first")
        self.assertEqual(len(first), 1, project.events())
        for words in ("plants small bugs in this goal's files", "at least 80 percent must be caught",
                      "Assert exact values and behaviour", "negative and edge cases the contract names",
                      "Never mock or fake the thing the goal is about"):
            self.assertIn(words, first[0])

        # Factory's breaks survived the weak test, and nothing else failed
        results = [l for l in lines if l.get("kind") == "goal_result" and l.get("goal") == "G1.1"]
        self.assertEqual([r["result"] for r in results], ["failed", "passed"], results)
        weak = results[0]
        self.assertTrue(weak["weak_tests"], weak)
        self.assertGreaterEqual(weak["counts"]["breaks_survived"], 1)
        self.assertTrue(all(d["file"] == "price.py" and isinstance(d["line"], int) and d["what"] and d["change"]
                            for d in weak["survivor_details"]), weak["survivor_details"])

        # the test writer got the surviving breaks and the contract, never the builder
        strengthen = self.prompts(project, "strengthen")
        self.assertEqual(len(strengthen), 1, project.events())
        survivor = weak["survivor_details"][0]
        self.assertIn("%s line %d: %s" % (survivor["file"], survivor["line"], survivor["what"]), strengthen[0])
        self.assertIn("Contract: ", strengthen[0])
        self.assertIn("Must see: Fifty for a member gives forty", strengthen[0])
        self.assertIn("- " + TEST_FILE, strengthen[0])
        self.assertNotIn("Make the tests stronger", "".join(self.prompts(project, "maker")))

        # the re-lock went through the recorded lock change path: planner ruling, test writer edit, new lock
        lock_lines = [l for l in lines if l.get("kind") == "test_lock" and l.get("path") == TEST_FILE]
        shas = [l["sha256"] for l in lock_lines]
        self.assertEqual([x for i, x in enumerate(shas) if i == 0 or shas[i - 1] != x],
                         [sha(sup.TEST_PRICE_WEAK), sha(sup.TEST_PRICE_STRONG)], "locked weak, then locked again strong")
        ruling = self.positions(lines, lambda l: l.get("kind") == "deviation" and l.get("failure_class") == "test-wrong"
                                and l.get("state") == "approved" and l.get("decided_by") == "planner"
                                and l.get("path") == TEST_FILE)
        edit = self.positions(lines, lambda l: l.get("kind") == "test_edit" and l.get("actor") == "test-writer"
                              and TEST_FILE in (l.get("paths") or []))
        relock = self.positions(lines, lambda l: l.get("kind") == "test_lock" and l.get("sha256") == sha(sup.TEST_PRICE_STRONG))
        self.assertEqual(len(ruling), 1, ruling)
        self.assertTrue(edit and ruling[0] < edit[-1] < relock[0], (ruling, edit, relock))
        self.assertIn("planted small bugs", lines[ruling[0]]["reason"])
        self.assertTrue(all("span_id" in lines[i] for i in ruling + edit + relock), "record lines are sealed")

        # the strengthening round is on the record, in plain words, and printed for the owner
        rounds = [l for l in lines if l.get("kind") == "tests_strengthened"]
        self.assertEqual(len(rounds), 1, rounds)
        self.assertEqual((rounds[0]["strengthen_round"], rounds[0]["limit"], rounds[0]["result"]), (1, 2, "locked again"))
        self.assertEqual(rounds[0]["paths"], [TEST_FILE])
        self.assertIn("the test writer made the tests stronger (round 1 of 2)", rounds[0]["plain"])
        self.assertIn("factory: tests made stronger: Price: Factory's planted breaks survived", done.stdout)

        # then the goal ran again and passed; the strong test reached the project's main line
        self.assertEqual(results[1]["counts"]["breaks_survived"] * 5 <= results[1]["counts"]["breaks_caught"]
                         + results[1]["counts"]["breaks_survived"], True, results[1]["counts"])
        approved = [v for v in project.kind("verdict", node="P1") if v.get("verdict") == "approved"]
        self.assertEqual(len(approved), 1)
        self.assertTrue(project.kind("merge", node="P1"))
        shown = sup.git(project.repo, "show", "HEAD:" + TEST_FILE).stdout
        self.assertEqual(shown, sup.TEST_PRICE_STRONG)
        self.assertEqual(len(self.prompts(project, "maker")), 1, "no extra builder round was used for the weak tests")

    def test_a_test_writer_that_stays_weak_stops_after_the_limit_and_asks_the_owner(self):
        project = self.project(stay_weak=True)
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        lines = project.lines()
        rounds = [l for l in lines if l.get("kind") == "tests_strengthened"]
        self.assertEqual([(r["strengthen_round"], r["result"]) for r in rounds],
                         [(1, "locked again"), (2, "locked again")], rounds)
        self.assertEqual(len(self.prompts(project, "strengthen")), 2, "the default limit is 2 rounds")
        results = [l for l in lines if l.get("kind") == "goal_result" and l.get("goal") == "G1.1"]
        self.assertEqual([r["result"] for r in results], ["failed"] * 3)
        self.assertTrue(all(r["weak_tests"] for r in results))
        stop = project.kind("loop_stop", node="P1")
        self.assertEqual([s["reason"] for s in stop], ["tests_too_weak"], stop)
        self.assertIn("after 2 strengthening rounds", stop[0]["why"])
        waits = [l for l in lines if l.get("kind") == "wait" and l.get("node") == "P1"]
        self.assertTrue(waits, "the owner was asked")
        self.assertIn("tests still miss too many of the small bugs Factory plants on purpose",
                      " ".join(str(w.get("question")) for w in waits))
        self.assertEqual(done.stdout.count("factory: tests made stronger:"), 2, done.stdout)
        self.assertFalse(project.kind("merge", node="P1"))

    def test_a_builder_cannot_change_the_locked_tests_or_start_a_strengthening_round(self):
        project = self.project(builder_edits_tests=True)
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        lines = project.lines()
        stop = project.kind("loop_stop", node="P1")
        self.assertEqual([s["reason"] for s in stop], ["locked_test_changed"], stop)
        self.assertEqual(self.prompts(project, "strengthen"), [])
        self.assertFalse([l for l in lines if l.get("kind") == "tests_strengthened"])
        self.assertFalse(project.kind("merge", node="P1"))
        # nobody can write a strengthening round by hand: the kind is not one factory log event writes
        forged = project.factory("log", "event", "--kind", "tests_strengthened", "--actor", "maker", "--node", "P1")
        self.assertNotEqual(forged.returncode, 0)
        self.assertFalse([l for l in project.lines() if l.get("kind") == "tests_strengthened"])

    def test_a_strengthening_line_put_on_the_record_by_hand_only_uses_rounds_up_and_never_starts_one(self):
        project = self.project()
        import factorylib as lib
        for number in (1, 2):
            lib.append(project.build_dir, {"kind": "tests_strengthened", "node": "P1", "strengthen_round": number,
                                           "plain": "planted by hand", "start": lib.now()})
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(self.prompts(project, "strengthen"), [])
        self.assertEqual([s["reason"] for s in project.kind("loop_stop", node="P1")], ["tests_too_weak"])


class TestWriterPrompt(E2Case):
    def _prompt(self, **changes):
        path = self.repo / "tests" / "test_piece.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("placeholder\n")
        hooks = FakeLoopHooks(self.tmp, checks=[self.check(["Gx.1", "Gx.2"]), self.check([], ["Gx.1", "Gx.2"])])
        self.execute(hooks, tests_by="test-writer", max_rounds=1, test_files=["tests/test_piece.py"], **changes)
        return next(call["prompt"] for call in hooks.launches if call["role"] == "test-writer")

    def test_the_test_writer_prompt_says_factory_plants_bugs_and_what_strong_tests_do(self):
        prompt = self._prompt()
        for words in ("plants small bugs in this goal's files", "at least 80 percent must be caught",
                      "Assert exact values and behaviour, never only that something came back",
                      "Include the negative and edge cases the contract names",
                      "Never mock or fake the thing the goal is about; exercise the real thing the contract names"):
            self.assertIn(words, prompt)
        self.assertNotIn("headless browser", prompt)

    def test_the_test_writer_prompt_asks_for_a_headless_browser_on_a_web_goal(self):
        prompt = self._prompt(criteria_kind={"Gx.1": "web"})
        self.assertIn("drive the real page in a headless browser (Playwright, or the project's own browser test "
                      "tool)", prompt)


class WebGoalNeedsABrowserTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-u-web-", dir="/tmp")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "plan").mkdir()
        (self.root / "checks").mkdir()
        (self.root / "checks" / "run.py").write_text("print('check')\n")
        (self.root / "plan" / "GRAPH.yaml").write_text(
            "nodes:\n  - id: P1\n    owns_files: [page.py]\n    test_files: [checks/test_page.py]\n"
            "    criteria: [G1.1]\n")
        self.contract = sup.price_contract()
        self.contract["subject"] = {"kind": "web", "build_cmd": "python3 -m py_compile page.py", "services": []}
        self.contract["action"]["check_cmd"] = "python3 checks/run.py test_page"

    def check(self):
        (self.root / "plan" / "CONTRACTS.json").write_text(json.dumps({"version": 1, "contracts": [self.contract]}))
        import subprocess
        return subprocess.run([sys.executable, str(sup.FACTORY), "contracts", "check", "plan"], cwd=str(self.root),
                              capture_output=True, text=True, timeout=120,
                              env=dict(__import__("os").environ, FACTORY_HOME=str(self.root / "home")))

    def test_a_web_goal_whose_check_runs_no_browser_test_is_refused_at_plan_time(self):
        done = self.check()
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("G1.1: this goal is about a web page, but its check runs no browser test", done.stderr)
        self.assertIn("headless browser", done.stderr)

    def test_a_browser_test_config_in_the_check_folder_or_named_by_the_command_is_accepted(self):
        (self.root / "checks" / "playwright.config.ts").write_text("export default {};\n")
        self.assertEqual(self.check().returncode, 0)
        (self.root / "checks" / "playwright.config.ts").unlink()
        self.contract["action"]["check_cmd"] = "npx playwright test --reporter=junit"
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_owner_may_allow_a_web_goal_without_a_browser_test_with_a_reason(self):
        self.contract["action"]["browser_waiver"] = "The page is one static file; a browser comes in the next stage."
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.contract["action"]["browser_waiver"] = "  "
        done = self.check()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("browser_waiver", done.stderr)

    def test_a_goal_that_is_not_a_web_page_needs_no_browser_test(self):
        self.contract["subject"]["kind"] = "library"
        self.assertEqual(self.check().returncode, 0)


if __name__ == "__main__":
    unittest.main()
