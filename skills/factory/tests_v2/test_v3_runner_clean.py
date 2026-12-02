"""Factory v3 A1: the clean runner. Factory runs a goal's check itself, on the exact commit, in a fresh copy.

Each test makes a real git repository holding a small real project (tests_v2/fixtures/v3_pyapp: a real
HTTP service, a real seed script, real unittest checks writing real JUnit XML), and calls the real
runner.run_contract. The runner makes a real git worktree, starts the real service, runs the real check
and stops the real processes. Nothing is faked. The node project test needs node and is skipped
(and says so) when node is not installed.
"""

import json
import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

from tests_v2 import v3_support as sup

import factorylib as lib  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402


def sandbox_on():
    return sandbox.is_on({})

NODE = shutil.which("node")
PYTHON3 = shutil.which("python3")


def _has_pytest():
    import subprocess
    try:
        return subprocess.run([PYTHON3, "-m", "pytest", "--version"], capture_output=True,
                              timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError, TypeError):
        return False


class RunnerCase(unittest.TestCase):
    fixture = "v3_pyapp"

    def setUp(self):
        self._tmp = sup.temp_root("fx-a1-runner-")
        self.tmp = Path(self._tmp.name)
        self.repo, self.commit = sup.make_repo(self.tmp, fixture=self.fixture)
        self.state = self.tmp / "state"
        self.build = sup.make_build(self.state, self.repo)
        self.work = self.tmp / "work"
        self.work.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def run_it(self, contract, commit=None, mode="normal", env_extra=None, mutation=None, settings=None):
        started = time.time()
        result = runner.run_contract(contract, commit or self.commit, mode, env_extra or {}, mutation,
                                     repo=self.repo, build_dir=self.build, settings=settings or {},
                                     work_root=self.work)
        result["_wall"] = time.time() - started
        return result

    def check(self, check_cmd, **action):
        item = sup.contract()
        item["action"] = dict(item["action"], check_cmd=check_cmd, **action)
        return item

    def manifest(self, result):
        return json.loads((self.build / result["manifest"]).read_text())

    def stored(self, result, step, stream="stdout"):
        manifest = self.manifest(result)
        for item in manifest["steps"]:
            if item["name"] == step:
                return (self.build / item[stream + "_file"]).read_text()
        self.fail("no %s step in the manifest" % step)

    def app_pid(self, result):
        text = self.stored(result, "start")
        for line in text.splitlines():
            if line.startswith("app pid "):
                return int(line.split()[-1])
        self.fail("the app did not print its pid: %r" % text)

    def assert_nothing_left(self, result):
        self.assertEqual(list(self.work.iterdir()), [], "the run left files in its work folder")
        listed = sup.git(self.repo, "worktree", "list", "--porcelain").stdout
        self.assertEqual(listed.count("worktree "), 1, listed)
        for process in self.manifest(result)["processes"]:
            self.assertFalse(sup.alive(process["pid"]), process)


