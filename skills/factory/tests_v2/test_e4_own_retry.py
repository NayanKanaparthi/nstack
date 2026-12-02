"""G2.8 locked real-driver tests for ownership checks after main moves."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests_v2 import v3_support


TESTS_DIR = Path(__file__).resolve().parent
FACTORY = TESTS_DIR.parent / "scripts" / "factory.py"
AGENT = TESTS_DIR / "fakes" / "e4o_agent.py"
FAST = TESTS_DIR / "fakes" / "e4o_fast.py"
CHECK = TESTS_DIR / "fakes" / "e4r_check.py"
PYTHON = "/usr/bin/python3"


class E4OwnRetryCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="factory-e4o-")
        self.tmp = Path(self.temporary.name)
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.fixture = self.tmp / "fixture"
        self.build = self.state / "runs" / "toy" / "own-retry"
        for folder in (self.repo, self.home, self.fixture, self.build / "messages"):
            folder.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/own-retry",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.git("init", "-q")
        self.git("config", "user.name", "E4 ownership fixture")
        self.git("config", "user.email", "e4o.invalid")
        (self.repo / "README.md").write_text("fixture\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "fixture base")
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "own-retry", "title": "E4 ownership retry",
            "repo": str(self.repo),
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
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], check=True, capture_output=True,
            text=True, timeout=5)

    def configure(self, a_rounds):
        runner = [PYTHON, str(AGENT), str(self.fixture)]
        fast = [PYTHON, str(FAST), str(self.fixture / "fast-state.json")]
        self.write_json(self.repo / "factory.json", {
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
            "timers": {"poll_s": 0.02, "default_cmd_timeout_s": 4,
                       "kill_grace_s": 0.05},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []}, "plain_words_ok": [],
        })
        goals = []
        nodes = []
        for piece, criterion, rounds in (("A", "G2.8", a_rounds), ("B", "G2.9", 1)):
            goals.append("| %s | Complete part %s. | Its check passes. |" %
                         (criterion, piece))
            command = "%s %s %s %s" % (
                shlex.quote(PYTHON), shlex.quote(str(CHECK)), criterion,
                shlex.quote(piece.lower() + ".txt"))
            nodes.extend([
                "  - id: %s" % piece,
                "    name: %s" % piece,
                "    plain_name: Part %s" % piece,
                "    purpose: Complete fixture part %s." % piece,
                "    depends_on: []",
                "    owns_files: [%s.txt]" % piece.lower(),
                "    test_files: []",
                "    check_cmd: %s" % json.dumps(command),
                "    criteria: [%s]" % criterion,
                "    max_rounds: %d" % rounds,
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

    def run_drive(self):
        try:
            return subprocess.run(
                [PYTHON, str(FACTORY), "drive"], cwd=str(self.repo), env=self.env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory drive exceeded 20s: %s" % exc)

    def trace(self):
        return [json.loads(line) for line in
                (self.build / "trace.jsonl").read_text().splitlines() if line.strip()]

    def assert_a_landed_without_own_failure(self):
        trace = self.trace()
        a_verdicts = [line for line in trace
                      if line.get("kind") == "verdict" and line.get("node") == "A"]
        self.assertEqual(len([line for line in a_verdicts
                              if "TESTS" in (line.get("rubric_fail") or [])]), 1,
                         a_verdicts)
        self.assertFalse([line for line in a_verdicts
                          if "OWN" in (line.get("rubric_fail") or [])], a_verdicts)
        a_merges = [line for line in trace
                    if line.get("kind") == "merge" and line.get("node") == "A"]
        self.assertGreaterEqual(len(a_merges), 2, a_merges)
        self.assertTrue(all(line.get("paths") == ["a.txt"] for line in a_merges), a_merges)
        b_verdicts = [line for line in trace
                      if line.get("kind") == "verdict" and line.get("node") == "B"]
        self.assertEqual(b_verdicts[-1].get("verdict"), "approved", b_verdicts)
        b_merges = [line for line in trace
                    if line.get("kind") == "merge" and line.get("node") == "B"]
        self.assertEqual([line.get("paths") for line in b_merges], [["b.txt"]], b_merges)
        self.assertEqual((self.repo / "a.txt").read_text(), "approved work for A\n")
        self.assertEqual((self.repo / "b.txt").read_text(), "approved work for B\n")
        self.assertEqual(
            self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.splitlines(),
            ["a.txt"])


class E4OwnRetryRealDriverTests(E4OwnRetryCase):
    def test_G2_8_retry_uses_moved_main_as_ownership_base(self):
        """G2.8 A retry excludes independent B's landed file from its OWN changes."""
        self.configure(a_rounds=2)

        result = self.run_drive()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_a_landed_without_own_failure()

    def test_G2_9_restart_retry_uses_moved_main_as_ownership_base(self):
        """G2.9 restarted A retry excludes B's landed file from its OWN changes."""
        self.configure(a_rounds=1)

        first = self.run_drive()

        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertEqual((self.repo / "b.txt").read_text(), "approved work for B\n")
        # the owner's grant of one more round, written through the record's own sealed append: a hand-typed
        # line would put the whole record in doubt, and then nothing on it counts (red team 7, C1)
        import factorylib  # noqa: E402  (v3_support put the kit's scripts on the path)
        factorylib.append(self.build, {
            "kind": "deviation", "node": "A", "failure_class": "more_rounds",
            "next_round": 2, "more_rounds": 1,
        })

        restarted = self.run_drive()

        self.assertEqual(restarted.returncode, 0, restarted.stdout + restarted.stderr)
        self.assert_a_landed_without_own_failure()


if __name__ == "__main__":
    unittest.main()
