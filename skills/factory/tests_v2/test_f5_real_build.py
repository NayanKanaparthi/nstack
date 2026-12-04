"""Factory 5: one real end-to-end run in build mode, with real Claude agents (a cheap model).

It makes real model calls, so it runs only with FACTORY_REAL_AGENTS=1. Everything stays in /tmp/f5-e2e: a test
Factory home, its own port book and a tiny notes web app with three goals, one of each check kind. The run
(tests_v2/f5_real_build.py) does what an owner and the orchestrator do: factory new, one real planner pass, one real
plan review, a second review that the round limit refuses, the owner's one approval, factory drive (one piece at a
time), the explorer on the piece it checks, then the owner's own checks with factory checked from the owner's
terminal in this test home. It writes /tmp/f5-e2e/summary.json, which this test reads.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parent


@unittest.skipUnless(os.environ.get("FACTORY_REAL_AGENTS") == "1", "makes real model calls; run with FACTORY_REAL_AGENTS=1")
class RealBuildMode(unittest.TestCase):
    def test_f5_real_build_mode_run_plans_once_builds_one_at_a_time_and_meters_it(self):
        done = subprocess.run([sys.executable, str(HERE / "f5_real_build.py"), str(KIT)], capture_output=True,
                              text=True, timeout=5400)
        sys.stderr.write(done.stdout[-3000:])
        summary = json.loads(Path("/tmp/f5-e2e/summary.json").read_text())
        self.assertTrue(summary["planned"], "the one planner pass did not give a whole plan")
        self.assertTrue(summary["marks"].get("review_limit_refused"), "a second plan review was not refused")
        self.assertTrue(summary["merges"], "no piece merged")
        kinds = {kind for _goal, _result, kind in summary["goal_results"]}
        self.assertEqual(kinds, {"factory", "explorer", "owner"})
        self.assertEqual(sorted(k for _g, k in summary["owner_checks"]), ["explorer", "owner"])
        meter = summary["meter"]
        self.assertGreater(meter["agent_calls"], 0)
        self.assertGreater(meter["tokens_out"] or 0, 0)


if __name__ == "__main__":
    unittest.main()
