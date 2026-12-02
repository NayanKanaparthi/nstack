"""Red team 4, old item 12 and item 8: the board checks a pass against the contract and approval now.

Old item 12: a recorded pass stands on the board only while the contract that was checked, the contract in
the plan file now and the owner's latest approval are the same contract; a change to the contract after the
check (approved again or not) turns the pass into couldn't tell. The badge Used the real service is checked
for each service the contract names, not summed over all of them. Item 8: the breaks badge is called
Caught Factory's code changes, and its words say what it shows and what it does not.

Real records: a real repository and plan, the owner's approval through `factory contracts approve`, real runs
through runner.run_contract (a real copy, the real app and check, sealed evidence). Stand-ins, named on
purpose: the goal_result lines are appended with factorylib.append in the engine's shape, and the gateway's
call lines are handed to the runs (the gateway itself is tested in test_v3_gateway_*.py), as in
v3_board_support.py.
"""

import json
import unittest
from pathlib import Path

from tests_v2 import v3_support as v3
from tests_v2 import v3_board_support as board_sup

import factorylib as lib  # noqa: E402
import runner  # noqa: E402

STALE = "the contract or your approval changed after this check ran"


def _control(repo):
    text = (repo / "app.py").read_text() + "# a harmless comment\n"
    return {"description": "app.py: add one comment line", "file": "app.py", "line": 0, "operator": "control",
            "files": {"app.py": text}}


def _wrong(repo):
    text = (repo / "app.py").read_text()
    return {"description": "the reply the app passes on is wrong", "file": "app.py", "line": 1, "operator": "custom",
            "files": {"app.py": text.replace('"count": items.count(name)', '"count": items.count(name) + 1')}}


def _calls(service, run_id, n, fault=None):
    return [dict(dict(board_sup.CALL_LINE, service=service, run_id=run_id,
                      request_id="req-%s-%s-%d" % (service, run_id[-8:], n)), **(fault or {})) for n in range(1)]


class StalePass(unittest.TestCase):
    """Old item 12, first half: a pass is compared with the contract and the approval now."""

    def setUp(self):
        self._tmp = v3.temp_root("fx-rt4-stale-")
        root = Path(self._tmp.name)
        self.goal = v3.contract("G1.1")
        self.goal["faults"] = dict(self.goal["faults"], code_break="n/a",
                                   faults_note="The breaks are tried in other tests; this goal shows the runs.")
        second = v3.contract("G1.2", claim="Adding the same item twice answers with a count of two.")
        self.repo, _ = v3.make_repo(root, plan=v3.contracts_file(self.goal, second))
        self.commit = v3.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.build = v3.make_build(root / "state", self.repo)
        self.env = v3.base_env(root / "state")
        self.approve()
        (root / "work").mkdir()
        self.work = root / "work"

    def tearDown(self):
        self._tmp.cleanup()

    def approve(self):
        done = v3.factory(self.repo, self.env, "contracts", "approve", "--by", "owner", "--note", "ok")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def run_goal(self, mode, mutation=None):
        return runner.run_contract(self.goal, self.commit, mode, {}, mutation, repo=self.repo, build_dir=self.build,
                                   settings={}, work_root=self.work)["run_id"]

    def item(self):
        board = lib.goals_board(self.build, [{"id": "P1", "goals": ["G1.1", "G1.2"]}])
        return {i["id"]: i for i in board["items"]}["G1.1"], board

    def test_rt4_12_a_pass_is_out_of_date_once_the_contract_changes(self):
        ids = [self.run_goal("normal"), self.run_goal("normal"), self.run_goal("unrelated", _control(self.repo))]
        lib.append(self.build, {"kind": "goal_result", "goal": "G1.1", "piece": "P1", "result": "passed",
                                "badges": ["Not sandboxed", "Same user"], "run_ids": ids, "start": lib.now()})
        item, _board = self.item()
        self.assertEqual(item["result"], "passed", item)
        self.assertEqual(item["approval"]["state"], "approved")
        # the owner's plan changes after the check: the claim is now wider than what was checked
        path = self.repo / "plan" / "CONTRACTS.json"
        data = json.loads(path.read_text())
        data["contracts"][0]["claim"] = "Adding any item, fresh or not, answers with a count of one, saved."
        path.write_text(json.dumps(data, indent=2) + "\n")
        item, board = self.item()
        self.assertEqual(item["result"], "couldnt_tell", item)
        self.assertIn(STALE, item["reasons"])
        self.assertEqual(item["approval"]["state"], "changed")
        self.assertTrue(any("checked again" in w for w in board["warnings"]), board["warnings"])
        self.assertEqual(board["summary"]["passed"], 0)
        status = v3.factory(self.repo, self.env, "status")
        self.assertIn("G1.1  Couldn't tell: %s" % STALE, status.stdout)
        # approving the new contract does not bring the old pass back: it checked the old one
        self.approve()
        item, _board = self.item()
        self.assertEqual(item["result"], "couldnt_tell", item)
        self.assertIn(STALE, item["reasons"])
        # the plan file the approval names cannot be read: no pass can be compared, so none is shown
        path.rename(path.with_name("CONTRACTS.moved.json"))
        item, _board = self.item()
        self.assertEqual(item["result"], "couldnt_tell")
        self.assertIn("the contract file your approval names cannot be read now", item["reasons"])


