"""Factory v3 C: what a person sees about goals, built from real record lines.

The record is made once (tests_v2/v3_board_support.py): real approvals and a real waiver through the
`factory contracts` command, real runs through runner.run_contract on the tiny item service (real
copies, the real app, real checks, real evidence, sealed manifests) and real breaks of app.py. The
stand-ins there are named in that module's docstring (goal_result lines in the SPEC shape, the
gateway's call lines). The unit under test is the board: factorylib.goals_board and board(), the
evidence reader the dashboard serves from, `factory status` and `factory finish`. None of them is faked.
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_board_support as boards
from tests_v2 import v3_support as sup

import factorylib as lib  # noqa: E402

KIT = Path(__file__).resolve().parents[1]


class GoalBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="fx-c-goals-", dir="/tmp")
        cls.root = Path(cls._tmp.name)
        cls.made = boards.make_goal_build(cls.root)
        cls.build = cls.made["build"]
        cls.board = lib.board(cls.build)
        # .get keeps each test failing on its own when the board has no goals (code before this change)
        cls.goals = cls.board.get("goals") or {"items": [], "warnings": [], "words": [], "summary": None,
                                                "pass_means": ""}
        cls.by_id = {item["id"]: item for item in cls.goals["items"]}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def copy_build(self):
        """A copy of the build folder (record, key and evidence) to change without touching the others."""
        target = Path(tempfile.mkdtemp(prefix="fx-c-copy-", dir="/tmp")) / "runs" / "toy" / "b1"
        self.addCleanup(shutil.rmtree, str(target.parents[2]), True)
        shutil.copytree(str(self.build), str(target))
        # the record's anchor lives outside the build folder; a copy without it is a record whose anchor is
        # missing, which Factory refuses to add to (red team 6, M1)
        anchor = lib.anchor_path(self.build)
        if anchor.exists():
            lib.anchor_path(target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(anchor), str(lib.anchor_path(target)))
        return target

    # -- one goal --------------------------------------------------------------------------------

    def test_every_goal_on_the_record_is_listed_in_order_with_its_piece(self):
        self.assertEqual([i["id"] for i in self.goals["items"]], ["G1.1", "G1.2", "G2.1", "G2.2", "G3.1", "G3.2"])
        self.assertEqual(self.by_id["G1.1"]["piece"], "P1")
        self.assertEqual(self.by_id["G1.1"]["piece_name"], "Item list")
        self.assertEqual(self.by_id["G2.1"]["piece"], "P2", "the piece comes from the plan when the result has none")
        pieces = {p["id"]: p for p in self.board["plan"]["pieces"]}
        self.assertEqual(pieces["P1"]["goals"], ["G1.1", "G1.2"])
        self.assertEqual(pieces["P3"]["goals"], ["G3.1", "G3.2"])

    def test_the_pass_is_named_for_the_check_and_says_factory_does_not_judge_the_contract_words(self):
        """Red team 5, O-H1: Factory does not read expect and judge; the locked check is the authority."""
        tip = ("Factory ran the goal's locked check itself and it reported the expected results in every run. "
               "Factory does not judge the contract's words; the check does.")
        item = self.by_id["G1.1"]
        self.assertEqual(item["result_label"], "Its check passed")
        self.assertEqual(item["result_tip"], tip)
        self.assertNotIn("matched the contract", item["result_text"])
        meanings = {w["word"]: w["meaning"] for w in self.goals["words"]}
        self.assertTrue(meanings["Its check passed"].startswith(tip), meanings.get("Its check passed"))
        self.assertNotIn("Passed its contract", meanings)
        self.assertIn("Factory does not judge the contract's words", self.goals["pass_means"])
        self.assertIsNone(self.by_id["G2.1"].get("result_tip"), "only a pass has this tooltip")

    def test_a_passed_goal_shows_its_claim_runs_badges_and_evidence(self):
        item = self.by_id["G1.1"]
        self.assertEqual(item["result_label"], "Its check passed")
        self.assertEqual(item["claim"], boards.CLAIMS["G1.1"])
        self.assertEqual(item["claim_from"], "run", "the claim is the one in the sealed run, not a file that may change")
        self.assertEqual([b["label"] for b in item["badges"]], ["Caught Factory's code changes", "Sandboxed (macOS)"])
        caught = [b for b in item["badges"] if b["key"] == "catches_breaks"][0]
        self.assertEqual(caught["behind"], "The check caught 4 of 5 breaks. 1 more was thrown out because the "
                                           "code did not build or start.")
        modes = [(r["mode"], r["short"]) for r in item["runs"]]
        self.assertEqual(modes.count(("normal", "Passed")), 2)
        self.assertEqual(modes.count(("code_break", "Caught")), 4)
        self.assertEqual(modes.count(("code_break", "Survived")), 1)
        self.assertEqual(modes.count(("code_break", "Thrown out")), 1)
        self.assertEqual(modes.count(("unrelated", "Still passed")), 1)
        survived = [r for r in item["runs"] if r["short"] == "Survived"][0]
        self.assertIn("answer 405 for an unknown address", survived["break_detail"])
        self.assertEqual(survived["text"], "Factory broke the code on purpose, but the check still passed.")
        thrown = [r for r in item["runs"] if r["short"] == "Thrown out"][0]
        self.assertEqual(thrown["text"], "The break was thrown out because the project could not be installed or "
                                         "built for the run, so it says nothing about the check.")
        self.assertEqual(item["count_lines"], ["Normal runs: 2 of 2 passed.",
                                               "Breaks by Factory: 4 of 5 caught, 1 survived, 1 thrown out."])
        normal = [r for r in item["runs"] if r["mode"] == "normal"][0]
        labels = [e["label"] for e in normal["evidence"]]
        self.assertEqual(labels[:4], ["Sealed record of this run", "What the check printed", "The test report",
                                      "What the separate confirmation printed"])
        for evidence in normal["evidence"]:
            self.assertTrue((self.build / evidence["file"]).is_file(), evidence)
        self.assertEqual(item["approval"]["state"], "approved")

    def test_used_the_real_service_is_shown_only_with_the_calls_and_the_caught_wrong_reply_behind_it(self):
        item = self.by_id["G1.2"]
        self.assertEqual([b["label"] for b in item["badges"]], ["Used the real service", "Sandboxed (macOS)"])
        real = item["badges"][0]
        self.assertEqual(real["tip"], "A real call to the service was recorded, and a wrong reply from it made the "
                                      "check fail.")
        self.assertEqual(real["behind"], "Recorded with the service's own request id in the normal runs (model: 2 "
                                         "real calls). With a wrong reply on purpose from each service, the check "
                                         "failed.")
        wrong = [r for r in item["runs"] if r["mode"] == "wrong_reply"][0]
        self.assertEqual((wrong["mode_label"], wrong["short"]), ("Wrong reply", "Caught"))
        self.assertIsNone(wrong["break_detail"], "a wrong reply is not shown as a break of the code")
        down = [r for r in item["runs"] if r["mode"] == "unavailable"][0]
        self.assertEqual((down["mode_label"], down["short"]), ("Service down", "As the contract asks"))
        # the record also claims the breaks badge (old records call it Tests catch breaks), but no break was run
        self.assertEqual(item["notes"], ["The record gives this goal the badge Caught Factory's code changes, but "
                                         "its runs show 0 of 0 breaks caught, so the badge is not shown."])
        self.assertIn("1 goal has a badge on the record that its runs do not back, so that badge is not shown. "
                      "Open the goals to read why.", self.goals["warnings"])

    def test_couldnt_tell_names_the_service_that_was_down(self):
        item = self.by_id["G2.1"]
        self.assertEqual(item["result_label"], "Couldn't tell")
        self.assertEqual(item["reasons"], ["the model service was down"])
        self.assertEqual(item["result_text"], "Factory could not reach a verdict, so this counts as neither a pass "
                                              "nor a fail.")
        self.assertEqual([b["label"] for b in item["badges"]], ["Sandboxed (macOS)"])

    def test_a_waived_goal_is_not_checked_for_real_with_the_owners_reason(self):
        item = self.by_id["G2.2"]
        self.assertEqual(item["result_label"], "Not checked for real")
        self.assertEqual(item["waiver"]["reason"], "No test account for payments yet.")
        self.assertEqual(item["approval"]["state"], "waived")
        self.assertEqual(item["claim"], boards.CLAIMS["G2.2"])
        self.assertEqual(item["claim_from"], "plan")
        self.assertEqual([b["label"] for b in item["badges"]], ["Needs review: security"],
                         "nothing ran, so there is nothing to call sandboxed or not")
        self.assertEqual(item["runs"], [])

    def test_a_failed_goal_says_which_run_did_not_match(self):
        item = self.by_id["G3.1"]
        self.assertEqual(item["result_label"], "Failed")
        self.assertEqual(item["result_text"], "Factory ran the check itself, and a run did not match the contract. "
                                              "The check did not see what the contract asks for.")

    def test_a_goal_never_run_is_not_checked_yet(self):
        item = self.by_id["G3.2"]
        self.assertEqual((item["result"], item["result_label"]), ("not_yet", "Not checked yet"))
        self.assertEqual(item["badges"], [])

    # -- the build line ---------------------------------------------------------------------------

    def test_the_honest_summary_counts_each_result_and_says_sandboxed(self):
        summary = self.goals["summary"]
        self.assertEqual(summary["headline"], "2 of 6 goals passed their checks.")
        self.assertEqual([p["text"] for p in summary["parts"]], [
            "1 of 6 failed: the check did not see what the contract asks for.",
            "1 of 6 couldn't tell: the model service was down.",
            "1 of 6 not checked for real, by your choice:",
            "1 of 6 not checked yet.",
            "1 of 6 still needs a security review: a pass does not cover that.",
            "Sandboxed (macOS): the checks ran on this computer inside Factory's sandbox, as your own user.",
        ])
        self.assertEqual(summary["parts"][2]["owner_words"], "No test account for payments yet.")
        self.assertEqual(summary["text"],
                         "2 of 6 goals passed their checks. 1 of 6 failed: the check did not see what the "
                         "contract asks for. 1 of 6 couldn't tell: the model service was down. 1 of 6 not checked "
                         "for real, by your choice: No test account for payments yet. 1 of 6 not checked yet. "
                         "1 of 6 still needs a security review: a pass does not cover that. Sandboxed (macOS): the "
                         "checks ran on this computer inside Factory's sandbox, as your own user.")

    def test_every_string_a_person_sees_passes_the_plain_words_check_and_never_says_proven(self):
        strings = boards.board_strings(self.goals)
        self.assertGreater(len(strings), 120)
        for kind, text in strings:
            check = lib.plain_check if kind == "plain" else lib.plain_label_check
            self.assertEqual(check(text), [], (kind, text))
            self.assertNotIn("—", text)
            self.assertNotRegex(text.lower(), r"\bproven\b|\bproves?\b|\bproof\b", text)
        words = [w["word"] for w in self.goals["words"]]
        for needed in ("Its check passed", "Failed", "Couldn't tell", "Not checked for real", "Used the real service",
                       "Caught Factory's code changes", "Sandboxed (macOS)", "Not sandboxed", "Same user", "Needs review",
                       "Normal run",
                       "Break by Factory", "Thrown out", "Wrong reply", "Service down", "Control run", "Evidence",
                       "Contract"):
            self.assertIn(needed, words)

    # -- trust ------------------------------------------------------------------------------------

    def test_a_changed_run_line_is_not_shown(self):
        build = self.copy_build()
        lines = (build / "trace.jsonl").read_text().splitlines()
        for index, raw in enumerate(lines):
            line = json.loads(raw)
            if line.get("kind") == "contract_run" and line.get("goal") == "G3.1":
                line["outcome"] = "pass"
                lines[index] = json.dumps(line)
        (build / "trace.jsonl").write_text("\n".join(lines) + "\n")
        goals = lib.goals_board(build)
        ids = [i["id"] for i in goals["items"]]
        self.assertEqual(ids.count("G3.1"), 1)
        item = [i for i in goals["items"] if i["id"] == "G3.1"][0]
        self.assertEqual(item["runs"], [], "a changed line is not trusted")
        self.assertIn("1 line about goals in the record is not sealed or was changed, so it is not shown",
                      goals["warnings"])

    def test_a_changed_manifest_hides_that_runs_evidence(self):
        build = self.copy_build()
        run = self.made["runs"]["G3.1"][0]
        path = build / run["manifest"]
        manifest = json.loads(path.read_text())
        manifest["outcome"] = "pass"
        path.chmod(0o644)
        path.write_text(json.dumps(manifest))
        goals = lib.goals_board(build)
        item = [i for i in goals["items"] if i["id"] == "G3.1"][0]
        self.assertFalse(item["runs"][0]["evidence_ok"])
        self.assertEqual(item["runs"][0]["evidence"], [])
        self.assertIn("The saved evidence of one run was changed after it was sealed, so it is not shown.",
                      item["notes"])
        self.assertIn("1 goal has saved evidence that was changed after it was sealed, so that evidence is not "
                      "shown.", goals["warnings"])

    def test_a_pass_with_no_passing_normal_run_is_shown_as_couldnt_tell(self):
        build = self.copy_build()
        lib.append(build, {"kind": "goal_result", "goal": "G3.1", "result": "passed", "badges": []})
        goals = lib.goals_board(build)
        item = [i for i in goals["items"] if i["id"] == "G3.1"][0]
        self.assertEqual(item["result_label"], "Couldn't tell")
        self.assertIn("the recorded result does not match the recorded runs", item["reasons"])

    def test_the_board_never_makes_a_record_key(self):
        build = self.copy_build()
        (build / "record.key").unlink()
        goals = lib.goals_board(build)
        self.assertFalse((build / "record.key").exists())
        self.assertEqual(goals["items"], [], "without the key nothing about goals can be trusted")
        self.assertTrue(goals["warnings"])

    # -- evidence the dashboard serves ------------------------------------------------------------

    def test_evidence_is_served_only_for_files_a_sealed_run_names(self):
        run = self.made["runs"]["G1.1"][0]
        status, body = lib.evidence_bytes(self.build, run["manifest"])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["run_id"], run["run_id"])
        folder = run["manifest"].rsplit("/", 1)[0]
        status, body = lib.evidence_bytes(self.build, folder + "/junit.xml")
        self.assertEqual(status, 200)
        self.assertIn(b"test_adding_a_fresh_item_counts_one", body)
        for bad in ("../build.json", "/etc/hosts", folder + "/../../build.json", "evidence/../record.key",
                    "record.key", folder, folder + "/", "evidence//manifest.json", folder + "/nope.txt"):
            self.assertEqual(lib.evidence_bytes(self.build, bad)[0], 404, bad)

    def test_evidence_refuses_unlisted_files_links_and_files_changed_after_the_run(self):
        build = self.copy_build()
        run = self.made["runs"]["G1.1"][0]
        folder = run["manifest"].rsplit("/", 1)[0]
        (build / folder / "planted.txt").write_text("written later by someone")
        self.assertEqual(lib.evidence_bytes(build, folder + "/planted.txt")[0], 404)
        outside = build.parent / "outside.txt"
        outside.write_text("not evidence")
        report = build / folder / "check.stdout.txt"
        report.chmod(0o644)
        report.unlink()
        os.symlink(str(outside), str(report))
        self.assertEqual(lib.evidence_bytes(build, folder + "/check.stdout.txt")[0], 404)
        junit = build / folder / "junit.xml"
        junit.chmod(0o644)
        junit.write_text("<testsuite tests='1'><testcase name='made up'/></testsuite>")
        status, body = lib.evidence_bytes(build, folder + "/junit.xml")
        self.assertEqual(status, 409)
        self.assertIn("changed after the run was sealed", body)

    def test_the_dashboard_server_serves_evidence_as_plain_text_read_only(self):
        spec = importlib.util.spec_from_file_location("fx_c_dash_server", str(KIT / "dashboard" / "server.py"))
        server = importlib.util.module_from_spec(spec)
        previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            spec.loader.exec_module(server)  # no cache left in the kit's dashboard folder
        finally:
            sys.dont_write_bytecode = previous
        old = os.environ.get("FACTORY_HOME")
        os.environ["FACTORY_HOME"] = str(self.made["home"])
        try:
            run = self.made["runs"]["G1.1"][0]
            status, ctype, body, extra = server.evidence("build=toy/b1&file=" + run["manifest"])
            self.assertEqual((status, ctype), (200, "text/plain; charset=utf-8"))
            self.assertIn(("Content-Security-Policy", "sandbox"), extra)
            self.assertEqual(json.loads(body)["hmac"], run["manifest_hmac"])
            for query in ("build=toy/b1&file=../build.json", "build=toy/../x&file=" + run["manifest"],
                          "build=toy/zz&file=" + run["manifest"], "file=" + run["manifest"], "build=toy/b1"):
                self.assertEqual(server.evidence(query)[0], 404, query)
        finally:
            if old is None:
                os.environ.pop("FACTORY_HOME", None)
            else:
                os.environ["FACTORY_HOME"] = old

    # -- the terminal ------------------------------------------------------------------------------

    def test_factory_status_shows_the_summary_first_and_each_goal(self):
        done = sup.factory(self.made["repo"], self.made["env"], "status")
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertTrue(lines[1].startswith("GOALS  2 of 6 goals passed their checks. 1 of 6 failed"), lines[:3])
        self.assertIn("  G1.1  Its check passed   Caught Factory's code changes, Sandboxed (macOS)", done.stdout)
        self.assertIn("  G2.1  Couldn't tell: the model service was down", done.stdout)
        self.assertIn("  G2.2  Not checked for real: No test account for payments yet.", done.stdout)
        self.assertIn(lib.WHAT_A_PASS_MEANS, done.stdout)

    def test_factory_finish_ends_with_the_summary_and_records_it(self):
        build = self.copy_build()
        home = build.parents[2]
        env = sup.base_env(home, "toy/b1")
        done = sup.factory(self.made["repo"], env, "finish", "--leftover", "P1=shown in a test",
                           "--leftover", "P2=shown in a test", "--leftover", "P3=shown in a test")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Finished toy/b1. Left open: 3, reasons recorded.", done.stdout)
        self.assertIn(self.goals["summary"]["text"], done.stdout)
        last = sup.record_lines(build)[-1]
        self.assertEqual(last.get("goals_summary"), self.goals["summary"]["text"])


class OldBuilds(unittest.TestCase):
    def test_a_build_without_goals_has_no_summary_and_no_goal_warnings(self):
        with tempfile.TemporaryDirectory(prefix="fx-c-old-", dir="/tmp") as tmp:
            build = sup.make_build(Path(tmp) / "state", Path(tmp))
            lib.append(build, {"kind": "feature", "actor": "orchestrator", "status": "running", "start": lib.now()})
            data = lib.board(build)
            self.assertEqual(data["goals"]["items"], [])
            self.assertIsNone(data["goals"]["summary"])
            self.assertEqual(data["goals"]["warnings"], [])


if __name__ == "__main__":
    unittest.main()


def _test_top_card_names_the_unsettled_goals(self):
        """The fixture build has a failed goal, a goal Factory couldn't judge and one not checked yet. The top card
        must not say "Nothing needs you" (found on the screenshot: it did, under a failed goal)."""
        calm = (self.board.get("owner") or {}).get("calm") or {}
        self.assertEqual(calm.get("title"), "Not every goal passed its check")
        self.assertEqual(calm.get("tone"), "stalled")
        self.assertIn("1 failed", calm.get("text", ""))
        self.assertIn("1 couldn't tell", calm.get("text", ""))
        self.assertIn("not checked yet", calm.get("text", ""))
        self.assertFalse(lib.plain_check(calm["title"], ()))
        self.assertFalse(lib.plain_check(calm["text"], ()))


GoalBoard.test_top_card_names_the_unsettled_goals = _test_top_card_names_the_unsettled_goals
