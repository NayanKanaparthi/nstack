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
import re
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
        # red team 7, C1: a record whose chain breaks backs no result at all; one plain warning instead
        self.assertEqual(goals["items"], [], "a changed line is not trusted, and neither is the rest")
        self.assertEqual(goals["warnings"], [lib.RECORD_DOUBT_WARNING])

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


# Level 1 and Level 2 of the simple dashboard avoid these words; they live in the technical details only.
LEVEL3_WORDS = re.compile(r"\\b(?:goals?|contracts?|badges?|sandbox(?:ed)?|mutations?|gateway|proxy|seals?|sealed|"
                          r"manifests?|verdicts?|pieces?|checker|span|node)\\b", re.I)


class SimpleBoard(unittest.TestCase):
    """The simple dashboard (board["simple"]): plain words built only from what the goals board recomputed
    from the sealed record, and from trusted record lines."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="fx-s-simple-", dir="/tmp")
        cls.root = Path(cls._tmp.name)
        cls.made = boards.make_goal_build(cls.root)
        cls.build = cls.made["build"]
        cls.board = lib.board(cls.build)
        cls.simple = cls.board["simple"]
        cls.items = {i["id"]: i for i in cls.simple["list"]["items"]}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    copy_build = GoalBoard.copy_build

    def test_each_thing_gets_one_word_problems_first(self):
        listing = self.simple["list"]
        self.assertEqual(listing["kind"], "goals")
        self.assertEqual(listing["title"], "The things you asked for")
        self.assertEqual([(i["id"], i["word"]) for i in listing["items"]], [
            ("G3.1", "Broken"), ("G2.1", "Not tested yet"), ("G3.2", "Not tested yet"),
            ("G2.2", "Not tested, your choice"), ("G1.1", "Works"), ("G1.2", "Works")])
        self.assertEqual(self.items["G3.1"]["name"], boards.PLAIN_NAMES["G3.1"])
        self.assertEqual(self.items["G3.1"]["name_from"], "plain_name")
        # no plain name in the contract: the claim, without its period
        self.assertEqual(self.items["G3.2"]["name"], boards.CLAIMS["G3.2"].rstrip("."))
        self.assertEqual(self.items["G3.2"]["name_from"], "claim")
        self.assertEqual(self.items["G2.2"]["owner_words"], "No test account for payments yet.")
        self.assertEqual(self.items["G2.1"]["why"], "Factory could not tell if this works: the AI service was down. "
                                                    "Ask Claude to test it again.")
        self.assertEqual(self.items["G3.1"]["why"], "The test did not see what you agreed to. Ask Claude to fix it.")
        self.assertEqual(self.simple["answer"]["text"],
                         "2 of 6 things you asked for work. 1 is broken. 3 are not tested.")
        self.assertEqual(self.simple["word"], "Needs you")
        self.assertEqual(self.simple["line"], "1 thing is broken. 3 are not tested.")

    def test_a_pass_that_needs_a_person_is_never_called_works(self):
        item = dict(self.board["goals"]["items"][0], result="passed", review="security")
        view = lib._goal_item(item, {})
        self.assertEqual((view["kind"], view["word"]), ("person", "Needs a person to check"))
        self.assertIn("a security review", view["why"])

    def test_how_factory_knows_comes_from_the_recomputed_counts(self):
        self.assertEqual(self.items["G1.1"]["facts"], [
            "Factory tested this 2 times. It worked both times.",
            "Factory added 5 small mistakes to the code on purpose. The test found 4 of them.",
            "Factory also made a harmless change. The test still passed, as it should."])
        self.assertEqual(self.items["G1.2"]["facts"], [
            "Factory tested this 2 times. It worked both times. The real AI service wrote the reply.",
            "Factory gave a wrong answer from the AI service on purpose. The test noticed.",
            "Factory also turned the AI service off on purpose. The test noticed.",
            "Factory also made a harmless change. The test still passed, as it should."])
        self.assertEqual(self.items["G3.1"]["facts"],
                         ["Factory tested this 1 time. The test did not see what you agreed to."])
        self.assertIn("A person must also check this (a security review). A passed test does not replace that.",
                      self.items["G2.2"]["facts"])
        self.assertEqual(self.items["G1.1"]["agreed"], "You agreed to this test before it ran.")
        self.assertEqual(self.items["G2.2"]["agreed"], "You chose to skip this test for now.")

    def test_next_steps_fix_the_broken_thing_first_then_test(self):
        nxt = self.simple["next"]
        self.assertEqual([a["title"] for a in nxt["actions"]],
                         ["Fix the 1 broken thing.", "Test the 2 things that are not tested yet."])
        self.assertEqual(nxt["actions"][0]["say"],
                         "Fix this: adding the same item twice gives a count of two. Then test it again.")
        self.assertEqual(nxt["later"], "Paying for a list takes the money only once stays untested for now. That "
                                       "was your choice. After its test, a person must also check it (a security "
                                       "review).")
        self.assertIsNone(nxt["text"])

    def test_the_safety_line_follows_the_sandbox_and_never_claims_more(self):
        self.assertEqual(self.simple["safety"], {"text": lib.SAFETY_BOXED, "tone": "boxed"})
        ran = {"items": [{"runs": [1]}], "summary": {"parts": [{"kind": "sandbox", "text": "Not sandboxed."}]},
               "sandbox": {"label": "Not sandboxed"}}
        self.assertEqual(lib._safety(ran)["tone"], "open")
        self.assertEqual(lib._safety({"items": [{"runs": [], "earlier_runs": 0}]})["tone"], "none")

    def simple_strings(self, simple):
        plain, level12 = [], []
        level12 += [simple["answer"]["text"], simple["line"], simple["now"]["idle"] or "", simple["safety"]["text"]]
        if simple["asked"]["missing"]:
            level12.append(simple["asked"]["missing"])
        for item in simple["list"]["items"]:
            level12 += [t for t in [item["why"], item["live"], item["agreed"]] + item.get("facts", []) if t]
        nxt = simple["next"]
        level12 += [t for t in [nxt["later"], nxt["text"]] + [a["title"] for a in nxt["actions"]] if t]
        plain += level12
        act = simple["activity"]
        for row in act["rows"]:
            plain.append(row["source"])
            if not row["detail_exempt"]:
                plain.append(row["detail"])
            if row["what_plain"]:
                plain.append(row["what"])
        if act["missing"]:
            plain.append(act["missing"])
        return plain, level12

    def test_every_simple_string_is_plain_and_levels_one_and_two_avoid_technical_words(self):
        plain, level12 = self.simple_strings(self.simple)
        self.assertGreater(len(plain), 40)
        for text in plain:
            with self.subTest(text=text):
                self.assertEqual(lib.plain_check(text), [])
                self.assertNotIn("\u2014", text)
        for text in level12:
            with self.subTest(level12=text):
                self.assertIsNone(LEVEL3_WORDS.search(text))
        for row in self.simple["activity"]["rows"]:
            for word in (row["kind"], row["who"], row["took"]):
                if word:
                    self.assertEqual(lib.plain_label_check(word), [], word)

    def test_activity_lists_every_sealed_run_and_ai_service_call(self):
        act = self.simple["activity"]
        runs = sum(len(i["runs"]) for i in self.board["goals"]["items"])
        tests = [r for r in act["rows"] if r["kind"] == "Test run"]
        self.assertEqual(len(tests), runs)
        calls = [r for r in act["rows"] if r["kind"] == "AI service call"]
        self.assertEqual(len(calls), 4, "G1.2: two normal runs, a wrong reply and the service down, one call each")
        self.assertEqual(sorted(r["what"] for r in calls), ["Asked the AI service", "Asked the AI service",
                                                             "Gave a wrong AI answer on purpose",
                                                             "Turned the AI service off on purpose"])
        broken = [r for r in tests if r["for"] == boards.PLAIN_NAMES["G3.1"]]
        self.assertEqual([r["result"] for r in broken], ["failed"])
        breaks = [r for r in tests if r["what"] == "Tested it with a small mistake added on purpose"]
        self.assertEqual(sorted(r["result"] for r in breaks), ["failed", "noresult", "ok", "ok", "ok", "ok"])
        whens = [lib.to_epoch(r["when"]) or 0 for r in act["rows"]]
        self.assertEqual(whens, sorted(whens, reverse=True), "newest first")
        self.assertEqual(act["missing"], lib.STEPS_MISSING)
        self.assertFalse(act["steps_recorded"])
        self.assertEqual(self.simple["asked"]["missing"], lib.ASKED_MISSING)

    def test_new_record_kinds_show_when_sealed_and_never_when_typed_by_hand(self):
        build = self.copy_build()
        lib.append(build, {"kind": "owner_request", "actor": "orchestrator", "text": "A shared item list."})
        lib.append(build, {"kind": "agent_call", "actor": "maker", "node": "P3", "call": "P3.maker.9",
                           "status": "running", "start": lib.now(), "model": "opus-5-5"})
        lib.append(build, {"kind": "agent_step", "call": "P3.maker.9", "actor": "maker", "tool": "Read",
                           "target": "app.py", "result": "ok", "duration_s": 0.02})
        lib.append(build, {"kind": "agent_step", "call": "P3.maker.9", "actor": "maker", "tool": "Bash",
                           "target": "python3 app.py", "result": "error", "duration_s": 1.5})
        lib.append(build, {"kind": "refusal", "actor": "maker", "what": "Read a private folder",
                           "target": "~/.ssh/config"})
        simple = lib.board(build)["simple"]
        self.assertEqual(simple["asked"]["text"], "A shared item list.")
        self.assertEqual(simple["word"], "Working")
        self.assertEqual(simple["next"]["text"], lib.BUSY_TEXT)
        agent = simple["now"]["agents"][0]
        self.assertEqual((agent["who"], agent["part"], agent["model"]), ("Builder", "Counting again", "Claude Opus 5.5"))
        self.assertTrue(agent["steps_recorded"])
        self.assertEqual([(x["text"], x["result"]) for x in agent["steps"][1:]],
                         [("Read app.py", ""), ("Ran: python3 app.py", "Failed")])
        by_id = {i["id"]: i for i in simple["list"]["items"]}
        self.assertEqual(by_id["G3.1"]["live"], "The builder is working on this part now.")
        self.assertIsNone(by_id["G1.1"]["live"], "a thing that works shows no live line")
        rows = simple["activity"]["rows"]
        self.assertEqual([(r["kind"], r["what"], r["result"]) for r in rows if r["group"] == "tools"], [
            ("Refusal", "Read a private folder: ~/.ssh/config", "refused"),
            ("Command", "Ran: python3 app.py", "failed"), ("Tool call", "Read app.py", "ok")])
        self.assertIsNone(simple["activity"]["missing"])
        # a line typed into the record by hand (no seal): the record is in doubt, so nothing from it is shown
        with open(str(build / "trace.jsonl"), "a") as out:
            out.write(json.dumps({"v": 1, "span_id": "x1", "ts": lib.now(), "kind": "owner_request",
                                  "text": "Typed by hand."}) + "\n")
        doubt = lib.board(build)["simple"]
        self.assertIsNone(doubt["asked"]["text"])
        self.assertEqual(doubt["asked"]["missing"], lib.ASKED_DOUBT)
        self.assertIsNotNone(doubt["alert"])
        self.assertEqual(doubt["list"]["kind"], "parts", "no goal results from a record in doubt")
        self.assertFalse([r for r in doubt["activity"]["rows"] if r["group"] in ("tools", "tests", "ai")])
        self.assertNotIn("Typed by hand", json.dumps(doubt))

    def test_the_build_list_gives_one_word_and_one_line(self):
        rows = lib.list_builds(self.made["home"])
        row = [r for r in rows if r["id"] == self.build.name][0]
        self.assertEqual((row["simple_word"], row["simple_key"]), ("Needs you", "needs"))
        self.assertEqual(row["simple_line"], "1 thing is broken. 3 are not tested.")
        self.assertIn(row["simple_word"], lib.SIMPLE_BUILD_WORDS.values())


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
