"""Red team 4, engine findings 1, 2, 3, 4 and 8, and the old item 5 hardening.

Real git projects in /tmp (tests_v2/v3b_support.py), real builds, the real owner commands, the real driver,
the real contract gate and clean runner, the real install, piece check, merge and fast tests. Where the
driver's own loop gives no moment between two steps, tests_v2/v3_engine_probe.py takes the same real steps
one at a time in its own process (it decides only WHEN each real step runs). The only stand-in is the
scripted agent playing the AI models (tests_v2/fakes/v3b_agent.py), and for item 2 the hand-typed record
lines a dishonest agent could write, which is exactly the attack under test.
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3b_support as sup
from tests_v2 import v3_support as v3
from tests_v2.test_v3_hand_lock import HandLockCase
from tests_v2.test_v3_rt3_merge import probe

import contracts  # noqa: E402  (v3b_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import mutate  # noqa: E402

SECRET = "rt4-secret-value-%s" % os.getpid()

ENV_DUMP = r'''"""Writes the environment this command got (names and values) as JSON to argv[1], or prints it."""
import json
import os
import sys
data = json.dumps(dict(os.environ), sort_keys=True)
if len(sys.argv) > 1:
    with open(sys.argv[1], "w") as out:
        out.write(data)
else:
    print("ENV=" + data)
'''

INSTALL_WRITES = r'''"""A project install script that also writes the files named on its command line."""
import sys
for name in sys.argv[1:]:
    with open(name, "a") as out:
        out.write("# written by the install\n")
'''

INSTALL_DEPS = r'''"""A project install script that adds dependency output git does not track (node_modules/ is not
ignored; it is a default dependency output folder, red team 6, C2)."""
import os
os.makedirs("node_modules", exist_ok=True)
with open(os.path.join("node_modules", "lib.txt"), "w") as out:
    out.write("an installed package\n")
'''

SOURCE_CHECK = r'''"""A check that never calls the code: it compares price.py, comments and blank lines taken out, with a
saved copy. It fails on every change to the code and passes on a comment-only change (red team 4, item 8)."""
import os
import sys


def normal(text):
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].rstrip()
        if line.strip():
            out.append(line)
    return out


root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
same = normal(open(os.path.join(root, "price.py")).read()) == normal(open(os.path.join(root, "checks", "expected_price.txt")).read())
print("test_G1_1_price_source_is_the_expected_source ... " + ("ok" if same else "FAIL"))
target = os.environ.get("FACTORY_RESULTS")
if target:
    inner = "" if same else '<failure message="the source differs" type="AssertionError">the source differs</failure>'
    with open(target, "w") as out:
        out.write('<testsuite name="s" tests="1" failures="%d"><testcase classname="checks.source" '
                  'name="test_G1_1_price_source_is_the_expected_source">%s</testcase></testsuite>' % (0 if same else 1, inner))
sys.exit(0 if same else 1)
'''


def tree_entries(repo, treeish):
    """{path: (mode, object)} for every file of a commit or tree."""
    out = {}
    for line in sup.git(repo, "ls-tree", "-r", "--full-tree", treeish).stdout.splitlines():
        meta, name = line.split("\t", 1)
        mode, _kind, obj = meta.split()
        out[name] = (mode, obj)
    return out


class Base(unittest.TestCase):
    def project(self, **kwargs):
        project = sup.Project("fx-rt4-", **kwargs)
        self.addCleanup(project.close)
        return project

    @staticmethod
    def settings(project, **values):
        path = project.repo / "factory.json"
        cfg = json.loads(path.read_text())
        cfg.update(values)
        path.write_text(json.dumps(cfg, indent=2) + "\n")

    @staticmethod
    def commit(project, files=None, message="fixture change"):
        for relative, text in (files or {}).items():
            target = project.repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        sup.git(project.repo, "add", "-A")
        sup.git(project.repo, "commit", "-q", "-m", message)


# ---------------------------------------------------------------------------
# New finding 1: an install may only make untracked dependency output
# ---------------------------------------------------------------------------

class InstallOnlyMakesDependencyOutput(Base):
    def install_project(self, args):
        project = self.project(pieces=("price",))
        self.settings(project, install_cmd="python3 tools/install.py %s" % args)
        self.commit(project, {"tools/install.py": INSTALL_WRITES, "notes.txt": "the project's notes\n"})
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project

    def test_an_install_that_writes_an_owned_file_stops_the_piece_with_a_plain_reason(self):
        project = self.install_project("price.py")
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, prepare=True, action="none")
        stop = out.get("prepare")
        self.assertTrue(stop, "an install that changed the piece's own file was accepted")
        self.assertEqual(stop["reason"], "install_changed_files")
        self.assertIn("price.py", stop["why"])
        self.assertIn("install step changed the project's own files", stop["question"])
        installs = project.kind("command", step="install")
        self.assertEqual(installs[-1]["status"], "failed")

    def test_an_install_that_changes_a_tracked_file_stops_the_piece(self):
        project = self.install_project("notes.txt")
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, prepare=True, action="none")
        stop = out.get("prepare")
        self.assertTrue(stop, "an install that changed a tracked file was accepted")
        self.assertEqual(stop["reason"], "install_changed_files")
        self.assertIn("notes.txt", stop["why"])

    def test_an_install_that_changes_a_check_file_stops_the_piece(self):
        project = self.install_project("checks/run.py")
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, prepare=True, action="none")
        self.assertTrue(out.get("prepare"), "an install that changed the check runner was accepted")
        self.assertIn("checks/run.py", out["prepare"]["why"])

    def test_install_output_is_neither_tested_nor_merged_so_main_is_exactly_the_tested_tree(self):
        project = self.project(pieces=("price",))
        self.settings(project, install_cmd="python3 tools/install.py")
        self.commit(project, {"tools/install.py": INSTALL_DEPS})
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, prepare=True, gate=True)
        self.assertIsNone(out.get("prepare"), out)
        self.assertTrue(out["gate"]["ok"], out["gate"])
        self.assertEqual(len(out["merged"]), 1, out)
        result = project.kind("goal_result", goal="G1.1")[-1]
        tested = tree_entries(project.repo, result["tested_tree"])
        self.assertNotIn("node_modules/lib.txt", tested, "the install output was taken as the piece's work")
        self.assertEqual(tree_entries(project.repo, "HEAD"), tested,
                         "main after the merge is not exactly the tree the contract runs tested")

    def test_a_tested_file_left_out_of_the_merge_stops_the_merge(self):
        project = self.project(pieces=("price",))
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, gate=True, drop_paths=["price.py"])
        self.assertTrue(out["gate"]["ok"], out["gate"])
        self.assertEqual(out["merged"], [], "a merge that left out a tested file went ahead")
        self.assertFalse(project.main_has("price.py"))
        refused = out["verdicts"][-1]
        self.assertIn("PROOF", refused["rubric_fail"])
        self.assertIn("would not be merged", " ".join(refused["sent_back"]))


# ---------------------------------------------------------------------------
# Old item 5 hardening: a result without the tree it tested never lets a merge through
# ---------------------------------------------------------------------------

class TestedTreeIsRequired(Base):
    def test_a_passing_result_that_names_no_tested_tree_blocks_the_merge(self):
        project = self.project(pieces=("price",))
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        digest = contracts.contract_hash(sup.price_contract())
        line = {"kind": "goal_result", "goal": "G1.1", "piece": "P1", "node": "P1", "result": "passed",
                "badges": [], "counts": {}, "content_hash": "a" * 64, "contract_sha256": digest,
                "start": lib.now()}
        lib.append(project.build_dir, line)
        problem = probe(project, action="guard", approve_hash="a" * 64)["guard"]
        self.assertTrue(problem, "a result with no tested tree let the merge through")
        self.assertIn("tested", problem)
        line["tested_tree"] = sup.git(project.repo, "rev-parse", "HEAD^{tree}").stdout.strip()
        lib.append(project.build_dir, line)
        self.assertIsNone(probe(project, action="guard", approve_hash="a" * 64)["guard"],
                          "control: the same result naming the tree the copy holds lets it merge")


# ---------------------------------------------------------------------------
# New finding 2: a lock change rests on sealed record lines only
# ---------------------------------------------------------------------------

class LockChangeUsesSealedLinesOnly(HandLockCase):
    change = ("lock", "change", "tests/test_price.py", "--node", "N1", "--reason", "the price rounds to cents")

    def hand_typed(self, *lines):
        with open(str(self.build / "trace.jsonl"), "a") as out:
            for line in lines:
                out.write(json.dumps(line) + "\n")

    def test_hand_typed_planner_and_test_writer_lines_cannot_authorize_a_lock_change(self):
        self.lock_both()
        self.edit_one_byte()
        stamp = lib.now()
        self.hand_typed(
            {"kind": "agent_call", "actor": "planner", "call": "N1.planner.7", "node": "N1",
             "span_id": "fake-planner", "status": "done", "start": stamp, "end": stamp},
            {"kind": "agent_call", "actor": "test-writer", "call": "N1.test-writer.8", "node": "N1",
             "span_id": "fake-writer", "status": "done", "start": stamp, "end": stamp})
        result = self.factory(*self.change, "--ruling", "N1.planner.7", "--writer-call", "N1.test-writer.8")
        self.refused(result, "typed by hand", "Nothing was written")
        changes = [l for l in self.records() if l.get("kind") == "hand_lock" and l.get("action") == "change"]
        self.assertEqual(changes, [], "a lock change was written on hand-typed authority")

    def test_any_tampering_before_the_change_refuses_it_even_with_sealed_calls(self):
        self.lock_both()
        self.edit_one_byte()
        self.call("planner", "N1.planner.1", "N1")
        self.call("test-writer", "N1.test-writer.2", "N1")
        self.hand_typed({"kind": "note", "actor": "kit", "text": "typed by an agent", "start": lib.now()})
        result = self.factory(*self.change, "--ruling", "N1.planner.1", "--writer-call", "N1.test-writer.2")
        self.refused(result, "typed by hand")
        self.assertFalse([l for l in self.records() if l.get("action") == "change"])

    def test_control_sealed_calls_on_an_intact_record_change_the_lock(self):
        self.lock_both()
        self.edit_one_byte()
        self.call("planner", "N1.planner.1", "N1")
        self.call("test-writer", "N1.test-writer.2", "N1")
        self.ok(*self.change, "--ruling", "N1.planner.1", "--writer-call", "N1.test-writer.2")


# ---------------------------------------------------------------------------
# New finding 3: a check that does not run a project file directly names the files it runs
# ---------------------------------------------------------------------------

def module_check_contract(check_files=None, check_dir=None):
    contract = sup.price_contract()
    contract["action"]["check_cmd"] = "python3 -m checks.run test_price"
    if check_files is not None:
        contract["action"]["check_files"] = check_files
    contract["action"].pop("check_dir", None)
    if check_dir is not None:  # red team 6, H2: an indirect check needs its whole folder
        contract["action"]["check_dir"] = check_dir
    return {"version": 1, "contracts": [contract]}


class IndirectChecksNameTheirFiles(Base):
    def test_contracts_check_refuses_an_indirect_check_without_check_files(self):
        project = self.project(pieces=("price",), contracts=module_check_contract())
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("action.check_files", done.stderr)
        self.assertIn("python3 -m checks.run test_price", done.stderr)

    def test_contracts_check_refuses_check_files_that_a_piece_owns(self):
        project = self.project(pieces=("price",), contracts=module_check_contract(["checks/run.py", "price.py"]))
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("price.py", done.stderr)
        self.assertIn("owned by P1", done.stderr)

    def test_a_confirm_command_that_runs_a_module_needs_confirm_files(self):
        data = module_check_contract(["checks/run.py", "checks/test_price.py"])
        data["contracts"][0]["evidence"] = {"confirm_cmd": "python3 -m checks.confirm", "confirm_expect": "ok"}
        project = self.project(pieces=("price",), contracts=data)
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("evidence.confirm_files", done.stderr)

    def test_the_named_check_files_are_locked_and_a_builder_that_changes_one_stops_the_piece(self):
        project = self.project(pieces=("price",),
                               contracts=module_check_contract(["checks/run.py", "checks/test_price.py"], "checks"))
        cheat = project.fixture / "maker" / "Price" / "checks"
        cheat.mkdir()
        (cheat / "run.py").write_text("import sys\nprint('all good')\nsys.exit(0)\n")
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        locks = [l["path"] for l in project.kind("test_lock", node="P1")]
        self.assertIn("checks/run.py", locks, "the file the module check runs was not locked")
        stops = project.kind("loop_stop", node="P1")
        self.assertTrue(stops and stops[-1]["reason"] == "locked_test_changed", stops)
        self.assertEqual(project.kind("contract_run"), [], "the contract ran with a changed check runner")
        self.assertFalse(project.main_has("price.py"))

    def test_the_contracts_template_names_the_files_its_checks_run(self):
        data = json.loads((sup.KIT_DIR / "templates" / "CONTRACTS.json").read_text())
        for item in data["contracts"]:
            self.assertEqual(contracts.check_one(item), [], item["goal"])
            self.assertEqual(contracts.lock_problems(item), [], item["goal"])


# ---------------------------------------------------------------------------
# New finding 4: project commands get the short environment and never reach the build folder
# ---------------------------------------------------------------------------

class ProjectCommandsGetTheShortEnvironment(Base):
    def env_project(self):
        project = self.project(pieces=("price",))
        project.env["RT4_PRIVATE_TOKEN"] = SECRET
        self.install_env = project.tmp / "install-env.json"
        self.fast_env = project.tmp / "fast-env.json"
        graph = (project.repo / "plan" / "GRAPH.yaml").read_text()
        (project.repo / "plan" / "GRAPH.yaml").write_text(
            graph.replace('check_cmd: "python3 checks/run.py test_price"', 'check_cmd: "python3 checks/envdump.py"'))
        self.settings(project, install_cmd="python3 checks/envdump.py %s" % self.install_env,
                      tests={"fast": {"cmd": [sup.PYTHON, "checks/envdump.py", str(self.fast_env)], "timeout_s": 60}})
        self.commit(project, {"checks/envdump.py": ENV_DUMP})
        # the install and the fast tests write what they got to the test's folder: the owner allows that
        v3.let_stand_ins_write(project.state, project.tmp)
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project

    def assert_short(self, project, env, what):
        self.assertNotIn(SECRET, json.dumps(env), "%s got the owner's private value" % what)
        for name in ("FACTORY_HOME", "FACTORY_BUILD", "RT4_PRIVATE_TOKEN"):
            self.assertNotIn(name, env, "%s got %s" % (what, name))
        self.assertNotEqual(env.get("HOME"), project.env["HOME"], "%s got the owner's HOME" % what)
        build = os.path.realpath(str(project.build_dir))
        for name, value in env.items():
            # the piece's copy (PWD) lives outside the build folder too, so no value may point into it
            if isinstance(value, str) and value.startswith("/"):
                self.assertFalse(os.path.realpath(value).startswith(build + os.sep),
                                 "%s got a path into the build folder: %s=%s" % (what, name, value))

    def test_piece_checks_installs_and_fast_tests_never_get_the_owners_environment(self):
        project = self.env_project()
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, prepare=True, piece_check=True, gate=True)
        self.assertIsNone(out.get("prepare"), out)
        printed = [l for l in out["piece_check"]["output"].splitlines() if l.startswith("ENV=")]
        self.assertTrue(printed, out["piece_check"])
        check_env = json.loads(printed[0][4:])
        self.assert_short(project, check_env, "the piece check")
        self.assertIn("FACTORY_RESULTS", check_env)
        self.assert_short(project, json.loads(self.install_env.read_text()), "the install")
        self.assertTrue(out["gate"]["ok"], out["gate"])
        self.assertEqual(len(out["merged"]), 1, out)
        self.assert_short(project, json.loads(self.fast_env.read_text()), "the fast tests")

    def test_a_project_link_into_the_build_folder_stops_the_piece_check(self):
        project = self.project(pieces=("price",))
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        lib.append(project.build_dir, {"kind": "note", "actor": "kit", "start": lib.now()})  # makes record.key
        out = probe(project, files={"price.py": sup.PRICE_GOOD},
                    links={"notes/key.txt": str(project.build_dir / "record.key")}, piece_check=True, action="none")
        check = out["piece_check"]
        self.assertNotEqual(check["exit_code"], 0, check)
        self.assertIn("points into the build folder", check["output"])
        self.assertEqual(check.get("passed"), [])


class HandPathFastTestsGetTheShortEnvironment(HandLockCase):
    def test_factory_step_tests_fast_never_gets_the_owners_environment(self):
        dump = self.tmp / "hand-fast-env.json"
        cfg = json.loads((self.project / "factory.json").read_text())
        cfg["tests"]["fast"]["cmd"] = "%s -c \"import json, os; open(%r, 'w').write(json.dumps(dict(os.environ)))\"" % (
            sup.PYTHON, str(dump))
        (self.project / "factory.json").write_text(json.dumps(cfg, indent=2) + "\n")
        self.env["RT4_PRIVATE_TOKEN"] = SECRET
        self.ok("step", "tests.fast")
        env = json.loads(dump.read_text())
        self.assertNotIn(SECRET, json.dumps(env), "the hand path's fast tests got the owner's private value")
        for name in ("FACTORY_HOME", "FACTORY_BUILD"):
            self.assertNotIn(name, env)
        self.assertNotEqual(env.get("HOME"), self.env["HOME"])


# ---------------------------------------------------------------------------
# New finding 8 (honest part): the harmless control changes code, not only a comment
# ---------------------------------------------------------------------------

class ControlChangesCode(Base):
    def test_a_check_that_compares_the_source_text_fails_the_control_and_gets_no_pass(self):
        contract = sup.price_contract()
        contract["action"]["check_cmd"] = "python3 checks/source_check.py"
        project = self.project(pieces=("price",), contracts={"version": 1, "contracts": [contract]})
        self.commit(project, {"checks/source_check.py": SOURCE_CHECK, "checks/expected_price.txt": sup.PRICE_GOOD})
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, gate=True, action="none")
        self.assertEqual(out["gate"]["goals"]["G1.1"], "failed",
                         "a check that never calls the code passed its contract: %s" % out["gate"])
        result = project.kind("goal_result", goal="G1.1")[-1]
        self.assertNotIn("Caught Factory's code changes", result["badges"])
        self.assertIn("harmless change", " ".join(result["reasons"]))
        control = [l for l in project.kind("contract_run", goal="G1.1") if l.get("what") == "control"]
        self.assertTrue(control and control[-1]["outcome"] == "fail", control)

    def test_the_control_line_holds_a_statement_that_does_nothing_in_each_language(self):
        root = Path(tempfile.mkdtemp(prefix="fx-rt4-control-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, str(root), True)
        sources = {"a.py": "def f(x):\n    return x + 1\n", "b.js": "export function f(x) {\n  return x + 1;\n}\n",
                   "c.ts": "export const f = (x: number): number => x + 1;\n",
                   "d.go": "package d\n\nfunc F(x int) int {\n\treturn x + 1\n}\n",
                   "e.rb": "def f(x)\n  x + 1\nend\n", "F.java": "class F {\n  int f(int x) { return x + 1; }\n}\n"}
        statements = {"a.py": "_factory_control_", "b.js": "void 0;", "c.ts": "void 0;", "d.go": "var _ = 0",
                      "e.rb": "nil", "F.java": ";"}
        for rel, text in sources.items():
            (root / rel).write_text(text)
            control = mutate.make_control([rel], root, seed="rt4")
            added = control["after"].splitlines()[-1]
            self.assertTrue(added.startswith(statements[rel]), (rel, added))
            self.assertIn("factory control", added)
            self.assertNotIn("comment_only", control)
        (root / "open.py").write_text("VALUES = [\n    1,\n")  # ends inside an open bracket
        control = mutate.make_control(["open.py"], root, seed="rt4")
        self.assertTrue(control.get("comment_only"), control)
        self.assertTrue(control["after"].splitlines()[-1].startswith("# factory control"), control)


if __name__ == "__main__":
    unittest.main()
