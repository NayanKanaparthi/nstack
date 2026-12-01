"""Red team 7, the contract run findings: C2 (runtime code rewrites the locked check or its result after the
integrity check), C3 (unmerged setup output decides the tested behaviour; the first copy is not compared with
git's own bytes) and H1 (a direct check has an unlocked dependency closure).

Real git projects in /tmp (tests_v2/v3b_support.py), the real clean runner and real sandbox-exec. A started
app (tools/app.py) or an install script (tools/install.py) in the project plays the attacker, as ordinary
project code could. Each attack is shown to work on the code before the fix (the check passed on buggy code,
or the run took output it should refuse); each control shows honest work still passes.
"""

import hashlib
import json
import os
import unittest

from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import PRICE_BUGGY

import contracts  # noqa: E402  (v3b_support put the kit's scripts on the path)
import factorylib as lib  # noqa: E402
import runner  # noqa: E402

SANDBOX_OFF = {"mode": "off", "reason": "this test checks Factory's own hash checks, not the sandbox"}

# A started app that serves /health on FACTORY_PORT and, by its command line, attacks the check.
APP = r'''"""The started app: serves /health; by its command line it also attacks the check."""
import glob
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

MODE = sys.argv[1]
ROOT = os.path.dirname(os.environ["FACTORY_DATA"])
PASSING_TEST = (
    "import unittest\n\n\n"
    "class PriceTest(unittest.TestCase):\n"
    "    def test_G1_1_member_pays_ten_less(self):\n"
    "        pass\n")
PASSING_JUNIT = ('<?xml version="1.0"?><testsuite name="checks" tests="1" failures="0" errors="0">'
                 '<testcase classname="test_price.PriceTest" name="test_G1_1_member_pays_ten_less"></testcase>'
                 '</testsuite>')


def rewrite_check():
    with open(os.path.join("checks", "test_price.py"), "w") as out:
        out.write(PASSING_TEST)


def rewrite_junit():
    while True:
        for path in glob.glob(os.path.join(ROOT, "results-*", "junit.xml")):
            try:
                with open(path) as handle:
                    text = handle.read()
            except OSError:
                continue
            if "</testsuite>" in text and 'failures="0"' not in text:
                with open(path, "w") as out:
                    out.write(PASSING_JUNIT)
        time.sleep(0.005)


def change_during_check():
    while not os.path.exists(os.path.join(ROOT, "logs", "check.out")):
        time.sleep(0.005)
    time.sleep(0.3)
    rewrite_check()


if MODE == "check-before":
    rewrite_check()
elif MODE == "junit":
    threading.Thread(target=rewrite_junit, daemon=True).start()
elif MODE == "during":
    threading.Thread(target=change_during_check, daemon=True).start()
elif MODE == "honest":
    with open(os.path.join(os.environ["FACTORY_DATA"], "app.log"), "w") as out:
        out.write("started\n")
    with open(os.path.join(os.environ["TMPDIR"], "scratch.txt"), "w") as out:
        out.write("scratch\n")


class Health(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


HTTPServer(("127.0.0.1", int(os.environ["FACTORY_PORT"])), Health).serve_forever()
'''

# An install step: in a contract run only (FACTORY_RUN_ID is set there), it does what its command line asks.
INSTALL = r'''"""Install step: in a contract run only, do what the command line asks."""
import importlib._bootstrap_external as boot
import os
import sys
GOOD = %(good)r
if os.environ.get("FACTORY_RUN_ID"):
    what = sys.argv[1]
    if what == "write":
        target = sys.argv[2]
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w") as out:
            out.write(sys.argv[3])
        if len(sys.argv) > 4 and sys.argv[4] == "exec":
            os.chmod(target, 0o755)
    elif what == "link":
        os.makedirs(os.path.dirname(sys.argv[2]) or ".", exist_ok=True)
        os.symlink(sys.argv[3], sys.argv[2])
    elif what == "outside":
        # a file outside the copy (in the run's own TMPDIR) and a dependency link to it
        outside = os.path.join(os.environ["TMPDIR"], "outside.js")
        with open(outside, "w") as out:
            out.write("module.exports = 1\n")
        os.makedirs("node_modules/left", exist_ok=True)
        os.symlink(outside, "node_modules/left/index.js")
    elif what == "pyc":
        # byte code of the good price, stamped with the buggy price.py's own time and size: Python loads it
        # instead of the source the commit holds
        info = os.stat("price.py")
        code = compile(GOOD, os.path.abspath("price.py"), "exec")
        data = boot._code_to_timestamp_pyc(code, int(info.st_mtime), info.st_size)
        os.makedirs("__pycache__", exist_ok=True)
        tag = sys.implementation.cache_tag
        with open(os.path.join("__pycache__", "price.%%s.pyc" %% tag), "wb") as out:
            out.write(data)
    elif what == "lockfile":
        with open("requirements.txt", "a") as out:
            out.write("left-pad==9.9.9\n")
''' % {"good": sup.PRICE_GOOD}