class Outcomes(RunnerCase):
    def test_a_real_passing_check_passes_with_its_independent_confirmation(self):
        result = self.run_it(sup.contract())
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertEqual(result["junit"]["tests"], 1)
        self.assertEqual(result["confirm"]["output"], "1")
        self.assertEqual(result["commit"], self.commit)
        self.assertIn("Sandboxed (macOS)" if sandbox_on() else "Not sandboxed", result["labels"])
        self.assertIn("Same user", result["labels"])
        self.assert_nothing_left(result)

    def test_an_assertion_that_does_not_hold_fails(self):
        result = self.run_it(self.check("python3 checks/run_checks.py wrong_check"))
        self.assertEqual(result["outcome"], "fail", result["reason"])
        self.assertEqual(result["junit"]["failures"], 1)
        self.assert_nothing_left(result)

    def test_a_check_that_errors_instead_of_asserting_is_couldnt_tell(self):
        """Red team: fail for the wrong reason. An exception is not a behavioural failure."""
        result = self.run_it(self.check("python3 checks/run_checks.py crash_check"))
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("error", result["reason"])

    def test_a_check_that_skips_is_couldnt_tell_never_pass(self):
        """Red team: skipped tests. Exit 0 with a skip is not a pass."""
        result = self.run_it(self.check("python3 checks/run_checks.py skip_check"))
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("skipped", result["reason"])

    def test_a_check_with_zero_tests_is_couldnt_tell(self):
        """Red team: no assertion. Exit 0 with no tests is not a pass."""
        result = self.run_it(self.check("python3 checks/run_checks.py none_check"))
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("no tests", result["reason"])

    def test_a_check_whose_report_is_missing_is_couldnt_tell(self):
        result = self.run_it(self.check("python3 -c \"print('all 12 tests passed')\""))
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("report", result["reason"])

    def test_a_check_that_writes_its_own_evidence_does_not_count(self):
        """Red team: fabricated evidence. Files the check writes are not evidence; Factory's capture is."""
        fake = self.run_it(self.check("python3 checks/fake_evidence.py"))
        self.assertEqual(fake["exit_code"], 0)
        self.assertEqual(fake["outcome"], "couldnt_tell", fake["reason"])
        honest = self.run_it(self.check("python3 checks/fake_evidence.py real-report"))
        self.assertEqual(honest["outcome"], "fail", honest["reason"])
        for result in (fake, honest):
            manifest_text = (self.build / result["manifest"]).read_text()
            self.assertNotIn("evidence.json", manifest_text)
            self.assertNotIn("pass.xml", manifest_text)
            self.assertNotIn("the model replied", manifest_text)
            ok, problems = runner.verify_manifest(self.build, result["manifest"])
            self.assertTrue(ok, problems)

    def test_a_slow_check_hits_its_time_limit_and_is_stopped(self):
        result = self.run_it(self.check("python3 -c \"import time; print('working', flush=True); "
                                        "time.sleep(60)\"", timeout_s=1.5))
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("time limit", result["reason"])
        self.assertLess(result["_wall"], 30)
        self.assert_nothing_left(result)

    def test_an_app_that_never_becomes_ready_is_couldnt_tell_and_the_check_never_runs(self):
        item = sup.contract()
        item["subject"] = dict(item["subject"], start_cmd="python3 -c \"import time; time.sleep(120)\"",
                               ready={"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 1.5})
        result = self.run_it(item)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("never became ready", result["reason"])
        self.assertNotIn("check", [step["name"] for step in self.manifest(result)["steps"]])
        self.assert_nothing_left(result)

    def test_an_app_that_dies_at_start_is_couldnt_tell(self):
        item = sup.contract()
        item["subject"] = dict(item["subject"], start_cmd="python3 -c \"raise SystemExit(3)\"")
        result = self.run_it(item)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("stopped before it was ready", result["reason"])

    def test_a_failing_build_is_couldnt_tell(self):
        item = sup.contract()
        item["subject"] = dict(item["subject"], build_cmd="python3 -c \"raise SystemExit(2)\"")
        result = self.run_it(item)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("build", result["reason"])

    def test_the_independent_confirmation_must_match(self):
        item = sup.contract()
        item["evidence"] = {"confirm_cmd": "python3 confirm.py", "confirm_expect": "2"}
        result = self.run_it(item)
        self.assertEqual(result["outcome"], "fail", result["reason"])
        self.assertIn("confirm", result["reason"])
        item["evidence"] = {"confirm_cmd": "python3 -c \"raise SystemExit(4)\"", "confirm_expect": "1"}
        result = self.run_it(item)
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])

    def test_infrastructure_reported_by_the_caller_is_couldnt_tell(self):
        result = runner.run_contract(sup.contract(), self.commit, "normal", {}, None, repo=self.repo,
                                     build_dir=self.build, settings={}, work_root=self.work,
                                     infra_check=lambda run_id: "the model service answered 429 (rate limited)")
        self.assertEqual(result["outcome"], "couldnt_tell", result["reason"])
        self.assertIn("rate limited", result["reason"])

    @unittest.skipUnless(_has_pytest(), "pytest is not installed for python3 on PATH")
    def test_a_real_pytest_check_passes(self):
        result = self.run_it(self.check('python3 -m pytest -q -p no:cacheprovider '
                                        '--junitxml="$FACTORY_RESULTS" checks/pytest_items.py'))
        self.assertEqual(result["outcome"], "pass", result["reason"])


