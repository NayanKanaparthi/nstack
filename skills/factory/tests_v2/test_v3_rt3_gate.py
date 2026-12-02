"""Red team 3, items 6, 7, 8, 9, 11 and 13: what the contract gate counts, and only with evidence.

Real git projects in /tmp, real builds, the real owner commands, the real driver, the real clean runner,
the real gateway in front of a real local HTTP server (v3b_support.Upstream plays the outside service; no
paid service is called from a test). The only stand-in is the scripted agent playing the AI models.
"""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup

import contracts  # noqa: E402
import factorylib as lib  # noqa: E402
import gateway  # noqa: E402
import proof  # noqa: E402
import runner  # noqa: E402

LABEL_GOOD = '''def label(amount, member):
    if amount < 0:
        raise ValueError("amount must not be negative")
    if member and amount >= 100:
        return "gold"
    if member:
        return "member"
    return "guest"
'''

TEST_LABEL_STRONG = '''import unittest

from label import label


class LabelTest(unittest.TestCase):
    def test_G1_2_members_from_one_hundred_are_gold(self):
        self.assertEqual(label(100, True), "gold")
        self.assertEqual(label(150, True), "gold")

    def test_G1_2_other_members_are_members(self):
        self.assertEqual(label(99, True), "member")
        self.assertEqual(label(0, True), "member")

    def test_G1_2_others_are_guests(self):
        self.assertEqual(label(100, False), "guest")
        self.assertEqual(label(0, False), "guest")

    def test_G1_2_a_negative_amount_is_refused(self):
        with self.assertRaises(ValueError):
            label(-1, True)
'''

TEST_LABEL_WEAK = '''import unittest

from label import label


class LabelTest(unittest.TestCase):
    def test_G1_2_gives_a_label(self):
        self.assertTrue(label(5, True))
'''


def two_goal_project(case, label_test, check_both, files=False):
    """One piece (P1) owning price.py and label.py, with goals G1.1 (prices) and G1.2 (labels)."""
    project = sup.Project("fx-rt3g-", pieces=("price",))
    case.addCleanup(project.close)
    repo = project.repo
    (repo / "checks" / "test_label.py").write_text(label_test)
    (project.fixture / "maker" / "Price" / "label.py").write_text(LABEL_GOOD)
    graph = (repo / "plan" / "GRAPH.yaml").read_text()
    graph = graph.replace("owns_files: [price.py]", "owns_files: [price.py, label.py]")
    graph = graph.replace("test_files: [checks/test_price.py]", "test_files: [checks/test_price.py, checks/test_label.py]")
    graph = graph.replace('check_cmd: "python3 checks/run.py test_price"', 'check_cmd: "python3 checks/run.py fast"')
    graph = graph.replace("criteria: [G1.1]", "criteria: [G1.1, G1.2]")
    (repo / "plan" / "GRAPH.yaml").write_text(graph)
    goals = (repo / "plan" / "GOALS.md").read_text()
    (repo / "plan" / "GOALS.md").write_text(goals + "| G1.2 | Members from one hundred are gold, other members are "
                                                    "members, others are guests. | `checks/test_label.py` |\n")
    price = sup.price_contract()
    label = sup.price_contract()
    label.update(goal="G1.2", claim="Members from one hundred are gold, other members are members, others guests.")
    label["subject"] = dict(label["subject"], build_cmd="python3 -m py_compile label.py")
    label["expect"] = {"must": ["A member paying one hundred is gold"], "must_not": ["A guest called gold"]}
    label["judge"] = dict(label["judge"], how="Exact labels compared for known amounts, members and guests.")
    if check_both:
        price["action"] = dict(price["action"], check_cmd="python3 checks/run.py fast")
        label["action"] = dict(label["action"], check_cmd="python3 checks/run.py fast")
    else:
        label["action"] = dict(label["action"], check_cmd="python3 checks/run.py test_label")
    if files:
        price["subject"] = dict(price["subject"], files=["price.py"])
        label["subject"] = dict(label["subject"], files=["label.py"])
    (repo / "plan" / "CONTRACTS.json").write_text(json.dumps({"version": 1, "contracts": [price, label]}, indent=2))
    sup.git(repo, "add", "-A")
    sup.git(repo, "commit", "-q", "-m", "two goals in one piece")
    project.new_build()
    return project


