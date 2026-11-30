"""Factory v3 A1: the acceptance contract file and `factory contracts check|show|approve|waive`.

Every test runs the real `factory.py` command in a real git project with a real plan folder and a real
build record. No stand-ins.
"""

import copy
import json
import unittest
from pathlib import Path

from tests_v2 import v3_support as sup


class ContractsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = sup.temp_root("fx-a1-contracts-")
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state"
        self.good = sup.contracts_file(sup.contract("G1.1"), self.second())
        self.repo, _commit = sup.make_repo(self.tmp, plan=self.good)
        self.build = sup.make_build(self.state, self.repo)
        self.env = sup.base_env(self.state)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def second():
        item = sup.contract("G1.2")
        item["claim"] = "Adding the same fresh item twice answers with a count of two."
        item["expect"] = {"must": ["The second reply shows a count of two"], "must_not": []}
        return item

    def write_plan(self, value):
        (self.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(value, indent=2) + "\n")

    def run_factory(self, *args, env=None):
        return sup.factory(self.repo, env or self.env, "contracts", *args)

    def refused(self, value, *needles):
        self.write_plan(value)
        result = self.run_factory("check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for needle in needles:
            self.assertIn(needle, result.stderr)
        return result.stderr


class Check(ContractsCase):
    def test_a_whole_contract_file_passes_the_check(self):
        result = self.run_factory("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 contracts", result.stdout)

    def test_missing_field_is_named(self):
        broken = copy.deepcopy(self.good)
        del broken["contracts"][0]["faults"]
        self.refused(broken, "G1.1", "faults")

    def test_judging_that_only_says_returns_200_is_refused(self):
        """Red team: health-only judging. 'Returns 200' alone can never satisfy a goal."""
        weak = copy.deepcopy(self.good)
        weak["contracts"][0]["judge"]["how"] = "Returns 200"
        text = self.refused(weak, "G1.1", "judge.how")
        self.assertIn("only says", text)

    def test_every_weak_judging_phrase_is_refused(self):
        for phrase in ("The API responds with HTTP 200 OK and the body is not empty",
                       "No errors in the console", "The page loads", "Health check passes",
                       "The command exits 0", "It works", "A connection to the model is made",
                       "Status code is 201", "Does not crash and returns valid JSON"):
            weak = copy.deepcopy(self.good)
            weak["contracts"][0]["judge"]["how"] = phrase
            self.refused(weak, "G1.1", "judge.how")

    def test_expectations_that_only_say_no_error_are_refused(self):
        weak = copy.deepcopy(self.good)
        weak["contracts"][0]["expect"]["must"] = ["No error", "Returns 200"]
        self.refused(weak, "G1.1", "expect.must")

    def test_a_weak_phrase_next_to_a_real_one_is_allowed(self):
        fine = copy.deepcopy(self.good)
        fine["contracts"][0]["expect"]["must"] = ["Returns 201", "The reply names the fresh item with a count of one"]
        fine["contracts"][0]["judge"]["how"] = "Status 201 and the exact fresh name in the reply body."
        self.write_plan(fine)
        result = self.run_factory("check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bad_kinds_fault_values_and_unrelated_fault(self):
        bad = copy.deepcopy(self.good)
        bad["contracts"][0]["subject"]["kind"] = "spaceship"
        self.refused(bad, "subject.kind")
        bad = copy.deepcopy(self.good)
        bad["contracts"][0]["faults"]["unrelated"] = "fail"
        self.refused(bad, "faults.unrelated")
        bad = copy.deepcopy(self.good)
        bad["contracts"][0]["faults"]["wrong_reply"] = "maybe"
        self.refused(bad, "faults.wrong_reply")
        bad = copy.deepcopy(self.good)
        bad["contracts"][0]["faults"].pop("faults_note")
        self.refused(bad, "faults_note")
        bad = copy.deepcopy(self.good)
        bad["contracts"][0]["kind_of_review"] = "vibes"
        self.refused(bad, "kind_of_review")

    def test_every_plan_goal_needs_a_contract_and_no_stray_goals(self):
        missing = sup.contracts_file(sup.contract("G1.1"))
        self.refused(missing, "G1.2", "no contract")
        stray = sup.contracts_file(sup.contract("G1.1"), self.second(), sup.contract("G9.9"))
        self.refused(stray, "G9.9")

    def test_a_start_command_needs_a_local_readiness_check(self):
        bad = copy.deepcopy(self.good)
        del bad["contracts"][0]["subject"]["ready"]
        self.refused(bad, "subject.ready")
        bad = copy.deepcopy(self.good)
        bad["contracts"][0]["subject"]["ready"]["url"] = "https://example.com/health"
        self.refused(bad, "subject.ready.url")

    def test_confirm_command_needs_its_expected_output(self):
        bad = copy.deepcopy(self.good)
        del bad["contracts"][0]["evidence"]["confirm_expect"]
        self.refused(bad, "evidence.confirm_expect")

    def test_unreadable_file_is_refused_plainly(self):
        (self.repo / "plan" / "CONTRACTS.json").write_text("{not json")
        result = self.run_factory("check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("CONTRACTS.json", result.stderr)


class ShowApproveWaive(ContractsCase):
    def test_show_prints_a_plain_block_per_goal_with_its_approval_state(self):
        result = self.run_factory("show")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("G1.1", result.stdout)
        self.assertIn("G1.2", result.stdout)
        self.assertIn("Adding a fresh item to an empty list", result.stdout)
        self.assertIn("Not approved yet", result.stdout)
        self.assertNotIn('"check_cmd"', result.stdout)

    def test_approve_writes_a_sealed_line_with_each_contract_hash(self):
        result = self.run_factory("approve", "--by", "owner", "--note", "read and agreed")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [line for line in sup.record_lines(self.build) if line.get("kind") == "contract_approval"]
        self.assertEqual(len(lines), 1)
        import contracts
        hashes = lines[0]["contracts"]
        self.assertEqual(hashes["G1.1"], contracts.contract_hash(self.good["contracts"][0]))
        self.assertEqual(hashes["G1.2"], contracts.contract_hash(self.good["contracts"][1]))
        self.assertEqual(lines[0]["by"], "owner")
        self.assertTrue(lines[0].get("seal"))
        state = contracts.approval_state(self.build, self.good["contracts"])
        self.assertEqual(state["G1.1"]["state"], "approved")
        shown = self.run_factory("show")
        self.assertIn("Approved by the owner", shown.stdout)

    def test_approve_only_by_the_owner_and_never_from_an_agent(self):
        refused = self.run_factory("approve", "--by", "maker", "--note", "looks fine")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("owner", refused.stderr)
        agent_env = dict(self.env, FACTORY_STARTED_BY="drive")
        refused = self.run_factory("approve", "--by", "owner", "--note", "ok", env=agent_env)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("agent", refused.stderr)
        self.assertEqual([l for l in sup.record_lines(self.build) if l.get("kind") == "contract_approval"], [])

    def test_approve_refuses_contracts_that_fail_the_check(self):
        weak = copy.deepcopy(self.good)
        weak["contracts"][0]["judge"]["how"] = "returns 200"
        self.write_plan(weak)
        refused = self.run_factory("approve", "--by", "owner", "--note", "ok")
        self.assertEqual(refused.returncode, 1)
        self.assertEqual([l for l in sup.record_lines(self.build) if l.get("kind") == "contract_approval"], [])

    def test_a_changed_contract_after_approval_is_no_longer_approved(self):
        """Red team: redefine the goal after approval. A changed contract needs a new yes."""
        import contracts
        self.assertEqual(self.run_factory("approve", "--by", "owner", "--note", "ok").returncode, 0)
        changed = copy.deepcopy(self.good)
        changed["contracts"][0]["expect"]["must"] = ["The reply names the fresh item"]
        self.write_plan(changed)
        state = contracts.approval_state(self.build, changed["contracts"])
        self.assertEqual(state["G1.1"]["state"], "changed")
        self.assertEqual(state["G1.2"]["state"], "approved")
        shown = self.run_factory("show")
        self.assertIn("Changed after approval", shown.stdout)
        again = self.run_factory("approve", "G1.1", "--by", "owner", "--note", "new wording is right")
        self.assertEqual(again.returncode, 0, again.stderr)
        state = contracts.approval_state(self.build, changed["contracts"])
        self.assertEqual(state["G1.1"]["state"], "approved")

    def test_a_hand_typed_approval_line_does_not_count(self):
        """Red team: forge an approval in the record. Only sealed lines written by the kit count."""
        import contracts
        forged = sup.factory(self.repo, self.env, "log", "event", "--kind", "contract_approval", "--actor", "owner")
        self.assertNotEqual(forged.returncode, 0)
        self.assertEqual(self.run_factory("approve", "G1.2", "--by", "owner", "--note", "ok").returncode, 0)
        line = {"v": 1, "span_id": "s900", "ts": "2026-11-30T12:00:00Z", "project": "toy", "feature": "b1",
                "kind": "contract_approval", "by": "owner", "decision": "approved",
                "contracts": {"G1.1": contracts.contract_hash(self.good["contracts"][0])}}
        with open(str(self.build / "trace.jsonl"), "a") as stream:
            stream.write(json.dumps(line) + "\n")
        state = contracts.approval_state(self.build, self.good["contracts"])
        self.assertEqual(state["G1.1"]["state"], "not_approved")

    def test_waive_needs_a_reason_and_marks_the_goal_not_checked_for_real(self):
        import contracts
        refused = self.run_factory("waive", "G1.2")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("reason", refused.stderr)
        done = self.run_factory("waive", "G1.2", "--reason", "No test account for payments yet.")
        self.assertEqual(done.returncode, 0, done.stderr)
        state = contracts.approval_state(self.build, self.good["contracts"])
        self.assertEqual(state["G1.2"]["state"], "waived")
        self.assertEqual(state["G1.2"]["reason"], "No test account for payments yet.")
        shown = self.run_factory("show")
        self.assertIn("Not checked for real", shown.stdout)
        agent = self.run_factory("waive", "G1.1", "--reason", "x", env=dict(self.env, FACTORY_STARTED_BY="drive"))
        self.assertEqual(agent.returncode, 2)

    def test_help_prints_usage_and_runs_nothing(self):
        before = (self.build / "trace.jsonl").read_text()
        result = sup.factory(self.repo, self.env, "contracts", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("usage: factory contracts"))
        self.assertEqual((self.build / "trace.jsonl").read_text(), before)

    def test_status_and_check_still_read_a_build_with_contract_lines(self):
        self.assertEqual(self.run_factory("approve", "--by", "owner", "--note", "ok").returncode, 0)
        status = sup.factory(self.repo, self.env, "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        check = sup.factory(self.repo, self.env, "check")
        self.assertNotIn("contract_approval", check.stdout + check.stderr)
        self.assertNotIn("changed", " ".join(__import__("factorylib").record_findings(self.build)))


if __name__ == "__main__":
    unittest.main()
