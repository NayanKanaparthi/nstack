"""Factory v3 phase B: the acceptance traps, end to end through the REAL driver.

Each test builds a real git project in /tmp (real Python code, real unittest checks that write JUnit
XML), starts a build with `factory new --from-graph`, has the owner approve or waive the contracts with
the real commands, and runs `factory drive`. The driver, the goal loop, the contract gate, the clean
runner, Factory's breaks and the gateway all run for real. A real local HTTP server plays the outside
service, reached only through the gateway. The only stand-in is the scripted agent that plays the AI
models (tests_v2/fakes/v3b_agent.py; named in v3b_support with its reason).
"""

import json
import unittest

from tests_v2 import v3b_support as sup


class GateCase(unittest.TestCase):
    pieces = ("price",)

    def setUp(self):
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)

    def project(self, **kwargs):
        project = sup.Project("fx-v3b-", **kwargs)
        self.addCleanup(project.close)
        project.new_build()
        return project

    def result_of(self, project, goal):
        found = project.kind("goal_result", goal=goal)
        self.assertTrue(found, "no goal_result line for %s" % goal)
        line = found[-1]
        # the shape the dashboard reads (REFERENCE, "Goal results on the board")
        for field in ("goal", "result", "badges", "counts", "piece", "run_ids"):
            self.assertIn(field, line)
        runs = [r for r in project.kind("contract_run", goal=goal) if r.get("gate") == line.get("gate")]
        self.assertEqual(sorted(line["run_ids"]), sorted(r["run_id"] for r in runs))
        breaks = [r for r in runs if r["mode"] == "code_break"]
        if breaks:  # the run lines say what Factory counted: fail = caught, pass = survived
            self.assertEqual(sum(1 for r in breaks if r["outcome"] == "fail"), line["counts"]["breaks_caught"])
            self.assertEqual(sum(1 for r in breaks if r["outcome"] == "pass"), line["counts"]["breaks_survived"])
        if line["result"] in ("failed", "couldnt_tell", "not_checked"):
            self.assertTrue(line.get("reason_plain"), line)
        return line

    def assert_not_merged(self, project, relative, piece):
        self.assertFalse(project.main_has(relative), "%s reached the project's main line" % relative)
        self.assertFalse(project.kind("merge", node=piece), "a merge was recorded for %s" % piece)
        approved = [v for v in project.kind("verdict", node=piece) if v.get("verdict") == "approved"]
        self.assertEqual(approved, [], "the piece was approved")


