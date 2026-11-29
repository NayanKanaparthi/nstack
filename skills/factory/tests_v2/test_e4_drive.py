"""Acceptance tests for E4, the graph driver and workspace boundary.

The driver seam is ``drive.run_driver(spec, hooks) -> result``.  Hooks provide
only machine effects (worktree creation, a controllable worker, merge, tests,
clock and process operations).  Scheduling, records, ownership gates, restart
recovery and exit reasons remain production policy in drive.py.
"""

import importlib.util
import json
import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
DRIVE_FILE = KIT_DIR / "scripts" / "drive.py"
LOOP_FILE = KIT_DIR / "scripts" / "loop.py"
FACTORY_FILE = KIT_DIR / "scripts" / "factory.py"
FAKE_AGENT = TESTS_DIR / "fakes" / "e4_agent.py"
ROUND_AGENT = TESTS_DIR / "fakes" / "partb_e4_round.py"
PYTHON = "/usr/bin/python3"

if not DRIVE_FILE.is_file():
    raise unittest.SkipTest("E4 engine is not installed: skills/factory/scripts/drive.py is missing")


def records(result, kind):
    return [item for item in result.get("records", []) if item.get("kind") == kind]


class FakeDriveHooks:
    """A deterministic machine boundary with no model or network calls."""

    def __init__(self, root, outcomes=None, release_after=None, tests=None, stop_after=None):
        self.root = Path(root)
        self.agent_record = self.root / "fake-agents.jsonl"
        self.outcomes = dict(outcomes or {})
        self.release_after = dict(release_after or {})
        self.test_results = list(tests or [{"exit_code": 0,
                                            "groups": {"os": "ok", "kit": "ok", "v2": "ok"}}])
        self.starts = []
        self.polls = 0
        self.piece_polls = {}
        self.active = {}
        self.worktrees = []
        self.merges = []
        self.tests = []
        self.stopped = []
        self.real_pids = set()
        self.round_records = {}
        self.closed_polls = []
        self.peak_open = 0
        self.now_value = 100.0
        self.stop_after = stop_after

    def create_worktree(self, piece, base_commit, destination):
        path = Path(destination)
        path.mkdir(parents=True, exist_ok=True)
        (path / ".fixture-base").write_text(str(base_commit) + "\n")
        self.worktrees.append({"piece": piece, "base": base_commit, "path": str(path)})
        return str(path)

    def start_piece(self, piece, worktree, started_by="drive", round_number=1):
        round_record = self.root / ("partb-%x-%s-round.jsonl" % (id(self), piece))
        self.round_records[piece] = round_record
        completed = subprocess.run(
            [PYTHON, str(ROUND_AGENT), "--record", str(round_record),
             "--piece", piece, "--round", str(round_number)], cwd=str(worktree),
            env={"HOME": str(self.root / "home"), "FACTORY_HOME": str(self.root / "state")},
            capture_output=True, text=True, timeout=1)
        item = {"piece": piece, "pid": 5100 + len(self.starts), "session": "%s-session" % piece,
                "started_by": started_by, "round": round_number, "start": self.now_value,
                "exit_code": completed.returncode}
        item["open_before"] = len(self.active)
        item["poll_at_start"] = self.polls
        self.starts.append(item)
        self.active[piece] = item
        self.peak_open = max(self.peak_open, len(self.active))
        return dict(item)

    def poll_piece(self, piece):
        self.polls += 1
        self.piece_polls[piece] = self.piece_polls.get(piece, 0) + 1
        threshold = self.release_after.get(piece, 0)
        if self.piece_polls[piece] < threshold:
            return None
        self.active.pop(piece, None)
        self.closed_polls.append(self.polls)
        outcome = dict(self.outcomes.get(piece, {}))
        outcome.setdefault("verdict", "approved")
        outcome.setdefault("round", 1)
        outcome.setdefault("rubric_pass", ["G.fixture"])
        outcome.setdefault("rubric_fail", [])
        outcome.setdefault("content_hash", "%s-hash" % piece)
        round_record = self.round_records[piece]
        if "records" not in outcome:
            outcome["records"] = [json.loads(line) for line in round_record.read_text().splitlines()]
        return outcome

    def changed_paths(self, piece, _worktree):
        return list(self.outcomes.get(piece, {}).get("changed_paths", ["%s.txt" % piece.lower()]))

    def merge_files(self, piece, worktree, paths):
        self.merges.append({"piece": piece, "worktree": worktree, "paths": list(paths)})
        return "%s-commit" % piece.lower()

    def run_fast_tests(self, times=1):
        self.tests.append(times)
        if self.test_results:
            return self.test_results.pop(0)
        return {"exit_code": 0, "groups": {"os": "ok", "kit": "ok", "v2": "ok"}}

    def process_alive(self, pid):
        return any(item["pid"] == pid for item in self.active.values())

    def stop_process_group(self, pid):
        self.stopped.append(pid)
        if pid in self.real_pids:
            os.killpg(pid, signal.SIGTERM)
        for piece, item in list(self.active.items()):
            if item["pid"] == pid:
                self.active.pop(piece)

    def now(self):
        self.now_value += 0.01
        return self.now_value

    def driver_stop_requested(self):
        return self.stop_after is not None and self.polls >= self.stop_after

    def stop_requested(self):
        return self.driver_stop_requested()


