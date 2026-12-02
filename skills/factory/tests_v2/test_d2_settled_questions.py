"""A stop question stops showing once its piece was opened again or approved later.

The owner saw a finished build still marked "needs you" with twelve stop questions that had all
been answered by later work. These tests pin the rule: a question about one piece is settled by a
later reopen, more rounds, rule change or approval of that same piece, and by nothing else.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = KIT_DIR / "scripts"
FACTORY = SCRIPTS / "factory.py"
NOW = "2026-11-29T18:00:00Z"


def _load():
    spec = importlib.util.spec_from_file_location("factorylib_d2", str(SCRIPTS / "factorylib.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


def _wait(span, node, at, gate):
    return {"v": 1, "span_id": span, "ts": at, "project": "toy", "feature": "b", "kind": "wait",
            "actor": "orchestrator", "waiting_on": "human", "status": "running", "start": at,
            "gate": gate, "question": "%s. Do you want more attempts, to stop it, or to change a rule?" % gate,
            "recommend": "Give it more rounds or stop it.", "node": node}


class SettledQuestions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factory-d2-")
        self.home = Path(self._tmp.name) / "factory-home"
        self.build = self.home / "runs" / "toy" / "b"
        self.build.mkdir(parents=True)
        (self.build / "build.json").write_text(json.dumps({"project": "toy", "id": "b"}) + "\n")
        lines = [
            # A stopped, then opened again by the owner: settled.
            _wait("s1", "A", "2026-11-29T15:00:00Z", "Alpha stopped"),
            {"v": 1, "ts": "2026-11-29T15:05:00Z", "kind": "deviation", "node": "A",
             "failure_class": "reopened", "reason": "owner: try again"},
            # B stopped, then approved later: settled.
            _wait("s2", "B", "2026-11-29T15:10:00Z", "Beta stopped"),
            {"v": 1, "ts": "2026-11-29T15:20:00Z", "kind": "verdict", "node": "B", "round": 3,
             "verdict": "approved"},
            # C approved first, stopped afterwards: still open.
            {"v": 1, "ts": "2026-11-29T15:30:00Z", "kind": "verdict", "node": "C", "round": 1,
             "verdict": "approved"},
            _wait("s3", "C", "2026-11-29T15:40:00Z", "Gamma stopped"),
            # D stopped, and only another piece moved on: still open.
            _wait("s4", "D", "2026-11-29T15:50:00Z", "Delta stopped"),
            {"v": 1, "ts": "2026-11-29T15:55:00Z", "kind": "deviation", "node": "E",
             "failure_class": "reopened", "reason": "owner: other piece"},
            # A release question with no piece never settles by itself.
            dict(_wait("s5", None, "2026-11-29T16:00:00Z", "Release"), node=None),
        ]
        with open(str(self.build / "trace.jsonl"), "w") as out:
            for line in lines:
                out.write(json.dumps(line) + "\n")
        self.lib = _load()

    def tearDown(self):
        self._tmp.cleanup()

    def test_only_settled_questions_leave_the_board(self):
        board = self.lib.board(self.build, NOW)
        gates = [w["gate"] for w in board["waiting_on_you"]]
        self.assertEqual(gates, ["Gamma stopped", "Delta stopped", "Release"])

    def test_settled_ids(self):
        spans = self.lib.read_build(self.build)["spans"]
        self.assertEqual(self.lib.settled_waits(self.build, spans), {"s1", "s2"})

    def test_finish_does_not_count_settled_questions(self):
        env = dict(os.environ, FACTORY_HOME=str(self.home), FACTORY_OSASCRIPT_BIN="/usr/bin/true")
        run = subprocess.run([sys.executable, str(FACTORY), "finish", "--build", "toy/b"],
                             cwd=str(self.home), env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Gamma stopped", run.stdout)
        self.assertIn("Delta stopped", run.stdout)
        self.assertNotIn("Alpha stopped", run.stdout)
        self.assertNotIn("Beta stopped", run.stdout)


if __name__ == "__main__":
    unittest.main()


class SameSecond(unittest.TestCase):
    """A reopen written in the same second as the question still answers it: order is by record position."""

    def test_same_second_reopen_settles(self):
        lib = _load()
        with tempfile.TemporaryDirectory(prefix="factory-d2s-") as tmp:
            build = Path(tmp) / "runs" / "toy" / "b"
            build.mkdir(parents=True)
            at = "2026-11-29T15:00:00Z"
            lines = [_wait("s1", "A", at, "Alpha stopped"),
                     {"v": 1, "ts": at, "kind": "deviation", "node": "A", "failure_class": "reopened"},
                     _wait("s2", "A", at, "Alpha stopped again")]
            (build / "trace.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
            spans = lib.read_build(build)["spans"]
            self.assertEqual(lib.settled_waits(build, spans), {"s1"})