class PerService(unittest.TestCase):
    """Old item 12, second half: Used the real service is checked for each service the contract names."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = v3.temp_root("fx-rt4-services-")
        root = Path(cls._tmp.name)
        both = {"code_break": "n/a", "wrong_reply": "fail", "unavailable": "n/a", "unrelated": "pass",
                "faults_note": "Breaks are tried in other tests; these goals show the services."}
        cls.goals = {}
        for goal in ("G1.1", "G1.2"):
            item = v3.contract(goal, claim="The reply for a new item comes from the model and the search service.")
            item["subject"] = dict(item["subject"], kind="ai", services=["model", "search"])
            item["faults"] = dict(both)
            cls.goals[goal] = item
        cls.repo, _ = v3.make_repo(root, plan=v3.contracts_file(cls.goals["G1.1"], cls.goals["G1.2"]))
        cls.commit = v3.git(cls.repo, "rev-parse", "HEAD").stdout.strip()
        cls.build = v3.make_build(root / "state", cls.repo)
        env = v3.base_env(root / "state")
        done = v3.factory(cls.repo, env, "contracts", "approve", "--by", "owner", "--note", "ok", "--call-limit", "40")
        if done.returncode != 0:
            raise AssertionError(done.stdout + done.stderr)
        (root / "work").mkdir()

        def run(goal, mode, mutation, lines):
            return runner.run_contract(cls.goals[goal], cls.commit, mode, {}, mutation, repo=cls.repo,
                                       build_dir=cls.build, settings={}, work_root=root / "work",
                                       gateway_lines=lines)["run_id"]

        model_only = lambda rid: _calls("model", rid, 1)  # noqa: E731
        both_called = lambda rid: _calls("model", rid, 1) + _calls("search", rid, 1)  # noqa: E731
        wrong_model = lambda rid: _calls("model", rid, 1, board_sup.WRONG_FAULT) + _calls("search", rid, 1)  # noqa
        wrong_both = lambda rid: (_calls("model", rid, 1, board_sup.WRONG_FAULT)  # noqa: E731
                                  + _calls("search", rid, 1, board_sup.WRONG_FAULT))
        # G1.1: both services called, but only the model's reply was changed in the wrong reply run
        g11 = [run("G1.1", "normal", None, both_called), run("G1.1", "normal", None, both_called),
               run("G1.1", "wrong_reply", _wrong(cls.repo), wrong_model),
               run("G1.1", "unrelated", _control(cls.repo), both_called)]
        # G1.2: both replies changed, but the normal runs only ever called the model
        g12 = [run("G1.2", "normal", None, model_only), run("G1.2", "normal", None, model_only),
               run("G1.2", "wrong_reply", _wrong(cls.repo), wrong_both),
               run("G1.2", "unrelated", _control(cls.repo), model_only)]
        for goal, ids in (("G1.1", g11), ("G1.2", g12)):
            lib.append(cls.build, {"kind": "goal_result", "goal": goal, "piece": "P1", "result": "passed",
                                   "badges": ["Used the real service", "Not sandboxed", "Same user"],
                                   "run_ids": ids, "start": lib.now()})
        board = lib.goals_board(cls.build, [{"id": "P1", "goals": ["G1.1", "G1.2"]}])
        cls.items = {i["id"]: i for i in board["items"]}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_rt4_12_a_wrong_reply_from_one_service_does_not_cover_another(self):
        item = self.items["G1.1"]
        self.assertEqual(item["result"], "couldnt_tell", item)
        self.assertTrue(any("for the service search" in note for note in item["notes"]), item["notes"])
        self.assertNotIn("Used the real service", [b["label"] for b in item["badges"]])

    def test_rt4_12_the_service_badge_needs_real_calls_to_every_service(self):
        item = self.items["G1.2"]
        self.assertEqual(item["result"], "passed", item)
        self.assertNotIn("Used the real service", [b["label"] for b in item["badges"]])
        self.assertIn("The record gives this goal the badge Used the real service, but its runs do not show a "
                      "recorded real call and a caught wrong reply for the service search, so the badge is not "
                      "shown.", item["notes"])


class BreaksBadgeWords(unittest.TestCase):
    """Item 8: the breaks badge is named for what it shows, and its words say what it does not show."""

    def test_rt4_8_the_breaks_badge_is_caught_factorys_code_changes(self):
        badge = lib._badge("catches_breaks")
        self.assertEqual(badge["label"], "Caught Factory's code changes")
        self.assertIn("It does not show that the check tests what the code does", badge["tip"])
        self.assertIn("a check that compares the code's text could earn it too", badge["tip"])
        self.assertEqual(lib._badge_key("Tests catch breaks"), ("catches_breaks", None),
                         "the engine's older word on the record still maps to the badge")
        words = dict(lib.GOAL_WORDS)
        self.assertNotIn("Tests catch breaks", words)
        self.assertEqual(words["Caught Factory's code changes"], badge["tip"])
        self.assertNotIn("Agents cannot write them", words["Evidence"])
        for text in (badge["label"], badge["tip"], words["Evidence"]):
            self.assertNotRegex(text.lower(), r"\bproven\b|\bproves?\b|\bproof\b|\bbehaviou?r\b")


if __name__ == "__main__":
    unittest.main()
