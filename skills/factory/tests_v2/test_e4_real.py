"""Locked real-command acceptance tests for E4.

These tests deliberately do not import ``drive`` or provide hooks.  Every case
uses ``factory.py`` against a temporary git repository and lets the production
workspace, loop, role launcher, worktrees, merge code, and process controls run.
"""

import json
import os
import shlex
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests_v2 import v3_support


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
AGENT = TESTS_DIR / "fakes" / "e4r_agent.py"
CHECK = TESTS_DIR / "fakes" / "e4r_check.py"
PYTHON = "/usr/bin/python3"


class RealDriveCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e4-real-")
        self.tmp = Path(self._temporary.name)
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.fixture = self.tmp / "fixture"
        self.build = self.state / "runs" / "toy" / "real"
        for path in (self.repo, self.home, self.fixture, self.build / "messages"):
            path.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/real",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self._processes = []
        self._git("init", "-q")
        self._git("config", "user.name", "E4 fixture")
        self._git("config", "user.email", "e4" + chr(64) + "example.invalid")
        (self.repo / "README.md").write_text("fixture\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "fixture base")
        self.base_commit = self._git("rev-parse", "HEAD").stdout.strip()
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "real", "title": "E4 real path", "repo": str(self.repo),
        })
        (self.build / "trace.jsonl").write_text("")
        self.set_control()
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        for process in self._processes:
            self.stop_saved_process(process)
        for event in self.events():
            pid = event.get("pid")
            if event.get("event") == "start" and isinstance(pid, int):
                self.stop_saved_pid(pid)
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def _git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True,
                              text=True, check=True, timeout=4)

    def set_control(self, **values):
        self.write_json(self.fixture / "control.json", values)

    def configure(self, pieces, poll_s=0.08):
        runner = [PYTHON, str(AGENT), str(self.fixture)]
        config = {
            "project": "toy", "plan_dir": ".",
            "roles": {
                "maker": {"runner": "fixture", "model": "fixture-maker", "effort": "low"},
                "checker": {"runner": "fixture", "model": "fixture-checker", "effort": "low"},
            },
            "models": [
                {"name": "fixture-maker", "runner": "fixture", "company": "Fixture",
                 "level": 1, "free": False, "keeps_data": False},
                {"name": "fixture-checker", "runner": "fixture", "company": "Fixture",
                 "level": 1, "free": False, "keeps_data": False},
            ],
            "runners": {"fixture": {"cmd": runner, "retains_data": False}},
            "tests": {"fast": {"cmd": [PYTHON, str(CHECK), "--fast"], "timeout_s": 3}},
            "limits": {"max_agents": 3},
            "timers": {"poll_s": poll_s, "default_cmd_timeout_s": 4, "kill_grace_s": 0.08},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []}, "plain_words_ok": [],
        }
        self.write_json(self.repo / "factory.json", config)
        goals = []
        nodes = []
        for index, item in enumerate(pieces, 1):
            piece = item["id"]
            criterion = item.get("criterion", "G9.%d" % index)
            goals.append("| %s | People can see this fixture is ready. | The command proves it. |" % criterion)
            check_cmd = "%s %s %s %s" % (
                shlex.quote(PYTHON), shlex.quote(str(CHECK)), shlex.quote(criterion),
                shlex.quote(piece.lower() + ".txt"))
            nodes.extend([
                "  - id: %s" % piece,
                "    name: %s" % piece,
                "    plain_name: Part %s" % piece,
                "    purpose: Complete fixture part %s." % piece,
                "    depends_on: [%s]" % ", ".join(item.get("depends", [])),
                "    owns_files: [%s.txt]" % piece.lower(),
                "    test_files: []",
                "    check_cmd: %s" % json.dumps(check_cmd),
                "    criteria: [%s]" % criterion,
                "    max_rounds: %d" % item.get("max_rounds", 2),
                "    max_minutes: 1",
                "    no_progress_rounds: 2",
            ])
        (self.repo / "GOALS.md").write_text(
            "# Fixture goals\n\n## Criteria\n\n| Id | In plain words | Proof |\n"
            "|---|---|---|\n" + "\n".join(goals) + "\n")
        (self.repo / "GRAPH.yaml").write_text("nodes:\n" + "\n".join(nodes) + "\n")
        self._git("add", "factory.json", "GOALS.md", "GRAPH.yaml")
        self._git("commit", "-q", "-m", "fixture plan")
        v3_support.waive_plan_goals(self.repo, self.env)  # Factory v3: the owner's waiver, see v3_support
        self.base_commit = self._git("rev-parse", "HEAD").stdout.strip()

    def run_factory(self, *args, timeout=15):
        try:
            return subprocess.run([PYTHON, str(FACTORY), *args], cwd=str(self.repo), env=self.env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory %s exceeded %ss: %s" % (" ".join(args), timeout, exc))

    def start_factory(self, *args):
        process = subprocess.Popen([PYTHON, str(FACTORY), *args], cwd=str(self.repo), env=self.env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        self._processes.append(process)
        return process

    def trace(self):
        try:
            return [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines()
                    if line.strip()]
        except (OSError, ValueError):
            return []

    def events(self):
        try:
            return [json.loads(line) for line in (self.fixture / "events.jsonl").read_text().splitlines()
                    if line.strip()]
        except (OSError, ValueError):
            return []

    def wait_for(self, predicate, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.02)
        self.fail("timed out waiting for real-path fixture state")

    @staticmethod
    def peak_alive(events):
        points = []
        for event in events:
            if event.get("event") in ("start", "end"):
                points.append((event["at"], 1 if event["event"] == "start" else -1))
        alive = peak = 0
        for _at, change in sorted(points, key=lambda point: (point[0], -point[1])):
            alive += change
            peak = max(peak, alive)
        return peak

    @staticmethod
    def stop_saved_process(process):
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=1)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=1)

    @staticmethod
    def stop_saved_pid(pid):
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return

    @staticmethod
    def pid_alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except (ProcessLookupError, PermissionError):
            return False