class E4Case(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e4-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.repo = self.tmp / "repo"
        self.build = self.state / "runs" / "toy" / "drive"
        for folder in (self.home, self.repo, self.build / "messages"):
            folder.mkdir(parents=True)
        module_spec = importlib.util.spec_from_file_location("factory_e4_drive", str(DRIVE_FILE))
        self.module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(self.module)
        self.run_driver = getattr(self.module, "run_driver", None)
        if not callable(self.run_driver):
            self.fail("E4 contract missing: drive.py must define run_driver(spec, hooks)")
        self.spec = {
            "project": "toy", "build": "drive", "repo": str(self.repo),
            "build_dir": str(self.build), "kit_dir": str(self.tmp / "installed-kit"),
            "kit_commit": "kit-commit", "build_commit": "base-commit", "max_agents": 3,
            "poll_s": 0.001,
            "pieces": [
                {"id": "A", "depends_on": [], "owns_files": ["a.txt"],
                 "test_files": [], "criteria": ["G.fixture"]},
                {"id": "B", "depends_on": ["A"], "owns_files": ["b.txt"],
                 "test_files": [], "criteria": ["G.fixture"]},
            ],
        }

    def tearDown(self):
        self._temporary.cleanup()

    def execute(self, hooks, **changes):
        spec = dict(self.spec)
        spec.update(changes)
        return self.run_driver(spec, hooks)

    def command_env(self):
        env = dict(os.environ)
        env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state),
                    "FACTORY_BUILD": "toy/drive", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
                    "PYTHONDONTWRITEBYTECODE": "1"})
        (self.build / "build.json").write_text(json.dumps({"project": "toy", "id": "drive",
                                                            "repo": str(self.repo)}) + "\n")
        (self.build / "trace.jsonl").touch()
        graph = ("nodes:\n"
                 "  - id: A\n    depends_on: []\n    owns_files: [a.txt]\n"
                 "    criteria: [G.fixture]\n    max_rounds: 3\n"
                 "    max_minutes: 60\n    no_progress_rounds: 2\n"
                 "  - id: B\n    depends_on: [A]\n    owns_files: [b.txt]\n"
                 "    criteria: [G.fixture]\n    max_rounds: 3\n"
                 "    max_minutes: 60\n    no_progress_rounds: 2\n")
        (self.build / "GRAPH.yaml").write_text(graph)
        (self.repo / "GRAPH.yaml").write_text(graph)
        (self.repo / "factory.json").write_text(json.dumps({
            "project": "toy", "plan_dir": ".",
            "roles": {"maker": {"runner": "fixture", "model": "fixture-model"}},
            "runners": {"fixture": {"command": ["/usr/bin/true"], "retains_data": False}},
            "vendors": {"required": [], "optional": []}, "plain_words_ok": [],
        }) + "\n")
        return env


