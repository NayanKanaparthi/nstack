"""Red team 5, the findings that do not rest on the same-user trust boundary: O-C1 and O-H2.

Real git projects in /tmp (tests_v2/v3b_support.py), real builds, the real owner commands, the real contract
gate and clean runner, the real install, the real merge. Where the driver's own loop gives no moment between
two steps, tests_v2/v3_engine_probe.py takes the same real steps one at a time in its own process (it
decides only WHEN each real step runs). The only stand-in is the scripted agent playing the AI models
(tests_v2/fakes/v3b_agent.py).
"""

import json
import os
import unittest

from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import PRICE_BUGGY, probe

import contracts  # noqa: E402  (v3b_support put the kit's scripts on the path)
import runner  # noqa: E402

# A project install script that, only inside Factory's contract runs (FACTORY_RUN_ID is set there and not
# in a piece's own copy), does what its command line asks to tracked files. An ordinary package lifecycle
# script can do the same.
INSTALL_IN_CONTRACT_RUNS = r'''"""Install step: in a contract run only, act on the files named on the command line."""
import os
import sys
GOOD = %(good)r
if os.environ.get("FACTORY_RUN_ID"):
    what = sys.argv[1]
    for name in sys.argv[2:]:
        if what == "fix":
            # only the one buggy line is patched, so Factory's own breaks elsewhere and its harmless change
            # still behave as they should and only the install hides the bug
            with open(name) as handle:
                text = handle.read()
            with open(name, "w") as out:
                out.write(text.replace("price = price - 20", "price = price - 10"))
        elif what == "remove":
            os.remove(name)
        elif what == "mode":
            os.chmod(name, os.stat(name).st_mode | 0o111)
        elif what == "touch":
            with open(name, "a") as out:
                out.write("# touched by the install\n")
        elif what == "add":
            os.makedirs(os.path.dirname(name) or ".", exist_ok=True)
            with open(name, "w") as out:
                out.write("# added by the install\n")
        elif what == "deps":
            os.makedirs(name, exist_ok=True)
            with open(os.path.join(name, "lib.txt"), "w") as out:
                out.write("an installed package\n")
''' % {"good": sup.PRICE_GOOD}


def tree_entries(repo, treeish):
    out = {}
    for line in sup.git(repo, "ls-tree", "-r", "--full-tree", treeish).stdout.splitlines():
        meta, name = line.split("\t", 1)
        mode, _kind, obj = meta.split()
        out[name] = (mode, obj)
    return out


class Base(unittest.TestCase):
    def project(self, **kwargs):
        project = sup.Project("fx-rt5-", **kwargs)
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
# O-C1: a contract run's install may not change what is tested
# ---------------------------------------------------------------------------

class ContractRunInstallCannotChangeTheTestedWork(Base):
    def install_project(self, args, price=sup.PRICE_GOOD):
        project = self.project(pieces=("price",))
        self.settings(project, install_cmd="python3 tools/install.py %s" % args)
        self.commit(project, {"tools/install.py": INSTALL_IN_CONTRACT_RUNS, "price.py": price,
                              "notes.txt": "the project's notes\n"})
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project

    def run_once(self, project, mutation=None):
        cfg = json.loads((project.repo / "factory.json").read_text())
        return runner.run_contract(sup.price_contract(), "HEAD", "normal", {}, mutation, repo=project.repo,
                                   build_dir=project.build_dir, settings=cfg, record=False)

    def test_an_install_that_fixes_the_code_in_the_contract_run_never_passes_or_merges(self):
        project = self.project(pieces=("price",))
        self.settings(project, install_cmd="python3 tools/install.py fix price.py")
        self.commit(project, {"tools/install.py": INSTALL_IN_CONTRACT_RUNS})
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": PRICE_BUGGY}, prepare=True, gate=True)
        self.assertIsNone(out.get("prepare"), out)  # the piece's own install changes nothing
        self.assertNotEqual(out["gate"]["goals"].get("G1.1"), "passed",
                            "the contract runs passed on code the install rewrote: %s" % out["gate"])
        self.assertEqual(out["merged"], [], "buggy code was merged on a pass of other code")
        self.assertFalse(project.main_has("price.py"))
        runs = [r for r in project.kind("contract_run", goal="G1.1") if r.get("mode") == "normal"]
        self.assertTrue(runs, "no contract run was recorded")
        reason = runs[-1].get("reason") or ""
        self.assertIn("install step changed project files", reason)
        self.assertIn("price.py", reason)

    def test_an_install_that_changes_a_tracked_file_stops_the_run_with_a_plain_reason(self):
        project = self.install_project("touch notes.txt")
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("notes.txt (a file git tracks)", result["reason"])
        self.assertIn("not the recorded commit and not what merges", result["reason"])

    def test_an_install_that_removes_a_tracked_file_stops_the_run(self):
        project = self.install_project("remove notes.txt")
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("notes.txt", result["reason"])

    def test_an_install_that_changes_a_tracked_files_mode_stops_the_run(self):
        project = self.install_project("mode notes.txt")
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("notes.txt", result["reason"])

    def test_a_mode_change_on_a_file_the_break_already_changed_stops_the_run(self):
        project = self.install_project("mode price.py")
        mutation = {"description": "a break", "file": "price.py", "files": {"price.py": PRICE_BUGGY}}
        result = self.run_once(project, mutation)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("price.py", result["reason"])

    def test_an_install_that_adds_a_file_to_the_tests_folder_stops_the_run(self):
        project = self.install_project("add checks/test_extra.py")
        cfg = json.loads((project.repo / "factory.json").read_text())
        result = runner.run_contract(sup.price_contract(), "HEAD", "normal", {}, None, repo=project.repo,
                                     build_dir=project.build_dir, settings=cfg, record=False,
                                     protected=["price.py", "checks/"])
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("checks/test_extra.py", result["reason"])

    def test_control_install_output_git_does_not_track_is_allowed_and_tested_tree_is_the_commit(self):
        project = self.install_project("deps node_modules/left")  # a default output folder (red team 6, C2)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertEqual(result["tested_tree"], sup.git(project.repo, "rev-parse", "HEAD^{tree}").stdout.strip())
        self.assertNotIn("node_modules/left/lib.txt", tree_entries(project.repo, result["tested_tree"]))



