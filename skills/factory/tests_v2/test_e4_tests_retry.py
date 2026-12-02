"""G2.9 locked real-driver tests for retrying failed post-approval tests."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_support


TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent
FACTORY = KIT_DIR / "scripts" / "factory.py"
AGENT = TESTS_DIR / "fakes" / "e4t_agent.py"
FAST = TESTS_DIR / "fakes" / "e4t_fast.py"
CHECK = TESTS_DIR / "fakes" / "e4r_check.py"
PYTHON = "/usr/bin/python3"
FAST_MARKER = "E4T_FAST_FAILURE_MARKER"


class E4RetryCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="factory-e4t-")
        self.tmp = Path(self.temporary.name)
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.fixture = self.tmp / "fixture"
        self.build = self.state / "runs" / "toy" / "retry"
        for folder in (self.repo, self.home, self.fixture, self.build / "messages"):
            folder.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home), "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/retry", "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.git("init", "-q")
        self.git("config", "user.name", "E4 retry fixture")
        self.git("config", "user.email", "e4t.invalid")
        (self.repo / "README.md").write_text("fixture\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "fixture base")
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "retry", "title": "E4 retry", "repo": str(self.repo),
        })
        (self.build / "trace.jsonl").write_text("")
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True, timeout=5)

    def configure(self, mode, pieces):
        runner = [PYTHON, str(AGENT), str(self.fixture)]
        fast = [PYTHON, str(FAST), str(self.fixture / "fast-state.json"), mode]
        config = {
            "project": "toy", "plan_dir": ".",
            "roles": {
                "maker": {"runner": "fixture", "model": "fixture-maker", "effort": "low"},
                "checker": {"runner": "fixture", "model": "fixture-checker", "effort": "low"},
            },
            "models": [
                {"name": "fixture-maker", "runner": "fixture", "company": "Fixture A",
                 "level": 1, "free": False, "keeps_data": False},
                {"name": "fixture-checker", "runner": "fixture", "company": "Fixture B",
                 "level": 1, "free": False, "keeps_data": False},
            ],
            "runners": {"fixture": {"cmd": runner, "retains_data": False}},
            "tests": {"fast": {"cmd": fast, "timeout_s": 3}},
            "limits": {"max_agents": 2},
            "timers": {"poll_s": 0.02, "default_cmd_timeout_s": 4, "kill_grace_s": 0.05},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []}, "plain_words_ok": [],
        }
        self.write_json(self.repo / "factory.json", config)
        nodes = []
        goals = []
        for index, piece in enumerate(pieces, 1):
            ident = piece["id"]
            criterion = "G2.%d" % (8 + index)
            goals.append("| %s | Complete part %s. | Its check passes. |" % (criterion, ident))
            check_cmd = "%s %s %s %s" % (
                shlex.quote(PYTHON), shlex.quote(str(CHECK)), criterion,
                shlex.quote(ident.lower() + ".txt"))
            nodes.extend([
                "  - id: %s" % ident,
                "    name: %s" % ident,
                "    plain_name: Part %s" % ident,
                "    purpose: %s" % piece.get(
                    "purpose", "Complete fixture part %s." % ident),
                "    depends_on: [%s]" % ", ".join(piece.get("depends", [])),
                "    owns_files: [%s.txt]" % ident.lower(),
                "    test_files: []",
                "    check_cmd: %s" % json.dumps(check_cmd),
                "    criteria: [%s]" % criterion,
                "    max_rounds: %d" % piece.get("max_rounds", 2),
                "    max_minutes: 1",
                "    no_progress_rounds: 3",
            ])
        (self.repo / "GOALS.md").write_text(
            "# Fixture goals\n\n## Criteria\n\n| Id | In plain words | Proof |\n"
            "|---|---|---|\n" + "\n".join(goals) + "\n")
        (self.repo / "GRAPH.yaml").write_text("nodes:\n" + "\n".join(nodes) + "\n")
        self.git("add", "factory.json", "GOALS.md", "GRAPH.yaml")
        self.git("commit", "-q", "-m", "fixture plan")
        v3_support.waive_plan_goals(self.repo, self.env)  # Factory v3: the owner's waiver, see v3_support

    def run_drive(self, timeout=20):
        try:
            return subprocess.run([PYTHON, str(FACTORY), "drive"], cwd=str(self.repo),
                                  env=self.env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory drive exceeded %ss: %s" % (timeout, exc))

    def trace(self):
        return [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines()
                if line.strip()]

    def events(self):
        path = self.fixture / "events.jsonl"
        return ([json.loads(line) for line in path.read_text().splitlines() if line.strip()]
                if path.exists() else [])


class E4TestsRetryTests(E4RetryCase):
    def test_G1_5_graph_purpose_reaches_first_builder_prompt_in_real_drive(self):
        """G1.5 GRAPH purpose text reaches the first builder prompt in a real drive."""
        purpose = "Carry the graph purpose marker into the first builder prompt."
        self.configure("once", [{"id": "A", "purpose": purpose}])

        result = self.run_drive()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        first_builder = next(event for event in self.events()
                             if event.get("piece") == "A" and
                             event.get("role") == "builder")
        self.assertIn(purpose, first_builder["prompt"])

    def test_G2_9_fast_failure_retries_and_round_two_approval_lands(self):
        """G2.9 one fast failure is sent to the builder and round two lands successfully."""
        self.configure("once", [{"id": "A", "max_rounds": 2}])

        result = self.run_drive()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        approvals = [line for line in self.trace()
                     if line.get("kind") == "verdict" and line.get("node") == "A"
                     and line.get("verdict") == "approved"]
        self.assertEqual(approvals[-1].get("round"), 2)
        test_rejection = next(line for line in self.trace()
                              if line.get("kind") == "verdict" and line.get("node") == "A"
                              and "TESTS" in (line.get("rubric_fail") or []))
        self.assertIn(FAST_MARKER, "\n".join(test_rejection.get("sent_back") or []))
        second_builder = [event for event in self.events()
                          if event.get("piece") == "A" and event.get("role") == "builder"][1]
        self.assertIn(FAST_MARKER, second_builder["prompt"])
        self.assertEqual((self.repo / "a.txt").read_text(), "approved work for A\n")

    def test_G2_12_repeated_fast_failure_stops_once_at_round_limit(self):
        """G2.12 repeated fast failures stop at round_limit and open one owner decision."""
        self.configure("always", [{"id": "A", "max_rounds": 2}])

        result = self.run_drive()

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        stops = [line for line in self.trace()
                 if line.get("kind") == "loop_stop" and line.get("node") == "A"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0].get("reason"), "round_limit")
        decisions = [line for line in self.trace()
                     if line.get("kind") == "wait" and line.get("node") == "A"
                     and line.get("waiting_on") == "human" and line.get("status") == "running"]
        self.assertEqual(len(decisions), 1)
        builders = [event for event in self.events()
                    if event.get("piece") == "A" and event.get("role") == "builder"]
        self.assertEqual(len(builders), 2)

    def test_G2_9_independent_piece_merges_while_failed_piece_is_held(self):
        """G2.9 an independent approved piece lands while the fast-failing piece is held."""
        self.configure("piece-a", [
            {"id": "A", "max_rounds": 1}, {"id": "B", "max_rounds": 1},
        ])

        result = self.run_drive()

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertTrue((self.repo / "b.txt").is_file(),
                        "independent approved piece B was not merged")
        self.assertEqual((self.repo / "b.txt").read_text(), "approved work for B\n")
        b_tests = [line for line in self.trace()
                   if line.get("kind") == "tests_run" and line.get("node") == "B"]
        self.assertTrue(b_tests)
        self.assertEqual(b_tests[-1].get("exit_code"), 0)

    def test_G2_12_restart_after_fast_failure_makes_progress(self):
        """G2.12 restart after a fast failure does not exit three without appending progress."""
        self.configure("always", [{"id": "A", "max_rounds": 2}])
        first = self.run_drive()
        before = len(self.trace())

        config = json.loads((self.repo / "factory.json").read_text())
        config["tests"]["fast"]["cmd"][-1] = "once"
        self.write_json(self.repo / "factory.json", config)
        with (self.build / "trace.jsonl").open("a") as stream:
            stream.write(json.dumps({
                "kind": "deviation", "node": "A", "failure_class": "more_rounds",
                "more_rounds": 1,
            }) + "\n")
        restarted = self.run_drive()
        after = len(self.trace())

        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertFalse(restarted.returncode == 3 and after == before,
                         restarted.stdout + restarted.stderr)
        self.assertGreater(after, before)


if __name__ == "__main__":
    unittest.main()