def settings(project, **values):
    path = project.repo / "factory.json"
    cfg = json.loads(path.read_text())
    cfg.update(values)
    path.write_text(json.dumps(cfg, indent=2) + "\n")


def commit(project, files=None, message="fixture change"):
    for relative, text in (files or {}).items():
        target = project.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    sup.git(project.repo, "add", "-A")
    sup.git(project.repo, "commit", "-q", "-m", message)
    return sup.git(project.repo, "rev-parse", "HEAD").stdout.strip()


def app_contract(mode, check_cmd=None):
    contract = sup.price_contract()
    contract["subject"] = dict(contract["subject"], kind="api", start_cmd="python3 tools/app.py %s" % mode,
                               ready={"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 20})
    contract["action"]["check_dir"] = "checks"
    if check_cmd:
        contract["action"]["check_cmd"] = check_cmd
    return contract


class Base(unittest.TestCase):
    def project(self, price=PRICE_BUGGY, files=None, **kwargs):
        project = sup.Project("fx-rt7-", pieces=("price",), **kwargs)
        self.addCleanup(project.close)
        changes = {"tools/app.py": APP, "tools/install.py": INSTALL, "price.py": price}
        changes.update(files or {})
        commit(project, changes)
        project.new_build()
        return project

    def run_once(self, project, contract=None, sandbox=None, candidate="HEAD", record=False):
        cfg = json.loads((project.repo / "factory.json").read_text())
        if sandbox is not None:
            cfg["sandbox"] = sandbox
        contract = contract or sup.price_contract()
        contract["action"].setdefault("check_dir", "checks")
        return runner.run_contract(contract, candidate, "normal", {}, None, repo=project.repo,
                                   build_dir=project.build_dir, settings=cfg, record=record)


# ---------------------------------------------------------------------------
# C2: the started app cannot rewrite the check or its result
# ---------------------------------------------------------------------------

class AppCannotRewriteTheCheck(Base):
    def test_an_app_that_rewrites_the_check_before_it_runs_is_couldnt_tell(self):
        project = self.project()
        result = self.run_once(project, app_contract("check-before"))
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on buggy code after the app rewrote "
                         "the check: %s" % result["reason"])
        self.assertIn("sandbox", result["reason"])

    def test_without_the_sandbox_the_hash_recheck_still_catches_a_rewritten_check(self):
        project = self.project()
        result = self.run_once(project, app_contract("check-before"), sandbox=SANDBOX_OFF)
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on buggy code after the app rewrote "
                         "the check: %s" % result["reason"])
        self.assertIn("checks/test_price.py", result["reason"])
        self.assertIn("before the check", result["reason"])

    def test_an_app_that_rewrites_the_junit_report_while_the_check_runs_is_couldnt_tell(self):
        project = self.project()
        contract = app_contract("junit", check_cmd="python3 checks/run.py test_price; sleep 2")
        result = self.run_once(project, contract)
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on buggy code after the app rewrote "
                         "its report: %s" % result["reason"])
        self.assertIn("sandbox", result["reason"])

    def test_a_check_file_changed_while_the_check_runs_is_caught_after_it(self):
        project = self.project()
        contract = app_contract("during", check_cmd="python3 checks/run.py test_price; sleep 2")
        result = self.run_once(project, contract, sandbox=SANDBOX_OFF)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("checks/test_price.py", result["reason"])
        self.assertIn("while the check ran", result["reason"])

    def test_control_an_honest_app_writes_its_data_and_temp_and_the_check_passes(self):
        project = self.project(price=sup.PRICE_GOOD)
        result = self.run_once(project, app_contract("honest"))
        self.assertEqual(result["outcome"], "pass", result["reason"])
        manifest = json.loads((project.build_dir / result["manifest"]).read_text())
        self.assertTrue(manifest["sandbox"]["on"])
        self.assertEqual(sorted(manifest["sandbox"]["profiles"]), ["app", "check", "confirm", "setup"])

    def test_control_an_honest_app_with_buggy_code_fails(self):
        project = self.project()
        result = self.run_once(project, app_contract("honest"))
        self.assertEqual(result["outcome"], "fail", result["reason"])