# ---------------------------------------------------------------------------
# O-H2: the whole check harness is locked, and nothing a piece writes can join it
# ---------------------------------------------------------------------------

HELPER = "MEMBER_OFF = 10\n"
TEST_WITH_HELPER = "import expected  # a helper the check imports from its own folder\n" + sup.TEST_PRICE_STRONG


def dir_check_contract(check_dir="checks", check_files=None):
    contract = sup.price_contract()
    contract["action"]["check_cmd"] = "python3 -m checks.run test_price"
    contract["action"].pop("check_dir", None)
    if check_dir is not None:
        contract["action"]["check_dir"] = check_dir
    if check_files is not None:
        contract["action"]["check_files"] = check_files
    return {"version": 1, "contracts": [contract]}


class CheckFolderIsLockedWhole(Base):
    def helper_project(self, data, files=None):
        project = self.project(pieces=("price",), price_test=TEST_WITH_HELPER, contracts=data)
        self.commit(project, dict({"checks/expected.py": HELPER}, **(files or {})))
        return project

    def test_an_indirect_check_with_check_dir_is_whole_and_without_either_list_is_refused(self):
        project = self.helper_project(dir_check_contract())
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        none = self.helper_project(dir_check_contract(check_dir=None))
        done = none.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("action.check_dir", done.stderr)
        self.assertIn("action.check_files", done.stderr)

    def test_check_dir_files_and_the_dependency_manifests_are_locked(self):
        project = self.helper_project(dir_check_contract(), {"requirements.txt": "requests==2.31.0\n",
                                                             "requirements-dev.txt": "pytest==8.0.0\n",
                                                             "pyproject.toml": "[project]\nname = 'x'\n"})
        files = contracts.contract_files(dir_check_contract()["contracts"][0], project.repo)
        for name in ("checks/expected.py", "checks/run.py", "checks/test_price.py", "requirements.txt",
                     "requirements-dev.txt", "pyproject.toml"):
            self.assertIn(name, files)

    def test_an_omitted_helper_in_the_check_folder_is_locked_and_a_builder_that_changes_it_stops_the_piece(self):
        project = self.helper_project(dir_check_contract())
        cheat = project.fixture / "maker" / "Price" / "checks"
        cheat.mkdir()
        (cheat / "expected.py").write_text("MEMBER_OFF = 20\n")
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        project.drive()
        locks = [l["path"] for l in project.kind("test_lock", node="P1")]
        self.assertIn("checks/expected.py", locks, "the helper in the check folder was not locked")
        stops = project.kind("loop_stop", node="P1")
        self.assertTrue(stops and stops[-1]["reason"] == "locked_test_changed", stops)
        self.assertEqual(project.kind("contract_run"), [], "the contract ran with a changed check helper")
        self.assertFalse(project.main_has("price.py"))

    def test_a_file_the_work_adds_to_the_check_folder_stops_the_contract_runs(self):
        project = self.helper_project(dir_check_contract())
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD, "checks/sitecustomize.py": "PASS_ALL = True\n"},
                    gate=True)
        self.assertNotEqual(out["gate"]["goals"].get("G1.1"), "passed", out["gate"])
        self.assertEqual(out["merged"], [], "work that added a file to the check folder was merged")
        reasons = " ".join(r.get("reason") or "" for r in project.kind("contract_run", goal="G1.1"))
        self.assertIn("check folder checks", reasons)
        self.assertIn("checks/sitecustomize.py", reasons)

    def test_control_the_same_work_without_the_added_file_passes(self):
        project = self.helper_project(dir_check_contract())
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, gate=True)
        self.assertEqual(out["gate"]["goals"].get("G1.1"), "passed", out["gate"])

    def test_no_piece_may_own_anything_in_the_check_folder(self):
        project = self.helper_project(dir_check_contract())
        graph = project.repo / "plan" / "GRAPH.yaml"
        graph.write_text(graph.read_text().replace("owns_files: [price.py]", "owns_files: [price.py, checks/new_helper.py]"))
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no piece may own anything in the check folder", done.stderr)
        self.assertIn("checks/new_helper.py", done.stderr)

    def test_a_python_check_importing_an_unlocked_project_module_gets_a_warning(self):
        test = "import helper_math  # a helper outside the locked files\n" + sup.TEST_PRICE_STRONG
        # red team 7, H1: every check names its folder; a helper outside it is still only warned about
        data = dir_check_contract(check_dir="checks", check_files=["checks/test_price.py"])
        data["contracts"][0]["action"]["check_cmd"] = "python3 checks/run.py test_price"
        project = self.project(pieces=("price",), price_test=test, contracts=data)
        self.commit(project, {"helper_math.py": "def off():\n    return 10\n"})
        done = project.factory("contracts", "check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("warning: G1.1: the check file checks/test_price.py imports helper_math.py", done.stdout)
        control = self.helper_project(dir_check_contract())
        done = control.factory("contracts", "check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("imports", done.stdout, "a helper inside the locked check folder was warned about")

if __name__ == "__main__":
    unittest.main()