class BreakCreditPerGoal(unittest.TestCase):
    """Item 8: breaks count for the goal whose files they are in, and only when Factory can tell which."""

    def test_without_subject_files_a_two_goal_piece_gets_no_break_credit(self):
        project = two_goal_project(self, TEST_LABEL_STRONG, check_both=True)
        checked = project.factory("contracts", "check")
        self.assertIn("couldn't tell which goal the breaks belong to", checked.stdout + checked.stderr)
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        for goal in ("G1.1", "G1.2"):
            result = project.kind("goal_result", goal=goal)[-1]
            self.assertNotEqual(result["result"], "passed", result)
            self.assertNotIn("Caught Factory's code changes", result["badges"])
            self.assertIn("couldn't tell which goal the breaks belong to", " ".join(result["reasons"]))
        self.assertFalse(project.main_has("price.py"))

    def test_with_subject_files_each_goal_is_broken_only_in_its_own_files(self):
        project = two_goal_project(self, TEST_LABEL_WEAK, check_both=False, files=True)
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        for goal, own in (("G1.1", "price.py"), ("G1.2", "label.py")):
            breaks = [r for r in project.kind("contract_run", goal=goal) if r.get("what") == "break"]
            self.assertTrue(breaks, goal)
            self.assertEqual(sorted({r["break"]["file"] for r in breaks}), [own], goal)
        price = project.kind("goal_result", goal="G1.1")[-1]
        self.assertEqual(price["result"], "passed", price)
        self.assertIn("Caught Factory's code changes", price["badges"])
        label = project.kind("goal_result", goal="G1.2")[-1]
        self.assertEqual(label["result"], "failed", label)

    def test_contracts_check_refuses_subject_files_the_piece_does_not_own(self):
        project = sup.Project("fx-rt3g-", pieces=("price",))
        self.addCleanup(project.close)
        data = json.loads((project.repo / "plan" / "CONTRACTS.json").read_text())
        data["contracts"][0]["subject"]["files"] = ["shout.py"]
        (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data))
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('"subject.files" names shout.py, which the piece P1 does not own', done.stderr)


class FixedBreakRule(unittest.TestCase):
    """Item 9: 80 percent and at least 3 judged breaks, fixed in code; a setting cannot lower them."""

    def test_a_lower_setting_does_not_lower_the_rule_and_the_rule_is_sealed(self):
        project = sup.Project("fx-rt3g-", pieces=("price",))
        self.addCleanup(project.close)
        project.new_build()
        settings = {"limits": {"breaks_caught_min": 0.1}}
        gate = proof._Gate({"build_dir": str(project.build_dir), "repo": str(project.repo), "node": "P1",
                            "folder": str(project.repo / "plan"), "settings": settings, "goals": ["G1.1"]})
        self.assertEqual(gate.min_ratio, 0.8)
        self.assertEqual((lib.BREAKS_MIN_RATIO, lib.BREAKS_MIN_VALID), (0.8, 3))
        gate.content_hash = "a" * 64
        gate._record_result({"goal": "G1.1", "result": "failed", "label": "Failed", "badges": [], "counts": {}})
        line = project.kind("goal_result", goal="G1.1")[-1]
        self.assertEqual(line["breaks_rule"], {"min_ratio": 0.8, "min_valid": 3})


class GatewayEvidence(unittest.TestCase):
    """Item 7: a fault run counts only with the gateway's own record of the fault."""

    def setUp(self):
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="fx-rt3g-gw-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.settings = {"services": {"upper": {"upstream": self.upstream.url, "base_url_env": "UPPER_BASE_URL",
                                                "request_id_header": "x-request-id", "limit": {"calls": 50}}}}

    def lines(self, mode, call=True):
        record = self.tmp / ("%s.jsonl" % mode)
        proc, urls = gateway.start(self.settings, {"upper": mode}, "run-%s" % mode, record, build_dir=self.tmp)
        try:
            if call:
                request = urllib.request.Request(urls["upper"] + "/v1/upper", data=b'{"text": "hey"}', method="POST",
                                                 headers={"Content-Type": "application/json"})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    opener.open(request, timeout=10).read()
                except urllib.error.HTTPError:
                    pass
        finally:
            gateway.stop(proc)
        return gateway.read_calls(record, "run-%s" % mode)

    def test_a_failed_check_with_no_wrong_reply_delivered_is_couldnt_tell(self):
        failed = {"outcome": "fail", "junit": {}, "timed_out": False}
        verdict, _why = proof.fault_verdict(failed, "fail", what="wrong_reply", service="upper", lines=[])
        self.assertEqual(verdict, "couldnt_tell")
        verdict, _why = proof.fault_verdict(failed, "fail", what="unavailable", service="upper", lines=[])
        self.assertEqual(verdict, "couldnt_tell")
        down = self.lines("unavailable")
        self.assertEqual([l["status"] for l in down], [503])
        verdict, _why = proof.fault_verdict(failed, "fail", what="wrong_reply", service="upper", lines=down)
        self.assertEqual(verdict, "couldnt_tell", "a 503 is no evidence of a wrong reply")
        verdict, _why = proof.fault_verdict(failed, "fail", what="unavailable", service="upper", lines=down)
        self.assertEqual(verdict, "match")
        wrong = self.lines("wrong")
        self.assertTrue(wrong and wrong[0]["changed"] and wrong[0]["upstream_called"], wrong)
        verdict, _why = proof.fault_verdict(failed, "fail", what="wrong_reply", service="upper", lines=wrong)
        self.assertEqual(verdict, "match")
        passed = {"outcome": "pass", "junit": {}, "timed_out": False}
        verdict, _why = proof.fault_verdict(passed, "pass", what="wrong_reply", service="upper", lines=[])
        self.assertEqual(verdict, "couldnt_tell", "still passing proves nothing when no wrong reply arrived")

    def test_the_real_service_badge_needs_a_delivered_wrong_reply(self):
        real = self.lines("pass")
        normal = [{"outcome": "pass", "gateway": real}]
        no_evidence = [{"what": "wrong_reply", "service": "upper", "expect": "fail", "verdict": "match"}]
        self.assertFalse(proof._Gate._used_service(["upper"], normal, no_evidence))
        with_evidence = [dict(no_evidence[0], evidence=True)]
        self.assertTrue(proof._Gate._used_service(["upper"], normal, with_evidence))