class RoundAndRestartTests(E4Case):
    def test_G1_2_drive_runs_builder_check_checker_round_without_intervention(self):
        """G1.2 the driver runs the real two-round loop with only machine effects faked."""
        self.assertTrue(LOOP_FILE.is_file(), "the driver needs the real E2 loop")
        loop_spec = importlib.util.spec_from_file_location("partb_real_loop", str(LOOP_FILE))
        loop_module = importlib.util.module_from_spec(loop_spec)
        loop_spec.loader.exec_module(loop_module)
        fake_spec = importlib.util.spec_from_file_location(
            "partb_e2_fakes", str(TESTS_DIR / "test_e2_loop.py"))
        fake_module = importlib.util.module_from_spec(fake_spec)
        fake_spec.loader.exec_module(fake_module)

        outer = self

        class RealLoopHooks(FakeDriveHooks):
            def start_piece(inner, piece, worktree, started_by="drive", round_number=1):
                call = super(RealLoopHooks, inner).start_piece(
                    piece, worktree, started_by=started_by, round_number=round_number)
                if piece == "A":
                    checks = [fake_module.E2Case.check(["G.fixture"], ["G.retry"]),
                              fake_module.E2Case.check(["G.fixture", "G.retry"])]
                    criteria = {"G.fixture": "Fixture rule", "G.retry": "Retry rule"}
                else:
                    checks = [fake_module.E2Case.check(["G.fixture"])]
                    criteria = {"G.fixture": "Fixture rule"}
                checker = [fake_module.E2Case.verdict(
                    list(criteria), [], approved=True, session="checker-%s" % piece)]
                loop_hooks = fake_module.FakeLoopHooks(
                    outer.tmp, checks=checks, checker=checker,
                    sessions={"builder": "builder-%s" % piece,
                              "checker": "checker-%s" % piece})
                piece_build = outer.build / ("piece-" + piece)
                (piece_build / "messages").mkdir(parents=True, exist_ok=True)
                loop_result = loop_module.run_piece({
                    "node": piece, "plain_name": "Piece " + piece,
                    "repo": worktree, "build_dir": str(piece_build), "started_by": "drive",
                    "criteria": criteria, "max_rounds": 3, "max_minutes": 60,
                    "no_progress_rounds": 3, "owns_files": [], "test_files": [],
                    "builder_company": "inside-fixture",
                    "checker_company": "outside-fixture",
                }, loop_hooks)
                final = [line for line in loop_result["records"]
                         if line.get("kind") == "verdict"][-1]
                inner.outcomes[piece] = dict(final, records=loop_result["records"])
                return call

        hooks = RealLoopHooks(self.tmp)
        result = self.execute(hooks)
        for round_number, checker_count in ((1, 0), (2, 1)):
            lines = [line for line in result["records"]
                     if line.get("node") == "A" and line.get("round") == round_number]
            calls = [line for line in lines if line.get("kind") == "agent_call"]
            maker_calls = {line.get("call") or line.get("span_id") for line in calls
                           if line.get("actor") == "maker"}
            checker_calls = {line.get("call") or line.get("span_id") for line in calls
                             if line.get("actor") == "checker"}
            self.assertNotIn(None, maker_calls | checker_calls)
            self.assertEqual(len(maker_calls), 1)
            self.assertEqual(len(checker_calls), checker_count)
            self.assertFalse([line for line in calls
                              if line.get("actor") not in ("maker", "checker")])
            self.assertEqual(len([line for line in lines if line.get("kind") == "check"]), 1)
            self.assertEqual(len([line for line in lines if line.get("kind") == "verdict"]), 1)
            self.assertTrue(all(line.get("started_by") == "drive" for line in lines
                                if line["kind"] == "agent_call"))

    def test_G1_16_restart_skips_verdict_round_and_closes_gone_process(self):
        """G1.16 restart resumes the record, never reruns a verdict round, and closes a gone call."""
        existing = [
            {"kind": "agent_call", "node": "A", "round": 1, "status": "running", "pid": 99991},
            {"kind": "verdict", "node": "A", "round": 1, "verdict": "approved",
             "content_hash": "a-hash"},
            {"kind": "agent_call", "node": "B", "round": 1, "status": "running", "pid": 99992},
        ]
        hooks = FakeDriveHooks(self.tmp, outcomes={"B": {"verdict": "approved", "round": 2}})
        result = self.execute(hooks, existing_records=existing)
        self.assertNotIn("A", [item["piece"] for item in hooks.starts])
        closed = [line for line in result["records"] if line.get("pid") == 99992 and line.get("status") == "stopped"]
        self.assertEqual(len(closed), 1)
        self.assertTrue(closed[0].get("reason"))


