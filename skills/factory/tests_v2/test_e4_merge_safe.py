"""G2.9 locked real-driver tests for merge-safe fast-test handling."""

import json
import os
import shlex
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


class MergeSafeCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="factory-e4m-")
        self.tmp = Path(self._temporary.name)
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.state = self.tmp / "state"
        self.fixture = self.tmp / "fixture"
        self.build = self.state / "runs" / "toy" / "merge-safe"
        for path in (self.repo, self.home, self.fixture, self.build / "messages"):
            path.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "FACTORY_HOME": str(self.state),
            "FACTORY_BUILD": "toy/merge-safe",
            "FACTORY_OSASCRIPT_BIN": "/usr/bin/true",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self._git("init", "-q")
        self._git("config", "user.name", "E4 merge fixture")
        self._git("config", "user.email", "e4m" + chr(64) + "example.invalid")
        (self.repo / "README.md").write_text("unchanged fixture\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "fixture base")
        self.write_json(self.build / "build.json", {
            "project": "toy", "id": "merge-safe", "title": "E4 merge safety",
            "repo": str(self.repo),
        })
        (self.build / "trace.jsonl").write_text("")
        self.write_json(self.fixture / "control.json", {})
        v3_support.let_stand_ins_write(self.state, self.tmp)

    def tearDown(self):
        self._temporary.cleanup()

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], capture_output=True, text=True,
            check=True, timeout=4)

    def configure(self, fast_cmd, dependent=True, independent=False):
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
            "tests": {"fast": {"cmd": fast_cmd, "timeout_s": 3}},
            "limits": {"max_agents": 1},
            "timers": {"poll_s": 0.03, "default_cmd_timeout_s": 4,
                       "kill_grace_s": 0.08},
            "vendors": {"required": [], "optional": []},
            "notify": {"channels": []}, "plain_words_ok": [],
        }
        self.write_json(self.repo / "factory.json", config)
        pieces = [("A", [], "G2.9")]
        if dependent or independent:
            pieces.append(("B", ["A"] if dependent else [], "G2.90"))
        nodes = []
        for piece, dependencies, criterion in pieces:
            check_cmd = "%s %s %s %s" % (
                shlex.quote(PYTHON), shlex.quote(str(CHECK)), criterion,
                shlex.quote(piece.lower() + ".txt"))
            nodes.extend([
                "  - id: %s" % piece,
                "    name: %s" % piece,
                "    plain_name: Part %s" % piece,
                "    purpose: Complete fixture part %s." % piece,
                "    depends_on: [%s]" % ", ".join(dependencies),
                "    owns_files: [%s.txt]" % piece.lower(),
                "    test_files: []",
                "    check_cmd: %s" % json.dumps(check_cmd),
                "    criteria: [%s]" % criterion,
                "    max_rounds: 2",
                "    max_minutes: 1",
                "    no_progress_rounds: 2",
            ])
        (self.repo / "GOALS.md").write_text(
            "# Fixture goals\n\n## Criteria\n\n| Id | In plain words | Proof |\n"
            "|---|---|---|\n"
            "| G2.9 | Approved work is merge safe. | Fast tests prove it. |\n"
            + ("| G2.90 | Separate work stays isolated. | Its start proves it. |\n"
               if dependent or independent else ""))
        (self.repo / "GRAPH.yaml").write_text("nodes:\n" + "\n".join(nodes) + "\n")
        self._git("add", "factory.json", "GOALS.md", "GRAPH.yaml")
        self._git("commit", "-q", "-m", "fixture plan")
        v3_support.waive_plan_goals(self.repo, self.env)  # Factory v3: the owner's waiver, see v3_support

    def run_factory(self, *args, timeout=15):
        try:
            return subprocess.run(
                [PYTHON, str(FACTORY), *args], cwd=str(self.repo), env=self.env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.fail("factory %s exceeded %ss: %s" % (" ".join(args), timeout, exc))

    def trace(self):
        return [json.loads(line) for line in (self.build / "trace.jsonl").read_text().splitlines()
                if line.strip()]

    def events(self):
        path = self.fixture / "events.jsonl"
        return ([json.loads(line) for line in path.read_text().splitlines() if line.strip()]
                if path.exists() else [])

    def project_snapshot(self):
        files = {}
        for path in sorted(self.repo.rglob("*")):
            if path.is_file() and ".git" not in path.relative_to(self.repo).parts:
                files[str(path.relative_to(self.repo))] = path.read_bytes()
        return self._git("rev-parse", "HEAD").stdout.strip(), files


class MergeSafeRealDriverTests(MergeSafeCase):
    def test_G2_9_failed_candidate_never_leaks_into_independent_work(self):
        """G2.9 failed candidate A leaves independent B on main without A's file."""
        self.configure(
            [PYTHON, "-c", "import sys; print('fast fixture failed'); sys.exit(1)"],
            dependent=False, independent=True)
        main_head = self._git("rev-parse", "HEAD").stdout.strip()

        result = self.run_factory("drive")

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        starts = [event for event in self.events()
                  if event.get("event") == "start" and event.get("role") == "maker"
                  and event.get("piece") == "B"]
        self.assertTrue(starts, self.events())
        self.assertEqual(starts[0].get("head"), main_head)
        b_worktree = Path(starts[0]["cwd"])
        self.assertFalse((b_worktree / "a.txt").exists(),
                         "A's failed candidate leaked into B's independent work copy")

    def test_G1_16_restart_removes_candidate_worktree_left_by_killed_driver(self):
        """G1.16 restart removes the candidate worktree left when fast tests lose the driver."""
        marker = self.tmp / "candidate-path.txt"
        fast_code = "\n".join([
            "import os, sys, time",
            "from pathlib import Path",
            "marker = Path(%s)" % json.dumps(str(marker)),
            "if marker.exists():",
            "    sys.exit(0)",
            "marker.write_text(os.getcwd())",
            "parent = os.getppid()",
            "while os.getppid() == parent:",
            "    time.sleep(0.02)",
        ])
        self.configure([PYTHON, "-c", fast_code], dependent=False)
        process = subprocess.Popen(
            [PYTHON, str(FACTORY), "drive"], cwd=str(self.repo), env=self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)
        driver_pid = process.pid
        deadline = time.monotonic() + 8
        try:
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(marker.exists(), "fast tests never started on a candidate worktree")
        finally:
            if process.poll() is None:
                os.kill(driver_pid, 9)
            process.communicate(timeout=3)

        candidate_worktree = Path(marker.read_text().strip())
        candidate_folder = candidate_worktree.parent
        restarted = self.run_factory("drive")

        try:
            self.assertEqual(restarted.returncode, 0, restarted.stdout + restarted.stderr)
            listed = self._git("worktree", "list", "--porcelain").stdout
            self.assertNotIn("factory-candidate-", listed, listed)
            self.assertFalse(candidate_worktree.exists(), str(candidate_worktree))
            self.assertFalse(candidate_folder.exists(), str(candidate_folder))
        finally:
            if candidate_worktree.exists():
                self._git("worktree", "remove", "--force", str(candidate_worktree))
            if candidate_folder.exists():
                candidate_folder.rmdir()

    def test_G2_9_failed_fast_tests_restore_main_and_block_dependents(self):
        """G2.9 failed post-approval tests restore main, send TESTS back, and block dependents."""
        self.configure([PYTHON, "-c", "import sys; print('fast fixture failed'); sys.exit(1)"])
        before = self.project_snapshot()

        result = self.run_factory("drive")

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.project_snapshot(), before,
                         "failed fast tests changed the main branch HEAD or project files")
        sent_back = [line for line in self.trace()
                     if line.get("kind") == "verdict" and line.get("node") == "A"
                     and line.get("verdict") == "rejected"]
        self.assertTrue(sent_back, self.trace())
        self.assertEqual(sent_back[-1].get("rubric_fail"), ["TESTS"])
        maker_starts = {event.get("piece") for event in self.events()
                        if event.get("event") == "start" and event.get("role") == "maker"}
        self.assertNotIn("B", maker_starts)

    def test_G2_9_passing_fast_tests_land_approved_work_on_main(self):
        """G2.9 passing fast tests leave the approved work committed on the main branch."""
        self.configure([PYTHON, str(CHECK), "--fast"], dependent=False)
        before_head, _before_files = self.project_snapshot()

        result = self.run_factory("drive")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotEqual(self._git("rev-parse", "HEAD").stdout.strip(), before_head)
        self.assertEqual((self.repo / "a.txt").read_text(), "approved work for A\n")
        self.assertEqual(self._git("log", "-1", "--format=%s").stdout.strip(),
                         "factory: A approved")
        tests = [line for line in self.trace()
                 if line.get("kind") == "tests_run" and line.get("node") == "A"]
        self.assertTrue(tests, self.trace())
        self.assertEqual(tests[-1].get("exit_code"), 0)

    def test_G2_9_exit_127_plainly_records_fast_command_not_found(self):
        """G2.9 exit 127 records plainly that the configured fast-tests command was not found."""
        self.configure("e4m_fast_command_that_does_not_exist", dependent=False)

        result = self.run_factory("drive")

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        tests = [line for line in self.trace()
                 if line.get("kind") == "tests_run" and line.get("node") == "A"]
        self.assertTrue(tests, self.trace())
        self.assertEqual(tests[-1].get("exit_code"), 127)
        sent_back = [line for line in self.trace()
                     if line.get("kind") == "verdict" and line.get("node") == "A"
                     and "TESTS" in (line.get("rubric_fail") or [])]
        self.assertTrue(sent_back, self.trace())
        reason = str(sent_back[-1].get("sent_back") or "").lower()
        self.assertIn("fast tests command was not found", reason)


if __name__ == "__main__":
    unittest.main()