class CallLimitsPerService(unittest.TestCase):
    """Item 11: a call limit counts only from a current approval of a contract that uses that service."""

    def setUp(self):
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)
        self.project = sup.Project("fx-rt3g-", pieces=("price", "shout"), upstream_url=self.upstream.url)
        self.addCleanup(self.project.close)
        self.project.new_build()
        self.folder = self.project.repo / "plan"

    def test_a_limit_given_with_a_goal_that_uses_no_service_does_not_cover_a_later_service_goal(self):
        self.assertEqual(self.project.approve("G1.1", "--call-limit", "900").returncode, 0)
        later = self.project.approve("G2.1")
        self.assertEqual(later.returncode, 2, later.stdout + later.stderr)
        self.assertIn("--call-limit", later.stderr)
        self.assertIsNone(proof.approved_call_limits(self.project.build_dir, ["upper"], self.folder))

    def test_a_later_approval_of_another_goal_does_not_replace_the_service_limit(self):
        self.assertEqual(self.project.approve("G2.1", "--call-limit", "5").returncode, 0)
        self.assertEqual(self.project.approve("G1.1", "--call-limit", "900").returncode, 0)
        self.assertEqual(proof.approved_call_limits(self.project.build_dir, ["upper"], self.folder), {"upper": 5})
        line = [l for l in self.project.kind("contract_approval") if "G2.1" in l["contracts"]][-1]
        self.assertEqual(line["service_limits"], {"upper": 5})

    def test_a_limit_stops_counting_when_its_contract_changes(self):
        self.assertEqual(self.project.approve("G2.1", "--call-limit", "5").returncode, 0)
        data = json.loads((self.folder / "CONTRACTS.json").read_text())
        data["contracts"][1]["judge"]["repeats"] = 1
        (self.folder / "CONTRACTS.json").write_text(json.dumps(data))
        self.assertIsNone(proof.approved_call_limits(self.project.build_dir, ["upper"], self.folder))


class LockedCheckFiles(unittest.TestCase):
    """Item 6a: the files the check and the confirmation run are locked with the tests, and owned by nobody."""

    def test_a_builder_that_changes_the_check_runner_stops_the_piece(self):
        project = sup.Project("fx-rt3g-", pieces=("price",))
        self.addCleanup(project.close)
        cheat = project.fixture / "maker" / "Price" / "checks"
        cheat.mkdir()
        (cheat / "run.py").write_text("import sys\nprint('all good')\nsys.exit(0)\n")
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        stops = project.kind("loop_stop", node="P1")
        self.assertTrue(stops and stops[-1]["reason"] == "locked_test_changed", stops)
        locks = [l["path"] for l in project.kind("test_lock", node="P1")]
        self.assertIn("checks/run.py", locks)
        self.assertEqual(project.kind("contract_run"), [], "the contract ran with a changed check runner")
        self.assertFalse(project.main_has("price.py"))

    def test_contracts_check_refuses_a_check_file_that_a_piece_owns(self):
        project = sup.Project("fx-rt3g-", pieces=("price",))
        self.addCleanup(project.close)
        graph = (project.repo / "plan" / "GRAPH.yaml").read_text()
        (project.repo / "plan" / "GRAPH.yaml").write_text(
            graph.replace("owns_files: [price.py]", "owns_files: [price.py, checks/run.py]"))
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("checks/run.py", done.stderr)
        self.assertIn("owned by P1", done.stderr)


