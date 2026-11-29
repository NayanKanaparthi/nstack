"""Acceptance tests for V1, the page-ready loop facts command.

The public seam is ``factory loop --json``.  Its ``rounds`` list is deliberately
flat so a page can group or sort it without reconstructing facts from the raw
append-only trace.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
PYTHON = "/usr/bin/python3"


class LoopViewCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-v1-loopview-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        self.build = self.state / "runs" / "toy" / "v1"
        for folder in (self.home, self.project, self.build):
            folder.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/v1",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "v1", "title": "Loop view fixture",
            "repo": str(self.project),
        })
        self.write_trace([
            {"kind": "agent_call", "actor": "maker", "node": "A", "round": 1,
             "span_id": "a1", "status": "running", "start": "2026-11-28T10:00:00Z"},
            {"kind": "agent_call", "actor": "maker", "node": "B", "round": 1,
             "span_id": "b1", "status": "running", "start": "2026-11-28T10:01:00Z"},
            {"span_id": "b1", "status": "done", "end": "2026-11-28T10:04:00Z",
             "duration_s": 180},
            {"kind": "verdict", "node": "B", "round": 1, "verdict": "rejected",
             "rubric_pass": [], "rubric_fail": ["GB.1"],
             "sent_back": ["B still needs its empty-state copy."],
             "start": "2026-11-28T10:04:00Z"},
            {"kind": "loop_stop", "node": "B", "round": 1, "reason": "round_limit",
             "start": "2026-11-28T10:04:01Z"},
            {"span_id": "a1", "status": "done", "end": "2026-11-28T10:05:00Z",
             "duration_s": 300},
            {"kind": "verdict", "node": "A", "round": 1, "verdict": "rejected",
             "rubric_pass": ["GA.1"], "rubric_fail": ["GA.2"],
             "sent_back": ["A needs the retry reason."],
             "start": "2026-11-28T10:05:00Z"},
            {"kind": "agent_call", "actor": "maker", "node": "A", "round": 2,
             "span_id": "a2", "status": "running", "start": "2026-11-28T10:06:00Z"},
            {"span_id": "a2", "status": "done", "end": "2026-11-28T10:08:00Z",
             "duration_s": 120},
            {"kind": "verdict", "node": "A", "round": 2, "verdict": "approved",
             "rubric_pass": ["GA.1", "GA.2"], "rubric_fail": [], "sent_back": [],
             "start": "2026-11-28T10:08:00Z"},
        ])

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def write_trace(self, values):
        (self.build / "trace.jsonl").write_text(
            "".join(json.dumps(value, sort_keys=True) + "\n" for value in values))

    def run_loop(self):
        return subprocess.run(
            [PYTHON, str(FACTORY), "loop", "--json"], cwd=str(self.project), env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=4)


class LoopFactsTests(LoopViewCase):
    def test_G5_1_every_piece_round_keeps_criteria_feedback_and_end_reason(self):
        """G5.1 every round of every piece keeps pass/fail, feedback, and why its loop ended."""
        result = self.run_loop()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        try:
            output = json.loads(result.stdout)
        except ValueError as exc:
            self.fail("factory loop --json did not return JSON: %s\n%s" % (exc, result.stdout))
        self.assertIsInstance(output.get("rounds"), list, output)
        rounds = {(row.get("piece"), row.get("round")): row for row in output["rounds"]}
        self.assertEqual(set(rounds), {("A", 1), ("A", 2), ("B", 1)})

        expected = {
            ("A", 1): (["GA.1"], ["GA.2"], ["A needs the retry reason."], None),
            ("A", 2): (["GA.1", "GA.2"], [], [], "approved"),
            ("B", 1): ([], ["GB.1"], ["B still needs its empty-state copy."], "round_limit"),
        }
        for key, facts in expected.items():
            with self.subTest(piece=key[0], round=key[1]):
                row = rounds[key]
                self.assertEqual(row.get("passed"), facts[0])
                self.assertEqual(row.get("failed"), facts[1])
                self.assertEqual(row.get("sent_back"), facts[2])
                self.assertEqual(row.get("ended_because"), facts[3])

    def test_G5_1_each_round_names_the_pieces_that_ran_side_by_side(self):
        """G5.1 each round says which other pieces overlapped it, without leaking into later rounds."""
        result = self.run_loop()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = json.loads(result.stdout)
        rounds = {(row.get("piece"), row.get("round")): row for row in output.get("rounds", [])}
        self.assertEqual(rounds[("A", 1)].get("side_by_side"), ["B"])
        self.assertEqual(rounds[("B", 1)].get("side_by_side"), ["A"])
        self.assertEqual(rounds[("A", 2)].get("side_by_side"), [])


if __name__ == "__main__":
    unittest.main()
