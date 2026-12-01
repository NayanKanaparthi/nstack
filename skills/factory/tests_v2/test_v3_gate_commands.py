"""Factory v3 phase B: the owner's commands around the contract gate, run for real.

`factory new --from-graph` without contracts, the call limit set at approval and enforced by the real
gateway, `factory contracts review` (text only, another company), the driver's merge guard, and what
`factory conform` / `factory check` count. Real projects, real builds, real commands; the stand-ins are
the scripted agent and reviewer (AI models) and the local upstream server, each named in its file.
"""

import json
import sys
import unittest

from tests_v2 import v3b_support as sup
from tests_v2 import v3_support as v3

REVIEWER = sup.TESTS_DIR / "fakes" / "v3b_reviewer.py"


class Commands(unittest.TestCase):
    def project(self, **kwargs):
        project = sup.Project("fx-v3b-cmd-", **kwargs)
        self.addCleanup(project.close)
        return project

    def test_new_from_graph_refuses_a_plan_without_contracts(self):
        project = self.project(pieces=("price",))
        (project.repo / "plan" / "CONTRACTS.json").unlink()
        done = project.factory("new", "b1", "--title", "No contracts", "--from-graph", "plan/GRAPH.yaml")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Write CONTRACTS.json for every goal; see factory contracts help", done.stderr)
        self.assertFalse(project.build_dir.exists(), "a build was made anyway")

    def test_a_contract_may_not_expect_the_check_to_pass_when_the_code_is_broken(self):
        project = self.project(pieces=("price",))
        data = json.loads((project.repo / "plan" / "CONTRACTS.json").read_text())
        data["contracts"][0]["faults"]["code_break"] = "pass"
        (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data))
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1)
        self.assertIn('"faults.code_break" must be "fail"', done.stderr)

    def test_approval_needs_a_call_limit_for_services_and_the_gateway_stops_there(self):
        upstream = sup.Upstream()
        self.addCleanup(upstream.close)
        project = self.project(pieces=("shout",), upstream_url=upstream.url)
        project.new_build()
        refused = project.approve()
        self.assertEqual(refused.returncode, 2)
        self.assertIn("needs --call-limit N", refused.stderr)
        self.assertEqual(project.kind("contract_approval"), [])
        self.assertEqual(project.approve("--call-limit", "3").returncode, 0)
        self.assertEqual(project.kind("contract_approval")[-1]["call_limit"], 3)
        done = project.drive()
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(upstream.count, 3, "the gateway let more calls through than the owner allowed")
        stop = project.kind("loop_stop", node="P2")[-1]
        self.assertEqual(stop["reason"], "call_limit")
        question = [w for w in project.kind("wait") if w.get("gate") == "P2 stopped"][-1]["question"]
        self.assertIn("reached your limit on real calls", question)
        result = project.kind("goal_result", goal="G2.1")[-1]
        self.assertEqual(result["result"], "couldnt_tell")
        self.assertFalse(project.main_has("shout.py"))

    def test_waive_takes_several_goals_and_needs_no_contract_file(self):
        project = self.project(pieces=("price", "shout"))
        project.new_build()
        (project.repo / "plan" / "CONTRACTS.json").unlink()
        done = project.factory("contracts", "waive", "G1.1", "G2.1", "--reason", "trying the engine only")
        self.assertEqual(done.returncode, 0, done.stderr)
        line = project.kind("contract_approval")[-1]
        self.assertEqual(sorted(line["contracts"]), ["G1.1", "G2.1"])
        self.assertEqual(line["decision"], "waived")
        unknown = project.factory("contracts", "waive", "G9.9", "--reason", "x")
        self.assertEqual(unknown.returncode, 2)

    def review_project(self, same_company=False):
        project = self.project(pieces=("price",))
        cfg = json.loads((project.repo / "factory.json").read_text())
        record = project.tmp / "review-input.json"
        # "review-model": a name the settings check reads as another maker; the company field decides here
        cfg["roles"]["plan-reviewer"] = {"runner": "fixreview", "model": "review-model", "effort": "low"}
        cfg["models"].append({"name": "review-model", "runner": "fixreview",
                              "company": "Fixture Makers" if same_company else "Fixture Reviewers",
                              "level": 1, "free": False, "keeps_data": False})
        cmd = [sys.executable, str(REVIEWER), str(record)]
        cfg["runners"]["fixreview"] = {"cmd": cmd, "text_only_cmd": cmd, "text_only_verified": True,
                                       "retains_data": False}
        (project.repo / "factory.json").write_text(json.dumps(cfg, indent=2))
        v3.let_stand_ins_write(project.state, project.tmp)  # the stand-in reviewer keeps its notes there
        project.new_build()
        return project, record

    def test_review_sends_plain_words_text_only_to_another_company_and_keeps_its_notes(self):
        project, record = self.review_project()
        done = project.factory("contracts", "review")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        seen = json.loads(record.read_text())
        self.assertIn("What is claimed: Members pay ten less", seen["prompt"])
        self.assertIn("Missing negative cases", seen["prompt"])
        self.assertNotIn('"check_cmd"', seen["prompt"], "the raw contract file was sent, not plain words")
        self.assertNotIn(str(project.repo), seen["cwd"])
        self.assertEqual(seen["files_here"], [], "the reviewer could see files")
        notes = project.build_dir / "contracts-review" / "review-1.md"
        self.assertIn("Verdict: needs changes", notes.read_text())
        calls = [l for l in project.kind("agent_call") if l.get("call") == "contracts.plan-reviewer.1"]
        self.assertTrue(calls and calls[0]["actor"] == "plan-reviewer" and calls[0].get("text_only") is True, calls)
        conform = json.loads(project.factory("conform", "--json").stdout)
        self.assertNotIn("contracts.plan-reviewer.1", " ".join(conform["unplanned"]))
        self.assertGreaterEqual(conform["counts"]["matched"], 1)

    def test_review_refuses_a_reviewer_from_the_makers_company(self):
        project, record = self.review_project(same_company=True)
        done = project.factory("contracts", "review")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("another company than the maker", done.stderr)
        self.assertFalse(record.exists())

    def test_the_driver_never_merges_an_approval_without_passing_contract_results(self):
        """An approved verdict on the record with no contract result (for example written by an older
        engine) is not merged: the driver sends it back, and the piece merges only after its gate passes."""
        project = self.project(pieces=("price",), rounds=3)
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        import factorylib as lib
        lib.append(project.build_dir, {"kind": "verdict", "node": "P1", "round": 1, "verdict": "approved",
                                       "judged_by": "checker", "rubric_pass": ["G1.1"], "rubric_fail": [],
                                       "content_hash": "0" * 64, "start": lib.now()})
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = project.lines()
        kinds = [(l.get("kind"), l.get("node"), l.get("verdict"), tuple(l.get("rubric_fail") or ()), l.get("result"))
                 for l in lines]
        proof = [i for i, k in enumerate(kinds) if k[0] == "verdict" and k[3] == ("PROOF",)]
        merges = [i for i, k in enumerate(kinds) if k[0] == "merge"]
        passed = [i for i, k in enumerate(kinds) if k[0] == "goal_result" and k[4] == "passed"]
        self.assertEqual(len(proof), 1, kinds)
        self.assertEqual(len(merges), 1, kinds)
        self.assertTrue(proof[0] < passed[0] < merges[0], kinds)
        self.assertIn("no contract result on the record for G1.1", lines[proof[0]]["sent_back"][0])

    def test_the_test_writer_is_shown_each_goals_contract(self):
        """The tests are written against the approved contract, not only the plain goal words."""
        project = self.project(pieces=("price",))
        cfg = json.loads((project.repo / "factory.json").read_text())
        cfg["roles"]["test-writer"] = {"runner": "fixture", "model": "writer-model", "effort": "low"}
        cfg["models"].append({"name": "writer-model", "runner": "fixture", "company": "Fixture Writers",
                              "level": 1, "free": False, "keeps_data": False})
        (project.repo / "factory.json").write_text(json.dumps(cfg, indent=2))
        graph = (project.repo / "plan" / "GRAPH.yaml").read_text()
        (project.repo / "plan" / "GRAPH.yaml").write_text(graph + "    tests_by: test-writer\n")
        sup.git(project.repo, "commit", "-qam", "a test writer")
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        prompts = [e["prompt"] for e in project.events() if "Write the tests for these criteria first" in e["prompt"]]
        self.assertEqual(len(prompts), 1, project.events())
        self.assertIn("Contract (Factory runs this check itself and breaks the code on purpose", prompts[0])
        self.assertIn("Must see: Fifty for a member gives forty; Five for a member gives zero.", prompts[0])
        self.assertIn("Judged by: Exact prices compared with the rule", prompts[0])
        self.assertIn("$FACTORY_RESULTS", prompts[0])

    def test_conform_and_check_count_contract_runs_and_flag_a_merge_without_proof(self):
        project = self.project(pieces=("price",))
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        self.assertEqual(project.drive().returncode, 0)
        conform = project.factory("conform", "--json")
        data = json.loads(conform.stdout)
        runs = project.kind("contract_run")
        self.assertEqual(data["contracts"]["runs"], len(runs))
        self.assertEqual(data["contracts"]["runs_by_what"]["normal"], 2)
        self.assertEqual(data["contracts"]["goal_results"], {"passed": 1, "failed": 0, "couldnt_tell": 0,
                                                              "not_checked": 0})
        self.assertNotIn("contract_run", json.dumps(data["unplanned"]))
        text = project.factory("check")
        self.assertIn("Contract runs by Factory: %d" % len(runs), text.stdout)
        import factorylib as lib
        lib.append(project.build_dir, {"kind": "merge", "node": "P9", "commit": "f" * 40, "paths": [],
                                       "start": lib.now()})
        flagged = project.factory("conform", "--json")
        self.assertEqual(flagged.returncode, 1)
        self.assertIn("P9 was merged with no contract result on the record",
                      json.loads(flagged.stdout)["contracts"]["merged_without_proof"])
        checked = project.factory("check")
        self.assertIn("Merged without proof: P9 was merged with no contract result", checked.stdout)
        self.assertEqual(checked.returncode, 1)


if __name__ == "__main__":
    unittest.main()