class RealSchedulingTests(RealDriveCase):
    def test_G2_3_real_drive_caps_five_ready_pieces_at_three_agents(self):
        """G2.3 real drive keeps five ready pieces at no more than three live agents."""
        pieces = [{"id": name, "criterion": "G8.%d" % index}
                  for index, name in enumerate("ADEFG", 1)]
        self.configure(pieces)
        self.set_control(delay_s=0.3)
        result = self.run_factory("drive")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        makers = [event for event in self.events()
                  if event.get("event") == "start" and event.get("role") == "maker"]
        self.assertEqual({event["piece"] for event in makers}, set("ADEFG"))
        self.assertEqual(self.peak_alive(self.events()), 3, self.events())

    def test_G2_5_real_drive_parallel_merges_then_dependent_uses_combined_head(self):
        """G2.5 real A and B work separately; C starts only from both approved merge commits."""
        self.configure([
            {"id": "A", "criterion": "G8.1"},
            {"id": "B", "criterion": "G8.2"},
            {"id": "C", "criterion": "G8.3", "depends": ["A", "B"]},
        ])
        self.set_control(delay_s=0.3)
        result = self.run_factory("drive")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        events = self.events()
        starts = {event["piece"]: event for event in events
                  if event.get("event") == "start" and event.get("role") == "maker"}
        ends = {event["piece"]: event for event in events
                if event.get("event") == "end" and event.get("role") == "maker"}
        self.assertLess(starts["A"]["at"], ends["B"]["at"])
        self.assertLess(starts["B"]["at"], ends["A"]["at"])
        self.assertNotEqual(starts["A"]["cwd"], starts["B"]["cwd"])
        trace = self.trace()
        merges = [line for line in trace if line.get("kind") == "merge"]
        self.assertEqual({line.get("node") for line in merges[:2]}, {"A", "B"})
        c_start = next(line for line in trace
                       if line.get("kind") == "drive_start" and line.get("node") == "C")
        combined_head = merges[1].get("commit")
        self.assertEqual(c_start.get("base"), combined_head)
        self.assertEqual(starts["C"].get("head"), combined_head)
        subjects = self._git("log", "--format=%s", "%s..HEAD" % self.base_commit).stdout.splitlines()
        self.assertEqual(subjects.count("factory: A approved"), 1)
        self.assertEqual(subjects.count("factory: B approved"), 1)