class SchedulingTests(E4Case):
    def test_G2_3_driver_caps_three_calls_and_fills_slot_within_two_polls(self):
        """G2.3 five ready pieces never exceed three open calls and refill within two polls."""
        pieces = [{"id": name, "depends_on": [], "owns_files": [name.lower() + ".txt"],
                   "test_files": [], "criteria": ["G.fixture"]} for name in "ABCDE"]
        hooks = FakeDriveHooks(self.tmp, release_after={"A": 2, "B": 4, "C": 6, "D": 8, "E": 10})
        self.execute(hooks, pieces=pieces)
        self.assertEqual(hooks.peak_open, 3)
        self.assertTrue(all(item["open_before"] < 3 for item in hooks.starts),
                        "a fourth worker must not start before one of the first three closes")
        for start in hooks.starts[3:]:
            prior_closes = [poll for poll in hooks.closed_polls if poll <= start["poll_at_start"]]
            self.assertTrue(prior_closes)
            self.assertLessEqual(start["poll_at_start"] - max(prior_closes), 2)

    def test_G2_5_dependency_approval_precedes_first_dependent_start(self):
        """G2.5 a dependent piece starts only after every dependency approval."""
        result = self.execute(FakeDriveHooks(self.tmp))
        approved = next(line for line in records(result, "verdict")
                        if line.get("node") == "A" and line.get("verdict") == "approved")
        b_start = next(line for line in records(result, "agent_call")
                       if line.get("node") == "B" and line.get("status") == "running")
        self.assertGreater(b_start["at"], approved["at"])

    def test_G2_6_out_of_order_and_hand_launch_require_reason_and_deviation(self):
        """G2.6 out-of-order start and by-hand run refuse no reason, then record why and who."""
        env = self.command_env()
        refused = subprocess.run([PYTHON, str(FACTORY_FILE), "start", "B"], cwd=str(self.repo), env=env,
                                 capture_output=True, text=True, timeout=2)
        self.assertNotEqual(refused.returncode, 0)
        self.assertRegex(refused.stdout + refused.stderr, r"\bA\b")
        allowed = subprocess.run([PYTHON, str(FACTORY_FILE), "start", "B", "--out-of-order",
                                  "--reason", "owner-directed fixture"], cwd=str(self.repo), env=env,
                                 capture_output=True, text=True, timeout=2)
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        run_refused = subprocess.run([PYTHON, str(FACTORY_FILE), "run", "--role", "maker",
                                      "--node", "B"], cwd=str(self.repo), env=env,
                                     capture_output=True, text=True, timeout=2)
        self.assertNotEqual(run_refused.returncode, 0)
        run_allowed = subprocess.run([PYTHON, str(FACTORY_FILE), "run", "--role", "maker",
                                      "--node", "B", "--by-hand", "--reason",
                                      "owner requested manual retry"],
                                     cwd=str(self.repo), env=env, capture_output=True, text=True,
                                     timeout=2)
        self.assertEqual(run_allowed.returncode, 0, run_allowed.stdout + run_allowed.stderr)
        lines = [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines()]
        deviations = [line for line in lines if line.get("kind") == "deviation"]
        self.assertEqual(len(deviations), 2)
        self.assertEqual({line.get("reason") for line in deviations},
                         {"owner-directed fixture", "owner requested manual retry"})
        self.assertTrue(all(line.get("piece") == "B" and line.get("who") for line in deviations))
        self.assertTrue(all(isinstance(line.get("rule"), str) and line["rule"].strip()
                            for line in deviations))
        hand_calls = [line for line in lines if line.get("kind") == "agent_call" and
                      line.get("node") == "B" and line.get("started_by") == "hand"]
        self.assertEqual(len(hand_calls), 1)


