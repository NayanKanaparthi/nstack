"""Locked regressions for answering an E2 stop after its trailing verdict."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
LOOP_FILE = KIT_DIR / "scripts" / "loop.py"
FACTORY_FILE = KIT_DIR / "scripts" / "factory.py"
PYTHON = "/usr/bin/python3"

if not LOOP_FILE.is_file():
    raise unittest.SkipTest("E2 engine is not installed: skills/factory/scripts/loop.py is missing")


class FakeHooks:
    """Small deterministic boundary for real ``loop.run_piece`` calls."""

    def __init__(self, checks=(), checker=()):
        self.checks = list(checks)
        self.checker = list(checker)
        self.launches = []

    def launch(self, role, _prompt, **_fields):
        number = len(self.launches) + 1
        text = self.checker.pop(0) if role == "checker" and self.checker else ""
        answer = {"text": text, "session": "%s-session-%d" % (role, number),
                  "pid": 5100 + number, "company": "outside-fixture"}
        self.launches.append((role, answer))
        return answer

    def run_check(self, _node, _round):
        if not self.checks:
            raise AssertionError("loop requested more checks than the fixture supplied")
        return self.checks.pop(0)

    def now(self):
        return 0.0

    def stop_process(self, _pid):
        return None

    def process_alive(self, _pid):
        return True

    def files_hash(self, _paths):
        return "fixture-content-hash"

    def lock_test(self, _path, _sha256):
        return None

    def open_decision(self, _question):
        return None


class StopAnswerTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e2-stop-answer-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.repo = self.tmp / "repo"
        self.build = self.state / "runs" / "toy" / "loop"
        for folder in (self.home, self.repo, self.build / "messages"):
            folder.mkdir(parents=True)

        spec = importlib.util.spec_from_file_location("factory_e2_stop_answer_loop", str(LOOP_FILE))
        self.loop = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.loop)
        self.trace = self.build / "trace.jsonl"
        (self.build / "build.json").write_text(json.dumps(
            {"project": "toy", "id": "loop", "repo": str(self.repo)}) + "\n")
        self.env = dict(os.environ)
        self.env.update({"HOME": str(self.home), "FACTORY_HOME": str(self.state),
                         "FACTORY_BUILD": "toy/loop", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true"})
        self.spec = {
            "node": "P", "plain_name": "Piece P", "repo": str(self.repo),
            "build_dir": str(self.build), "started_by": "drive",
            "criteria": {"Gx.1": "The piece works"}, "max_rounds": 3,
            "max_minutes": 60, "no_progress_rounds": 2, "owns_files": ["one.txt"],
            "test_files": [], "builder_company": "inside-fixture",
            "checker_company": "outside-fixture",
        }

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def check(passed=(), failed=()):
        return {"exit_code": 0 if not failed else 1, "passed": list(passed),
                "failed": list(failed), "output": "fixture check"}

    @staticmethod
    def approved():
        return json.dumps({"verdict": "approved", "rubric_pass": ["Gx.1"],
                           "rubric_fail": []})

    def write_trace(self, lines):
        self.trace.write_text("".join(json.dumps(line) + "\n" for line in lines))

    def reopen(self, reason="owner answer"):
        return subprocess.run(
            [PYTHON, str(FACTORY_FILE), "reopen", "P", "--reason", reason],
            cwd=str(self.repo), env=self.env, capture_output=True, text=True, timeout=2)

    def test_G1_15_real_stop_can_be_answered_after_trailing_rejection_and_starts_next_round(self):
        """G1.15 a real stop remains answerable after its trailing rejected verdict."""
        stopped_spec = dict(self.spec)
        stopped_spec.update({"tests_by": "test-writer", "test_files": ["test_piece.py"]})
        stopped = self.loop.run_piece(
            stopped_spec, FakeHooks(checks=[self.check(["Gx.1"])]))
        self.assertEqual(stopped.get("loop_stop"), "no_test_file")

        lines = list(stopped["records"])
        stop_round = [line for line in lines if line.get("kind") == "loop_stop"][-1]["round"]
        lines.append({"kind": "verdict", "node": "P", "round": stop_round,
                      "verdict": "rejected", "rubric_pass": [],
                      "rubric_fail": ["Gx.1"], "judged_by": "kit", "sent_back": []})
        self.write_trace(lines)

        opened = self.reopen("tests are now available")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        reopened_lines = [json.loads(raw) for raw in self.trace.read_text().splitlines()]
        resumed = self.loop.run_piece(
            dict(self.spec, existing_records=reopened_lines),
            FakeHooks(checks=[self.check(["Gx.1"])], checker=[self.approved()]))
        new_rounds = [line["round"] for line in resumed["records"]
                      if line.get("kind") == "verdict"]
        self.assertEqual(new_rounds, [1])

    def test_G1_15_loop_stop_then_rejected_verdict_still_counts_as_stopped(self):
        """G1.15 loop_stop followed by a rejected verdict still counts as stopped."""
        self.write_trace([
            {"kind": "loop_stop", "node": "P", "round": 4, "reason": "no_test_file"},
            {"kind": "verdict", "node": "P", "round": 4, "verdict": "rejected",
             "rubric_pass": [], "rubric_fail": ["Gx.1"]},
        ])
        state, top, seen = self.loop._piece_state(self.build, "P")
        self.assertEqual((state, top, seen), ("stopped", 4, True))

    def test_G1_15_reopen_accepts_real_no_test_file_trace_with_trailing_waits_and_verdict(self):
        """G1.15 reopen accepts the real no-test-file record order after waits and verdict."""
        self.write_trace([
            {"kind": "drive_start", "node": "P", "round": 1},
            {"kind": "agent_call", "node": "P", "round": 1,
             "actor": "test-writer", "status": "running"},
            {"kind": "agent_call", "node": "P", "round": 1,
             "actor": "test-writer", "status": "done"},
            {"kind": "check", "node": "P", "round": 0},
            {"kind": "deviation", "node": "P", "failure_class": "test-wrong"},
            {"kind": "loop_stop", "node": "P", "round": 0,
             "reason": "no_test_file"},
            {"kind": "wait", "node": "P", "round": 0},
            {"kind": "wait", "node": "P", "round": 0},
            {"kind": "verdict", "node": "P", "round": 1,
             "verdict": "rejected", "judged_by": "kit"},
        ])

        reopened = self.reopen("the test file is ready")
        self.assertEqual(reopened.returncode, 0, reopened.stdout + reopened.stderr)

    def test_G1_15_reopen_accepts_failed_diagnosis_stop_but_refuses_later_round_work(self):
        """G1.15 reopen accepts a stopped diagnosis trace unless later-round work follows."""
        stopped = [
            {"kind": "deviation", "node": "P", "failure_class": "reopened",
             "reason": "owner supplied new evidence", "next_round": 5},
            {"kind": "agent_call", "node": "P", "round": 5,
             "actor": "stuck-diagnosis", "status": "running"},
            {"kind": "agent_call", "node": "P", "round": 5,
             "actor": "stuck-diagnosis", "status": "failed"},
            {"kind": "loop_stop", "node": "P", "round": 5,
             "reason": "no_outside_help"},
            {"kind": "wait", "node": "P", "round": 5},
            {"kind": "wait", "node": "P", "round": 5},
        ]
        rejected = {"kind": "verdict", "node": "P", "round": 6,
                    "verdict": "rejected", "judged_by": "kit"}
        self.write_trace(stopped + [rejected])

        reopened = self.reopen("outside diagnosis can run now")
        self.assertEqual(reopened.returncode, 0, reopened.stdout + reopened.stderr)

        later_work = [
            {"kind": "check", "node": "P", "round": 6},
            {"kind": "agent_call", "node": "P", "round": 6,
             "actor": "maker", "status": "running"},
        ]
        for work in later_work:
            with self.subTest(kind=work["kind"]):
                self.write_trace(stopped + [work, rejected])
                refused = self.reopen("outside diagnosis can run now")
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("still in progress",
                              (refused.stdout + refused.stderr).lower())

    def test_G1_15_rejected_without_loop_stop_is_still_in_progress(self):
        """G1.15 a rejected piece without loop_stop is still refused as in progress."""
        self.write_trace([
            {"kind": "verdict", "node": "P", "round": 2, "verdict": "rejected",
             "rubric_pass": [], "rubric_fail": ["Gx.1"]},
        ])
        refused = self.reopen()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("still in progress", (refused.stdout + refused.stderr).lower())


if __name__ == "__main__":
    unittest.main()
