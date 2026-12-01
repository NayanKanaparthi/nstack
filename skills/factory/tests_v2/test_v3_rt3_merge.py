"""Red team 3, items 3, 4, 5 and 14: a piece merges exactly what was tested, and nothing else.

Real git projects in /tmp (tests_v2/v3b_support.py), real builds, the real owner commands, the real
contract gate, the real driver and its merge. Where the driver's own loop gives no moment between an
approval and its merge, tests_v2/v3_engine_probe.py takes the same real steps one at a time in its own
process (it decides only WHEN each real step runs). The only stand-in is the scripted agent playing the
AI models (tests_v2/fakes/v3b_agent.py).
"""

import json
import subprocess
import unittest

from tests_v2 import v3b_support as sup

import factorylib as lib  # noqa: E402  (v3b_support put the kit's scripts on the path)
import contracts  # noqa: E402

PROBE = sup.TESTS_DIR / "v3_engine_probe.py"
PRICE_BUGGY = sup.PRICE_GOOD.replace("price = price - 10", "price = price - 20")


def probe(project, **steps):
    steps.setdefault("build", "gate/b1")
    path = project.tmp / "probe.json"
    path.write_text(json.dumps(steps))
    done = subprocess.run([sup.PYTHON, str(PROBE), str(path)], cwd=str(project.repo), env=project.env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        raise AssertionError("the engine probe failed: %s%s" % (done.stdout, done.stderr))
    return json.loads(done.stdout.strip().splitlines()[-1])


def entries(repo, treeish, paths):
    """{path: (mode, type, object)} for the paths in a commit or tree (missing paths are left out)."""
    done = sup.git(repo, "ls-tree", "-r", "--full-tree", treeish, "--", *paths)
    out = {}
    for line in done.stdout.splitlines():
        meta, name = line.split("\t", 1)
        mode, kind, obj = meta.split()
        out[name] = (mode, kind, obj)
    return out


class Base(unittest.TestCase):
    def project(self, **kwargs):
        project = sup.Project("fx-rt3m-", **kwargs)
        self.addCleanup(project.close)
        return project


class MergesWhatWasTested(Base):
    """Item 3: immediately before merging, the files are hashed again and must be the approved ones."""

    def test_an_edit_after_the_contract_runs_is_never_merged(self):
        project = self.project(pieces=("price",))
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, gate=True, tamper={"price.py": PRICE_BUGGY})
        self.assertTrue(out["gate"]["ok"], out["gate"])
        self.assertEqual(out["merged"], [], "a file changed after its contract runs was merged")
        self.assertFalse(project.main_has("price.py"))
        refused = out["verdicts"][-1]
        self.assertEqual(refused["verdict"], "rejected")
        self.assertIn("PROOF", refused["rubric_fail"])
        self.assertIn("changed after", " ".join(refused["sent_back"]))

    def test_the_tested_files_merge_and_main_holds_exactly_the_tested_tree(self):
        project = self.project(pieces=("price",))
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, gate=True)
        self.assertTrue(out["gate"]["ok"], out["gate"])
        self.assertEqual(len(out["merged"]), 1, out)
        self.assertEqual(out["tests"][-1]["exit_code"], 0)
        result = project.kind("goal_result", goal="G1.1")[-1]
        self.assertTrue(result.get("tested_tree"), "the goal result does not name the tree that was tested")
        paths = ["price.py", "checks/test_price.py"]
        self.assertEqual(entries(project.repo, "HEAD", paths), entries(project.repo, result["tested_tree"], paths))
        self.assertEqual(out["merged"][0].get("content_hash"), out["content_hash"])


class DeletionsAndLinks(Base):
    """Item 4: deletions and links reach the project as tested, through the real driver."""

    def test_a_tested_deletion_and_a_link_are_merged_as_tested(self):
        project = self.project(pieces=("price",))
        graph = (project.repo / "plan" / "GRAPH.yaml").read_text()
        (project.repo / "plan" / "GRAPH.yaml").write_text(
            graph.replace("owns_files: [price.py]", "owns_files: [price.py, legacy.py, link.py]"))
        (project.repo / "legacy.py").write_text("OLD_RATE = 10\n")
        sup.git(project.repo, "add", "-A")
        sup.git(project.repo, "commit", "-q", "-m", "an old file the piece removes")
        (project.fixture / "delete-Price").write_text("legacy.py\n")
        (project.fixture / "links-Price.json").write_text(json.dumps({"link.py": "price.py"}))
        project.new_build()
        waived = project.factory("contracts", "waive", "G1.1", "--reason", "trying the merge only")
        self.assertEqual(waived.returncode, 0, waived.stderr)
        done = project.drive()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(project.kind("merge", node="P1"))
        self.assertFalse(project.main_has("legacy.py"), "the tested deletion did not reach the project")
        link = entries(project.repo, "HEAD", ["link.py"])
        self.assertEqual(link.get("link.py", ("?",))[0], "120000", "the link was merged as a copied file")
        target = sup.git(project.repo, "cat-file", "-p", link["link.py"][2]).stdout
        self.assertEqual(target, "price.py")
        result = project.kind("goal_result", goal="G1.1")[-1]
        paths = ["price.py", "link.py", "legacy.py", "checks/test_price.py"]
        self.assertTrue(result.get("tested_tree"))
        self.assertEqual(entries(project.repo, "HEAD", paths), entries(project.repo, result["tested_tree"], paths))


