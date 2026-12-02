"""Red team 3, items 1, 2, 10 (in part) and 12: what Factory can do while project code runs as the same user.

The full fix for items 1, 2 and 10 needs project code to run as a separate operating system user; these
tests prove only the parts done here: approvals and waivers are refused while a driver or an agent call of
the build runs, or from a process with an agent above it; the gateway gets a minimal environment; the
count file and the record key are readable by the owner only; a project link into the build folder stops
a run; and the board says the known limit plainly. Item 12: the board recomputes a claimed pass from the
sealed runs. Real projects, real builds, real commands and runs; the scripted agent plays the AI models.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from tests_v2 import v3_support as v3
from tests_v2 import v3b_support as sup

import factorylib as lib  # noqa: E402
import gateway  # noqa: E402
import runner  # noqa: E402

SAME_USER_WARNING = ("Same user: a harmful builder could forge approvals or read keys until project code runs "
                     "as a separate user or inside Factory's sandbox.")


def wait_for(predicate, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.1)
    return False


class OwnerOnly(unittest.TestCase):
    """Items 1, 2 and 10 (a): no approval or waiver while the build's agents run, or from below an agent."""

    def setUp(self):
        self.project = sup.Project("fx-rt3o-", pieces=("price",))
        self.addCleanup(self.project.close)
        self.project.new_build()

    def approvals(self):
        return self.project.kind("contract_approval")

    def test_no_approval_or_waiver_while_the_driver_runs(self):
        project = self.project
        self.assertEqual(project.factory("contracts", "waive", "G1.1", "--reason", "merge only").returncode, 0)
        (project.fixture / "sleep-Price").write_text("6")
        driver = subprocess.Popen([sup.PYTHON, str(sup.FACTORY), "drive"], cwd=str(project.repo), env=project.env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: driver.poll() is not None or driver.kill())
        self.assertTrue(wait_for(lambda: any(l.get("status") == "running" for l in project.kind("agent_call"))))
        before = len(self.approvals())
        approved = project.approve()
        self.assertEqual(approved.returncode, 2, approved.stdout + approved.stderr)
        self.assertIn("running", approved.stderr)
        waived = project.factory("contracts", "waive", "G1.1", "--reason", "x")
        self.assertEqual(waived.returncode, 2, waived.stdout + waived.stderr)
        self.assertEqual(len(self.approvals()), before)
        driver.communicate(timeout=300)
        self.assertEqual(project.approve().returncode, 0, "the owner may approve again once the driver ended")

    def test_no_approval_while_an_agent_call_of_the_build_is_open(self):
        project = self.project
        (project.fixture / "sleep-Price").write_text("6")
        prompt = project.tmp / "prompt.md"
        prompt.write_text("Piece: Price\nRound: 1\n")
        scratch = project.tmp / "scratch"
        scratch.mkdir()
        call = subprocess.Popen([sup.PYTHON, str(sup.FACTORY), "run", "--role", "maker", "--node", "P1", "--call",
                                 "P1.maker.9", "--input", str(prompt), "--cwd", str(scratch), "--build", "gate/b1",
                                 "--by-hand", "--reason", "an open call for this test"],
                                cwd=str(project.repo), env=project.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: call.poll() is not None or call.kill())
        self.assertTrue(wait_for(lambda: any(l.get("status") == "running" for l in project.kind("agent_call"))))
        refused = project.approve()
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("agent call", refused.stderr)
        call.communicate(timeout=120)
        self.assertEqual(self.approvals(), [])

    def test_no_approval_from_a_process_with_an_agent_above_it(self):
        folder = Path(tempfile.mkdtemp(prefix="fx-rt3o-agent-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, str(folder), True)
        agent = folder / "claude"
        os.symlink(sys.executable, str(agent))
        argv = [str(agent), "-c", "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))",
                sup.PYTHON, str(sup.FACTORY), "contracts", "approve", "--by", "owner", "--note", "ok"]
        done = subprocess.run([sup.PYTHON, str(v3.OWNER_TERMINAL)] + argv, cwd=str(self.project.repo), env=self.project.env, capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("agent", done.stderr)
        self.assertEqual(self.approvals(), [])

    def test_no_approval_from_an_environment_an_agent_marked(self):
        argv = ["/usr/bin/env", "CLAUDECODE=1", sup.PYTHON, str(sup.FACTORY), "contracts", "approve", "--by",
                "owner", "--note", "ok"]
        done = subprocess.run([sup.PYTHON, str(v3.OWNER_TERMINAL)] + argv, cwd=str(self.project.repo),
                              env=self.project.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(self.approvals(), [])


SITE = '''import json, os
dump = os.environ.get("FX_RT3_DUMP")
if dump:
    with open(dump, "a") as out:
        out.write(json.dumps(dict(os.environ)) + "\\n")
'''


class KeysAndCounts(unittest.TestCase):
    """Items 10 (b) and (c): the gateway's environment, and who may read the count and the key."""

    def setUp(self):
        self.upstream = sup.Upstream()
        self.addCleanup(self.upstream.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="fx-rt3o-gw-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.settings = {"services": {"upper": {"upstream": self.upstream.url, "base_url_env": "UPPER_BASE_URL",
                                                "key": {"from_env": "FX_RT3_UPPER_KEY"},
                                                "request_id_header": "x-request-id", "limit": {"calls": 50}}}}

    def call(self, url):
        request = urllib.request.Request(url + "/v1/upper", data=b'{"text": "hey"}', method="POST",
                                         headers={"Content-Type": "application/json"})
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10).read()

    def test_the_gateway_starts_with_only_what_it_needs(self):
        site = self.tmp / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(SITE)
        dump = self.tmp / "env.jsonl"
        owner = dict(os.environ, PYTHONPATH=str(site), FX_RT3_DUMP=str(dump), FX_RT3_OTHER_SECRET="other-secret-value",
                     FX_RT3_UPPER_KEY="upper-key-value-123456")
        proc, urls = gateway.start(self.settings, "pass", "run-env", self.tmp / "calls.jsonl", build_dir=self.tmp,
                                   env=owner)
        try:
            self.call(urls["upper"])
        finally:
            gateway.stop(proc)
        self.assertEqual(self.upstream.count, 1, "the gateway did not carry the call")
        seen = dump.read_text() if dump.exists() else ""
        self.assertNotIn("other-secret-value", seen, "the gateway got the owner's whole environment")
        # the key reaches the gateway on its standard input, never in its environment (sandbox work, item 4)
        self.assertNotIn("FX_RT3_UPPER_KEY", gateway.gateway_env(self.settings, owner))
        self.assertNotIn("FX_RT3_OTHER_SECRET", gateway.gateway_env(self.settings, owner))
        self.assertNotIn("PYTHONPATH", gateway.gateway_env(self.settings, owner))

    def test_the_count_file_and_the_record_key_are_the_owners_alone(self):
        count = self.tmp / gateway.COUNT_FILE
        count.write_text("")
        os.chmod(str(count), 0o644)
        owner = dict(os.environ, FX_RT3_UPPER_KEY="upper-key-value-123456")
        proc, urls = gateway.start(self.settings, "pass", "run-mode", self.tmp / "calls.jsonl", build_dir=self.tmp,
                                   env=owner)
        try:
            self.call(urls["upper"])
        finally:
            gateway.stop(proc)
        self.assertEqual(stat.S_IMODE(os.stat(str(count)).st_mode), 0o600)
        build = self.tmp / "build"
        build.mkdir()
        (build / "trace.jsonl").write_text("")
        key = build / "record.key"
        key.write_text("k" * 64)
        os.chmod(str(key), 0o644)
        lib.append(build, {"kind": "incident", "summary": "a line", "start": lib.now()})
        self.assertEqual(stat.S_IMODE(os.stat(str(key)).st_mode), 0o600)


class BoardRecomputes(unittest.TestCase):
    """Item 12 and item 10 (d): the board recomputes a claimed pass from the sealed runs."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = v3.temp_root("fx-rt3o-board-")
        root = Path(cls._tmp.name)
        cls.goal = v3.contract("G1.1")
        cls.goal["faults"] = dict(cls.goal["faults"], code_break="n/a",
                                  faults_note="The breaks are tried in other tests; this goal shows the runs.")
        second = v3.contract("G1.2", claim="Adding the same item twice answers with a count of two.")
        cls.repo, _ = v3.make_repo(root, plan=v3.contracts_file(cls.goal, second))
        cls.commit = v3.git(cls.repo, "rev-parse", "HEAD").stdout.strip()
        cls.build = v3.make_build(root / "state", cls.repo)
        env = v3.base_env(root / "state")
        done = v3.factory(cls.repo, env, "contracts", "approve", "--by", "owner", "--note", "ok")
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        (root / "work").mkdir()

        def run(mode, mutation=None):
            # the same user warning is about runs outside Factory's sandbox, so these runs have it off
            off = {"sandbox": {"mode": "off", "reason": "this test shows the board's same user warning"}}
            return runner.run_contract(cls.goal, cls.commit, mode, {}, mutation, repo=cls.repo, build_dir=cls.build,
                                       settings=off, work_root=root / "work")["run_id"]

        text = (cls.repo / "app.py").read_text()
        broken = {"description": "count one more", "file": "app.py", "line": 1, "operator": "custom",
                  "files": {"app.py": text.replace('"count": items.count(name)', '"count": items.count(name) + 1')}}
        control = {"description": "app.py: add one comment line", "file": "app.py", "line": 0, "operator": "control",
                   "files": {"app.py": text + "# a harmless comment\n"}}
        cls.ids = {"pass1": run("normal"), "pass2": run("normal"), "fail": run("normal", broken),
                   "control": run("unrelated", control)}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def claim(self, goal, ids):
        lib.append(self.build, {"kind": "goal_result", "goal": goal, "piece": "P1", "result": "passed",
                                "badges": ["Not sandboxed", "Same user"], "run_ids": [self.ids[i] for i in ids],
                                "start": lib.now()})
        board = lib.goals_board(self.build, [{"id": "P1", "goals": ["G1.1", "G1.2"]}])
        return {item["id"]: item for item in board["items"]}["G1.1"], board

    def test_1_an_honest_pass_stays_a_pass(self):
        item, board = self.claim("G1.1", ["pass1", "pass2", "control"])
        self.assertEqual(item["result"], "passed", item)
        self.assertIn(SAME_USER_WARNING, board["warnings"])

    def test_2_a_pass_with_a_failed_normal_run_does_not_add_up(self):
        item, board = self.claim("G1.1", ["pass1", "fail", "control"])
        self.assertNotEqual(item["result"], "passed")
        self.assertIn("the record does not add up", item["reasons"])
        self.assertTrue(any("does not add up" in w for w in board["warnings"]), board["warnings"])

    def test_3_a_pass_without_the_harmless_change_does_not_add_up(self):
        item, _board = self.claim("G1.1", ["pass1", "pass2"])
        self.assertNotEqual(item["result"], "passed")
        self.assertIn("the record does not add up", item["reasons"])


if __name__ == "__main__":
    unittest.main()