class WorkspaceAndMergeTests(E4Case):
    def test_G2_8_piece_gets_own_worktree_and_foreign_change_fails_OWN(self):
        """G2.8 each piece has its own dependency-based copy and foreign changes fail OWN without merge."""
        outcomes = {"A": {"verdict": "approved", "changed_paths": ["a.txt", "foreign.txt"]},
                    "B": {"verdict": "approved"}}
        hooks = FakeDriveHooks(self.tmp, outcomes=outcomes)
        result = self.execute(hooks)
        own = [line for line in records(result, "verdict") if "OWN" in line.get("rubric_fail", [])]
        self.assertTrue(own)
        self.assertIn("foreign.txt", json.dumps(own[0].get("sent_back")))
        self.assertNotIn("A", [item["piece"] for item in hooks.merges])

    def test_G2_8_two_worktrees_use_dependency_base_and_allow_owned_folder_and_tests(self):
        """G2.8 A and B get separate copies; owned folders and declared test files may merge."""
        pieces = [
            {"id": "A", "depends_on": [], "owns_files": ["owned/"],
             "test_files": ["tests/test_a.py"], "criteria": ["G.fixture"]},
            {"id": "B", "depends_on": ["A"], "owns_files": ["b.txt"],
             "test_files": [], "criteria": ["G.fixture"]},
        ]
        outcomes = {
            "A": {"verdict": "approved",
                  "changed_paths": ["owned/new.txt", "tests/test_a.py"]},
            "B": {"verdict": "approved", "changed_paths": ["b.txt"]},
        }
        hooks = FakeDriveHooks(self.tmp, outcomes=outcomes)
        result = self.execute(hooks, pieces=pieces)
        self.assertEqual([item["piece"] for item in hooks.merges], ["A", "B"])
        self.assertFalse([line for line in records(result, "verdict")
                          if "OWN" in line.get("rubric_fail", [])])
        self.assertEqual(len({item["path"] for item in hooks.worktrees}), 2)
        bases = {item["piece"]: item["base"] for item in hooks.worktrees}
        self.assertEqual(bases, {"A": "base-commit", "B": "a-commit"})
        for item in hooks.worktrees:
            marker = Path(item["path"]) / ".fixture-base"
            self.assertEqual(marker.read_text().strip(), item["base"])

    def test_G2_9_approval_merges_owned_files_runs_fast_tests_and_blocks_on_failure(self):
        """G2.9 approved files merge, tests_run records groups, and test failure sends back and blocks waiters."""
        hooks = FakeDriveHooks(self.tmp, tests=[{"exit_code": 1,
                                                "groups": {"os": "ok", "kit": "FAIL", "v2": "ok"},
                                                "output": "kit group failed"}])
        result = self.execute(hooks)
        self.assertEqual([item["piece"] for item in hooks.merges], ["A"])
        test_line = records(result, "tests_run")[0]
        self.assertEqual(test_line["exit_code"], 1)
        self.assertEqual(test_line["groups"]["kit"], "FAIL")
        self.assertIn("seconds", test_line)
        self.assertEqual(result["piece_states"]["A"], "sent_back")
        self.assertNotIn("B", [item["piece"] for item in hooks.starts])

    def test_G2_9_manual_tests_times_runs_exact_count(self):
        """G2.9 factory tests --times N runs and records the fast suite exactly N times."""
        run_tests = getattr(self.module, "run_tests", None)
        self.assertTrue(callable(run_tests), "drive.py must expose run_tests(spec, hooks, times)")
        hooks = FakeDriveHooks(self.tmp, tests=[{"exit_code": 0, "groups": {}}] * 3)
        result = run_tests(self.spec, hooks, times=3)
        self.assertEqual(hooks.tests, [1, 1, 1])
        self.assertEqual(len(records(result, "tests_run")), 3)

    def test_G2_10_drive_refuses_self_owned_kit_and_records_source_commit(self):
        """G2.10 drive refuses pieces owning its live kit and every accepted start records kit commit."""
        unsafe = [{"id": "KIT", "depends_on": [],
                   "owns_files": ["skills/factory/scripts/drive.py"], "test_files": [],
                   "criteria": ["G.fixture"]}]
        hooks = FakeDriveHooks(self.tmp)
        refused = self.execute(hooks, pieces=unsafe, kit_dir=str(self.repo / "skills" / "factory"))
        self.assertNotEqual(refused["exit_code"], 0)
        self.assertFalse(hooks.starts)
        safe = self.execute(FakeDriveHooks(self.tmp))
        starts = records(safe, "drive_start")
        self.assertTrue(starts)
        self.assertTrue(all(line["kit_folder"] == self.spec["kit_dir"] and
                            line["commit"] == "kit-commit" for line in starts))