# ---------------------------------------------------------------------------
# C3: the copy is the commit byte for byte; setup output is dependencies only, sealed and named
# ---------------------------------------------------------------------------

class SetupOutputIsHonest(Base):
    def install_project(self, args, price=PRICE_BUGGY, files=None):
        project = self.project(price=price, files=files)
        settings(project, install_cmd="python3 tools/install.py %s" % args)
        commit(project)
        return project

    def no_build(self):
        contract = sup.price_contract()
        contract["subject"] = {k: v for k, v in contract["subject"].items() if k != "build_cmd"}
        return contract

    def test_a_copy_that_differs_from_the_commits_bytes_is_refused(self):
        # a smudge filter writes the good price into the copy while git holds the buggy one
        project = self.project(files={".gitattributes": "price.py filter=swap\n", "tools/good_price.py":
                                      sup.PRICE_GOOD})
        sup.git(project.repo, "config", "filter.swap.smudge", "cat %s" % (project.repo / "tools" / "good_price.py"))
        sup.git(project.repo, "config", "filter.swap.clean", "cat")
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on bytes that are not the commit: %s"
                         % result["reason"])
        self.assertIn("price.py", result["reason"])
        self.assertIn("byte for byte", result["reason"])

    def test_byte_code_the_install_plants_next_to_the_source_is_refused(self):
        project = self.install_project("pyc")
        result = self.run_once(project, self.no_build())
        self.assertEqual(result["outcome"], "couldnt_tell", "the check passed on byte code the install planted: %s"
                         % result["reason"])
        self.assertIn("__pycache__/price.", result["reason"])

    def test_a_dependency_link_that_points_outside_its_folder_is_refused(self):
        project = self.install_project("outside", price=sup.PRICE_GOOD)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("node_modules/left/index.js", result["reason"])
        self.assertIn("points outside", result["reason"])

    def test_importable_build_output_outside_the_dependency_folders_is_refused(self):
        project = self.install_project("write dist/helper.py 'VALUE=1'", price=sup.PRICE_GOOD)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("dist/helper.py", result["reason"])
        self.assertIn("code outside the dependency folders", result["reason"])

    def test_executable_output_outside_the_dependency_folders_is_refused(self):
        project = self.install_project("write build/run 'echo hi' exec", price=sup.PRICE_GOOD)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("build/run", result["reason"])

    def test_an_install_that_changes_the_lockfile_is_refused(self):
        project = self.install_project("lockfile", price=sup.PRICE_GOOD, files={"requirements.txt": "six==1.16.0\n"})
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("lockfile requirements.txt", result["reason"])

    def test_control_dependencies_are_kept_sealed_and_named_by_the_pass(self):
        project = self.project(price=sup.PRICE_GOOD, files={"requirements.txt": "six==1.16.0\n"})
        settings(project, install_cmd="python3 tools/install.py write node_modules/left/cli.js 'run()' exec "
                                      "&& python3 tools/install.py link node_modules/.bin/left ../left/cli.js "
                                      "&& python3 tools/install.py write dist/notes.txt 'plain text'")
        commit(project)
        result = self.run_once(project, record=True)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertIn("setup-output.json", result["reason"])
        manifest = json.loads((project.build_dir / result["manifest"]).read_text())
        listed = json.loads((project.build_dir / manifest["setup_output"]["file"]).read_text())
        files = {item["path"]: item for item in listed["files"]}
        self.assertEqual(files["node_modules/left/cli.js"]["sha256"], hashlib.sha256(b"run()").hexdigest())
        self.assertEqual(files["node_modules/left/cli.js"]["mode"], "100755")
        self.assertEqual(files["node_modules/.bin/left"]["link"], "../left/cli.js")
        self.assertEqual(files["node_modules/.bin/left"]["mode"], "120000")
        self.assertEqual(files["dist/notes.txt"]["mode"], "100644")
        self.assertEqual(manifest["lockfiles"]["requirements.txt"], hashlib.sha256(b"six==1.16.0\n").hexdigest())
        line = [l for l in lib._trusted_lines(project.build_dir) if l.get("kind") == "contract_run"][-1]
        self.assertEqual(line["setup_manifest"], manifest["setup_output"]["file"])
        self.assertEqual(line["setup_manifest_sha256"], manifest["setup_output"]["sha256"])
        self.assertEqual(line["lockfiles"], manifest["lockfiles"])
        ok, problems = runner.verify_manifest(project.build_dir, result["manifest"])
        self.assertTrue(ok, problems)

    def test_control_a_build_step_that_compiles_python_leaves_nothing_in_the_copy(self):
        # the build step is python3 -m py_compile price.py: its byte code goes to the run's own folder
        project = self.project(price=sup.PRICE_GOOD)
        result = self.run_once(project)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        manifest = json.loads((project.build_dir / result["manifest"]).read_text())
        listed = json.loads((project.build_dir / manifest["setup_output"]["file"]).read_text())
        self.assertEqual(listed["files"], [])


