"""D7.2 a piece whose launch failed: the driver says why, opens a real question, and reopen works.

Before this, `drive` ended with "A stopped because its launch failed" and nothing else, no question
was opened, and `reopen` refused with "no finished rounds". The newcomer had to start a new build.
These run the real driver, loop and role launcher against a temporary git project.
"""

import json
import time
import unittest

from tests_v2.test_e4_real import RealDriveCase

QUESTION = "Part A could not start: the maker role has no effort setting. Fix the settings, then ask for another try."


class LaunchFailure(RealDriveCase):
    def settings(self, maker_effort):
        config = json.loads((self.repo / "factory.json").read_text())
        if maker_effort is None:
            config["roles"]["maker"].pop("effort", None)
        else:
            config["roles"]["maker"]["effort"] = maker_effort
        self.write_json(self.repo / "factory.json", config)
        self._git("add", "factory.json")
        self._git("commit", "-q", "-m", "settings")

    def questions(self):
        spans = {}
        for line in self.trace():
            if line.get("kind") == "wait" and line.get("span_id"):
                spans.setdefault(line["span_id"], {}).update(line)
        return list(spans.values())

    def test_D7_2_drive_names_the_reason_and_opens_a_question(self):
        """D7.2 the closing line gives the launch reason and one owner question is opened on the piece."""
        self.configure([{"id": "A", "criterion": "G7.1"}])
        self.settings(None)
        result = self.run_factory("drive", timeout=30)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("factory: waiting for the owner: A stopped because its launch failed (role maker has no "
                      "effort in the settings. Set roles.maker.effort in factory.json (for example \"medium\"))",
                      result.stdout)
        asked = self.questions()
        self.assertEqual(len(asked), 1, asked)
        self.assertEqual(asked[0].get("node"), "A")
        self.assertEqual(asked[0].get("waiting_on"), "human")
        self.assertEqual(asked[0].get("status"), "running")
        self.assertEqual(asked[0].get("question"), QUESTION)
        self.assertTrue(asked[0].get("recommend"))
        again = self.run_factory("drive", timeout=30)
        self.assertEqual(again.returncode, 3)
        self.assertEqual(len(self.questions()), 1, "a second drive must not ask the same question again")

    def test_D7_2_reopen_after_a_launch_failure_and_drive_starts_it_again(self):
        """D7.2 reopen accepts a piece that never started (0 rounds, next round 1); drive then builds it."""
        self.configure([{"id": "A", "criterion": "G7.2"}])
        self.settings(None)
        self.assertEqual(self.run_factory("drive", timeout=30).returncode, 3)
        self.settings("low")
        # the record keeps whole seconds; an owner answers later than the second the question was asked
        time.sleep(1.1)
        reopened = self.run_factory("reopen", "A", "--reason", "the maker effort is set now")
        self.assertEqual(reopened.returncode, 0, reopened.stdout + reopened.stderr)
        self.assertIn("A is open again; its next round is 1.", reopened.stdout)
        result = self.run_factory("drive", timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("all pieces are done", result.stdout)
        verdicts = [line for line in self.trace() if line.get("kind") == "verdict" and line.get("node") == "A"]
        self.assertEqual([(v.get("round"), v.get("verdict")) for v in verdicts], [(1, "approved")])
        finished = self.run_factory("finish")
        self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)


if __name__ == "__main__":
    unittest.main()
