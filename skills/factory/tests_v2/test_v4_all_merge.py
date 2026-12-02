"""Where the four Factory v4 branches meet (fv4-int, fv4-u-tests, fv4-v-explorer, fv4-x-issues).

Each branch was tested alone. These tests cover what only shows once they are together:
- the explorer (a finding is never a verdict) and the honest finished build (a closed build never says Done
  while a part did not finish): an explorer run on a done part does not undo it, and a part opened again
  because the owner accepted a finding as a new test is not shown as done;
- the explorer's private app port and the personal-area denies (issue 21) in the same sandbox profile, and a
  split profile (Box.variant) that keeps the personal-area denies;
- the line kinds only the new kit writes (explorer, strengthening rounds, spending rules, owner decisions) make
  a record without an anchor new, like the other anchoring-era kinds;
- the owner's decisions (issue 35) can name the explorer role;
- the fixed machine rules with the stay-in-your-folder block (issue 21) reach the test writer's prompts (tests
  first and strengthening) and the explorer's prompt.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as v3
from tests_v2.test_v4_finished_honest import NOW, Shop, _at
from tests_v2.test_v4_older_builds import make_old_abandoned, _line, _write

import decide  # noqa: E402  (v3_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import roles  # noqa: E402
import sandbox  # noqa: E402

MAC = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)


class ExplorerAndTheHonestFinish(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-allmerge-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"

    def tearDown(self):
        self._tmp.cleanup()

    def done_shop(self):
        shop = Shop(self.home, "basket", gate_b_recorded=True, b_redone=True)
        self.assertEqual(lib.board(shop.folder, NOW)["simple"]["word"], "Done")  # the control
        return shop

    def test_an_explorer_run_on_a_done_part_leaves_it_done(self):
        # the explorer explored D after D's checker approved it and it was merged, before the build closed
        shop = _ShopWithExplorer(self.home, "basket", gate_b_recorded=True, b_redone=True)
        board = lib.board(shop.folder, NOW)
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertEqual(pieces["D"]["state"], "done")
        self.assertEqual((board["simple"]["word"], board["simple"]["line"]),
                         ("Done", "Everything is finished. Nothing is left to do."))
        # its call is shown as the explorer's, not as another try of the builder
        rows = {row["key"]: row for row in pieces["D"]["calls"]}
        self.assertEqual(rows["x-D"]["label"], "Explored the app")
        self.assertEqual([r["label"] for r in pieces["D"]["calls"] if r["key"] != "x-D"], ["Try 1", "Review 1"])
        self.assertNotIn("Try 2", json.dumps(pieces["D"]))

    def test_a_part_opened_again_for_an_accepted_finding_after_the_close_never_says_done(self):
        shop = self.done_shop()
        # the owner accepts an explorer finding as a new test after the build closed: explore.accept opens D again
        shop.add(_at(55), kind="explorer_accept", finding="D-1-f1", piece="D", route="test", goal="G1.1",
                 by="owner", note="read it", test_file="tests/test_explorer_d_1_f1.py", start=_at(55))
        shop.add(_at(55), kind="deviation", node="D", failure_class="reopened", next_round=2, state="sent_back",
                 reason="the owner accepted explorer finding D-1-f1 as a new test for goal G1.1",
                 rule="a finished piece stays finished", expected="no more rounds on a approved piece",
                 actual="opened again", decided_by="owner", owner_told="yes", approved_by="owner",
                 finding="D-1-f1", start=_at(55))
        board = lib.board(shop.folder, NOW)
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertNotEqual(pieces["D"]["state"], "done")
        simple = board["simple"]
        self.assertNotEqual(simple["word"], "Done")
        self.assertNotIn("Nothing is left to do", json.dumps(simple))
        self.assertIn("Show totals with tax", json.dumps(simple["next"]))

    def test_control_a_reopen_before_the_last_approval_leaves_the_part_done(self):
        other = Path(self._tmp.name) / "other-home"
        shop = _ShopReopenedThenApproved(other, "basket", gate_b_recorded=True, b_redone=True)
        board = lib.board(shop.folder, NOW)
        pieces = {p["id"]: p for p in board["plan"]["pieces"]}
        self.assertEqual(pieces["D"]["state"], "done")
        self.assertEqual(board["simple"]["word"], "Done")


class _ShopWithExplorer(Shop):
    """The basket build where the explorer explored D (minutes 46 to 47) after D was approved and merged."""

    def part(self, node, minute, verdict, attempt=1):
        Shop.part(self, node, minute, verdict, attempt)
        if node == "D":
            self.add(_at(minute + 4), kind="agent_call", actor="explorer", node="D", call="explore.D-1",
                     status="running", start=_at(minute + 4), model="claude-haiku-5-5", span_id="x-D")
            self.add(_at(minute + 5), span_id="x-D", kind="agent_call", status="done", end=_at(minute + 5),
                     exit_code=0)


class _ShopReopenedThenApproved(Shop):
    """The basket build where D was opened again for an accepted finding and then built and approved again."""

    def part(self, node, minute, verdict, attempt=1):
        if node == "D":
            Shop.part(self, node, minute - 6, verdict, attempt)
            self.add(_at(minute - 2), kind="deviation", node="D", failure_class="reopened", next_round=2,
                     state="sent_back", reason="the owner accepted explorer finding D-1-f1 as a new test",
                     decided_by="owner", owner_told="yes", approved_by="owner", start=_at(minute - 2))
            Shop.part(self, node, minute, verdict, attempt + 1)
            return
        Shop.part(self, node, minute, verdict, attempt)


@unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec")
class SandboxTogether(unittest.TestCase):
    def test_the_explorer_profile_keeps_its_port_and_the_personal_area_denies(self):
        areas = [os.path.expanduser("~/Desktop")]
        text = sandbox.agent_profile(["/tmp/w"], [], [], {}, reach_ports=[47300],
                                     personal=(areas, ["/tmp/w", os.path.expanduser("~/Library/Caches/ms-playwright")]))
        self.assertIn('(remote ip "localhost:47300")', text)
        self.assertIn("the owner's personal areas", text)
        self.assertIn("ms-playwright", text)
        app = sandbox.project_profile(["/tmp/a"], [], [], explored_ports=[47301], personal=(areas, ["/tmp/a"]))
        self.assertIn('(local ip "localhost:47301")', app)
        self.assertIn("the owner's personal areas", app)

    def test_a_split_profile_keeps_the_personal_area_denies(self):
        tmp = tempfile.mkdtemp(prefix="fx-allmerge-box-", dir="/tmp")
        self.addCleanup(lambda: os.rmdir(tmp))
        box = sandbox.Box("(version 1)\n(allow default)\n", "project", None, [], [])
        box.made = ([], [], [], [], [], "the project's command",
                    ([os.path.expanduser("~/Desktop")], [tmp]))
        part = box.variant([tmp], what="the check")
        self.assertIn("the owner's personal areas", part.profile)
        self.assertIn(os.path.realpath(os.path.expanduser("~/Desktop")), part.profile)


class NewKitKinds(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fx-allmerge-era-", dir="/tmp")
        self.home = Path(self._tmp.name) / "factory-home"
        (self.home / "runs").mkdir(parents=True)
        self.folder = make_old_abandoned(self.home)
        self.assertEqual(lib.record_era(self.folder), lib.ERA_OLDER)  # the control

    def tearDown(self):
        self._tmp.cleanup()

    def test_each_line_kind_only_the_new_kit_writes_makes_a_record_new(self):
        for kind in ("explorer_run", "explorer_finding", "explorer_accept", "tests_strengthened", "spend_rules",
                     "usage_stop", "spend_answer", "spend_fallback_used", "owner_decision",
                     "owner_decision_confirm"):
            lines = lib.raw_lines(self.folder)
            _write(self.folder / "trace.jsonl", lines + [
                _line("s099", "2026-11-20T19:45:00Z", "demo", "old-abandoned", kind=kind)])
            self.assertEqual(lib.record_era(self.folder), lib.ERA_NO_ANCHOR, kind)
            _write(self.folder / "trace.jsonl", lines)


class DecisionsNameTheExplorer(unittest.TestCase):
    def test_the_owner_s_words_can_name_the_explorer(self):
        self.assertEqual(decide.roles_named("the explorer may use the smaller model"), ["explorer"])
        self.assertIn("explorer", decide.roles_named("every role may use the smaller model"))
        self.assertEqual(decide.roles_named("use the cheaper model for builders"), ["maker"])  # the control


class MachineRulesReachEveryPrompt(unittest.TestCase):
    """Issue 21's stay-in-your-folder block is in the fixed machine rules every agent prompt starts with."""

    def test_the_test_writer_prompts_start_with_the_machine_rules(self):
        from tests_v2.test_u_tests_strength import StrongTestsCase

        class Run(StrongTestsCase):
            def runTest(self):
                pass

        case = Run()
        case.addCleanup = self.addCleanup
        project = case.project()
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        first = case.prompts(project, "tests-first")
        stronger = case.prompts(project, "strengthen")
        self.assertTrue(first and stronger, project.events())
        self.assertIn("4. Stay in your folder.", roles.MACHINE_BOUNDARY_TEXT)
        for prompt in first + stronger:
            self.assertTrue(prompt.startswith(roles.MACHINE_BOUNDARY_TEXT), prompt[:400])


@unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec")
class ExplorerPromptHasTheMachineRules(unittest.TestCase):
    def test_the_explorer_prompt_starts_with_the_machine_rules(self):
        from tests_v2.test_v4_explorer import Home

        class Run(Home):
            def runTest(self):
                pass

        case = Run()
        case.addCleanup = self.addCleanup
        case.setUp()
        self.addCleanup(case.tearDown)
        done = case.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = [line for line in case.lines() if str(line.get("call") or "").startswith("explore.")
                 and line.get("input_ref")]
        self.assertTrue(calls)
        prompt = (case.build / calls[0]["input_ref"]).read_text()
        self.assertTrue(prompt.startswith(roles.MACHINE_BOUNDARY_TEXT), prompt[:400])
        self.assertIn("4. Stay in your folder.", prompt)
        # fv4-int's step lines reach the explorer too: one sealed agent_step per browser tool use
        steps = [l for l in case.lines("agent_step") if str(l.get("call") or "").startswith("explore.")]
        self.assertEqual(len(steps), 3, case.lines("agent_step"))
        self.assertEqual([l["target"] for l in steps], ["playwright browser_navigate", "playwright browser_type",
                                                        "playwright browser_take_screenshot"])


class KeepWhatWasThereWithNewKit(unittest.TestCase):
    """Issue 27's merge refusal next to the strengthening rounds and the explorer's accepted tests."""

    def project(self, before=None):
        from tests_v2 import v3b_support as sup
        project = sup.Project("fx-allmerge-keep-", pieces=("price",))
        self.addCleanup(project.close)
        for relative, text in (before or {}).items():
            (project.repo / relative).write_text(text)
        sup.git(project.repo, "add", "-A")
        sup.git(project.repo, "commit", "-q", "--allow-empty", "-m", "the project before the build")
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project, sup

    def test_a_test_file_from_before_the_build_made_stronger_still_merges(self):
        # the plan gives the piece checks/test_price.py, which was in the project before the build: the test
        # writer's strengthening round may replace it
        project, sup = self.project()
        self.assertTrue(project.main_has("checks/test_price.py"))
        from tests_v2.test_v3_rt3_merge import probe
        out = probe(project, files={"price.py": sup.PRICE_GOOD,
                                    "checks/test_price.py": sup.TEST_PRICE_STRONG + "# made stronger\n"}, gate=True)
        self.assertEqual(len(out["merged"]), 1, out)

    def test_an_accepted_explorer_test_never_replaces_a_file_that_was_there(self):
        before = "# the owner's own notes, here before the build\n"
        project, sup = self.project({"checks/test_explorer_p1_1_f1.py": before})
        with mock.patch.dict(os.environ, {"FACTORY_HOME": str(project.state)}):
            lib.append(project.build_dir, {"kind": "explorer_accept", "finding": "P1-1-f1", "piece": "P1",
                                           "route": "test", "goal": "G1.1", "by": "owner", "note": "read it",
                                           "test_file": "checks/test_explorer_p1_1_f1.py", "task": "a new test",
                                           "start": lib.now()})
        from tests_v2.test_v3_rt3_merge import probe
        out = probe(project, files={"price.py": sup.PRICE_GOOD,
                                    "checks/test_explorer_p1_1_f1.py": "def test_G1_1_x(): pass\n"}, gate=True)
        self.assertEqual(out["merged"], [], out)
        said = " ".join(out["verdicts"][-1]["sent_back"])
        self.assertIn("KEEP", said)
        self.assertIn("checks/test_explorer_p1_1_f1.py (replaced)", said)
        self.assertEqual(sup.git(project.repo, "show", "HEAD:checks/test_explorer_p1_1_f1.py").stdout, before)


@unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec")
class AcceptedTestIsANewFile(unittest.TestCase):
    def test_an_accepted_test_gets_a_new_file_name_when_its_name_is_taken(self):
        from tests_v2.test_v4_explorer import Home
        import explore

        class Run(Home):
            def runTest(self):
                pass

        case = Run()
        case.addCleanup = self.addCleanup
        case.setUp()
        self.addCleanup(case.tearDown)
        taken = case.repo / "checks" / "test_explorer_p1_1_f2.py"
        taken.parent.mkdir(parents=True, exist_ok=True)
        taken.write_text("# the owner's own file\n")
        v3.git(case.repo, "add", "-A")
        v3.git(case.repo, "commit", "-q", "-m", "a file of the owner's")
        done = case.explore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        done = case.owner("explore", "accept", "P1-1-f2", "--by", "owner", "--note", "yes", "--as", "test",
                          "--goal", "G1.2")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([t["path"] for t in explore.accepted_tests(case.build, "P1")],
                         ["checks/test_explorer_p1_1_f2_2.py"])
        self.assertEqual(taken.read_text(), "# the owner's own file\n")


@unittest.skipUnless(MAC, "Factory's sandbox uses macOS's sandbox-exec")
class ExplorerUsageLimitIsTheOwnersQuestion(unittest.TestCase):
    def test_an_explorer_stopped_by_a_usage_limit_opens_the_owner_s_question(self):
        from tests_v2.test_v4_explorer import Home

        class Run(Home):
            mode = "usage"

            def runTest(self):
                pass

        case = Run()
        case.addCleanup = self.addCleanup
        case.setUp()
        self.addCleanup(case.tearDown)
        case.explore()
        stops = case.lines("usage_stop")
        self.assertEqual([(s["role"], s["node"]) for s in stops], [("explorer", "P1")], case.lines())
        closing = [l for l in case.lines() if l.get("kind") == "agent_call" and l.get("stop_reason")]
        self.assertEqual([l["stop_reason"] for l in closing], ["usage_limit"])


class MachineRulesInStreamInput(unittest.TestCase):
    """The designer's prompt goes in as one stream-json message (design.stream_input): the machine rules must sit
    inside its text block, and the message must stay one valid JSON line."""

    def test_a_stream_json_prompt_stays_valid_and_carries_the_machine_rules(self):
        import agents
        import design
        argv = ["claude", "-p", "--input-format", "stream-json"]
        message = design.stream_input("Write the brief.", [])
        out = agents.with_machine_rules(message, argv)
        first = json.loads(out.splitlines()[0])
        self.assertTrue(first["message"]["content"][0]["text"].startswith(roles.MACHINE_BOUNDARY_TEXT))
        self.assertIn("Write the brief.", first["message"]["content"][0]["text"])
        # already there: unchanged
        ready = design.stream_input(roles.MACHINE_BOUNDARY_TEXT + roles.BOUNDARY_SEPARATOR + "Write it.", [])
        self.assertEqual(agents.with_machine_rules(ready, argv), ready)
        # a plain prompt still gets them in front (the control)
        self.assertTrue(agents.with_machine_rules("Do it.", ["claude", "-p"]).startswith(roles.MACHINE_BOUNDARY_TEXT))


if __name__ == "__main__":
    unittest.main()