class FailClosed(Base):
    """Item 5: the merge guard fails closed on missing hashes, old contracts and old waivers."""

    def setUp(self):
        self.p = self.project(pieces=("price",))
        self.p.new_build()
        self.assertEqual(self.p.approve().returncode, 0)
        self.digest = contracts.contract_hash(sup.price_contract())

    def result(self, **fields):
        # the tree the piece's untouched copy holds: a result must name the tree it tested (red team 4)
        tree = sup.git(self.p.repo, "rev-parse", "HEAD^{tree}").stdout.strip()
        line = {"kind": "goal_result", "goal": "G1.1", "piece": "P1", "node": "P1", "result": "passed",
                "badges": [], "counts": {}, "content_hash": "a" * 64, "contract_sha256": self.digest,
                "tested_tree": tree, "start": lib.now()}
        line.update(fields)
        for key in [k for k, v in line.items() if v is None]:
            line.pop(key)
        lib.append(self.p.build_dir, line)

    def guard(self, approve_hash="a" * 64):
        return probe(self.p, action="guard", approve_hash=approve_hash)["guard"]

    def test_a_current_passing_result_lets_the_piece_merge(self):
        self.result()
        self.assertIsNone(self.guard())

    def test_no_content_hash_on_the_approval_blocks(self):
        self.result()
        self.assertTrue(self.guard(approve_hash=None))

    def test_no_content_hash_on_the_result_blocks(self):
        self.result(content_hash=None)
        self.assertTrue(self.guard())

    def test_no_contract_hash_on_the_result_blocks(self):
        self.result(contract_sha256=None)
        self.assertTrue(self.guard())

    def test_a_result_for_an_older_contract_blocks_after_the_owner_approves_a_new_one(self):
        self.result()
        data = json.loads((self.p.repo / "plan" / "CONTRACTS.json").read_text())
        data["contracts"][0]["judge"]["repeats"] = 3
        (self.p.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data))
        self.assertEqual(self.p.approve().returncode, 0)
        problem = self.guard()
        self.assertTrue(problem)
        self.assertIn("contract", problem)

    def test_a_result_blocks_while_the_contract_is_changed_and_not_approved_again(self):
        self.result()
        data = json.loads((self.p.repo / "plan" / "CONTRACTS.json").read_text())
        data["contracts"][0]["judge"]["repeats"] = 3
        (self.p.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data))
        self.assertTrue(self.guard())

    def test_a_waiver_result_stops_counting_once_the_owner_approves_the_goal_instead(self):
        waived = self.p.factory("contracts", "waive", "G1.1", "--reason", "no account yet")
        self.assertEqual(waived.returncode, 0, waived.stderr)
        self.result(result="not_checked", contract_sha256=None, waiver="no account yet")
        self.assertIsNone(self.guard())
        self.assertEqual(self.p.approve().returncode, 0)
        problem = self.guard()
        self.assertTrue(problem, "an old waiver result still counted after the owner approved the goal")


class MergeAudit(Base):
    """Item 14: the merge audit knows every goal of the piece from the plan."""

    def test_a_merge_with_one_goal_proved_and_one_without_a_result_is_reported(self):
        project = self.project(pieces=("price",))
        graph = (project.repo / "plan" / "GRAPH.yaml").read_text()
        (project.repo / "plan" / "GRAPH.yaml").write_text(graph.replace("criteria: [G1.1]", "criteria: [G1.1, G1.2]"))
        goals = (project.repo / "plan" / "GOALS.md").read_text()
        (project.repo / "plan" / "GOALS.md").write_text(
            goals + "| G1.2 | Members see the saving. | `checks/test_price.py` |\n")
        data = json.loads((project.repo / "plan" / "CONTRACTS.json").read_text())
        second = dict(sup.price_contract(), goal="G1.2")
        data["contracts"].append(second)
        (project.repo / "plan" / "CONTRACTS.json").write_text(json.dumps(data, indent=2))
        sup.git(project.repo, "add", "-A")
        sup.git(project.repo, "commit", "-q", "-m", "two goals")
        project.new_build()
        lib.append(project.build_dir, {"kind": "goal_result", "goal": "G1.1", "piece": "P1", "node": "P1",
                                       "result": "passed", "content_hash": "b" * 64, "start": lib.now()})
        lib.append(project.build_dir, {"kind": "merge", "node": "P1", "commit": "c" * 40, "paths": ["price.py"],
                                       "content_hash": "b" * 64, "start": lib.now()})
        done = project.factory("conform", "--json")
        found = json.loads(done.stdout)["contracts"]["merged_without_proof"]
        self.assertTrue(any("G1.2" in item for item in found), found)
        check = project.factory("check", "--json")
        self.assertTrue(any("G1.2" in item for item in json.loads(check.stdout)["unproven"]), check.stdout)


if __name__ == "__main__":
    unittest.main()