class CleanCopy(RunnerCase):
    def test_runs_the_exact_commit_not_the_working_folder_or_a_later_commit(self):
        good = self.commit
        app = (self.repo / "app.py").read_text()
        buggy = sup.commit_file(self.repo, "app.py", app.replace("items.count(name)}", "items.count(name) + 1}"),
                                "bug")
        self.assertEqual(self.run_it(sup.contract(), commit=good)["outcome"], "pass")
        self.assertEqual(self.run_it(sup.contract(), commit=buggy)["outcome"], "fail")
        # a broken, uncommitted working folder does not leak into a run of the good commit
        (self.repo / "app.py").write_text("raise SystemExit('broken working folder')\n")
        result = self.run_it(sup.contract(), commit=good)
        self.assertEqual(result["outcome"], "pass", result["reason"])
        self.assertEqual(result["tree"], sup.git(self.repo, "rev-parse", good + "^{tree}").stdout.strip())

    def test_an_unknown_commit_is_couldnt_tell(self):
        result = self.run_it(sup.contract(), commit="0" * 40)
        self.assertEqual(result["outcome"], "couldnt_tell")
        self.assertIn("commit", result["reason"])

    def test_fresh_home_tmp_data_port_and_no_owner_secrets(self):
        """Red team: shared state, keys in the environment. Each run gets its own folders and port."""
        item = self.check("python3 checks/run_checks.py env_check")
        with mock.patch.dict(os.environ, {"EXAMPLE_API_KEY": "sk-owner-secret-value-123456",
                                          "FACTORY_BUILD": "toy/b1"}):
            first = self.run_it(item, env_extra={"MODEL_BASE_URL": "http://127.0.0.1:9/v1"})
            second = self.run_it(item, env_extra={"MODEL_BASE_URL": "http://127.0.0.1:9/v1"})
        self.assertEqual(first["outcome"], "pass", first["reason"])
        seen = []
        for result in (first, second):
            line = [l for l in self.stored(result, "check").splitlines() if l.startswith("ENV ")][0]
            env = json.loads(line[4:])
            seen.append(env)
            self.assertNotIn("EXAMPLE_API_KEY", env["names"])
            self.assertNotIn("FACTORY_HOME", env["names"])
            self.assertNotIn("FACTORY_BUILD", env["names"])
            self.assertEqual(env["service"], "http://127.0.0.1:9/v1")
            self.assertNotEqual(env["home"], os.path.expanduser("~"))
            self.assertEqual(env["home_listing"], [])
            for key in ("home", "tmpdir", "data", "results", "cwd"):
                self.assertTrue(os.path.realpath(env[key]).startswith(os.path.realpath(str(self.work))),
                                (key, env[key]))
            self.assertEqual(env["run_id"], result["run_id"])
            self.assertNotIn(int(env["port"]), (4242, 7878))
            self.assertFalse(sup.alive(env["straggler"]), "a process the check left behind is still running")
        self.assertNotEqual(seen[0]["fresh"], seen[1]["fresh"])
        self.assertNotEqual(seen[0]["home"], seen[1]["home"])
        self.assertNotEqual(seen[0]["run_id"], seen[1]["run_id"])
        self.assertNotIn("sk-owner-secret", json.dumps(self.manifest(first)))
        self.assert_nothing_left(first)

    def test_a_mutation_is_applied_to_the_copy_only_and_fingerprinted(self):
        app = (self.repo / "app.py").read_text()
        broken = app.replace("items.count(name)}", "items.count(name) + 1}")
        mutation = {"description": "count is off by one", "file": "app.py", "line": 52,
                    "files": {"app.py": broken}}
        result = self.run_it(sup.contract(), mode="code_break", mutation=mutation)
        self.assertEqual(result["outcome"], "fail", result["reason"])
        self.assertEqual((self.repo / "app.py").read_text(), app, "the mutation reached the real project")
        manifest = self.manifest(result)
        self.assertEqual(manifest["mode"], "code_break")
        self.assertEqual(manifest["mutation"]["description"], "count is off by one")
        self.assertNotEqual(manifest["tested_tree"], manifest["source_tree"])
        refused = self.run_it(sup.contract(), mutation={"description": "escape", "files": {"../outside.py": "x"}})
        self.assertEqual(refused["outcome"], "couldnt_tell")
        self.assertFalse((self.tmp / "outside.py").exists())

    def test_run_as_without_sudo_set_up_fails_plainly(self):
        result = self.run_it(sup.contract(), settings={"run_as": "factory-no-such-user-a1"})
        self.assertEqual(result["outcome"], "couldnt_tell")
        self.assertIn("factory-no-such-user-a1", result["reason"])
        self.assertIn("not set up", result["reason"])
        self.assertEqual(self.manifest(result)["steps"], [])
        bad = self.run_it(sup.contract(), settings={"run_as": "root; rm -rf x"})
        self.assertEqual(bad["outcome"], "couldnt_tell")
        self.assertIn("run_as", bad["reason"])