class StopAndExitTests(E4Case):
    def test_G2_11_stop_targets_one_process_group_and_refuses_other_build(self):
        """G2.11 stop kills only the recorded process group and refuses another build's call."""
        own = subprocess.Popen([PYTHON, str(FAKE_AGENT), "--record", str(self.tmp / "own.jsonl"),
                                "--piece", "own", "--mode", "wait"], start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        beside = subprocess.Popen([PYTHON, str(FAKE_AGENT), "--record", str(self.tmp / "beside.jsonl"),
                                   "--piece", "beside", "--mode", "wait"], start_new_session=True,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: self._stop_saved_pid(own))
        self.addCleanup(lambda: self._stop_saved_pid(beside))
        stop_call = getattr(self.module, "stop_call", None)
        self.assertTrue(callable(stop_call), "drive.py must expose stop_call(call, build, hooks)")
        hook = FakeDriveHooks(self.tmp)
        hook.active["own"] = {"pid": own.pid}
        hook.real_pids.add(own.pid)
        stopped = stop_call({"call": "A.maker.1", "pid": own.pid, "build": "toy/drive"},
                            "toy/drive", hook)
        self.assertEqual(stopped, 0)
        self.assertIn(own.pid, hook.stopped)
        own.wait(timeout=1)
        self.assertIsNotNone(own.returncode)
        self.assertIsNone(beside.poll(), "the beside process must remain alive")
        refused = stop_call({"call": "X.maker.1", "pid": beside.pid, "build": "other/build"},
                            "toy/drive", hook)
        self.assertNotEqual(refused, 0)
        self.assertNotIn(beside.pid, hook.stopped)

    @staticmethod
    def _stop_saved_pid(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=1)

    def test_G2_12_drive_exit_codes_and_plain_reasons_cover_all_terminal_states(self):
        """G2.12 drive exits 0 done, 3 owner-blocked, or 4 driver-stopped with one plain reason."""
        loop_spec = importlib.util.spec_from_file_location("partb_blocking_loop", str(LOOP_FILE))
        loop_module = importlib.util.module_from_spec(loop_spec)
        loop_spec.loader.exec_module(loop_module)
        fake_spec = importlib.util.spec_from_file_location(
            "partb_blocking_fakes", str(TESTS_DIR / "test_e2_loop.py"))
        fake_module = importlib.util.module_from_spec(fake_spec)
        fake_spec.loader.exec_module(fake_module)
        outer = self

        class OwnerBlockedHooks(FakeDriveHooks):
            def start_piece(inner, piece, worktree, started_by="drive", round_number=1):
                call = super(OwnerBlockedHooks, inner).start_piece(
                    piece, worktree, started_by=started_by, round_number=round_number)
                loop_hooks = fake_module.FakeLoopHooks(
                    outer.tmp, checks=[fake_module.E2Case.check([], ["G.fixture"])])
                piece_build = outer.build / ("blocked-" + piece)
                (piece_build / "messages").mkdir(parents=True, exist_ok=True)
                stopped = loop_module.run_piece({
                    "node": piece, "plain_name": "Piece " + piece, "repo": worktree,
                    "build_dir": str(piece_build), "started_by": "drive",
                    "criteria": {"G.fixture": "Fixture rule"}, "max_rounds": 1,
                    "max_minutes": 60, "no_progress_rounds": 3,
                    "owns_files": [], "test_files": [], "dependents": ["B"],
                    "builder_company": "inside-fixture",
                    "checker_company": "outside-fixture",
                }, loop_hooks)
                final = [line for line in stopped["records"] if line.get("kind") == "verdict"][-1]
                inner.outcomes[piece] = dict(stopped, **final)
                inner.outcomes[piece]["records"] = stopped["records"]
                inner.outcomes[piece]["open_decision"] = len(loop_hooks.questions) == 1
                return call

        cases = (
            (FakeDriveHooks(self.tmp), 0, "done"),
            (OwnerBlockedHooks(self.tmp), 3, "owner"),
            (FakeDriveHooks(self.tmp, release_after={"A": 99}, stop_after=1), 4, "stopped"),
        )
        for hooks, code, word in cases:
            with self.subTest(code=code):
                result = self.execute(hooks)
                self.assertEqual(result["exit_code"], code)
                lines = [line for line in result["message"].splitlines() if line.strip()]
                self.assertEqual(len(lines), 1)
                self.assertIn(word, lines[0].lower())


if __name__ == "__main__":
    unittest.main()