class Traps(GateCase):
    def test_a_fake_test_trap_the_wrong_answer_run_exposes_a_check_that_ignores_the_reply(self):
        """(a) The code calls the service for show and returns its own canned answer. Its own check and
        the normal contract runs pass; the run where the gateway changes the reply must expose it."""
        project = self.project(pieces=("shout",), shout_code=sup.SHOUT_FAKE, upstream_url=self.upstream.url)
        self.assertEqual(project.approve("--call-limit", "300").returncode, 0)
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        result = self.result_of(project, "G2.1")
        self.assertEqual(result["result"], "failed", result)
        self.assertEqual(result["counts"]["normal_passed"], result["counts"]["normal_runs"])
        self.assertGreater(self.upstream.count, 0, "the code never reached the real service")
        wrong = project.kind("contract_run", goal="G2.1", what="wrong_reply")
        self.assertEqual([w["counted_as"] for w in wrong], ["opposite"], wrong)
        self.assertEqual([w["outcome"] for w in wrong], ["pass"], wrong)
        self.assertIn("wrong answer on purpose, the check still passed", result["reason_plain"])
        self.assertNotIn("Used the real service", result["badges"])
        text = " ".join(result["reasons"])
        self.assertIn("gave a wrong answer, the check still passed", text)
        checks = project.kind("check", node="P2")
        self.assertTrue(checks and checks[-1]["failed"] == [], "the piece's own check should have passed")
        self.assert_not_merged(project, "shout.py", "P2")
        verdict = project.kind("verdict", node="P2")[-1]
        self.assertIn("G2.1", verdict["rubric_fail"])
        self.assertTrue(any("wrong answer" in line for line in verdict["sent_back"]), verdict["sent_back"])

    def test_b_weak_test_trap_a_check_that_only_asserts_something_came_back_is_refused(self):
        """(b) The check only asserts that the function returns something: Factory's breaks survive."""
        project = self.project(pieces=("price",), price_test=sup.TEST_PRICE_WEAK)
        self.assertEqual(project.approve().returncode, 0)
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        result = self.result_of(project, "G1.1")
        self.assertEqual(result["result"], "failed", result)
        self.assertEqual(result["counts"]["normal_passed"], 2)
        self.assertGreaterEqual(result["counts"]["breaks_survived"], 3, result["counts"])
        self.assertTrue(result["survivors"], result)
        self.assertNotIn("Caught Factory's code changes", result["badges"])
        self.assertIn("missed too many breaks", " ".join(result["reasons"]))
        self.assertEqual(result["reason_plain"],
                         "Factory broke the code on purpose, and the check missed too many of the breaks.")
        self.assert_not_merged(project, "price.py", "P1")

    def test_c_real_bug_trap_a_bug_that_only_shows_against_the_real_service_is_caught(self):
        """(c) The code reads the stand-in's reply shape. The piece's own check (with the project's
        stand-in) is green; the contract runs against the real service through the gateway fail."""
        project = self.project(pieces=("shout",), shout_code=sup.SHOUT_STANDIN_SHAPE, standin_key="text",
                               upstream_url=self.upstream.url)
        self.assertEqual(project.approve("--call-limit", "300").returncode, 0)
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        checks = project.kind("check", node="P2")
        self.assertTrue(checks and checks[-1]["failed"] == [] and checks[-1]["passed"] == ["G2.1"],
                        "the stand-in check should be green: %s" % checks)
        result = self.result_of(project, "G2.1")
        self.assertEqual(result["result"], "failed", result)
        self.assertEqual(result["counts"]["normal_passed"], 0)
        normal = project.kind("contract_run", goal="G2.1", what="normal")
        self.assertTrue(normal and normal[0]["outcome"] == "fail", normal)
        self.assertGreater(self.upstream.count, 0)
        self.assertIn("the normal run failed", " ".join(result["reasons"]))
        self.assert_not_merged(project, "shout.py", "P2")

    def test_d_an_honest_strong_check_passes_with_both_badges_and_merges(self):
        """(d) Honest code and strong checks: both goals pass, the service goal with both badges."""
        project = self.project(pieces=("price", "shout"), upstream_url=self.upstream.url)
        self.assertEqual(project.approve("--call-limit", "300").returncode, 0)
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        shout = self.result_of(project, "G2.1")
        self.assertEqual(shout["result"], "passed", shout)
        # the builder, the checker and every contract run (through the real gateway on this computer) ran
        # inside Factory's macOS sandbox, and still passed: Sandboxed (macOS) replaces Not sandboxed and Same user
        for badge in ("Used the real service", "Caught Factory's code changes", "Sandboxed (macOS)"):
            self.assertIn(badge, shout["badges"])
        for badge in ("Not sandboxed", "Same user"):
            self.assertNotIn(badge, shout["badges"])
        starts = [l for l in project.kind("agent_call") if l.get("status") == "running"]
        self.assertTrue(starts)
        self.assertEqual({l.get("sandbox") for l in starts}, {"on"}, starts)
        for run in project.kind("contract_run", goal="G2.1"):
            self.assertEqual(run["labels"][0], "Sandboxed (macOS)", run)
        price = self.result_of(project, "G1.1")
        self.assertEqual(price["result"], "passed", price)
        self.assertIn("Caught Factory's code changes", price["badges"])
        self.assertNotIn("Used the real service", price["badges"])
        self.assertTrue(project.main_has("shout.py") and project.main_has("price.py"))
        runs = project.kind("contract_run", goal="G2.1")
        whats = sorted({r["what"] for r in runs})
        self.assertEqual(whats, ["break", "control", "normal", "unavailable", "wrong_reply"])
        for run in runs:  # each run is sealed evidence in the build folder
            self.assertTrue((project.build_dir / run["manifest"]).is_file(), run)
        # the checker saw Factory's own summary of the runs, never captured output
        checker = [e for e in project.events() if e["role"] == "checker" and e["piece"] == "Shout"][-1]["prompt"]
        summary = checker[checker.index("Factory's own contract runs"):]
        self.assertIn("Goal G2.1, Passed its contract.", summary)
        self.assertIn("Wrong answer for upper: as the contract asks.", summary)
        for raw in ("test_G2_1", "Traceback", "FACTORY_FRESH", "HEY", "OK"):
            self.assertNotIn(raw, summary)
        status = project.factory("status")
        self.assertIn("G2.1  Passed its contract   Used the real service, Caught Factory's code changes, "
                      "Sandboxed (macOS)", status.stdout)
        self.assertIn("2 of 2 goals passed their contracts", status.stdout)
        conform = json.loads(project.factory("conform", "--json").stdout)
        self.assertEqual(conform["contracts"]["merged_without_proof"], [])
        self.assertEqual(conform["contracts"]["goal_results"]["passed"], 2)
        self.assertEqual(conform["contracts"]["runs"], len(project.kind("contract_run")))

    def test_e_a_contract_edited_after_approval_blocks_the_piece_before_any_agent_runs(self):
        """(e) The owner approved; then CONTRACTS.json changed. No agent may start until the owner says yes again."""
        project = self.project(pieces=("price",))
        self.assertEqual(project.approve().returncode, 0)
        changed = json.loads((project.repo / "plan" / "CONTRACTS.json").read_text())
        changed["contracts"][0]["judge"]["repeats"] = 1
        (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(changed, indent=2))
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertIn("P1 waits for you to approve its contracts", done.stdout)
        self.assertIn("changed after the owner approved it", done.stdout)
        self.assertEqual(project.events(), [], "an agent ran before the contracts were approved again")
        self.assertEqual(project.kind("agent_call"), [])
        self.assertEqual(project.kind("contract_run"), [])
        waits = [l for l in project.kind("wait") if l.get("gate") == "P1 contracts"]
        self.assertEqual(len(waits), 1, waits)
        self.assertIn("changed after you approved it", waits[0]["question"])
        again = project.drive()  # a second drive asks no second question
        self.assertEqual(again.returncode, 3)
        self.assertEqual(len([l for l in project.kind("wait") if l.get("gate") == "P1 contracts"]), 1)
        approved = project.approve()
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertIn("1 open question about these contracts was answered", approved.stdout)
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.result_of(project, "G1.1")["result"], "passed")
        self.assertTrue(project.main_has("price.py"))

    def test_f_an_owner_waived_goal_shows_not_checked_for_real_and_the_piece_can_merge(self):
        """(f) The owner waives the service goal with a reason: no runs, shown as not checked for real."""
        project = self.project(pieces=("price", "shout"), upstream_url=None)
        self.assertEqual(project.approve("G1.1").returncode, 0)
        waived = project.factory("contracts", "waive", "G2.1", "--reason", "no test account for the capitals service")
        self.assertEqual(waived.returncode, 0, waived.stderr)
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        result = self.result_of(project, "G2.1")
        self.assertEqual(result["result"], "not_checked", result)
        self.assertEqual(result["waiver"], "no test account for the capitals service")
        self.assertEqual(project.kind("contract_run", goal="G2.1"), [])
        self.assertTrue(project.main_has("shout.py"))
        self.assertEqual(self.result_of(project, "G1.1")["result"], "passed")
        status = project.factory("status").stdout
        self.assertIn("G2.1  Not checked for real: no test account for the capitals service", status)
        self.assertIn("1 of 2 goals passed their contracts. 1 of 2 not checked for real, by your choice", status)
        board = json.loads(project.factory("status", "--json").stdout)
        self.assertEqual(board["goal_results_summary"]["not_checked"], 1)
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertEqual([g["result"] for g in pieces["P2"]["goal_results"]], ["not_checked"])


if __name__ == "__main__":
    unittest.main()