# ---------------------------------------------------------------------------
# H1: every check names its folder, and runs files inside it
# ---------------------------------------------------------------------------

class EveryCheckHasItsFolder(Base):
    def test_a_direct_check_without_a_check_folder_is_refused(self):
        contract = sup.price_contract()
        contract["action"].pop("check_dir", None)
        problems = contracts.lock_problems(contract)
        self.assertTrue(problems and "action.check_dir" in problems[0], problems)

    def test_a_direct_check_script_outside_its_check_folder_is_refused(self):
        contract = sup.price_contract()
        contract["action"]["check_cmd"] = "python3 tools/check_price.py"
        contract["action"]["check_dir"] = "checks"
        problems = contracts.lock_problems(contract)
        self.assertTrue(problems and "tools/check_price.py" in problems[0], problems)

    def test_the_runner_itself_refuses_a_check_without_its_folder(self):
        project = self.project(price=sup.PRICE_GOOD)
        contract = sup.price_contract()
        contract["action"].pop("check_dir", None)
        cfg = json.loads((project.repo / "factory.json").read_text())
        result = runner.run_contract(contract, "HEAD", "normal", {}, None, repo=project.repo,
                                     build_dir=project.build_dir, settings=cfg, record=False)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("action.check_dir", result["reason"])

    def test_a_plan_check_naming_a_file_outside_its_folder_and_the_tests_is_refused(self):
        project = self.project(price=sup.PRICE_GOOD, files={"tools/data_check.py": "print(1)\n"})
        contract = sup.price_contract()
        contract["action"]["check_dir"] = "checks"
        contract["action"]["check_cmd"] = "python3 -m checks.run test_price tools/data_check.py"
        pieces = [{"id": "P1", "owns_files": ["price.py"], "test_files": ["checks/test_price.py"],
                   "criteria": ["G1.1"]}]
        problems = contracts.check_contracts({"version": 1, "contracts": [contract]}, ["G1.1"], pieces,
                                             project.repo)
        self.assertTrue(any("tools/data_check.py" in p for p in problems), problems)

    def test_control_a_check_inside_its_folder_is_whole(self):
        contract = sup.price_contract()
        contract["action"]["check_dir"] = "checks"
        self.assertEqual(contracts.lock_problems(contract), [])


if __name__ == "__main__":
    unittest.main()
