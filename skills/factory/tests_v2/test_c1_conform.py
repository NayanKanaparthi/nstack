"""Acceptance tests for C1: compare the plan, record, and rule departures."""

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


class ConformCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-c1-conform-")
        self.tmp = Path(self._temporary.name)
        self.home = self.tmp / "home"
        self.state = self.tmp / "factory-home"
        self.project = self.tmp / "project"
        self.build = self.state / "runs" / "toy" / "c1"
        for folder in (self.home, self.project, self.build):
            folder.mkdir(parents=True)

        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/c1",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "c1", "title": "Conform fixture",
            "repo": str(self.project),
        })
        self.write_json(self.build / "plan.json", {
            "v": 1,
            "source": "GRAPH.yaml",
            "pieces": [
                {"id": "A", "name": "First piece", "depends_on": [], "stage": 1},
                {"id": "B", "name": "Second piece", "depends_on": ["A"], "stage": 2},
            ],
            "stages": [
                {"n": 1, "name": "First", "members": ["A"]},
                {"n": 2, "name": "Second", "members": ["B"]},
            ],
        })
        self.write_jsonl(self.build / "expected.jsonl", [
            {"call": "A.maker.1", "node": "A", "role": "maker", "try": 1},
            {"call": "A.checker.1", "node": "A", "role": "checker", "try": 1},
            {"call": "B.maker.1", "node": "B", "role": "maker", "try": 1},
            {"call": "B.checker.1", "node": "B", "role": "checker", "try": 1},
        ])
        self.write_jsonl(self.build / "trace.jsonl", [
            self.call("a-maker", "A.maker.1", "A", "maker"),
            self.call("a-checker", "A.checker.1", "A", "checker"),
            self.call("a-helper", "A.helper.1", "A", "helper"),
            {"kind": "deviation", "node": "A", "rule": "outside reviewer",
             "expected": "another company", "actual": "same company",
             "decided_by": "owner", "reason": "fixture", "owner_told": "yes",
             "approved_by": "owner"},
            {"kind": "incident", "node": "B", "rule": "tests before build",
             "expected": "tests first", "actual": "build first",
             "decided_by": "orchestrator", "reason": "fixture", "owner_told": "no",
             "approved_by": "nobody"},
        ])

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    @staticmethod
    def write_jsonl(path, values):
        path.write_text("".join(json.dumps(value, sort_keys=True) + "\n" for value in values))

    @staticmethod
    def call(span, call, node, actor):
        return {
            "kind": "agent_call", "span_id": span, "call": call, "node": node,
            "actor": actor, "status": "done", "start": "2026-11-29T12:00:00Z",
            "end": "2026-11-29T12:01:00Z",
        }

    def run_conform(self):
        return subprocess.run(
            [PYTHON, str(FACTORY), "conform", "--json"],
            cwd=str(self.project), env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=4,
        )

    def conform_json(self):
        result = self.run_conform()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            self.fail("factory conform --json did not return JSON: %s\n%s" %
                      (exc, result.stdout + result.stderr))


class ConformComparisonTests(ConformCase):
    def test_G4_3_conform_compares_planned_calls_with_the_record_and_rules(self):
        """G4.3 one conform command identifies missing, unplanned, and departed-from-rule facts."""
        output = self.conform_json()

        self.assertFalse(output.get("ok"), output)
        self.assertEqual(len(output.get("missing", [])), 2, output)
        self.assertEqual(len(output.get("unplanned", [])), 1, output)
        missing = "\n".join(output["missing"])
        self.assertIn("B", missing)
        self.assertIn("maker", missing.lower())
        self.assertIn("checker", missing.lower())
        self.assertIn("helper", "\n".join(output["unplanned"]).lower())

        departures = output.get("deviations", {})
        departure_text = "\n".join(departures.get("items", []))
        self.assertIn("outside reviewer", departure_text)
        self.assertIn("tests before build", departure_text)

    def test_G4_4_conform_returns_exact_integer_counts_for_each_comparison_fact(self):
        """G4.4 the comparison gives exact countable plan, record, and rule facts."""
        output = self.conform_json()

        expected = {
            "expected": 4,
            "logged": 3,
            "matched": 2,
            "missing": 2,
            "unplanned": 1,
            "duplicate": 0,
            "unfinished": 0,
        }
        self.assertEqual(output.get("counts"), expected)
        self.assertTrue(all(type(value) is int for value in output["counts"].values()))
        self.assertEqual(output.get("deviations", {}).get("total"), 2)
        self.assertEqual(output.get("deviations", {}).get("unexplained"), 1)
        self.assertIs(type(output["deviations"]["total"]), int)
        self.assertIs(type(output["deviations"]["unexplained"]), int)


if __name__ == "__main__":
    unittest.main()