class RealLaunchRecordTests(RealDriveCase):
    def test_G1_2_real_launch_has_one_complete_call_identity_per_program(self):
        """G1.2 each real launch has one call with piece, round, pid, and started_by drive."""
        self.configure([{"id": "A", "criterion": "G1.2"}])
        result = self.run_factory("drive")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        launches = [line for line in self.trace()
                    if line.get("kind") == "agent_call" and line.get("status") == "running"]
        fake_starts = [event for event in self.events() if event.get("event") == "start"]
        self.assertEqual(len(launches), len(fake_starts), self.trace())
        self.assertEqual(len({line.get("call") for line in launches}), len(launches))
        for line in launches:
            self.assertEqual(line.get("node"), "A")
            self.assertEqual(line.get("round"), 1)
            self.assertIsInstance(line.get("pid"), int)
            self.assertEqual(line.get("started_by"), "drive")

    def test_G1_2_real_nonzero_launch_is_failure_not_a_completed_round(self):
        """G1.2 a real nonzero agent launch is recorded failed and does not consume a round."""
        self.configure([{"id": "A", "criterion": "G1.2", "max_rounds": 1}])
        self.set_control(fail=["A"])
        result = self.run_factory("drive")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        trace = self.trace()
        failed = [line for line in trace
                  if line.get("kind") == "agent_call" and line.get("status") == "failed"]
        self.assertEqual(len(failed), 1, trace)
        opened = next(line for line in trace if line.get("kind") == "agent_call" and
                      line.get("span_id") == failed[0].get("span_id") and
                      line.get("status") == "running")
        self.assertEqual(opened.get("node"), "A")
        self.assertEqual(opened.get("round"), 1)
        self.assertIsInstance(opened.get("pid"), int)
        self.assertEqual(opened.get("started_by"), "drive")
        self.assertFalse([line for line in trace if line.get("node") == "A" and
                          line.get("kind") in ("check", "verdict")], trace)