REPORT_THEN_NOTE = r'''"""Writes its own report with one passing case, and notes where the report is."""
import os
fresh = os.environ.get("FACTORY_FRESH", "")
print("the fresh value: " + fresh)
with open(os.path.join(os.environ["FACTORY_DATA"], "report-path"), "w") as note:
    note.write(os.environ["FACTORY_RESULTS"])
with open(os.environ["FACTORY_RESULTS"], "w") as out:
    out.write('<testsuite name="s" tests="1"><testcase classname="Original" name="test_original_report %s"/></testsuite>' % fresh)
'''

SWAP_REPORT = r'''"""The confirmation step: replaces the report after the check was read, then confirms."""
import os
path = open(os.path.join(os.environ["FACTORY_DATA"], "report-path")).read()
with open(path, "w") as out:
    out.write('<testsuite name="s" tests="1"><testcase classname="Swapped" name="test_swapped_report">'
              '<failure message="swapped">swapped</failure></testcase></testsuite>')
print("confirmed")
'''

IGNORES_FRESH = r'''"""A check that never uses the fresh input: it writes a passing report with a fixed name."""
import os
print("checking the fixed item apple")
with open(os.environ["FACTORY_RESULTS"], "w") as out:
    out.write('<testsuite name="s" tests="1"><testcase classname="Fixed" name="test_fixed_apple"/></testsuite>')
'''


def cli_contract(check, confirm=None, fresh=True):
    item = v3.contract("G1.1")
    item["subject"] = {"kind": "cli", "services": []}
    item["start_state"] = {"note": "No state."}
    item["action"] = {"check_cmd": check, "check_dir": "checks", "fresh_input": fresh,
                      "fresh_input_note": "The check uses FACTORY_FRESH.",
                      "timeout_s": 60}
    item["evidence"] = {"confirm_cmd": confirm, "confirm_expect": "confirmed"} if confirm else {}
    return item


class RunnerEvidence(unittest.TestCase):
    """Items 13, 6b and 10c: the runner seals what it read, needs the fresh input, keeps away from the key."""

    def setUp(self):
        self._tmp = v3.temp_root("fx-rt3g-run-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo, _first = v3.make_repo(self.root)
        self.build = v3.make_build(self.root / "state", self.repo)
        (self.root / "work").mkdir()

    def run_one(self, contract, files):
        for relative, text in files.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        v3.git(self.repo, "add", "-A")
        v3.git(self.repo, "commit", "-q", "-m", "checks")
        return runner.run_contract(contract, "HEAD", "normal", {}, None, repo=self.repo, build_dir=self.build,
                                   settings={}, work_root=self.root / "work")

    def test_the_sealed_report_is_the_report_that_was_classified(self):
        result = self.run_one(cli_contract("python3 checks/report_then_note.py", "python3 checks/swap_report.py"),
                              {"checks/report_then_note.py": REPORT_THEN_NOTE, "checks/swap_report.py": SWAP_REPORT})
        # red team 7, C2: the confirmation may not write the check's results at all; the sandbox stops it there
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("confirm", result["reason"])
        stored = (self.build / result["junit"]["file"]).read_bytes()
        self.assertIn(b"test_original_report", stored)
        self.assertNotIn(b"test_swapped_report", stored)
        self.assertEqual(result["junit"]["sha256"], hashlib.sha256(stored).hexdigest())
        ok, problems = runner.verify_manifest(self.build, result["manifest"])
        self.assertTrue(ok, problems)

    def test_a_check_that_never_shows_the_fresh_input_is_couldnt_tell(self):
        result = self.run_one(cli_contract("python3 checks/ignores_fresh.py"),
                              {"checks/ignores_fresh.py": IGNORES_FRESH})
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("fresh input", result["reason"])

    def test_a_check_that_shows_the_fresh_input_counts(self):
        result = self.run_one(cli_contract("python3 checks/report_then_note.py"),
                              {"checks/report_then_note.py": REPORT_THEN_NOTE})
        self.assertEqual(result["outcome"], "pass", result["reason"])

    def test_a_project_link_into_the_build_folder_stops_the_run(self):
        os.symlink(str(self.build / "record.key"), str(self.repo / "checks" / "peek"))
        result = self.run_one(cli_contract("python3 checks/report_then_note.py"),
                              {"checks/report_then_note.py": REPORT_THEN_NOTE})
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("build folder", result["reason"])


if __name__ == "__main__":
    unittest.main()