class Evidence(RunnerCase):
    def test_manifest_is_sealed_outside_the_copy_and_any_change_is_found(self):
        result = self.run_it(sup.contract())
        path = self.build / result["manifest"]
        self.assertTrue(str(path.resolve()).startswith(str(self.build.resolve())))
        manifest = json.loads(path.read_text())
        for key in ("run_id", "goal", "mode", "contract_sha256", "check_cmd", "commit", "source_tree",
                    "lockfiles", "settings", "mutation", "junit", "steps", "gateway_lines", "hmac"):
            self.assertIn(key, manifest)
        import contracts
        self.assertEqual(manifest["contract_sha256"], contracts.contract_hash(sup.contract()))
        self.assertEqual(manifest["hmac"], result["manifest_hmac"])
        self.assertEqual(runner.verify_manifest(self.build, result["manifest"]), (True, []))
        # change a stored file the manifest names: found
        junit_copy = self.build / manifest["junit"]["file"]
        original = junit_copy.read_text()
        junit_copy.write_text(original.replace('name="checks"', 'name="checkz"'))
        ok, problems = runner.verify_manifest(self.build, result["manifest"])
        self.assertFalse(ok)
        self.assertTrue(any("junit" in p for p in problems), problems)
        junit_copy.write_text(original)
        # change the manifest itself: found
        manifest["outcome"] = "pass" if manifest["outcome"] != "pass" else "fail"
        path.write_text(json.dumps(manifest))
        ok, problems = runner.verify_manifest(self.build, result["manifest"])
        self.assertFalse(ok)

    def test_each_run_writes_one_sealed_contract_run_line(self):
        result = self.run_it(self.check("python3 checks/run_checks.py wrong_check"), mode="normal")
        lines = [line for line in sup.record_lines(self.build) if line.get("kind") == "contract_run"]
        self.assertEqual(len(lines), 1)
        line = lines[0]
        for key, value in (("goal", "G1.1"), ("mode", "normal"), ("outcome", "fail"), ("exit_code", 1),
                           ("manifest", result["manifest"]), ("manifest_hmac", result["manifest_hmac"]),
                           ("run_id", result["run_id"]), ("commit", self.commit)):
            self.assertEqual(line.get(key), value, key)
        self.assertIsInstance(line.get("duration_s"), (int, float))
        self.assertEqual(lib.record_findings(self.build), [])

    def test_lockfiles_and_settings_are_fingerprinted(self):
        commit = sup.commit_file(self.repo, "requirements.txt", "requests==2.0\n", "lock")
        result = self.run_it(sup.contract(), commit=commit, settings={"install_cmd": "python3 -c \"print(1)\""})
        self.assertEqual(result["outcome"], "pass", result["reason"])
        manifest = self.manifest(result)
        self.assertIn("requirements.txt", manifest["lockfiles"])
        self.assertEqual(len(manifest["lockfiles"]["requirements.txt"]), 64)
        self.assertEqual(manifest["settings"]["install_cmd"], "python3 -c \"print(1)\"")
        self.assertIn("install", [step["name"] for step in manifest["steps"]])


@unittest.skipUnless(NODE, "node is not installed, so the node project is not run")
class NodeProject(RunnerCase):
    fixture = "v3_nodeapp"

    def node_contract(self, check="checks/items.check.mjs"):
        item = sup.contract()
        item["subject"] = {"kind": "api", "build_cmd": "node --check app.mjs", "start_cmd": "node app.mjs",
                           "ready": {"url": "http://127.0.0.1:$FACTORY_PORT/health", "timeout_s": 15},
                           "services": []}
        item["start_state"] = {"setup_cmd": "node seed.mjs", "note": "An empty item list."}
        item["action"] = dict(item["action"], check_cmd='node --test --test-reporter=junit '
                              '--test-reporter-destination="$FACTORY_RESULTS" ' + check)
        item["evidence"] = {"confirm_cmd": "node confirm.mjs", "confirm_expect": "1"}
        return item

    def test_a_real_node_test_check_passes_and_a_mutant_fails(self):
        result = self.run_it(self.node_contract())
        self.assertEqual(result["outcome"], "pass", result["reason"])
        app = (self.repo / "app.mjs").read_text()
        broken = app.replace("items.filter((x) => x === name).length", "items.length + 1")
        self.assertNotEqual(broken, app)
        mutant = self.run_it(self.node_contract(), mode="code_break",
                             mutation={"description": "count every item", "files": {"app.mjs": broken}})
        self.assertEqual(mutant["outcome"], "fail", mutant["reason"])
        self.assert_nothing_left(mutant)

    def test_node_checks_that_crash_or_skip_are_couldnt_tell(self):
        crash = self.run_it(self.node_contract("checks/crash.check.mjs"))
        self.assertEqual(crash["outcome"], "couldnt_tell", crash["reason"])
        skip = self.run_it(self.node_contract("checks/skip.check.mjs"))
        self.assertEqual(skip["outcome"], "couldnt_tell", skip["reason"])


if __name__ == "__main__":
    unittest.main()