class RealRestartAndStopTests(RealDriveCase):
    def test_G1_16_real_two_crashes_keep_independent_piece_on_its_real_base(self):
        """G1.16 independent B survives crashes around A's approval/merge on its real base."""
        self.configure([
            {"id": "A", "criterion": "G8.1"},
            {"id": "B", "criterion": "G8.2"},
        ], poll_s=0.5)
        self.set_control(wait=["B"])

        before_merge = self.start_factory("drive")
        self.wait_for(lambda: any(line.get("kind") == "verdict" and
                                  line.get("node") == "A" and
                                  line.get("verdict") == "approved"
                                  for line in self.trace()))
        self.assertFalse(any(line.get("kind") == "merge" and line.get("node") == "A"
                             for line in self.trace()))
        os.killpg(before_merge.pid, signal.SIGTERM)
        before_merge.wait(timeout=2)

        after_approval = self.start_factory("drive")
        self.wait_for(lambda: (any(line.get("kind") == "merge" and
                                   line.get("node") == "A" for line in self.trace()) and
                               len([line for line in self.trace()
                                    if line.get("kind") == "drive_start" and
                                    line.get("node") == "B"]) >= 2 and
                               any(event.get("event") == "start" and
                                   event.get("piece") == "B" and
                                   event.get("role") == "maker" and
                                   self.pid_alive(event["pid"])
                                   for event in self.events())))
        os.killpg(after_approval.pid, signal.SIGTERM)
        after_approval.wait(timeout=2)

        self.set_control()
        restarted = self.run_factory("drive")
        self.assertEqual(restarted.returncode, 0, restarted.stdout + restarted.stderr)
        trace = self.trace()
        b_starts = [line for line in trace
                    if line.get("kind") == "drive_start" and line.get("node") == "B"]
        self.assertGreaterEqual(len(b_starts), 3, trace)
        # Factory step 2: a copy is brought up to the latest finished work when its piece starts, so
        # once A is merged B's copy holds A's merge; every start names the copy's real base then.
        a_merge = [line for line in trace if line.get("kind") == "merge" and line.get("node") == "A"][0]["commit"]
        self.assertEqual(b_starts[0].get("base"), self.base_commit, b_starts)
        self.assertTrue(all(line.get("base") in (self.base_commit, a_merge) for line in b_starts), b_starts)
        self.assertEqual(b_starts[-1].get("base"), a_merge, b_starts)
        b_verdicts = [line for line in trace
                      if line.get("kind") == "verdict" and line.get("node") == "B"]
        self.assertEqual(b_verdicts[-1].get("verdict"), "approved", b_verdicts)
        self.assertFalse([line for line in b_verdicts
                          if "OWN" in (line.get("rubric_fail") or [])], b_verdicts)
        b_merges = [line for line in trace
                    if line.get("kind") == "merge" and line.get("node") == "B"]
        self.assertEqual(len(b_merges), 1, b_merges)
        self.assertEqual(b_merges[0].get("paths"), ["b.txt"])

    def test_G1_16_real_restart_merges_approved_piece_before_dependent_and_keeps_call_ids(self):
        """G1.16 restart after approval merges/tests first, then starts dependents without reused calls."""
        self.configure([
            {"id": "A", "criterion": "G8.1"},
            {"id": "B", "criterion": "G8.2", "depends": ["A"]},
        ], poll_s=0.5)
        driver = self.start_factory("drive")
        self.wait_for(lambda: any(line.get("kind") == "verdict" and line.get("node") == "A" and
                                  line.get("verdict") == "approved" for line in self.trace()))
        self.assertFalse(any(line.get("kind") == "merge" and line.get("node") == "A"
                             for line in self.trace()))
        os.killpg(driver.pid, signal.SIGTERM)
        driver.wait(timeout=2)
        restarted = self.run_factory("drive")
        self.assertEqual(restarted.returncode, 0, restarted.stdout + restarted.stderr)
        trace = self.trace()
        merge_at = next(index for index, line in enumerate(trace)
                        if line.get("kind") == "merge" and line.get("node") == "A")
        tests_at = next(index for index, line in enumerate(trace)
                        if line.get("kind") == "tests_run" and line.get("node") == "A")
        b_at = next(index for index, line in enumerate(trace)
                    if line.get("kind") == "drive_start" and line.get("node") == "B")
        self.assertLess(merge_at, tests_at)
        self.assertLess(tests_at, b_at)
        calls = [line.get("call") for line in trace
                 if line.get("kind") == "agent_call" and line.get("status") == "running"]
        self.assertNotIn(None, calls)
        self.assertEqual(len(calls), len(set(calls)), calls)

    def test_G2_11_real_stop_refuses_a_call_whose_process_already_ended(self):
        """G2.11 real factory stop refuses an ended call instead of reporting it stopped."""
        self.configure([{"id": "A", "criterion": "G2.11"}])
        driven = self.run_factory("drive")
        self.assertEqual(driven.returncode, 0, driven.stdout + driven.stderr)
        call = next(line["call"] for line in self.trace()
                    if line.get("kind") == "agent_call" and line.get("status") == "running")
        stopped = self.run_factory("stop", call)
        self.assertNotEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        words = (stopped.stdout + stopped.stderr).lower()
        self.assertTrue("not running" in words or "ended" in words, words)

    def test_G2_12_real_stop_driver_launches_nothing_more_and_leaves_no_agent(self):
        """G2.12 real stop --driver prevents later launches and leaves no fake agent alive."""
        pieces = [{"id": name, "criterion": "G8.%d" % index}
                  for index, name in enumerate("ABCDE", 1)]
        self.configure(pieces, poll_s=0.05)
        self.set_control(wait=["*"])
        driver = self.start_factory("drive")
        self.wait_for(lambda: len([event for event in self.events()
                                  if event.get("event") == "start"]) >= 3)
        stopped = self.run_factory("stop", "--driver", timeout=4)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        driver.wait(timeout=12)
        starts_after_stop = [event for event in self.events() if event.get("event") == "start"]
        time.sleep(0.15)
        self.assertEqual([event for event in self.events() if event.get("event") == "start"],
                         starts_after_stop)
        live = [event["pid"] for event in starts_after_stop if self.pid_alive(event["pid"])]
        self.assertEqual(live, [], "fake agents left alive after stop --driver: %r" % live)


if __name__ == "__main__":
    unittest.main()
